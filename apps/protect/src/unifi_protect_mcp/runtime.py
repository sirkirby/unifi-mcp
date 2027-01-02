# ruff: noqa: E402
from __future__ import annotations

"""Shared runtime objects for the UniFi-Protect MCP server.

This module is the *single* source of truth for global singletons such as the
FastMCP server instance, loaded configuration, and all manager helpers.

Downstream code (tool modules, tests, etc.) should import these via::

    from unifi_protect_mcp.runtime import server, config, camera_manager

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

from unifi_core.auth import UniFiAuth
from unifi_core.operation_gate import GateKey, GateSettings, OperationGate, gate_registry
from unifi_core.targeting import ConsoleIdentity, ConsoleRegistry
from unifi_core.tls import server_ssl_setting, ssl_setting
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
from unifi_protect_mcp.bootstrap import UNIFI_TOOL_REGISTRATION_MODE, load_config, logger
from unifi_protect_mcp.support import ProtectSupportBundleAdapter

_TOOLS_MANIFEST_PATH = Path(__file__).resolve().parent / "tools_manifest.json"
from unifi_core.protect.managers.ai_manager import AiManager
from unifi_core.protect.managers.alarm_facade import AlarmRulesFacade
from unifi_core.protect.managers.alarm_manager import AlarmManager
from unifi_core.protect.managers.camera_manager import CameraManager
from unifi_core.protect.managers.chime_manager import ChimeManager
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from unifi_core.protect.managers.event_manager import EventManager
from unifi_core.protect.managers.light_manager import LightManager
from unifi_core.protect.managers.liveview_manager import LiveviewManager
from unifi_core.protect.managers.recognition_manager import RecognitionManager
from unifi_core.protect.managers.recording_manager import RecordingManager
from unifi_core.protect.managers.sensor_manager import SensorManager
from unifi_core.protect.managers.system_manager import SystemManager
from unifi_protect_mcp.tool_index import TOOL_REGISTRY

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
    return UniFiAuth(api_key=api_key if api_key else None, late_secrets=late_secrets("PROTECT"))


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
        name="unifi-protect-mcp",
        debug=False,
        website_url=PROJECT_WEBSITE_URL,
        transport_security=transport_security,
        tools_manifest_path=_TOOLS_MANIFEST_PATH,
        mcp_content_mode=resolve_mcp_content_mode("protect", config=get_config()),
    )
    configure_mcp_server_metadata(server, package_name="unifi-protect-mcp", icon_family="protect")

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
    value = resolve_env(key, env_prefix="PROTECT", logger=logger) or cfg.get(key)
    return str(value) if value else None


# How each manager is built from the others of the same console. ``m(name)``
# returns that console's ``connection_manager`` or another manager, so the
# server's own console and every extra console share one wiring.
_MANAGER_BUILDERS: dict[str, Callable[[Callable[[str], Any]], Any]] = {
    "camera_manager": lambda m: CameraManager(m("connection_manager")),
    "event_manager": lambda m: EventManager(m("connection_manager"), config=_events_config()),
    "recording_manager": lambda m: RecordingManager(m("connection_manager")),
    "light_manager": lambda m: LightManager(m("connection_manager")),
    "sensor_manager": lambda m: SensorManager(m("connection_manager")),
    "chime_manager": lambda m: ChimeManager(m("connection_manager")),
    "liveview_manager": lambda m: LiveviewManager(m("connection_manager")),
    "recognition_manager": lambda m: RecognitionManager(m("connection_manager")),
    "system_manager": lambda m: SystemManager(m("connection_manager")),
    "ai_manager": lambda m: AiManager(m("connection_manager")),
    "alarm_manager": lambda m: AlarmManager(m("connection_manager")),
    "alarm_facade": lambda m: AlarmRulesFacade.from_connection(m("connection_manager")),
    # The operation gate is the one of the console the call targets (see get_operation_gate).
    "support_bundle_adapter": lambda m: ProtectSupportBundleAdapter(
        m("connection_manager"), operation_gate=get_operation_gate
    ),
}


def _primary(name: str) -> Any:
    """The server's own console's ``name``, through its ``get_*`` factory (patchable in tests)."""
    return globals()[f"get_{name}"]()


@lru_cache
def get_connection_manager() -> ProtectConnectionManager:
    cfg = _unifi_settings()
    api_key = getattr(cfg, "api_key", None)
    verify_ssl = parse_verify_ssl(
        str(cfg.verify_ssl or False), key_name="unifi.verify_ssl in the config file", logger=logger
    )
    fingerprint = _ssl_fingerprint(cfg)
    server_ssl_setting(logger, verify_ssl, fingerprint, product="Protect", env_prefix="PROTECT")
    return ProtectConnectionManager(
        host=cfg.host,
        username=cfg.username,
        password=cfg.password,
        port=cfg.port,
        site=cfg.site,
        verify_ssl=verify_ssl,
        api_key=api_key if api_key else None,
        ssl_fingerprint=fingerprint,
        tls_env_prefix="PROTECT",
        auth_failure_hint=credential_cut_hint("PROTECT"),
        console_identity=_own_console_identity(),
        console_name=own_console_handle(),
        late_secrets=late_secrets("PROTECT"),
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

    Extra consoles come from ``protect.d/<console>.env`` files (see
    :mod:`unifi_mcp_shared.console_settings`). A console file that cannot be
    used refuses startup. Registers the result with the shared targeting layer,
    which then requires a ``console`` on every tool call.
    """
    cfg = _unifi_settings()
    if not cfg.host:
        return None  # Setup mode: nothing to target yet.
    try:
        registry, extras = load_console_registry(
            "protect",
            host=cfg.host,
            port=cfg.port,
            site=cfg.site,
            logger=logger,
            default_site="default",
        )
    except ConsoleSettingsError as error:
        logger.critical("[protect] %s", error)
        raise SystemExit(2) from None
    _EXTRA_CONSOLES.clear()
    _EXTRA_CONSOLES.update({console.profile.console: console for console in extras})
    set_console_registry(registry)
    if registry is not None:
        logger.info("[protect] Serving %d consoles: %s", len(registry.handles()), ", ".join(registry.handles()))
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


