# ruff: noqa: E402
from __future__ import annotations

"""Shared runtime objects for the UniFi InnerSpace MCP server.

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
from pydantic import BaseModel, ValidationError

from unifi_core.exceptions import UniFiError
from unifi_core.innerspace.managers.attenuation_manager import InnerSpaceAttenuationManager
from unifi_core.innerspace.managers.connection_manager import InnerSpaceConnectionManager
from unifi_core.innerspace.managers.floor_plan_manager import InnerSpaceFloorPlanManager
from unifi_core.innerspace.managers.inventory_manager import InnerSpaceInventoryManager
from unifi_core.innerspace.managers.project_manager import InnerSpaceProjectManager
from unifi_core.innerspace.managers.project_settings_manager import InnerSpaceProjectSettingsManager
from unifi_core.innerspace.managers.system_manager import InnerSpaceSystemManager
from unifi_core.innerspace.managers.wall_manager import InnerSpaceWallManager
from unifi_core.innerspace.managers.wall_type_manager import InnerSpaceWallTypeManager
from unifi_core.innerspace.models import writes as write_models
from unifi_core.operation_gate import GateKey, GateSettings, OperationGate, gate_registry
from unifi_core.redaction import redact_sensitive_fields
from unifi_core.targeting import ConsoleIdentity, ConsoleRegistry
from unifi_core.tls import ssl_setting
from unifi_core.write_verification import WriteVerificationResult, format_tool_payload
from unifi_innerspace_mcp.bootstrap import load_config, logger
from unifi_innerspace_mcp.tool_index import TOOL_REGISTRY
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
from unifi_mcp_shared.tool_gate import gate_settings_from_env

_TOOLS_MANIFEST_PATH = Path(__file__).resolve().parent / "tools_manifest.json"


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
        name="unifi-innerspace-mcp",
        debug=False,
        website_url=PROJECT_WEBSITE_URL,
        transport_security=transport_security,
        tools_manifest_path=_TOOLS_MANIFEST_PATH,
        mcp_content_mode=resolve_mcp_content_mode("innerspace", config=get_config()),
    )
    configure_mcp_server_metadata(server, package_name="unifi-innerspace-mcp", icon_family="innerspace")

    # Until main.py installs the full permissioned_tool, a fail-closed stand-in
    # accepts the permission kwargs so tool modules can be imported directly.
    from unifi_mcp_shared.permissioned_tool import create_import_time_tool_decorator
    from unifi_mcp_shared.protocol import create_mcp_tool_adapter

    server._original_tool = create_mcp_tool_adapter(server.tool)
    server.tool = create_import_time_tool_decorator(server._original_tool, logger=logger)

    return server


def _ssl_fingerprint(cfg: Any) -> str | None:
    """A pin from the environment, or from an operator's ``CONFIG_PATH`` file.

    Read here rather than through ``load_config``'s keys, which log their values at
    debug level: a malformed pin is rejected without being echoed, and the value
    may be something pasted by mistake.
    """
    value = resolve_env("ssl_fingerprint", env_prefix="INNERSPACE", logger=logger) or cfg.get("ssl_fingerprint")
    return str(value) if value else None


def _tls_settings(cfg: Any) -> tuple[bool, str | None]:
    """``verify_ssl`` and the pin, checked at startup.

    A malformed pin stops the server rather than starting without the check the
    operator asked for; the log line never echoes it. The warning that nothing
    checks the console is the connection manager's, logged once at its first
    request, so it is not repeated here.
    """
    verify_ssl = parse_verify_ssl(
        str(cfg.verify_ssl or False), key_name="unifi.verify_ssl in the config file", logger=logger
    )
    fingerprint = _ssl_fingerprint(cfg)
    try:
        ssl_setting(verify_ssl, fingerprint)
    except ValueError as error:
        logger.critical("Invalid UNIFI_SSL_FINGERPRINT or UNIFI_INNERSPACE_SSL_FINGERPRINT: %s", error)
        raise SystemExit(2) from None
    return verify_ssl, fingerprint


def _port(cfg: Any) -> int:
    """The console port; an empty value, as a compose file passes for an unset one, is the default 443."""
    value = str(cfg.port).strip()
    return int(value) if value else 443


@lru_cache
def get_connection_manager() -> InnerSpaceConnectionManager:
    cfg = get_config().unifi
    verify_ssl, fingerprint = _tls_settings(cfg)
    try:
        return InnerSpaceConnectionManager(
            host=cfg.host,
            username=cfg.username,
            password=cfg.password,
            port=_port(cfg),
            verify_ssl=verify_ssl,
            ssl_fingerprint=fingerprint,
            tls_env_prefix="INNERSPACE",
            auth_failure_hint=credential_cut_hint("INNERSPACE"),
            console_identity=_own_console_identity(),
            console_name=own_console_handle(),
            late_secrets=late_secrets("INNERSPACE"),
        )
    except ValueError:
        # The manager's text is fixed and carries nothing from the settings.
        logger.critical(_INVALID_ADDRESS)
        raise SystemExit(2) from None


_INVALID_ADDRESS = "UNIFI_INNERSPACE_HOST and UNIFI_INNERSPACE_PORT must name a valid console address."

# How each manager is built from the others of the same console. ``m(name)``
# returns that console's ``connection_manager`` or another manager, so the
# server's own console and every extra console share one wiring.
_MANAGER_BUILDERS: dict[str, Callable[[Callable[[str], Any]], Any]] = {
    "project_manager": lambda m: InnerSpaceProjectManager(m("connection_manager")),
    "floor_plan_manager": lambda m: InnerSpaceFloorPlanManager(m("connection_manager")),
    "inventory_manager": lambda m: InnerSpaceInventoryManager(m("connection_manager")),
    "system_manager": lambda m: InnerSpaceSystemManager(m("connection_manager")),
    "wall_manager": lambda m: InnerSpaceWallManager(m("connection_manager")),
    "wall_type_manager": lambda m: InnerSpaceWallTypeManager(m("connection_manager")),
    "attenuation_manager": lambda m: InnerSpaceAttenuationManager(m("connection_manager")),
    "project_settings_manager": lambda m: InnerSpaceProjectSettingsManager(m("connection_manager")),
}


def _primary(name: str) -> Any:
    """The server's own console's ``name``, through its ``get_*`` factory (patchable in tests)."""
    return globals()[f"get_{name}"]()


@lru_cache
def get_project_manager() -> InnerSpaceProjectManager:
    return _MANAGER_BUILDERS["project_manager"](_primary)


@lru_cache
def get_floor_plan_manager() -> InnerSpaceFloorPlanManager:
    return _MANAGER_BUILDERS["floor_plan_manager"](_primary)


@lru_cache
def get_inventory_manager() -> InnerSpaceInventoryManager:
    return _MANAGER_BUILDERS["inventory_manager"](_primary)


@lru_cache
def get_system_manager() -> InnerSpaceSystemManager:
    return _MANAGER_BUILDERS["system_manager"](_primary)


@lru_cache
def get_wall_manager() -> InnerSpaceWallManager:
    return _MANAGER_BUILDERS["wall_manager"](_primary)


@lru_cache
def get_wall_type_manager() -> InnerSpaceWallTypeManager:
    return _MANAGER_BUILDERS["wall_type_manager"](_primary)


@lru_cache
def get_attenuation_manager() -> InnerSpaceAttenuationManager:
    return _MANAGER_BUILDERS["attenuation_manager"](_primary)


@lru_cache
def get_project_settings_manager() -> InnerSpaceProjectSettingsManager:
    return _MANAGER_BUILDERS["project_settings_manager"](_primary)


# ---------------------------------------------------------------------------
# Consoles
# ---------------------------------------------------------------------------

# Extra consoles by handle, filled by get_console_registry.
_EXTRA_CONSOLES: dict[str, ConsoleSettings] = {}
_EXTRA_GRAPHS: dict[str, Callable[[str], Any]] = {}

# Console-file keys InnerSpace has no use for: it logs in with a session only and
# has no sites. A file that sets one is refused rather than half-applied.
_UNUSED_CONSOLE_KEYS = frozenset(
    {"UNIFI_SITE", *(f"UNIFI_API_KEY{suffix}" for suffix in ("", "_FILE", "_COMMAND", "_REF"))}
)


@lru_cache
def get_console_registry() -> ConsoleRegistry | None:
    """Every console this server reaches, or ``None`` for the one console it has always had.

    Extra consoles come from ``innerspace.d/<console>.env`` files (see
    :mod:`unifi_mcp_shared.console_settings`). A console file that cannot be
    used refuses startup. Registers the result with the shared targeting layer,
    which then requires a ``console`` on every tool call.
    """
    cfg = get_config().unifi
    host = str(cfg.host or "").strip()
    if not host:
        return None  # Setup mode: nothing to target yet.
    try:
        port = _port(cfg)
    except ValueError:
        logger.critical(_INVALID_ADDRESS)
        raise SystemExit(2) from None
    try:
        registry, extras = load_console_registry("innerspace", host=host, port=port, site=None, logger=logger)
    except ConsoleSettingsError as error:
        logger.critical("[innerspace] %s", error)
        raise SystemExit(2) from None
    for console in extras:
        unused = sorted(key for key in console.values if key in _UNUSED_CONSOLE_KEYS)
        if unused:
            logger.critical(
                "[innerspace] Console %r (%s) sets %s, which InnerSpace does not use: it logs in with a username "
                "and password and has no sites. Remove it from the file.",
                console.profile.console,
                console.path.name,
                ", ".join(unused),
            )
            raise SystemExit(2)
    _EXTRA_CONSOLES.clear()
    _EXTRA_CONSOLES.update({console.profile.console: console for console in extras})
    set_console_registry(registry)
    if registry is not None:
        logger.info("[innerspace] Serving %d consoles: %s", len(registry.handles()), ", ".join(registry.handles()))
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


def _extra_connection_manager(console: ConsoleSettings) -> InnerSpaceConnectionManager:
    profile = console.profile
    where = console.path.name
    verify_ssl = parse_verify_ssl(
        console.get("UNIFI_VERIFY_SSL") or "false", key_name=f"UNIFI_VERIFY_SSL in {where}", logger=logger
    )
    fingerprint = console.get("UNIFI_SSL_FINGERPRINT")
    try:
        ssl_setting(verify_ssl, fingerprint)
    except ValueError:
        logger.critical("[innerspace] Console %r (%s) has an invalid UNIFI_SSL_FINGERPRINT.", profile.console, where)
        raise SystemExit(2) from None
    if not verify_ssl and not fingerprint:
        logger.warning(
            "[innerspace] Console %r does not check its certificate; set UNIFI_SSL_FINGERPRINT in %s to pin it.",
            profile.console,
            where,
        )
    try:
        late = console.late_secrets(on_demand=connects_on_demand(get_config()))
        password = console.secret("UNIFI_PASSWORD", logger, late) or ""
    except ConsoleSettingsError as error:
        # Read first: its text names the password setting at fault, never a value.
        logger.critical("[innerspace] %s", error)
        raise SystemExit(2) from None
    try:
        return InnerSpaceConnectionManager(
            host=profile.host,
            username=console.get("UNIFI_USERNAME") or "",
            password=password,
            port=profile.port,
            verify_ssl=verify_ssl,
            ssl_fingerprint=fingerprint,
            console_identity=profile.identity,
            console_name=profile.console,
            late_secrets=late,
        )
    except ValueError:
        logger.critical("[innerspace] Console %r (%s) has an invalid UNIFI_HOST or UNIFI_PORT.", profile.console, where)
        raise SystemExit(2) from None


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
    """``name`` (``connection_manager``, ``project_manager``, ...) for whichever console the call targets.

    With one console this is the plain singleton, exactly as before.
    """
    registry = get_console_registry()
    if registry is None:
        return _primary(name)
    return console_routed(registry, lambda profile: _console_graph(profile.console)(name), label=name)


def console_handles() -> tuple[str | None, ...]:
    """Every console to connect at startup and close at shutdown; ``(None,)`` with one console."""
    registry = get_console_registry()
    return (None,) if registry is None else tuple(registry.handles())


def for_console(handle: str | None, name: str) -> Any:
    """``name`` for one console by handle, for startup and shutdown work; ``None`` is the only console."""
    return _primary(name) if handle is None else _console_graph(handle)(name)


@lru_cache
def get_gate_settings() -> GateSettings:
    """Operation-gate limits from UNIFI_INNERSPACE_* or the shared UNIFI_*; a bad value refuses startup."""
    return gate_settings_from_env("INNERSPACE", logger=logger)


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
        return gate_registry().get(GateKey.for_host(cm.host, cm.port, "innerspace"), get_gate_settings())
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
    return gate_registry().get(GateKey.for_console(profile.identity, "innerspace"), get_gate_settings())


@lru_cache
def get_tool_registry() -> dict[str, Any]:
    """Return the global tool registry for runtime access."""
    return TOOL_REGISTRY


config = get_config()
console_registry = get_console_registry()
server = get_server()
connection_manager = console_routed_runtime("connection_manager")
project_manager = console_routed_runtime("project_manager")
floor_plan_manager = console_routed_runtime("floor_plan_manager")
inventory_manager = console_routed_runtime("inventory_manager")
system_manager = console_routed_runtime("system_manager")
wall_manager = console_routed_runtime("wall_manager")
wall_type_manager = console_routed_runtime("wall_type_manager")
attenuation_manager = console_routed_runtime("attenuation_manager")
project_settings_manager = console_routed_runtime("project_settings_manager")
tool_registry = get_tool_registry()
# Read now, so a bad gate setting refuses startup instead of the first tool call.
gate_settings = get_gate_settings()
# Every console's connection is built now, so a console file whose credentials
# cannot be resolved refuses startup instead of the first call that names it.
for _handle in console_handles():
    for_console(_handle, "connection_manager")


def should_redact_sensitive_fields() -> bool:
    """Whether InnerSpace MCP responses should redact sensitive fields."""
    return should_redact_response_sensitive_fields("innerspace", config)


def tool_success(data: dict[str, Any]) -> dict[str, Any]:
    """A successful tool response, redacted according to the response policy."""
    return redact_sensitive_fields({"success": True, "data": data}, redact_sensitive=should_redact_sensitive_fields())


def tool_failure(operation: str, error: BaseException) -> dict[str, Any]:
    """Log a failed tool call and build its error response.

    InnerSpace errors are built from fixed text, the HTTP status and an error
    code, so their message is returned; when it already starts with the
    operation, the operation is not repeated. Invalid arguments get fixed text:
    the rejected value is never echoed. Anything else may carry request
    details: only its class is logged and returned.
    """
    logger.error("Failed to %s: %s", operation, type(error).__name__)
    if isinstance(error, UniFiError):
        text = str(error)
        if text.startswith(f"{operation}:"):
            return {"success": False, "error": f"Failed to {text}"}
        return {"success": False, "error": f"Failed to {operation}: {text}"}
    if isinstance(error, ValidationError):
        return {"success": False, "error": f"Failed to {operation}: invalid arguments"}
    return {"success": False, "error": f"Failed to {operation}: unexpected {type(error).__name__}"}


# Field names of the write arguments: the only parts of a validation error's location a reply may name.
_WRITE_FIELDS = frozenset(
    name
    for model in vars(write_models).values()
    if isinstance(model, type) and issubclass(model, BaseModel)
    for name in model.model_fields
)
_MAX_REPORTED_ERRORS = 3
NO_CHANGE = "No change: the console already holds the requested values, so nothing was sent."
ALREADY_APPLIED = "Already applied: an earlier call with the same arguments created these objects, so nothing was sent."
NONE_FOUND = (
    "Nothing to remove: none of these ids is in the project (already removed, or never existed), so nothing was sent."
)
# The one message for each reason a confirmed write sent nothing (the core's ``noop``).
_NOOP_MESSAGES = {"already_applied": ALREADY_APPLIED, "none_found": NONE_FOUND}


def _invalid_arguments(error: ValidationError) -> str:
    """Pydantic's fixed messages, located by known field names and indexes only; never a value or a caller's key."""
    parts = []
    for item in error.errors(include_url=False, include_input=False, include_context=False)[:_MAX_REPORTED_ERRORS]:
        where = ".".join(str(p) for p in item["loc"] if isinstance(p, int) or p in _WRITE_FIELDS)
        parts.append(f"{where}: {item['msg']}" if where else item["msg"])
    return "; ".join(parts)


def write_failure(operation: str, error: BaseException) -> dict[str, Any]:
    """A write tool's error response; invalid arguments name the field and the rule, never the value."""
    if isinstance(error, ValidationError):
        logger.error("Failed to %s: %s", operation, type(error).__name__)
        return {"success": False, "error": f"Failed to {operation}: invalid arguments: {_invalid_arguments(error)}"}
    return tool_failure(operation, error)


