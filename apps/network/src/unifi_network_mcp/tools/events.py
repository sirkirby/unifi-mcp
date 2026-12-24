"""
UniFi Network MCP event and alarm tools.

This module provides MCP tools to view events and manage alarms on a UniFi Network Controller.
"""

import logging
from typing import Annotated, Any, Dict, List, Optional

from mcp.types import ToolAnnotations
from pydantic import Field

from unifi_core.confirmation import preview_response
from unifi_core.network.models.events import AFFECTED_DEVICE_LIMIT, threat_event_log_from_controller
from unifi_core.network.models.system import event_types_from_controller
from unifi_core.network.read_views import shape_system_log
from unifi_mcp_shared.console_resources import resource_uri_for_call
from unifi_network_mcp.event_state import get_event_manager as _get_event_manager
from unifi_network_mcp.event_state import listener_state as _listener_state
from unifi_network_mcp.runtime import server

logger = logging.getLogger(__name__)

_IncludeAffectedDevices = Annotated[
    bool,
    Field(
        description=(
            f"Include up to {AFFECTED_DEVICE_LIMIT} distinct affected devices per grouped row and "
            "affected_devices_truncated. By default only the count and its partial flag are added."
        )
    ),
]


@server.tool(
    name="unifi_list_events",
    permission_action="read",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    description=(
        "Returns timestamped event log entries (client connects/disconnects, device "
        "state changes, firmware updates, config changes) sorted newest-first. "
        "Filter by within_hours (default 24), an exact event_type key (use "
        "unifi_get_event_types for recently observed keys), categories (for example "
        "['SECURITY']) and severities (for example ['HIGH', 'VERY_HIGH']) on v2 controllers, "
        "and paginate with start/limit. "
        "Grouped events include affected_device_count. For critical alerts use unifi_list_alarms. "
        "Keep source_view with each ID because the same ID can describe different devices in each view."
    ),
)
async def list_events(
    within_hours: Annotated[int, Field(description="Only return events from the last N hours (default 24)")] = 24,
    limit: Annotated[
        int, Field(description="Maximum number of events to return; must be zero or greater (default 100)")
    ] = 100,
    start: Annotated[int, Field(description="Offset for pagination, skip the first N events (default 0)")] = 0,
    event_type: Annotated[
        Optional[str],
        Field(
            description="Filter by an exact event key (for example 'CLIENT_DISCONNECTED_WIRELESS_2'). Use unifi_get_event_types to see recently observed keys"
        ),
    ] = None,
    categories: Annotated[
        Optional[List[str]],
        Field(
            description="Filter by v2 system-log categories (for example ['SECURITY', 'UNIFI_DEVICES']). 'AUDIT' returns admin activity (configuration changes, admin logins) and is not in the default set. Ignored on legacy controllers"
        ),
    ] = None,
    severities: Annotated[
        Optional[List[str]],
        Field(
            description="Filter by v2 system-log severities (for example ['HIGH', 'VERY_HIGH']). Ignored on legacy controllers"
        ),
    ] = None,
    include_affected_devices: _IncludeAffectedDevices = False,
) -> Dict[str, Any]:
    """List events with optional filtering."""
    if limit < 0:
        return {"success": False, "error": "Failed to list events: limit must be zero or greater"}
    try:
        event_manager = _get_event_manager()
        events = await event_manager.get_events(
            within=within_hours,
            limit=limit,
            start=start,
            event_type=event_type,
            categories=categories,
            severities=severities,
        )

        shaped = shape_system_log(events, source_view="events", include_affected_devices=include_affected_devices)
        return {
            "success": True,
            "site": event_manager._connection.site,
            "count": len(shaped),
            "filters": {
                "within_hours": within_hours,
                "limit": limit,
                "start": start,
                "event_type": event_type,
                "categories": categories,
                "severities": severities,
            },
            "events": shaped,
        }
    except Exception as e:
        logger.error("Error listing events: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list events: {e}"}


@server.tool(
    name="unifi_list_alarms",
    permission_action="read",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    description=(
        "Returns active alarms (security alerts, connectivity issues, firmware warnings). "
        "Each alarm includes id, key, message, timestamp, archived state, source_view "
        "and, when available, severity, actor MAC and IP. The same ID in unifi_list_events "
        "can describe a different device. "
        "By default shows only unresolved alarms; set include_archived=true for history. "
        "For general event logs (non-critical), use unifi_list_events."
    ),
)
async def list_alarms(
    include_archived: Annotated[
        bool, Field(description="When true, includes previously resolved/archived alarms. Default false (active only)")
    ] = False,
    limit: Annotated[int, Field(description="Maximum number of alarms to return (default 100)")] = 100,
    include_affected_devices: _IncludeAffectedDevices = False,
) -> Dict[str, Any]:
    """List alarms with optional archived filter."""
    try:
        event_manager = _get_event_manager()
        alarms = await event_manager.get_alarms(
            archived=include_archived,
            limit=limit,
        )

        shaped = shape_system_log(alarms, source_view="alarms", include_affected_devices=include_affected_devices)
        return {
            "success": True,
            "site": event_manager._connection.site,
            "count": len(shaped),
            "include_archived": include_archived,
            "alarms": shaped,
        }
    except Exception as e:
        logger.error("Error listing alarms: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list alarms: {e}"}


