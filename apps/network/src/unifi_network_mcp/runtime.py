# ruff: noqa: E402
from __future__ import annotations

"""Shared runtime objects for the UniFi‑Network MCP server.

This module is the *single* source of truth for global singletons such as the
FastMCP server instance, loaded configuration, and all manager helpers.

Downstream code (tool modules, tests, etc.) should import these via::

    from unifi_network_mcp.runtime import server, config, device_manager

Lazy factories (`get_*`) are provided so unit tests can substitute fakes by
monkey‑patching before the first call.

IMPORTANT: The server's `tool` decorator is wrapped here (not in main.py) to
ensure that tool modules can be imported directly (for testing, etc.) without
errors from unrecognized decorator kwargs like `permission_category`.
"""

import os
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from mcp.server.transport_security import TransportSecuritySettings

from unifi_core.auth import UniFiAuth
from unifi_core.config_helpers import parse_config_bool
from unifi_core.operation_gate import GateKey, GateSettings, OperationGate, gate_registry
from unifi_core.targeting import ConsoleIdentity, ConsoleRegistry
from unifi_core.tls import server_ssl_setting, ssl_setting
from unifi_mcp_shared.bootstrap import _escape_interpolation, credential_cut_hint, parse_verify_ssl, resolve_env
from unifi_mcp_shared.console_settings import ConsoleSettings, ConsoleSettingsError, load_console_registry
from unifi_mcp_shared.console_targeting import (
    ConsoleTargetMissing,
    console_routed,
    current_target,
    published_consoles,
    set_console_registry,
)
from unifi_mcp_shared.metadata import PROJECT_WEBSITE_URL, configure_mcp_server_metadata
from unifi_mcp_shared.response_policy import resolve_mcp_content_mode, should_redact_response_sensitive_fields
from unifi_mcp_shared.server import UniFiMCPServer, resolve_allowed_hosts
from unifi_mcp_shared.support_bundle import (
    SupportBundleService,
    configured_filter,
    configured_transports,
    fixed_manifest_reader,
)
from unifi_mcp_shared.tool_gate import gate_settings_from_env
from unifi_network_mcp.bootstrap import UNIFI_TOOL_REGISTRATION_MODE, load_config, logger
from unifi_network_mcp.support import NetworkSupportBundleAdapter

_TOOLS_MANIFEST_PATH = Path(__file__).resolve().parent / "tools_manifest.json"
from unifi_core.network.controller_type import VALID_CONTROLLER_TYPES
from unifi_core.network.managers.acl_manager import AclManager
from unifi_core.network.managers.client_group_manager import ClientGroupManager
from unifi_core.network.managers.client_manager import ClientManager
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.network.managers.content_filter_manager import ContentFilterManager
from unifi_core.network.managers.device_manager import DeviceManager
from unifi_core.network.managers.dns_manager import DnsManager
from unifi_core.network.managers.dpi_manager import DpiManager
from unifi_core.network.managers.dynamic_dns_manager import DynamicDnsManager
from unifi_core.network.managers.event_manager import EventManager
from unifi_core.network.managers.firewall_manager import FirewallManager
from unifi_core.network.managers.gateway_settings_manager import GatewaySettingsManager
from unifi_core.network.managers.hotspot_manager import HotspotManager
from unifi_core.network.managers.matter_manager import MatterManager
from unifi_core.network.managers.nat_manager import NatManager
from unifi_core.network.managers.network_manager import NetworkManager
from unifi_core.network.managers.oon_manager import OonManager
from unifi_core.network.managers.qos_manager import QosManager
from unifi_core.network.managers.routing_manager import RoutingManager
from unifi_core.network.managers.stats_manager import StatsManager
from unifi_core.network.managers.switch_manager import SwitchManager
from unifi_core.network.managers.system_manager import SystemManager
from unifi_core.network.managers.traffic_flow_manager import TrafficFlowManager
from unifi_core.network.managers.traffic_route_manager import TrafficRouteManager
from unifi_core.network.managers.usergroup_manager import UsergroupManager
from unifi_core.network.managers.vpn_manager import VpnManager
from unifi_network_mcp.tool_index import TOOL_REGISTRY