def write_preview(preview: dict[str, Any]) -> dict[str, Any]:
    """A preview response: nothing was sent, and confirming with the same arguments applies it."""
    message = (
        "Nothing to change: confirming sends nothing."
        if preview.get("no_op")
        else "Review the preview, then call again with the same arguments and confirm=true to apply."
    )
    return redact_sensitive_fields(
        {"success": True, "requires_confirmation": True, "preview": preview, "message": message},
        redact_sensitive=should_redact_sensitive_fields(),
    )


def write_result(result: WriteVerificationResult, *, applied: str) -> dict[str, Any]:
    """A confirmed write's response: ``success`` follows the read-back, so a write not applied is a failure.

    ``mutation_applied`` False after a send is a failure; ``None`` is a failure whose outcome is unknown.
    A success that sent nothing says whether the values were already there or an earlier identical
    create made them.
    """
    payload = format_tool_payload(result, site="", success_message=applied)
    # InnerSpace writes take a plan id, not a site, so the payload names none.
    payload.pop("site", None)
    if result.success and result.mutation_applied is False:
        payload["message"] = _NOOP_MESSAGES.get(result.metadata.get("noop"), NO_CHANGE)
    elif not result.success or result.mutation_applied is None:
        # An unknown outcome is never a success, whatever the result says.
        payload["success"] = False
        payload.pop("message", None)
        error = result.error or f"{result.operation}: the change was not applied."
        if result.mutation_applied is None and "read before retrying" not in error.lower():
            error += " Whether it was applied is unknown; read before retrying."
        payload["error"] = f"Failed to {error}"
        logger.warning("Failed to %s: mutation_applied=%s", result.operation, result.mutation_applied)
    return redact_sensitive_fields(payload, redact_sensitive=should_redact_sensitive_fields())


logger.debug("runtime.py: shared singletons initialised")