@server.tool(
    name="unifi_recent_events",
    permission_action="read",
    description=(
        "Get recent events from the in-memory websocket buffer. This is fast "
        "(no API call) and returns events received via the real-time websocket "
        "stream. Supports filtering by exact event_type key, client/device mac, "
        "and limit. Use this for real-time monitoring; use unifi_list_events "
        "for historical queries. The response reports whether the listener is "
        "running (listening) and attached to the controller (attached, with "
        "last_error when not), the buffer occupancy (buffer_size) and its "
        "capacity (buffer_capacity); an empty buffer with attached=false is "
        "not 'no events'."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def unifi_recent_events(
    event_type: Annotated[
        Optional[str],
        Field(
            description="Filter by an exact event key (for example 'CLIENT_CONNECTED_WIRELESS_2'). Use unifi_get_event_types for recently observed keys."
        ),
    ] = None,
    mac_address: Annotated[
        Optional[str],
        Field(description="Filter events to a specific client or device by MAC address. Omit to include all."),
    ] = None,
    limit: Annotated[
        Optional[int],
        Field(
            description="Maximum number of events to return from the buffer; must be zero or greater. Omit to return all buffered events."
        ),
    ] = None,
) -> Dict[str, Any]:
    """Return recent events from the websocket ring buffer."""
    if limit is not None and limit < 0:
        return {"success": False, "error": "Failed to get recent events: limit must be zero or greater"}
    logger.info("unifi_recent_events called")
    mgr = _get_event_manager()
    events = mgr.get_recent_from_buffer(event_type=event_type, mac=mac_address, limit=limit)
    shaped = [threat_event_log_from_controller(e).model_dump(exclude_none=True) for e in events]
    return {"success": True, "events": shaped, "count": len(shaped), **_listener_state(mgr)}


@server.tool(
    name="unifi_subscribe_events",
    permission_action="read",
    description=(
        "Returns a handle describing how to subscribe to live network events. "
        "Provides the MCP resource URI for the event stream and pointers to the "
        "buffered-event tool, plus whether the websocket listener is running "
        "(listening) and attached (attached, last_error) and the buffer "
        "occupancy and capacity. Use this to set up "
        "continuous event monitoring."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def unifi_subscribe_events() -> Dict[str, Any]:
    """Return a handle describing how to subscribe to live network events."""
    logger.info("unifi_subscribe_events called")
    mgr = _get_event_manager()
    stream = resource_uri_for_call("network://events/stream")
    summary = resource_uri_for_call("network://events/stream/summary")
    return {
        "success": True,
        "resource_uri": stream,
        "summary_uri": summary,
        **_listener_state(mgr),
        "instructions": (
            f"Read the resource at '{stream}' for buffered events (newest first) and '{summary}' "
            "for counts by event key; poll every 5-10 seconds. unifi_recent_events filters the same "
            "buffer. The unifi-api service (if running) exposes /v1/streams/network/events for live "
            "SSE consumption."
        ),
    }


@server.tool(
    name="unifi_get_event_types",
    permission_action="read",
    description="""Get recently observed exact event keys for filtering events.

Use a returned key with the unifi_list_events event_type parameter. Keys are sampled from the 1,000 most recent events within the last 7 days, so event types absent from that sample are not included.""",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_event_types() -> Dict[str, Any]:
    """Get recently observed exact event keys."""
    try:
        event_manager = _get_event_manager()
        event_types = await event_manager.get_event_types()
        shaped = event_types_from_controller(event_types)

        return {
            "success": True,
            "event_types": shaped.event_types,
            "usage": (
                "Use a key value with the unifi_list_events event_type parameter. "
                "Keys are sampled from the 1,000 most recent events within the last 7 days."
            ),
        }
    except Exception as e:
        logger.error("Error getting event types: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get event types: {e}"}


@server.tool(
    name="unifi_archive_alarm",
    description="Archive (resolve/dismiss) a specific alarm by its ID",
    permission_category="events",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
)
async def archive_alarm(
    alarm_id: Annotated[
        str, Field(description="Unique identifier (_id) of the alarm to archive (from unifi_list_alarms)")
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, archives the alarm. When false (default), requires confirmation"),
    ] = False,
) -> Dict[str, Any]:
    """Archive a specific alarm."""
    if not confirm:
        return preview_response(
            action="archive",
            resource_type="alarm",
            resource_id=alarm_id,
            current_state={"archived": False},
            proposed_changes={"archived": True},
            resource_name=alarm_id,
            warnings=["This will archive/dismiss the alarm."],
        )

    try:
        event_manager = _get_event_manager()
        success = await event_manager.archive_alarm(alarm_id)

        if success:
            return {
                "success": True,
                "message": f"Alarm {alarm_id} archived successfully.",
            }
        return {"success": False, "error": f"Failed to archive alarm {alarm_id}."}
    except Exception as e:
        logger.error("Error archiving alarm %s: %s", alarm_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to archive alarm {alarm_id}: {e}"}


@server.tool(
    name="unifi_archive_all_alarms",
    description="Archive (resolve/dismiss) all active alarms",
    permission_category="events",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
)
async def archive_all_alarms(
    confirm: Annotated[
        bool,
        Field(description="When true, archives all active alarms. When false (default), requires confirmation"),
    ] = False,
) -> Dict[str, Any]:
    """Archive all active alarms."""
    if not confirm:
        return preview_response(
            action="archive",
            resource_type="alarm_collection",
            resource_id="all_active_alarms",
            current_state={"scope": "active_alarms"},
            proposed_changes={"archived": True},
            resource_name="all active alarms",
            warnings=["This will archive/dismiss every active alarm."],
        )

    try:
        event_manager = _get_event_manager()
        success = await event_manager.archive_all_alarms()

        if success:
            return {
                "success": True,
                "message": "All alarms archived successfully.",
            }
        return {"success": False, "error": "Failed to archive all alarms."}
    except Exception as e:
        logger.error("Error archiving all alarms: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to archive all alarms: {e}"}