# ---------------------------------------------------------------------------
# Core singletons
# ---------------------------------------------------------------------------


def deferred_password_enabled() -> bool:
    return parse_config_bool(get_config().get("server", {}).get("defer_controller_init", False))


def _resolve_password() -> str:
    # Reuse host-bound precedence and trusted-provider handling; do not read the API key twice.
    return str(load_config(deferred_keys=("api_key",)).unifi.password)


@lru_cache
def get_config():
    """Load and cache configuration."""
    cfg = load_config(deferred_keys=("password",))
    if not parse_config_bool(cfg.server.get("defer_controller_init", False)):
        cfg.unifi.password = _escape_interpolation(str(load_config(deferred_keys=("api_key",)).unifi.password))
    return cfg


@lru_cache
def get_auth() -> UniFiAuth:
    """Create and cache the dual-auth instance."""
    settings = get_config().unifi
    api_key = getattr(settings, "api_key", None)
    return UniFiAuth(api_key=api_key if api_key else None)


@lru_cache
def get_server() -> UniFiMCPServer:
    """Create the FastMCP server instance exactly once."""
    # The operator owns the public allowlist. Deployments such as Docker Compose
    # can add required internal service names without overriding that setting.
    allowed_hosts = resolve_allowed_hosts(
        os.getenv("UNIFI_MCP_ALLOWED_HOSTS"),
        override_hosts=(
            os.getenv("UNIFI_MCP_COMPOSE_ALLOWED_HOSTS_OVERRIDE")
            if os.getenv("UNIFI_MCP_COMPOSE_ALLOWED_HOSTS_OVERRIDE_SET") == "true"
            else None
        ),
        internal_hosts=os.getenv("UNIFI_MCP_INTERNAL_ALLOWED_HOSTS"),
    )

    # Allow disabling DNS rebinding protection entirely (default: enabled)
    # Set to "false" for Kubernetes/proxy deployments where allowed_hosts is insufficient
    enable_dns_rebinding = os.getenv("UNIFI_MCP_ENABLE_DNS_REBINDING_PROTECTION", "true").lower() == "true"

    # Configure transport security settings
    transport_security = TransportSecuritySettings(
        allowed_hosts=allowed_hosts,
        enable_dns_rebinding_protection=enable_dns_rebinding,
    )

    logger.debug(
        "Configuring FastMCP with allowed_hosts: %s, dns_rebinding_protection: %s", allowed_hosts, enable_dns_rebinding
    )

    server = UniFiMCPServer(
        name="unifi-network-mcp",
        debug=False,
        website_url=PROJECT_WEBSITE_URL,
        transport_security=transport_security,
        tools_manifest_path=_TOOLS_MANIFEST_PATH,
        mcp_content_mode=resolve_mcp_content_mode("network", config=get_config()),
    )
    configure_mcp_server_metadata(server, package_name="unifi-network-mcp", icon_family="network")

    # Until main.py installs the full permissioned_tool, a fail-closed stand-in
    # accepts the permission kwargs so tool modules can be imported directly.
    # A tool registered through it with a permission declared denies every call.
    from unifi_mcp_shared.permissioned_tool import create_import_time_tool_decorator
    from unifi_mcp_shared.protocol import create_mcp_tool_adapter

    # Wrap Layer 1 (raw FastMCP decorator) with protocol adapter.
    # server._original_tool must be set to the adapter (not raw server.tool),
    # because setup_permissioned_tool reads server._original_tool (line 47 of
    # permissioned_tool.py) and uses it as the bottom of the decorator chain.
    # This ensures Layer 3 delegates to the protocol adapter.
    server._original_tool = create_mcp_tool_adapter(server.tool)
    server.tool = create_import_time_tool_decorator(server._original_tool, logger=logger)

    return server


# ---------------------------------------------------------------------------
# Manager factories ---------------------------------------------------------
# ---------------------------------------------------------------------------

