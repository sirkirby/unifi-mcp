# ruff: noqa: E402
from __future__ import annotations

"""Shared runtime objects for the UniFi-Access MCP server.

This module is the *single* source of truth for global singletons such as the
FastMCP server instance, loaded configuration, and all manager helpers.

Downstream code (tool modules, tests, etc.) should import these via::

    from unifi_access_mcp.runtime import server, config, door_manager

Lazy factories (`get_*`) are provided so unit tests can substitute fakes by
monkey-patching before the first call.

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

from unifi_access_mcp.bootstrap import UNIFI_TOOL_REGISTRATION_MODE, load_config, logger
from unifi_access_mcp.sdk_logging import install_console_address_filter
from unifi_access_mcp.support import AccessSupportBundleAdapter
from unifi_core.operation_gate import GateKey, GateSettings, OperationGate, gate_registry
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

_TOOLS_MANIFEST_PATH = Path(__file__).resolve().parent / "tools_manifest.json"
from unifi_access_mcp.tool_index import TOOL_REGISTRY
from unifi_core.access.managers.connection_manager import AccessConnectionManager
from unifi_core.access.managers.credential_manager import CredentialManager
from unifi_core.access.managers.device_manager import DeviceManager
from unifi_core.access.managers.door_manager import DoorManager
from unifi_core.access.managers.event_manager import EventManager
from unifi_core.access.managers.policy_manager import PolicyManager
from unifi_core.access.managers.system_manager import SystemManager
from unifi_core.access.managers.visitor_manager import VisitorManager
from unifi_core.auth import UniFiAuth
from unifi_core.targeting import ConsoleIdentity, ConsoleRegistry
from unifi_core.tls import parse_fingerprint, server_ssl_setting, ssl_setting
from unifi_mcp_shared.bootstrap import (
    connects_on_demand,
    credential_cut_hint,
    late_secrets,
    parse_verify_ssl,
    resolve_env,
)
from unifi_mcp_shared.console_settings import ConsoleSettings, ConsoleSettingsError, load_console_registry
from unifi_mcp_shared.console_targeting import (
    ConsoleTargetMissing,
    console_routed,
    current_target,
    published_consoles,
    set_console_registry,
)

# ---------------------------------------------------------------------------
# Core singletons
# ---------------------------------------------------------------------------


@lru_cache
def get_config():
    """Load and cache configuration."""
    return load_config()


@lru_cache
def get_auth() -> UniFiAuth:
    """Create and cache the dual-auth instance."""
    settings = get_config().unifi
    api_key = getattr(settings, "api_key", None)
    return UniFiAuth(api_key=api_key if api_key else None, late_secrets=late_secrets("ACCESS"))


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
        "Configuring FastMCP with allowed_hosts: %s, dns_rebinding_protection: %s",
        allowed_hosts,
        enable_dns_rebinding,
    )

    server = UniFiMCPServer(
        name="unifi-access-mcp",
        debug=False,
        website_url=PROJECT_WEBSITE_URL,
        transport_security=transport_security,
        tools_manifest_path=_TOOLS_MANIFEST_PATH,
        mcp_content_mode=resolve_mcp_content_mode("access", config=get_config()),
    )
    configure_mcp_server_metadata(server, package_name="unifi-access-mcp", icon_family="access")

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


def _unifi_settings() -> Any:
    cfg = get_config().unifi
    return cfg


def _ssl_fingerprint(cfg: Any, key: str = "ssl_fingerprint") -> str | None:
    """A pin from the environment, or from an operator's ``CONFIG_PATH`` file.

    Read here rather than through ``load_config``'s keys, which log their values at
    debug level: a malformed pin is rejected without being echoed, and the value
    may be something pasted by mistake.
    """
    value = resolve_env(key, env_prefix="ACCESS", logger=logger) or cfg.get(key)
    return str(value) if value else None


def _access_tls_settings(cfg: Any) -> tuple[bool, str | None, str | None]:
    """``verify_ssl`` and the pins for port 443 and the developer API port, checked at startup.

    Pinning either port stops the startup warning: the other path is then refused
    rather than left unchecked.
    """
    verify_ssl = parse_verify_ssl(
        str(cfg.verify_ssl or False), key_name="unifi.verify_ssl in the config file", logger=logger
    )
    fingerprint = _ssl_fingerprint(cfg)
    api_fingerprint = _ssl_fingerprint(cfg, "api_ssl_fingerprint")
    try:
        api_pinned = parse_fingerprint(api_fingerprint) is not None
    except ValueError as error:
        logger.critical("Invalid UNIFI_ACCESS_API_SSL_FINGERPRINT: %s", error)
        raise SystemExit(2) from None
    server_ssl_setting(logger, verify_ssl or api_pinned, fingerprint, product="Access", env_prefix="ACCESS")
    return verify_ssl, fingerprint, api_fingerprint


# How each manager is built from the others of the same console. ``m(name)``
# returns that console's ``connection_manager`` or another manager, so the
# server's own console and every extra console share one wiring.
_MANAGER_BUILDERS: dict[str, Callable[[Callable[[str], Any]], Any]] = {
    "door_manager": lambda m: DoorManager(m("connection_manager")),
    "policy_manager": lambda m: PolicyManager(m("connection_manager")),
    "credential_manager": lambda m: CredentialManager(m("connection_manager")),
    "visitor_manager": lambda m: VisitorManager(m("connection_manager")),
    "event_manager": lambda m: EventManager(m("connection_manager"), config=_events_config()),
    "device_manager": lambda m: DeviceManager(m("connection_manager")),
    "system_manager": lambda m: SystemManager(m("connection_manager")),
    # The operation gate is the one of the console the call targets (see get_operation_gate).
    "support_bundle_adapter": lambda m: AccessSupportBundleAdapter(
        m("connection_manager"), operation_gate=get_operation_gate
    ),
}

# What a console file may set besides its connection and credentials: the pin
# for that console's developer API port, which presents its own certificate.
_CONSOLE_FILE_KEYS = frozenset({"UNIFI_API_SSL_FINGERPRINT"})


def _primary(name: str) -> Any:
    """The server's own console's ``name``, through its ``get_*`` factory (patchable in tests)."""
    return globals()[f"get_{name}"]()


def _api_port() -> int:
    """The developer API port from config.yaml ``access.api_port`` (default 12445), for every console."""
    api_port = 12445
    try:
        api_port = int(get_config().access.api_port)
    except (AttributeError, TypeError, ValueError) as exc:
        logger.debug("Could not parse access.api_port, using default %d: %s", api_port, exc)
    return api_port


@lru_cache
def get_connection_manager() -> AccessConnectionManager:
    cfg = _unifi_settings()
    verify_ssl, fingerprint, api_fingerprint = _access_tls_settings(cfg)
    api_key = getattr(cfg, "api_key", None)
    return AccessConnectionManager(
        host=cfg.host,
        username=cfg.username,
        password=cfg.password,
        port=int(cfg.port),
        verify_ssl=verify_ssl,
        api_key=api_key if api_key else None,
        api_port=_api_port(),
        ssl_fingerprint=fingerprint,
        api_ssl_fingerprint=api_fingerprint,
        tls_env_prefix="ACCESS",
        auth_failure_hint=credential_cut_hint("ACCESS"),
        console_identity=_own_console_identity(),
        console_name=own_console_handle(),
        late_secrets=late_secrets("ACCESS"),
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

    Extra consoles come from ``access.d/<console>.env`` files (see
    :mod:`unifi_mcp_shared.console_settings`). A console file that cannot be
    used refuses startup. Registers the result with the shared targeting layer,
    which then requires a ``console`` on every tool call. Also keeps every
    console's address out of the Access SDK's log lines.
    """
    cfg = _unifi_settings()
    if not cfg.host:
        return None  # Setup mode: nothing to target yet.
    try:
        registry, extras = load_console_registry(
            "access",
            host=cfg.host,
            port=cfg.port,
            site=cfg.site,
            logger=logger,
            default_site="default",
            extra_keys=_CONSOLE_FILE_KEYS,
        )
    except ConsoleSettingsError as error:
        logger.critical("[access] %s", error)
        raise SystemExit(2) from None
    _EXTRA_CONSOLES.clear()
    _EXTRA_CONSOLES.update({console.profile.console: console for console in extras})
    set_console_registry(registry)
    if registry is None:
        install_console_address_filter({str(cfg.host): None})
    else:
        install_console_address_filter({registry.get(h).host: h for h in registry.handles()})
        logger.info("[access] Serving %d consoles: %s", len(registry.handles()), ", ".join(registry.handles()))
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