def _extra_connection_manager(console: ConsoleSettings) -> ProtectConnectionManager:
    profile = console.profile
    where = console.path.name
    verify_ssl = parse_verify_ssl(
        console.get("UNIFI_VERIFY_SSL") or "false", key_name=f"UNIFI_VERIFY_SSL in {where}", logger=logger
    )
    fingerprint = console.get("UNIFI_SSL_FINGERPRINT")
    try:
        ssl_setting(verify_ssl, fingerprint)
    except ValueError:
        logger.critical("[protect] Console %r (%s) has an invalid UNIFI_SSL_FINGERPRINT.", profile.console, where)
        raise SystemExit(2) from None
    if not verify_ssl and not fingerprint:
        logger.warning(
            "[protect] Console %r does not check its certificate; set UNIFI_SSL_FINGERPRINT in %s to pin it.",
            profile.console,
            where,
        )
    try:
        late = console.late_secrets(on_demand=connects_on_demand(get_config()))
        api_key = console.secret("UNIFI_API_KEY", logger, late)
        password = console.secret("UNIFI_PASSWORD", logger, late) or ""
    except ConsoleSettingsError as error:
        # Read first: its text names the credential setting at fault, never a value.
        logger.critical("[protect] %s", error)
        raise SystemExit(2) from None
    return ProtectConnectionManager(
        host=profile.host,
        username=console.get("UNIFI_USERNAME") or "",
        password=password,
        port=profile.port,
        site=profile.default_site or "default",
        verify_ssl=verify_ssl,
        api_key=api_key or None,
        ssl_fingerprint=fingerprint,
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
        return dict(cfg.protect.events) if hasattr(cfg, "protect") and hasattr(cfg.protect, "events") else {}
    except Exception:
        return {}


@lru_cache
def get_camera_manager() -> CameraManager:
    return _MANAGER_BUILDERS["camera_manager"](_primary)


@lru_cache
def get_event_manager() -> EventManager:
    return _MANAGER_BUILDERS["event_manager"](_primary)


@lru_cache
def get_recording_manager() -> RecordingManager:
    return _MANAGER_BUILDERS["recording_manager"](_primary)


@lru_cache
def get_light_manager() -> LightManager:
    return _MANAGER_BUILDERS["light_manager"](_primary)


@lru_cache
def get_sensor_manager() -> SensorManager:
    return _MANAGER_BUILDERS["sensor_manager"](_primary)


@lru_cache
def get_chime_manager() -> ChimeManager:
    return _MANAGER_BUILDERS["chime_manager"](_primary)


@lru_cache
def get_liveview_manager() -> LiveviewManager:
    return _MANAGER_BUILDERS["liveview_manager"](_primary)


@lru_cache
def get_recognition_manager() -> RecognitionManager:
    return _MANAGER_BUILDERS["recognition_manager"](_primary)


@lru_cache
def get_system_manager() -> SystemManager:
    return _MANAGER_BUILDERS["system_manager"](_primary)


@lru_cache
def get_ai_manager() -> AiManager:
    return _MANAGER_BUILDERS["ai_manager"](_primary)


@lru_cache
def get_alarm_manager() -> AlarmManager:
    return _MANAGER_BUILDERS["alarm_manager"](_primary)


@lru_cache
def get_alarm_facade() -> AlarmRulesFacade:
    return _MANAGER_BUILDERS["alarm_facade"](_primary)


@lru_cache
def get_tool_registry() -> dict[str, Any]:
    """Return the global tool registry for runtime access."""
    return TOOL_REGISTRY


@lru_cache
def get_gate_settings() -> GateSettings:
    """Operation-gate limits from UNIFI_PROTECT_* or the shared UNIFI_*; a bad value refuses startup."""
    return gate_settings_from_env("PROTECT", logger=logger)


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
        return gate_registry().get(GateKey.for_host(cm.host, cm.port, "protect"), get_gate_settings())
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
    return gate_registry().get(GateKey.for_console(profile.identity, "protect"), get_gate_settings())


@lru_cache
def get_support_bundle_adapter() -> ProtectSupportBundleAdapter:
    """The server's own console's support-bundle adapter."""
    return _MANAGER_BUILDERS["support_bundle_adapter"](_primary)


@lru_cache
def get_support_bundle_service() -> SupportBundleService:
    """Create the process-wide Protect support-bundle service."""
    cfg = get_config()
    return SupportBundleService(
        # With several consoles, the adapter of the console each call targets.
        adapter=console_routed_runtime("support_bundle_adapter"),
        registration_mode=UNIFI_TOOL_REGISTRATION_MODE,
        content_mode=resolve_mcp_content_mode("protect", config=cfg),
        transports=configured_transports(cfg.server),
        diagnostics_enabled=str(cfg.server.diagnostics.get("enabled", False)).lower() in {"true", "1", "yes"},
        response_redaction_enabled=should_redact_response_sensitive_fields("protect", cfg),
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
camera_manager = console_routed_runtime("camera_manager")
event_manager = console_routed_runtime("event_manager")
recording_manager = console_routed_runtime("recording_manager")
light_manager = console_routed_runtime("light_manager")
sensor_manager = console_routed_runtime("sensor_manager")
chime_manager = console_routed_runtime("chime_manager")
liveview_manager = console_routed_runtime("liveview_manager")
recognition_manager = console_routed_runtime("recognition_manager")
system_manager = console_routed_runtime("system_manager")
ai_manager = console_routed_runtime("ai_manager")
alarm_manager = console_routed_runtime("alarm_manager")
alarm_facade = console_routed_runtime("alarm_facade")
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
    """Whether Protect MCP responses should redact sensitive fields.

    Policy-resolved per call (env → config) so the surface-specific and global
    ``UNIFI_*REDACT_SENSITIVE_FIELDS`` overrides both take effect. Binds the
    ``"protect"`` prefix + config in one place for the tool modules.
    """
    return should_redact_response_sensitive_fields("protect", config)


logger.debug("runtime.py: shared singletons initialised")