# How each manager is built from the others of the same console. ``m(name)``
# returns that console's ``connection_manager``, ``auth`` or another manager,
# so the server's own console and every extra console share one wiring.
_MANAGER_BUILDERS: dict[str, Callable[[Callable[[str], Any]], Any]] = {
    "acl_manager": lambda m: AclManager(m("connection_manager")),
    "client_group_manager": lambda m: ClientGroupManager(m("connection_manager")),
    "client_manager": lambda m: ClientManager(m("connection_manager")),
    "content_filter_manager": lambda m: ContentFilterManager(m("connection_manager")),
    "dns_manager": lambda m: DnsManager(m("connection_manager")),
    "dynamic_dns_manager": lambda m: DynamicDnsManager(m("connection_manager")),
    "dpi_manager": lambda m: DpiManager(m("connection_manager"), m("auth")),
    "device_manager": lambda m: DeviceManager(m("connection_manager")),
    "stats_manager": lambda m: StatsManager(m("connection_manager"), m("client_manager")),
    "qos_manager": lambda m: QosManager(m("connection_manager")),
    "vpn_manager": lambda m: VpnManager(m("connection_manager")),
    "network_manager": lambda m: NetworkManager(m("connection_manager")),
    "oon_manager": lambda m: OonManager(m("connection_manager")),
    "switch_manager": lambda m: SwitchManager(m("connection_manager")),
    "system_manager": lambda m: SystemManager(m("connection_manager")),
    "firewall_manager": lambda m: FirewallManager(
        m("connection_manager"),
        m("auth"),
        traffic_route_manager=m("traffic_route_manager"),
    ),
    "gateway_settings_manager": lambda m: GatewaySettingsManager(m("connection_manager")),
    "hotspot_manager": lambda m: HotspotManager(m("connection_manager")),
    "matter_manager": lambda m: MatterManager(m("connection_manager")),
    "usergroup_manager": lambda m: UsergroupManager(m("connection_manager")),
    "routing_manager": lambda m: RoutingManager(m("connection_manager")),
    "nat_manager": lambda m: NatManager(m("connection_manager")),
    "traffic_flow_manager": lambda m: TrafficFlowManager(
        m("connection_manager"), m("dpi_manager"), m("client_manager")
    ),
    "traffic_route_manager": lambda m: TrafficRouteManager(m("connection_manager"), m("network_manager")),
    "event_manager": lambda m: EventManager(m("connection_manager"), config=_events_config()),
    # The operation gate is the one of the console the call targets (see get_operation_gate).
    "support_bundle_adapter": lambda m: NetworkSupportBundleAdapter(
        m("connection_manager"),
        integration_api_key_configured=m("auth").has_api_key,
        operation_gate=get_operation_gate,
    ),
}

# What a console file may set besides its connection and credentials: the
# connection manager applies each to that console only.
_CONSOLE_FILE_KEYS = frozenset({"UNIFI_CONTROLLER_TYPE"})


def _primary(name: str) -> Any:
    """The server's own console's ``name``, through its ``get_*`` factory (patchable in tests)."""
    return globals()[f"get_{name}"]()


def _unifi_settings() -> Any:
    cfg = get_config().unifi
    return cfg


def _ssl_fingerprint(cfg: Any, key: str = "ssl_fingerprint") -> str | None:
    """A pin from the environment, or from an operator's ``CONFIG_PATH`` file.

    Read here rather than through ``load_config``'s keys, which log their values at
    debug level: a malformed pin is rejected without being echoed, and the value
    may be something pasted by mistake.
    """
    value = resolve_env(key, env_prefix="NETWORK", logger=logger) or cfg.get(key)
    return str(value) if value else None


