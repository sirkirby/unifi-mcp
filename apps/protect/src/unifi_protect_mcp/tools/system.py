"""System tools for UniFi Protect MCP server.

Provides read-only tools for querying NVR system info, health,
connected viewers, and firmware update status.
"""

import logging
from typing import Annotated, Any, Dict

from mcp.types import ToolAnnotations
from pydantic import Field

from unifi_core.confirmation import preview_response
from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.models.system import (
    firmware_status_from_controller,
    health_from_controller,
    system_info_from_controller,
    viewer_from_controller,
    viewer_list_from_controller,
)
from unifi_protect_mcp.runtime import server, system_manager

logger = logging.getLogger(__name__)


@server.tool(
    name="protect_get_system_info",
    permission_action="read",
    description=(
        "Returns NVR model, firmware version, uptime, storage usage, and connected device counts. "
        "Use for basic 'is the NVR healthy?' checks and capacity overview."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_get_system_info() -> Dict[str, Any]:
    """Get Protect NVR system information."""
    logger.info("protect_get_system_info tool called")
    try:
        raw = await system_manager.get_system_info()
        data = system_info_from_controller(raw).model_dump(exclude_none=True)
        return {"success": True, "data": data}
    except Exception as e:
        logger.error("Error getting system info: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get system info: {e}"}


@server.tool(
    name="protect_get_health",
    permission_action="read",
    description=(
        "Returns NVR health summary including CPU load and temperature, memory usage, "
        "and storage utilization. Use to diagnose performance issues or storage pressure."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_get_health() -> Dict[str, Any]:
    """Get Protect NVR health metrics."""
    logger.info("protect_get_health tool called")
    try:
        raw = await system_manager.get_health()
        data = health_from_controller(raw).model_dump(exclude_none=True)
        return {"success": True, "data": data}
    except Exception as e:
        logger.error("Error getting health: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get health: {e}"}


@server.tool(
    name="protect_list_viewers",
    permission_action="read",
    description=(
        "Lists all connected Protect viewers (e.g., UP-Viewer, Viewport) with their "
        "connection state, firmware version, and assigned liveview."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_list_viewers() -> Dict[str, Any]:
    """List connected Protect viewers."""
    logger.info("protect_list_viewers tool called")
    try:
        raw_viewers = await system_manager.list_viewers()
        shaped_viewers = [viewer_from_controller(v).model_dump(exclude_none=True) for v in raw_viewers]
        data = viewer_list_from_controller({"viewers": shaped_viewers, "count": len(shaped_viewers)}).model_dump(
            exclude_none=True
        )
        return {"success": True, "data": data}
    except Exception as e:
        logger.error("Error listing viewers: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list viewers: {e}"}


@server.tool(
    name="protect_update_viewer",
    auth="both",
    description=(
        "Updates a UniFi Protect viewer name or liveview assignment. Get viewer_id values from "
        "protect_list_viewers and liveview_id values from protect_list_liveviews. These IDs are scoped "
        "to the Protect viewer/liveview tool family - do not pass them to camera, sensor, or chime tools. "
        "Requires a Protect public API key: UNIFI_PROTECT_API_KEY (or UNIFI_API_KEY on the UNIFI_HOST console). "
        "Requires confirm=True to apply. Pass only the fields you want to change - current values are "
        "automatically preserved. Supported keys: name, liveview_id, clear_liveview. Set clear_liveview=True "
        "to remove the current liveview assignment."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    permission_category="system",
    permission_action="update",
    risk="none",
)
async def protect_update_viewer(
    viewer_id: Annotated[str, Field(description="Viewer UUID from protect_list_viewers")],
    settings: Annotated[
        dict,
        Field(
            description=(
                "Dictionary of viewer settings to update. Supported keys: name, liveview_id, clear_liveview. "
                "Use liveview_id to assign a liveview from protect_list_liveviews, or clear_liveview=True "
                "to remove the current assignment."
            )
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, executes the mutation. When false (default), returns a preview of the changes."),
    ] = False,
) -> Dict[str, Any]:
    """Update a Protect viewer with preview/confirm."""
    logger.info("protect_update_viewer tool called for %s (confirm=%s)", viewer_id, confirm)
    try:
        if not confirm:
            preview_data = await system_manager.update_viewer(viewer_id, settings)
            return preview_response(
                action="update",
                resource_type="viewer_settings",
                resource_id=viewer_id,
                current_state=preview_data["current_state"],
                proposed_changes=preview_data["proposed_changes"],
                resource_name=preview_data["viewer_name"],
            )

        result = await system_manager.apply_viewer_update(viewer_id, settings)
        return {"success": True, "data": result}
    except (UniFiNotFoundError, ValueError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error updating viewer %s: %s", viewer_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to update viewer: {e}"}


@server.tool(
    name="protect_get_firmware_status",
    permission_action="read",
    description=(
        "Returns firmware update availability for the NVR and all adopted devices "
        "(cameras, lights, sensors, viewers, chimes, bridges, doorlocks). "
        "Use to check whether any device needs a firmware update."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_get_firmware_status() -> Dict[str, Any]:
    """Get firmware status for NVR and devices."""
    logger.info("protect_get_firmware_status tool called")
    try:
        raw = await system_manager.get_firmware_status()
        data = firmware_status_from_controller(raw).model_dump(exclude_none=True)
        return {"success": True, "data": data}
    except Exception as e:
        logger.error("Error getting firmware status: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get firmware status: {e}"}


logger.info(
    "System tools registered: protect_get_system_info, protect_get_health, "
    "protect_list_viewers, protect_update_viewer, protect_get_firmware_status"
)
