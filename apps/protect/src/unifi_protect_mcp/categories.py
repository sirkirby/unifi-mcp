"""Protect server category mappings and tool module map.

Maps tool category shorthands to their config key names used in
the policy gate system. This mapping is injected into the
PolicyGateChecker at startup.

Also provides:
- ``TOOL_MODULE_MAP`` for lazy/on-demand tool loading
"""

from functools import cache
from pathlib import Path
from typing import Callable, Dict

from unifi_mcp_shared.lazy_tools import (
    LazyToolLoader,
    build_tool_module_map,
)
from unifi_mcp_shared.lazy_tools import (
    setup_lazy_loading as _shared_setup_lazy_loading,
)
from unifi_mcp_shared.tool_index import policy_gates_from_manifest

# ---------------------------------------------------------------------------
# Permission category mapping
# ---------------------------------------------------------------------------

# Mapping from tool category shorthand to config key
PROTECT_CATEGORY_MAP = {
    "camera": "cameras",
    "event": "events",
    "recording": "recordings",
    "light": "lights",
    "sensor": "sensors",
    "chime": "chimes",
    "liveview": "liveviews",
    "recognition": "recognition",
    "system": "system",
    "alarm": "alarm",
    "ai": "ai",
}

# Backward-compatible alias
CATEGORY_MAP = PROTECT_CATEGORY_MAP


# ---------------------------------------------------------------------------
# Tool module map (lazy loading)
# ---------------------------------------------------------------------------

# Protect-specific manifest path
_MANIFEST_PATH = Path(__file__).parent / "tools_manifest.json"
_MANIFEST_FALLBACK = Path("apps/protect/src/unifi_protect_mcp/tools_manifest.json")


def _manifest_path() -> Path:
    return _MANIFEST_PATH if _MANIFEST_PATH.exists() else _MANIFEST_FALLBACK


def _build_tool_module_map() -> Dict[str, str]:
    """Build tool-to-module mapping for the protect app."""
    manifest = _manifest_path()
    return build_tool_module_map("unifi_protect_mcp.tools", manifest_path=str(manifest), tool_prefix="protect_")


# Build the tool map at module load time
TOOL_MODULE_MAP: Dict[str, str] = _build_tool_module_map()


# Read-only tools lazy mode lists directly, so a client that permits only
# readOnlyHint tools can call them without the non-read-only *_execute. The
# other tools in their modules stay unlisted until loaded.
# Incident evidence, and the camera lookup that reads a camera's MAC.
LAZY_DIRECT_TOOLS: tuple[str, ...] = ("protect_get_incident_evidence", "protect_get_camera")


@cache
def policy_gates() -> frozenset[tuple[str, str]]:
    """(permission_category, permission_action) pairs the manifest's tools gate on."""
    return policy_gates_from_manifest(_manifest_path())


def setup_lazy_loading(server, tool_decorator: Callable) -> LazyToolLoader:
    """Setup lazy tool loading for the protect app.

    Wraps the shared setup_lazy_loading, automatically passing TOOL_MODULE_MAP.

    Args:
        server: FastMCP server instance
        tool_decorator: The decorator function to register tools

    Returns:
        LazyToolLoader instance
    """
    return _shared_setup_lazy_loading(server, tool_decorator, TOOL_MODULE_MAP)


# Reviewed risk class of every create, update or delete tool: erases_data,
# reachability or none. The manifest must agree (tests/test_manifest_risk_classification.py).
# Change an entry only as a reviewed edit; a write tool with no entry fails CI.
RISK_CLASSES: dict[str, str] = {
    "protect_acknowledge_event": "none",
    "protect_alarm_arm": "none",
    "protect_alarm_create_rule": "none",
    "protect_alarm_delete_rule": "none",
    "protect_alarm_disarm": "none",
    "protect_alarm_fire_webhook": "none",
    "protect_alarm_update_rule": "none",
    "protect_create_liveview": "none",
    "protect_delete_known_face": "none",
    "protect_delete_known_license_plate": "none",
    "protect_delete_liveview": "none",
    "protect_delete_recording": "none",
    "protect_merge_known_faces": "none",
    "protect_ptz_move": "none",
    "protect_ptz_preset": "none",
    "protect_ptz_zoom": "none",
    "protect_reboot_camera": "none",
    "protect_rename_camera_detection_area": "none",
    "protect_toggle_recording": "none",
    "protect_toggle_rtsp": "none",
    "protect_trigger_chime": "none",
    "protect_update_ai_policy": "none",
    "protect_update_camera_settings": "none",
    "protect_update_chime": "none",
    "protect_update_known_face": "none",
    "protect_update_known_license_plate": "none",
    "protect_update_light": "none",
    "protect_update_sensor_settings": "none",
    "protect_update_viewer": "none",
}
