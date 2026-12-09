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
from functools import lru_cache
from pathlib import Path
from typing import Any

from mcp.server.transport_security import TransportSecuritySettings

from unifi_core.auth import UniFiAuth
from unifi_core.operation_gate import GateKey, GateSettings, OperationGate, gate_registry
from unifi_core.tls import server_ssl_setting
from unifi_mcp_shared.bootstrap import credential_cut_hint, parse_verify_ssl, resolve_env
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
    )


@lru_cache
def get_camera_manager() -> CameraManager:
    return CameraManager(get_connection_manager())


@lru_cache
def get_event_manager() -> EventManager:
    cfg = get_config()
    events_cfg: dict = {}
    try:
        events_cfg = dict(cfg.protect.events) if hasattr(cfg, "protect") and hasattr(cfg.protect, "events") else {}
    except Exception:
        pass
    return EventManager(get_connection_manager(), config=events_cfg)


@lru_cache
def get_recording_manager() -> RecordingManager:
    return RecordingManager(get_connection_manager())


@lru_cache
def get_light_manager() -> LightManager:
    return LightManager(get_connection_manager())


@lru_cache
def get_sensor_manager() -> SensorManager:
    return SensorManager(get_connection_manager())


@lru_cache
def get_chime_manager() -> ChimeManager:
    return ChimeManager(get_connection_manager())


@lru_cache
def get_liveview_manager() -> LiveviewManager:
    return LiveviewManager(get_connection_manager())


@lru_cache
def get_recognition_manager() -> RecognitionManager:
    return RecognitionManager(get_connection_manager())


@lru_cache
def get_system_manager() -> SystemManager:
    return SystemManager(get_connection_manager())


@lru_cache
def get_ai_manager() -> AiManager:
    return AiManager(get_connection_manager())


@lru_cache
def get_alarm_manager() -> AlarmManager:
    return AlarmManager(get_connection_manager())


@lru_cache
def get_alarm_facade() -> AlarmRulesFacade:
    return AlarmRulesFacade.from_connection(get_connection_manager())


@lru_cache
def get_tool_registry() -> dict[str, Any]:
    """Return the global tool registry for runtime access."""
    return TOOL_REGISTRY


@lru_cache
def get_gate_settings() -> GateSettings:
    """Operation-gate limits from UNIFI_PROTECT_* or the shared UNIFI_*; a bad value refuses startup."""
    return gate_settings_from_env("PROTECT", logger=logger)


def get_operation_gate() -> OperationGate | None:
    """This server's controller operation gate; ``None`` while no host is configured (setup mode).

    Keyed by the configured host and port plus the product, so it outlives any
    connection manager and is shared by every tool call in this process.
    """
    cm = get_connection_manager()
    if not cm.host:
        return None
    return gate_registry().get(GateKey.for_host(cm.host, cm.port, "protect"), get_gate_settings())


@lru_cache
def get_support_bundle_adapter() -> ProtectSupportBundleAdapter:
    """Create the Protect adapter over existing safe runtime singletons."""
    return ProtectSupportBundleAdapter(get_connection_manager(), operation_gate=get_operation_gate)


@lru_cache
def get_support_bundle_service() -> SupportBundleService:
    """Create the process-wide Protect support-bundle service."""
    cfg = get_config()
    return SupportBundleService(
        adapter=get_support_bundle_adapter(),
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
auth = get_auth()
server = get_server()
connection_manager = get_connection_manager()
camera_manager = get_camera_manager()
event_manager = get_event_manager()
recording_manager = get_recording_manager()
light_manager = get_light_manager()
sensor_manager = get_sensor_manager()
chime_manager = get_chime_manager()
liveview_manager = get_liveview_manager()
recognition_manager = get_recognition_manager()
system_manager = get_system_manager()
ai_manager = get_ai_manager()
alarm_manager = get_alarm_manager()
alarm_facade = get_alarm_facade()
tool_registry = get_tool_registry()
# Read now, so a bad gate setting refuses startup instead of the first tool call.
gate_settings = get_gate_settings()
support_bundle_adapter = get_support_bundle_adapter()
support_bundle_service = get_support_bundle_service()


def should_redact_sensitive_fields() -> bool:
    """Whether Protect MCP responses should redact sensitive fields.

    Policy-resolved per call (env → config) so the surface-specific and global
    ``UNIFI_*REDACT_SENSITIVE_FIELDS`` overrides both take effect. Binds the
    ``"protect"`` prefix + config in one place for the tool modules.
    """
    return should_redact_response_sensitive_fields("protect", config)


logger.debug("runtime.py: shared singletons initialised")
