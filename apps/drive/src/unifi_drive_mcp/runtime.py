# ruff: noqa: E402
from __future__ import annotations

"""Shared runtime objects for the UniFi Drive MCP server.

The single source of truth for the FastMCP server instance, the loaded
configuration and the managers. Tool modules import these aliases; tests
substitute fakes by monkey-patching them.
"""

import os
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from mcp.server.transport_security import TransportSecuritySettings

from unifi_core.drive.managers.connection_manager import (
    DriveConnectionManager,
    DriveWriteNotSent,
    DriveWriteOutcomeUnknown,
)
from unifi_core.drive.managers.file_service_manager import FileServiceManager
from unifi_core.drive.managers.log_manager import DriveLogManager
from unifi_core.drive.managers.performance_manager import PerformanceManager
from unifi_core.drive.managers.shared_drive_manager import SharedDriveManager
from unifi_core.drive.managers.snapshot_manager import SnapshotManager
from unifi_core.drive.managers.storage_manager import StorageManager
from unifi_core.drive.managers.system_manager import DriveSystemManager
from unifi_core.drive.managers.user_manager import DriveUserManager
from unifi_core.exceptions import UniFiError
from unifi_core.operation_gate import GateKey, GateSettings, OperationGate, gate_registry
from unifi_core.redaction import redact_sensitive_fields
from unifi_core.targeting import ConsoleIdentity, ConsoleRegistry
from unifi_core.tls import server_ssl_setting, ssl_setting
from unifi_drive_mcp.bootstrap import load_config, logger
from unifi_drive_mcp.tool_index import TOOL_REGISTRY
from unifi_mcp_shared.bootstrap import connects_on_demand, late_secrets, parse_verify_ssl, resolve_env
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
from unifi_mcp_shared.tool_gate import gate_settings_from_env

_TOOLS_MANIFEST_PATH = Path(__file__).resolve().parent / "tools_manifest.json"
_DEFAULT_TIMEOUT_SECONDS = 30.0


@lru_cache
def get_config():
    """Load and cache configuration."""
    return load_config()


@lru_cache
def get_server() -> UniFiMCPServer:
    """Create the FastMCP server instance exactly once."""
    allowed_hosts = resolve_allowed_hosts(
        os.getenv("UNIFI_MCP_ALLOWED_HOSTS"),
        override_hosts=(
            os.getenv("UNIFI_MCP_COMPOSE_ALLOWED_HOSTS_OVERRIDE")
            if os.getenv("UNIFI_MCP_COMPOSE_ALLOWED_HOSTS_OVERRIDE_SET") == "true"
            else None
        ),
        internal_hosts=os.getenv("UNIFI_MCP_INTERNAL_ALLOWED_HOSTS"),
    )
    enable_dns_rebinding = os.getenv("UNIFI_MCP_ENABLE_DNS_REBINDING_PROTECTION", "true").lower() == "true"
    transport_security = TransportSecuritySettings(
        allowed_hosts=allowed_hosts,
        enable_dns_rebinding_protection=enable_dns_rebinding,
    )

    server = UniFiMCPServer(
        name="unifi-drive-mcp",
        debug=False,
        website_url=PROJECT_WEBSITE_URL,
        transport_security=transport_security,
        tools_manifest_path=_TOOLS_MANIFEST_PATH,
        mcp_content_mode=resolve_mcp_content_mode("drive", config=get_config()),
    )
    configure_mcp_server_metadata(server, package_name="unifi-drive-mcp", icon_family="drive")

    # Until main.py installs the full permissioned_tool, a fail-closed stand-in
    # accepts the permission kwargs so tool modules can be imported directly.
    from unifi_mcp_shared.permissioned_tool import create_import_time_tool_decorator
    from unifi_mcp_shared.protocol import create_mcp_tool_adapter

    server._original_tool = create_mcp_tool_adapter(server.tool)
    server.tool = create_import_time_tool_decorator(server._original_tool, logger=logger)

    return server