def _extra_connection_manager(console: ConsoleSettings) -> AccessConnectionManager:
    profile = console.profile
    where = console.path.name
    verify_ssl = parse_verify_ssl(
        console.get("UNIFI_VERIFY_SSL") or "false", key_name=f"UNIFI_VERIFY_SSL in {where}", logger=logger
    )
    fingerprint = console.get("UNIFI_SSL_FINGERPRINT")
    api_fingerprint = console.get("UNIFI_API_SSL_FINGERPRINT")
    for key, pin in (("UNIFI_SSL_FINGERPRINT", fingerprint), ("UNIFI_API_SSL_FINGERPRINT", api_fingerprint)):
        try:
            ssl_setting(verify_ssl, pin)
        except ValueError:
            logger.critical("[access] Console %r (%s) has an invalid %s.", profile.console, where, key)
            raise SystemExit(2) from None
    if not verify_ssl and not fingerprint and not api_fingerprint:
        logger.warning(
            "[access] Console %r does not check its certificate; set UNIFI_SSL_FINGERPRINT and "
            "UNIFI_API_SSL_FINGERPRINT in %s to pin it.",
            profile.console,
            where,
        )
    try:
        late = console.late_secrets(on_demand=connects_on_demand(get_config()))
        api_key = console.secret("UNIFI_API_KEY", logger, late)
        password = console.secret("UNIFI_PASSWORD", logger, late) or ""
    except ConsoleSettingsError as error:
        # Read first: its text names the credential setting at fault, never a value.
        logger.critical("[access] %s", error)
        raise SystemExit(2) from None
    return AccessConnectionManager(
        host=profile.host,
        username=console.get("UNIFI_USERNAME") or "",
        password=password,
        port=profile.port,
        verify_ssl=verify_ssl,
        api_key=api_key or None,
        api_port=_api_port(),
        ssl_fingerprint=fingerprint,
        api_ssl_fingerprint=api_fingerprint,
        console_identity=profile.identity,
        console_name=profile.console,
        late_secrets=late,
    )