@lru_cache
def get_connection_manager() -> ConnectionManager:
    cfg = _unifi_settings()
    verify_ssl = parse_verify_ssl(
        str(cfg.verify_ssl or False), key_name="unifi.verify_ssl in the config file", logger=logger
    )
    fingerprint = _ssl_fingerprint(cfg)
    server_ssl_setting(logger, verify_ssl, fingerprint, product="Network", env_prefix="NETWORK")
    return ConnectionManager(
        host=cfg.host,
        username=cfg.username,
        password=cfg.password,
        password_provider=_resolve_password if deferred_password_enabled() else None,
        port=cfg.port,
        site=cfg.site,
        verify_ssl=verify_ssl,
        ssl_fingerprint=fingerprint,
        tls_env_prefix="NETWORK",
        auth=get_auth(),
        auth_failure_hint=credential_cut_hint("NETWORK"),
        console_identity=_own_console_identity(),
        console_name=own_console_handle(),
    )


# ---------------------------------------------------------------------------
# Consoles ------------------------------------------------------------------
# ---------------------------------------------------------------------------

# Extra consoles by handle, filled by get_console_registry.
_EXTRA_CONSOLES: dict[str, ConsoleSettings] = {}
_EXTRA_GRAPHS: dict[str, Callable[[str], Any]] = {}


@lru_cache
def get_console_registry() -> ConsoleRegistry | None:
    """Every console this server reaches, or ``None`` for the one console it has always had.

    Extra consoles come from ``network.d/<console>.env`` files (see
    :mod:`unifi_mcp_shared.console_settings`). A console file that cannot be
    used refuses startup. Registers the result with the shared targeting layer,
    which then requires a ``console`` on every tool call.
    """
    cfg = _unifi_settings()
    if not cfg.host:
        return None  # Setup mode: nothing to target yet.
    try:
        registry, extras = load_console_registry(
            "network",
            host=cfg.host,
            port=cfg.port,
            site=cfg.site,
            logger=logger,
            default_site="default",
            extra_keys=_CONSOLE_FILE_KEYS,
        )
    except ConsoleSettingsError as error:
        logger.critical("[network] %s", error)
        raise SystemExit(2) from None
    _EXTRA_CONSOLES.clear()
    _EXTRA_CONSOLES.update({console.profile.console: console for console in extras})
    set_console_registry(registry)
    if registry is not None:
        logger.info("[network] Serving %d consoles: %s", len(registry.handles()), ", ".join(registry.handles()))
    return registry


def _own_console_identity() -> ConsoleIdentity | None:
    """The identity recorded for the server's own console, checked before every login once setup named it."""
    registry = get_console_registry()
    if registry is not None:
        return registry.get(own_console_handle()).identity
    # A lone console named by setup is published with this identity for gateways to
    # route by, so it is confirmed exactly like a console among several.
    lone = published_consoles()
    return ConsoleIdentity.parse(lone[0]["identity"]) if lone else None


def own_console_handle() -> str | None:
    """The handle of the console from the server's own settings; ``None`` with one console."""
    registry = get_console_registry()
    if registry is None:
        return None
    extras = set(_EXTRA_CONSOLES)
    return next(handle for handle in registry.handles() if handle not in extras)


def _extra_connection_manager(console: ConsoleSettings) -> ConnectionManager:
    profile = console.profile
    where = console.path.name
    verify_ssl = parse_verify_ssl(
        console.get("UNIFI_VERIFY_SSL") or "false", key_name=f"UNIFI_VERIFY_SSL in {where}", logger=logger
    )
    fingerprint = console.get("UNIFI_SSL_FINGERPRINT")
    try:
        ssl_setting(verify_ssl, fingerprint)
    except ValueError:
        logger.critical("[network] Console %r (%s) has an invalid UNIFI_SSL_FINGERPRINT.", profile.console, where)
        raise SystemExit(2) from None
    if not verify_ssl and not fingerprint:
        logger.warning(
            "[network] Console %r does not check its certificate; set UNIFI_SSL_FINGERPRINT in %s to pin it.",
            profile.console,
            where,
        )
    controller_type = (console.get("UNIFI_CONTROLLER_TYPE") or "").lower() or None
    if controller_type is not None and controller_type not in VALID_CONTROLLER_TYPES:
        logger.critical(
            "[network] Console %r (%s) has an invalid UNIFI_CONTROLLER_TYPE; use auto, proxy or direct.",
            profile.console,
            where,
        )
        raise SystemExit(2)
    try:
        api_key = console.secret("UNIFI_API_KEY", logger)
        password = "" if deferred_password_enabled() else console.secret("UNIFI_PASSWORD", logger) or ""
    except ConsoleSettingsError as error:
        # Read first: its text names the credential setting at fault, never a value.
        logger.critical("[network] %s", error)
        raise SystemExit(2) from None
    return ConnectionManager(
        host=profile.host,
        username=console.get("UNIFI_USERNAME") or "",
        password=password,
        password_provider=(lambda: console.secret("UNIFI_PASSWORD", logger) or "")
        if deferred_password_enabled()
        else None,
        port=profile.port,
        site=profile.default_site or "default",
        verify_ssl=verify_ssl,
        ssl_fingerprint=fingerprint,
        auth=UniFiAuth(api_key=api_key or None),
        console_identity=profile.identity,
        controller_type=controller_type,
        console_name=profile.console,
    )