def _timeout_seconds() -> float:
    try:
        value = float(get_config().drive.timeout_seconds)
    except (AttributeError, TypeError, ValueError):
        return _DEFAULT_TIMEOUT_SECONDS
    return value if value > 0 else _DEFAULT_TIMEOUT_SECONDS


def _ssl_fingerprint(cfg: Any) -> str | None:
    """A pin from ``UNIFI_DRIVE_SSL_FINGERPRINT``, or from an operator's ``CONFIG_PATH`` file.

    Read here rather than through ``load_config``'s keys, which log their values
    at debug level. ``UNIFI_SSL_FINGERPRINT`` pins the gateway's certificate, so
    it is not used for the NAS.
    """
    value = resolve_env("ssl_fingerprint", env_prefix="DRIVE", logger=logger, shared_fallback=False) or cfg.get(
        "ssl_fingerprint"
    )
    return str(value) if value else None


def _port(cfg: Any) -> int:
    try:
        return int(cfg.get("port", 443))
    except (TypeError, ValueError):
        return 443


@lru_cache
def get_connection_manager() -> DriveConnectionManager:
    cfg = get_config().unifi
    verify_ssl = parse_verify_ssl(
        str(cfg.get("verify_ssl") or False), key_name="unifi.verify_ssl in the config file", logger=logger
    )
    fingerprint = _ssl_fingerprint(cfg)
    host = str(cfg.get("host", "") or "")
    if host:
        # Warns once when nothing checks the NAS certificate; exits on a malformed pin.
        # UNIFI_SSL_FINGERPRINT pins the gateway, so the warning names only Drive's own pin.
        server_ssl_setting(logger, verify_ssl, fingerprint, product="Drive", env_prefix="DRIVE", shared_pin=False)
    return DriveConnectionManager(
        host=host,
        username=str(cfg.get("username", "") or ""),
        password=str(cfg.get("password", "") or ""),
        port=_port(cfg),
        verify_ssl=verify_ssl,
        ssl_fingerprint=fingerprint if host else None,
        tls_env_prefix="DRIVE",
        timeout_seconds=_timeout_seconds(),
        console_identity=_own_console_identity(),
        console_name=own_console_handle(),
        late_secrets=late_secrets("DRIVE"),
    )


# How each manager is built from the others of the same console. ``m(name)``
# returns that console's ``connection_manager`` or another manager, so the
# server's own console and every extra console share one wiring.
_MANAGER_BUILDERS: dict[str, Callable[[Callable[[str], Any]], Any]] = {
    "system_manager": lambda m: DriveSystemManager(m("connection_manager")),
    "storage_manager": lambda m: StorageManager(m("connection_manager")),
    "shared_drive_manager": lambda m: SharedDriveManager(m("connection_manager")),
    "file_service_manager": lambda m: FileServiceManager(m("connection_manager"), m("shared_drive_manager")),
    "log_manager": lambda m: DriveLogManager(m("connection_manager")),
    "performance_manager": lambda m: PerformanceManager(m("connection_manager")),
    "snapshot_manager": lambda m: SnapshotManager(m("connection_manager"), m("shared_drive_manager")),
    "user_manager": lambda m: DriveUserManager(m("connection_manager")),
}


def _primary(name: str) -> Any:
    """The server's own console's ``name``, through its ``get_*`` factory (patchable in tests)."""
    return globals()[f"get_{name}"]()


@lru_cache
def get_system_manager() -> DriveSystemManager:
    return _MANAGER_BUILDERS["system_manager"](_primary)


@lru_cache
def get_storage_manager() -> StorageManager:
    return _MANAGER_BUILDERS["storage_manager"](_primary)


@lru_cache
def get_shared_drive_manager() -> SharedDriveManager:
    return _MANAGER_BUILDERS["shared_drive_manager"](_primary)


@lru_cache
def get_file_service_manager() -> FileServiceManager:
    return _MANAGER_BUILDERS["file_service_manager"](_primary)


@lru_cache
def get_log_manager() -> DriveLogManager:
    return _MANAGER_BUILDERS["log_manager"](_primary)