def _console_graph(handle: str) -> Callable[[str], Any]:
    """``m(name)`` for *handle*: that console's connection and managers, each built once."""
    if handle == own_console_handle():
        return _primary
    graph = _EXTRA_GRAPHS.get(handle)
    if graph is not None:
        return graph
    built: dict[str, Any] = {"connection_manager": _extra_connection_manager(_EXTRA_CONSOLES[handle])}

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


def console_handles() -> tuple[str | None, ...]:
    """Every console to connect at startup and clean up at shutdown; ``(None,)`` with one console."""
    registry = get_console_registry()
    return (None,) if registry is None else tuple(registry.handles())


def for_console(handle: str | None, name: str) -> Any:
    """``name`` for one console by handle, for startup and shutdown work; ``None`` is the only console."""
    return _primary(name) if handle is None else _console_graph(handle)(name)


def serves_several_consoles() -> bool:
    """Whether this server reaches more than one console (every call then names its ``console``)."""
    return get_console_registry() is not None


def _events_config() -> dict:
    cfg = get_config()
    try:
        return dict(cfg.access.events) if hasattr(cfg, "access") and hasattr(cfg.access, "events") else {}
    except Exception:
        return {}


@lru_cache
def get_door_manager() -> DoorManager:
    return _MANAGER_BUILDERS["door_manager"](_primary)


