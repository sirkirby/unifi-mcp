"""Event resources for the UniFi Network MCP server.

``network://events/stream`` returns the websocket event buffer of the console
the read names (newest first), shaped as ``unifi_recent_events`` shapes it;
``network://events/stream/summary`` counts it by event key. With more than one
console each URI names its console (``network://consoles/<console>/events/stream``).

Both are read on demand: clients poll them. ``unifi_recent_events`` filters the
same buffer, and ``unifi_subscribe_events`` returns these URIs.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from mcp.types import Annotations

from unifi_core.network.models.events import threat_event_log_from_controller
from unifi_mcp_shared.console_resources import console_resource
from unifi_network_mcp.event_state import get_event_manager, listener_state
from unifi_network_mcp.runtime import server

logger = logging.getLogger(__name__)

EVENT_STREAM_URI = "network://events/stream"
EVENT_SUMMARY_URI = "network://events/stream/summary"

EVENT_RESOURCE_META = {
    "io.unifi.resourceKind": "event-buffer",
    "io.unifi.updateMode": "poll",
    "io.unifi.pollIntervalMs": 1000,
    "io.unifi.protocolSubscribe": False,
    "io.unifi.relatedTools": ["unifi_recent_events", "unifi_subscribe_events"],
}

EVENT_SUMMARY_RESOURCE_META = {**EVENT_RESOURCE_META, "io.unifi.resourceKind": "event-summary"}


def _shaped_events() -> list[dict[str, Any]]:
    events = get_event_manager().get_recent_from_buffer()
    return [threat_event_log_from_controller(event).model_dump(exclude_none=True) for event in events]


@console_resource(
    server,
    EVENT_STREAM_URI,
    name="Network Event Stream",
    title="Recent Network Events",
    description=(
        "Real-time UniFi Network events from the websocket buffer, newest first, as a JSON array. "
        "Poll this resource to follow client connects, device state changes and alerts."
    ),
    mime_type="application/json",
    annotations=Annotations(audience=["user", "assistant"], priority=0.8),
    meta=EVENT_RESOURCE_META,
)
async def event_stream() -> str:
    """Return the buffered events as JSON."""
    try:
        return json.dumps(_shaped_events(), default=str)
    except Exception as exc:
        logger.error("[event-resource] Error reading event buffer: %s", type(exc).__name__)
        return json.dumps({"error": f"Failed to read the event buffer: {type(exc).__name__}"})


@console_resource(
    server,
    EVENT_SUMMARY_URI,
    name="Network Event Stream Summary",
    title="Network Event Buffer Summary",
    description=(
        "Counts for the event buffer: total events, a breakdown by event key, the buffer's "
        "occupancy and capacity, and whether the websocket listener is attached."
    ),
    mime_type="application/json",
    annotations=Annotations(audience=["assistant"], priority=0.5),
    meta=EVENT_SUMMARY_RESOURCE_META,
)
async def event_stream_summary() -> str:
    """Return summary counts of the event buffer as JSON."""
    try:
        manager = get_event_manager()
        events = manager.get_recent_from_buffer()
        by_key: dict[str, int] = {}
        for event in events:
            key = event.get("key") or "unknown"
            by_key[key] = by_key.get(key, 0) + 1
        return json.dumps({"total_events": len(events), "by_key": by_key, **listener_state(manager)}, default=str)
    except Exception as exc:
        logger.error("[event-resource] Error summarizing event buffer: %s", type(exc).__name__)
        return json.dumps({"error": f"Failed to summarize the event buffer: {type(exc).__name__}"})