def get_performance_manager() -> PerformanceManager:
    return _MANAGER_BUILDERS["performance_manager"](_primary)


def get_snapshot_manager() -> SnapshotManager:
    return _MANAGER_BUILDERS["snapshot_manager"](_primary)


def get_user_manager() -> DriveUserManager:
    return _MANAGER_BUILDERS["user_manager"](_primary)


# ---------------------------------------------------------------------------
# Consoles
# ---------------------------------------------------------------------------

# Extra consoles by handle, filled by get_console_registry.
_EXTRA_CONSOLES: dict[str, ConsoleSettings] = {}
_EXTRA_GRAPHS: dict[str, Callable[[str], Any]] = {}

# Console-file keys Drive has no use for: it logs in with a session only and has
# no sites. A file that sets one is refused rather than half-applied.
_UNUSED_CONSOLE_KEYS = frozenset(
    {"UNIFI_SITE", *(f"UNIFI_API_KEY{suffix}" for suffix in ("", "_FILE", "_COMMAND", "_REF"))}
)


@lru_cache
def get_console_registry() -> ConsoleRegistry | None:
    """Every console this server reaches, or ``None`` for the one console it has always had.

    Extra consoles come from ``drive.d/<console>.env`` files (see
    :mod:`unifi_mcp_shared.console_settings`). A console file that cannot be
    used refuses startup. Registers the result with the shared targeting layer,
    which then requires a ``console`` on every tool call.
    """
    cfg = get_config().unifi
    host = str(cfg.get("host", "") or "")
    if not host:
        return None  # Setup mode: nothing to target yet.
    try:
        registry, extras = load_console_registry("drive", host=host, port=_port(cfg), site=None, logger=logger)
    except ConsoleSettingsError as error:
        logger.critical("[drive] %s", error)
        raise SystemExit(2) from None
    for console in extras:
        unused = sorted(key for key in console.values if key in _UNUSED_CONSOLE_KEYS)
        if unused:
            logger.critical(
                "[drive] Console %r (%s) sets %s, which Drive does not use: it logs in with a username and "
                "password and has no sites. Remove it from the file.",
                console.profile.console,
                console.path.name,
                ", ".join(unused),
            )
            raise SystemExit(2)
    _EXTRA_CONSOLES.clear()
    _EXTRA_CONSOLES.update({console.profile.console: console for console in extras})
    set_console_registry(registry)
    if registry is not None:
        logger.info("[drive] Serving %d consoles: %s", len(registry.handles()), ", ".join(registry.handles()))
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