@lru_cache
def get_policy_manager() -> PolicyManager:
    return _MANAGER_BUILDERS["policy_manager"](_primary)


@lru_cache
def get_credential_manager() -> CredentialManager:
    return _MANAGER_BUILDERS["credential_manager"](_primary)


@lru_cache
def get_visitor_manager() -> VisitorManager:
    return _MANAGER_BUILDERS["visitor_manager"](_primary)


@lru_cache
def get_event_manager() -> EventManager:
    return _MANAGER_BUILDERS["event_manager"](_primary)


@lru_cache
def get_device_manager() -> DeviceManager:
    return _MANAGER_BUILDERS["device_manager"](_primary)


@lru_cache
def get_system_manager() -> SystemManager:
    return _MANAGER_BUILDERS["system_manager"](_primary)


@lru_cache
def get_tool_registry() -> dict[str, Any]:
    """Return the global tool registry for runtime access."""
    return TOOL_REGISTRY


@lru_cache
def get_gate_settings() -> GateSettings:
    """Operation-gate limits from UNIFI_ACCESS_* or the shared UNIFI_*; a bad value refuses startup."""
    return gate_settings_from_env("ACCESS", logger=logger)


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
        return gate_registry().get(GateKey.for_host(cm.host, cm.port, "access"), get_gate_settings())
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
    return gate_registry().get(GateKey.for_console(profile.identity, "access"), get_gate_settings())


@lru_cache
def get_support_bundle_adapter() -> AccessSupportBundleAdapter:
    """The server's own console's support-bundle adapter."""
    return _MANAGER_BUILDERS["support_bundle_adapter"](_primary)


@lru_cache
def get_support_bundle_service() -> SupportBundleService:
    """Create the process-wide Access support-bundle service."""
    cfg = get_config()
    return SupportBundleService(
        # With several consoles, the adapter of the console each call targets.
        adapter=console_routed_runtime("support_bundle_adapter"),
        registration_mode=UNIFI_TOOL_REGISTRATION_MODE,
        content_mode=resolve_mcp_content_mode("access", config=cfg),
        transports=configured_transports(cfg.server),
        diagnostics_enabled=str(cfg.server.diagnostics.get("enabled", False)).lower() in {"true", "1", "yes"},
        response_redaction_enabled=should_redact_response_sensitive_fields("access", cfg),
        manifest_reader=fixed_manifest_reader(_TOOLS_MANIFEST_PATH),
        enabled_categories=configured_filter(cfg.server.get("enabled_categories")),
        enabled_tools=configured_filter(cfg.server.get("enabled_tools")),
    )


# ---------------------------------------------------------------------------
# Shorthand aliases (import-time singletons) --------------------------------
# ---------------------------------------------------------------------------

# These provide the convenient attribute style while still being created lazily
# the first time the corresponding factory is called.

config = get_config()
console_registry = get_console_registry()
auth = get_auth()
server = get_server()
connection_manager = console_routed_runtime("connection_manager")
door_manager = console_routed_runtime("door_manager")
policy_manager = console_routed_runtime("policy_manager")
credential_manager = console_routed_runtime("credential_manager")
visitor_manager = console_routed_runtime("visitor_manager")
event_manager = console_routed_runtime("event_manager")
device_manager = console_routed_runtime("device_manager")
system_manager = console_routed_runtime("system_manager")
tool_registry = get_tool_registry()
# Read now, so a bad gate setting refuses startup instead of the first tool call.
gate_settings = get_gate_settings()
# Every console's connection is built now, so a console file whose credentials
# cannot be resolved refuses startup instead of the first call that names it.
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
    """Whether Access MCP responses should redact sensitive fields.

    Policy-resolved per call (env → config) so the surface-specific and global
    ``UNIFI_*REDACT_SENSITIVE_FIELDS`` overrides both take effect. Binds the
    ``"access"`` prefix + config in one place for the tool modules.
    """
    return should_redact_response_sensitive_fields("access", config)


logger.debug("runtime.py: shared singletons initialised")