def _console_graph(handle: str) -> Callable[[str], Any]:
    """``m(name)`` for *handle*: that console's connection, auth and managers, each built once."""
    if handle == own_console_handle():
        return _primary
    graph = _EXTRA_GRAPHS.get(handle)
    if graph is not None:
        return graph
    connection = _extra_connection_manager(_EXTRA_CONSOLES[handle])
    built: dict[str, Any] = {"connection_manager": connection, "auth": connection.unifi_auth}

    def lookup(name: str) -> Any:
        if name not in built:
            built[name] = _MANAGER_BUILDERS[name](lookup)
        return built[name]

    _EXTRA_GRAPHS[handle] = lookup
    return lookup


def console_routed_runtime(name: str) -> Any:
    """``name`` (``connection_manager``, ``event_manager``, ...) for whichever console the call targets.

    With one console this is the plain singleton, exactly as before.
    """
    registry = get_console_registry()
    if registry is None:
        return _primary(name)
    return console_routed(registry, lambda profile: _console_graph(profile.console)(name), label=name)


def for_current_console(name: str) -> Any:
    """``name`` for the console the running call targets: the plain singleton with one console."""
    if get_console_registry() is None:
        return _primary(name)
    return globals()[name]


def console_handles() -> tuple[str | None, ...]:
    """Every console to connect at startup and clean up at shutdown; ``(None,)`` with one console."""
    registry = get_console_registry()
    return (None,) if registry is None else tuple(registry.handles())


def for_console(handle: str | None, name: str) -> Any:
    """``name`` for one console by handle, for startup and shutdown work; ``None`` is the only console."""
    return _primary(name) if handle is None else _console_graph(handle)(name)


@lru_cache
def get_acl_manager() -> AclManager:
    return _MANAGER_BUILDERS["acl_manager"](_primary)


@lru_cache
def get_client_group_manager() -> ClientGroupManager:
    return _MANAGER_BUILDERS["client_group_manager"](_primary)


@lru_cache
def get_client_manager() -> ClientManager:
    return _MANAGER_BUILDERS["client_manager"](_primary)


@lru_cache
def get_content_filter_manager() -> ContentFilterManager:
    return _MANAGER_BUILDERS["content_filter_manager"](_primary)


@lru_cache
def get_dns_manager() -> DnsManager:
    return _MANAGER_BUILDERS["dns_manager"](_primary)


@lru_cache
def get_dynamic_dns_manager() -> DynamicDnsManager:
    return _MANAGER_BUILDERS["dynamic_dns_manager"](_primary)


@lru_cache
def get_dpi_manager() -> DpiManager:
    return _MANAGER_BUILDERS["dpi_manager"](_primary)


@lru_cache
def get_device_manager() -> DeviceManager:
    return _MANAGER_BUILDERS["device_manager"](_primary)


@lru_cache
def get_stats_manager() -> StatsManager:
    return _MANAGER_BUILDERS["stats_manager"](_primary)


@lru_cache
def get_qos_manager() -> QosManager:
    return _MANAGER_BUILDERS["qos_manager"](_primary)


@lru_cache
def get_vpn_manager() -> VpnManager:
    return _MANAGER_BUILDERS["vpn_manager"](_primary)