def _extra_connection_manager(console: ConsoleSettings) -> DriveConnectionManager:
    profile = console.profile
    where = console.path.name
    verify_ssl = parse_verify_ssl(
        console.get("UNIFI_VERIFY_SSL") or "false", key_name=f"UNIFI_VERIFY_SSL in {where}", logger=logger
    )
    fingerprint = console.get("UNIFI_SSL_FINGERPRINT")
    try:
        ssl_setting(verify_ssl, fingerprint)
    except ValueError:
        logger.critical("[drive] Console %r (%s) has an invalid UNIFI_SSL_FINGERPRINT.", profile.console, where)
        raise SystemExit(2) from None
    if not verify_ssl and not fingerprint:
        logger.warning(
            "[drive] Console %r does not check its certificate; set UNIFI_SSL_FINGERPRINT in %s to pin it.",
            profile.console,
            where,
        )
    try:
        late = console.late_secrets(on_demand=connects_on_demand(get_config()))
        password = console.secret("UNIFI_PASSWORD", logger, late) or ""
    except ConsoleSettingsError as error:
        # Read first: its text names the password setting at fault, never a value.
        logger.critical("[drive] %s", error)
        raise SystemExit(2) from None
    return DriveConnectionManager(
        host=profile.host,
        username=console.get("UNIFI_USERNAME") or "",
        password=password,
        port=profile.port,
        verify_ssl=verify_ssl,
        ssl_fingerprint=fingerprint,
        timeout_seconds=_timeout_seconds(),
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
    """``name`` (``connection_manager``, ``system_manager``, ...) for whichever console the call targets.

    With one console this is the plain singleton, exactly as before.
    """
    registry = get_console_registry()
    if registry is None:
        return _primary(name)
    return console_routed(registry, lambda profile: _console_graph(profile.console)(name), label=name)


def console_handles() -> tuple[str | None, ...]:
    """Every console to build at startup and close at shutdown; ``(None,)`` with one console."""
    registry = get_console_registry()
    return (None,) if registry is None else tuple(registry.handles())


def for_console(handle: str | None, name: str) -> Any:
    """``name`` for one console by handle, for startup and shutdown work; ``None`` is the only console."""
    return _primary(name) if handle is None else _console_graph(handle)(name)


@lru_cache
def get_gate_settings() -> GateSettings:
    """Operation-gate limits from UNIFI_DRIVE_* or the shared UNIFI_*; a bad value refuses startup."""
    return gate_settings_from_env("DRIVE", logger=logger)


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
        return gate_registry().get(GateKey.for_host(cm.host, cm.port, "drive"), get_gate_settings())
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
    return gate_registry().get(GateKey.for_console(profile.identity, "drive"), get_gate_settings())


@lru_cache
def get_tool_registry() -> dict[str, Any]:
    """Return the global tool registry for runtime access."""
    return TOOL_REGISTRY


config = get_config()
console_registry = get_console_registry()
server = get_server()
connection_manager = console_routed_runtime("connection_manager")
system_manager = console_routed_runtime("system_manager")
storage_manager = console_routed_runtime("storage_manager")
shared_drive_manager = console_routed_runtime("shared_drive_manager")
file_service_manager = console_routed_runtime("file_service_manager")
log_manager = console_routed_runtime("log_manager")
performance_manager = console_routed_runtime("performance_manager")
snapshot_manager = console_routed_runtime("snapshot_manager")
user_manager = console_routed_runtime("user_manager")
tool_registry = get_tool_registry()
# Read now, so a bad gate setting refuses startup instead of the first tool call.
gate_settings = get_gate_settings()
# Every console's connection is built now, so a console file whose credentials
# cannot be resolved refuses startup instead of the first call that names it.
for _handle in console_handles():
    for_console(_handle, "connection_manager")


def should_redact_sensitive_fields() -> bool:
    """Whether Drive MCP responses should redact sensitive fields."""
    return should_redact_response_sensitive_fields("drive", config)


def tool_success(data: Any) -> dict[str, Any]:
    """A successful tool response, redacted according to the response policy."""
    return redact_sensitive_fields({"success": True, "data": data}, redact_sensitive=should_redact_sensitive_fields())


def tool_failure(operation: str, exc: Exception) -> dict[str, Any]:
    """Log a failed tool call and build its error response.

    Drive errors are built from fixed text, the request path, the HTTP status
    and a length-capped upstream message with the NAS address removed; their
    message is returned. Anything else may carry request details: only its
    class is returned. A change stopped before it was sent reports
    ``mutation_applied: false`` (the gate's own outcome counts the write's
    earlier reads as sent); a change sent and never answered reports
    ``mutation_applied: null``.
    """
    if isinstance(exc, (DriveWriteNotSent, DriveWriteOutcomeUnknown)):
        logger.error("Failed to %s: %s", operation, exc)
        applied = False if isinstance(exc, DriveWriteNotSent) else None
        return {"success": False, "error": f"Failed to {operation}: {exc}", "mutation_applied": applied}
    if isinstance(exc, UniFiError):
        logger.error("Failed to %s: %s", operation, exc)
        return {"success": False, "error": f"Failed to {operation}: {exc}"}
    logger.error("Failed to %s: unexpected %s", operation, type(exc).__name__, exc_info=True)
    return {"success": False, "error": f"Failed to {operation}: unexpected {type(exc).__name__}"}


logger.debug("runtime.py: shared singletons initialised")
