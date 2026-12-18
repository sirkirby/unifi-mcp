"""Read-only Matter and Thread inventory tools for UniFi Network MCP server (Network 11+)."""

from __future__ import annotations

import logging
from typing import Any, Dict

from mcp.types import ToolAnnotations

from unifi_core.exceptions import UniFiAuthError, UniFiOperationError
from unifi_core.network.models.matter import (
    matter_node_from_controller,
    thread_network_from_controller,
)
from unifi_core.redaction import redact_sensitive_fields
from unifi_network_mcp.runtime import matter_manager, server, should_redact_sensitive_fields

logger = logging.getLogger(__name__)

_SAFE_ERRORS = (UniFiAuthError, UniFiOperationError)


def _error_response(label: str, exc: Exception) -> Dict[str, Any]:
    logger.error("Failed to list %s: %s", label, type(exc).__name__)
    if isinstance(exc, _SAFE_ERRORS):
        return {"success": False, "error": str(exc)}
    return {"success": False, "error": f"Failed to list {label} ({type(exc).__name__})."}


@server.tool(
    name="unifi_list_thread_networks",
    auth="local_only",
    permission_category="matter",
    permission_action="read",
    description=(
        "List Thread networks detected by the UniFi Network console (Network 11+), including "
        "border routers, channel, extended PAN ID, and Matter fabrics. Requires Network session "
        "authentication. To inspect Thread end-device clients or join against commissioned Matter "
        "nodes via thread_client_id, use unifi_list_clients(filter_type='thread') and "
        "unifi_list_matter_nodes."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_thread_networks() -> Dict[str, Any]:
    """List Thread networks detected by the console."""
    try:
        records = await matter_manager.list_thread_networks()
        shaped = [thread_network_from_controller(record).model_dump() for record in records]
        return {
            "success": True,
            "data": redact_sensitive_fields(shaped, redact_sensitive=should_redact_sensitive_fields()),
        }
    except Exception as exc:
        return _error_response("Thread networks", exc)


@server.tool(
    name="unifi_list_matter_nodes",
    auth="local_only",
    permission_category="matter",
    permission_action="read",
    description=(
        "List Matter nodes commissioned through the UniFi Network console (Network 11+). "
        "Setup/pairing codes are never returned. Requires Network session authentication. "
        "Each node's thread_client_id links to the matching client record returned by "
        "unifi_list_clients(filter_type='thread')."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_matter_nodes() -> Dict[str, Any]:
    """List Matter nodes commissioned through the console."""
    try:
        records = await matter_manager.list_matter_nodes()
        shaped = [matter_node_from_controller(record).model_dump() for record in records]
        return {
            "success": True,
            "data": redact_sensitive_fields(shaped, redact_sensitive=should_redact_sensitive_fields()),
        }
    except Exception as exc:
        return _error_response("Matter nodes", exc)