@lru_cache
def get_network_manager() -> NetworkManager:
    return _MANAGER_BUILDERS["network_manager"](_primary)


@lru_cache
def get_oon_manager() -> OonManager:
    return _MANAGER_BUILDERS["oon_manager"](_primary)


@lru_cache
def get_switch_manager() -> SwitchManager:
    return _MANAGER_BUILDERS["switch_manager"](_primary)


@lru_cache
def get_system_manager() -> SystemManager:
    return _MANAGER_BUILDERS["system_manager"](_primary)


@lru_cache
def get_firewall_manager() -> FirewallManager:
    return _MANAGER_BUILDERS["firewall_manager"](_primary)


@lru_cache
def get_gateway_settings_manager() -> GatewaySettingsManager:
    return _MANAGER_BUILDERS["gateway_settings_manager"](_primary)


def _events_config() -> dict:
    cfg = get_config()
    try:
        return dict(cfg.network.events) if hasattr(cfg, "network") and hasattr(cfg.network, "events") else {}
    except Exception as exc:
        logger.warning("Ignoring unreadable network.events config (%s); using defaults", type(exc).__name__)
        return {}


@lru_cache
def get_event_manager() -> EventManager:
    return _MANAGER_BUILDERS["event_manager"](_primary)


@lru_cache
def get_hotspot_manager() -> HotspotManager:
    return _MANAGER_BUILDERS["hotspot_manager"](_primary)


@lru_cache
def get_matter_manager() -> MatterManager:
    return _MANAGER_BUILDERS["matter_manager"](_primary)


@lru_cache
def get_usergroup_manager() -> UsergroupManager:
    return _MANAGER_BUILDERS["usergroup_manager"](_primary)


@lru_cache
def get_routing_manager() -> RoutingManager:
    return _MANAGER_BUILDERS["routing_manager"](_primary)


@lru_cache
def get_nat_manager() -> NatManager:
    return _MANAGER_BUILDERS["nat_manager"](_primary)


@lru_cache
def get_traffic_flow_manager() -> TrafficFlowManager:
    return _MANAGER_BUILDERS["traffic_flow_manager"](_primary)


@lru_cache
def get_traffic_route_manager() -> TrafficRouteManager:
    return _MANAGER_BUILDERS["traffic_route_manager"](_primary)


@lru_cache
def get_tool_registry() -> dict[str, Any]:
    """Return the global tool registry for runtime access."""
    return TOOL_REGISTRY


@lru_cache
def get_gate_settings() -> GateSettings:
    """Operation-gate limits from UNIFI_NETWORK_* or the shared UNIFI_*; a bad value refuses startup."""
    return gate_settings_from_env("NETWORK", logger=logger)


def get_operation_gate() -> OperationGate | None:
    """The operation gate of the console this call targets; ``None`` while no host is configured (setup mode).

    With one console it is keyed by the configured host and port plus the
    product, as always. With several, each console's gate is keyed by its
    recorded identity, so two names or addresses for one console share a gate
    and two consoles never do. Outlives any connection manager.
    """
    registry = get_console_registry()
    if registry is None:
        cm = get_connection_manager()
        if not cm.host:
            return None
        return gate_registry().get(GateKey.for_host(cm.host, cm.port, "network"), get_gate_settings())
    target = current_target()
    if target is None:
        raise ConsoleTargetMissing("the operation gate was requested outside a call that names its console")
    return console_operation_gate(target.console)


def console_operation_gate(handle: str) -> OperationGate:
    """The operation gate of one named console (multi-console only)."""
    registry = get_console_registry()
    profile = registry.get(handle) if registry is not None else None
    if profile is None or profile.identity is None:
        raise ConsoleTargetMissing(f"no console {handle!r} with a recorded identity")
    return gate_registry().get(GateKey.for_console(profile.identity, "network"), get_gate_settings())


@lru_cache
def get_support_bundle_adapter() -> NetworkSupportBundleAdapter:
    """The server's own console's support-bundle adapter."""
    return _MANAGER_BUILDERS["support_bundle_adapter"](_primary)


@lru_cache
def get_support_bundle_service() -> SupportBundleService:
    """Create the process-wide Network support-bundle service."""
    cfg = get_config()
    return SupportBundleService(
        # With several consoles, the adapter of the console each call targets.
        adapter=console_routed_runtime("support_bundle_adapter"),
        registration_mode=UNIFI_TOOL_REGISTRATION_MODE,
        content_mode=resolve_mcp_content_mode("network", config=cfg),
        transports=configured_transports(cfg.server),
        diagnostics_enabled=str(cfg.server.diagnostics.get("enabled", False)).lower() in {"true", "1", "yes"},
        response_redaction_enabled=should_redact_response_sensitive_fields("network", cfg),
        manifest_reader=fixed_manifest_reader(_TOOLS_MANIFEST_PATH),
        enabled_categories=configured_filter(cfg.server.get("enabled_categories")),
        enabled_tools=configured_filter(cfg.server.get("enabled_tools")),
    )


# ---------------------------------------------------------------------------
# Shorthand aliases (import‑time singletons) --------------------------------
# ---------------------------------------------------------------------------

# These provide the convenient attribute style while still being created lazily
# the first time the corresponding factory is called.

config = get_config()
console_registry = get_console_registry()
auth = get_auth()
server = get_server()
connection_manager = console_routed_runtime("connection_manager")
acl_manager = console_routed_runtime("acl_manager")
client_group_manager = console_routed_runtime("client_group_manager")
client_manager = console_routed_runtime("client_manager")
content_filter_manager = console_routed_runtime("content_filter_manager")
dns_manager = console_routed_runtime("dns_manager")
dynamic_dns_manager = console_routed_runtime("dynamic_dns_manager")
dpi_manager = console_routed_runtime("dpi_manager")
device_manager = console_routed_runtime("device_manager")
stats_manager = console_routed_runtime("stats_manager")
switch_manager = console_routed_runtime("switch_manager")
qos_manager = console_routed_runtime("qos_manager")
vpn_manager = console_routed_runtime("vpn_manager")
network_manager = console_routed_runtime("network_manager")
oon_manager = console_routed_runtime("oon_manager")
system_manager = console_routed_runtime("system_manager")
firewall_manager = console_routed_runtime("firewall_manager")
gateway_settings_manager = console_routed_runtime("gateway_settings_manager")
event_manager = console_routed_runtime("event_manager")
hotspot_manager = console_routed_runtime("hotspot_manager")
matter_manager = console_routed_runtime("matter_manager")
usergroup_manager = console_routed_runtime("usergroup_manager")
routing_manager = console_routed_runtime("routing_manager")
nat_manager = console_routed_runtime("nat_manager")
traffic_flow_manager = console_routed_runtime("traffic_flow_manager")
traffic_route_manager = console_routed_runtime("traffic_route_manager")
tool_registry = get_tool_registry()
# Read now, so a bad gate setting refuses startup instead of the first tool call.
gate_settings = get_gate_settings()
# Build every console now. Deferred passwords are resolved by its first connection
# attempt; all other settings retain their startup validation.
for _handle in console_handles():
    for_console(_handle, "connection_manager")
support_bundle_adapter = get_support_bundle_adapter()
support_bundle_service = get_support_bundle_service()


def get_support_bundle_handler() -> Callable[..., Any]:
    """The support bundle tool's handler: it reports on the console the call targets.

    Register it with ``support_bundle_per_console=True``: with several consoles
    the tool then takes ``console`` like any read.
    """
    return get_support_bundle_service().generate


def should_redact_sensitive_fields() -> bool:
    """Whether Network MCP responses should redact sensitive fields.

    Policy-resolved per call (env → config) so the surface-specific and global
    ``UNIFI_*REDACT_SENSITIVE_FIELDS`` overrides both take effect. Binds the
    ``"network"`` prefix + config in one place for the tool modules.
    """
    return should_redact_response_sensitive_fields("network", config)


logger.debug("runtime.py: shared singletons initialised")
