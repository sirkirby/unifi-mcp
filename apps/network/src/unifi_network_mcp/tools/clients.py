"""
Unifi Network MCP client management tools.

This module provides MCP tools to manage network clients/devices on a Unifi Network Controller.
"""

import logging
from typing import Annotated, Any, Dict, Literal, Optional

from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from unifi_core.confirmation import create_preview, toggle_preview, update_preview
from unifi_core.exceptions import UniFiNotFoundError, UniFiValidationError
from unifi_core.mac import canonical_mac
from unifi_core.network.managers.client_manager import (
    FixedApAuthError,
    FixedApNotFoundError,
    FixedApOperationError,
    FixedApValidationError,
)
from unifi_core.network.models._actions import (
    CLIENT_NOTE_MAX_LENGTH,
    AuthorizeGuestInput,
    BlockClientInput,
    ForceReconnectClientInput,
    ForgetClientInput,
    SetClientFixedApInput,
    SetClientIpSettingsInput,
    UnauthorizeGuestInput,
    UnblockClientInput,
    UpdateClientInput,
)
from unifi_core.network.models.clients import blocked_client_from_controller, client_lookup_from_controller
from unifi_core.network.read_views import shape_client_details, shape_client_inventory

# Import the global FastMCP server instance, config, and managers
from unifi_network_mcp.runtime import client_manager, server
from unifi_network_mcp.utils.arguments import COMMA_SEPARATED

logger = logging.getLogger(__name__)


@server.tool(
    name="unifi_lookup_by_ip",
    permission_action="read",
    auth="either",
    description="Quick IP-to-client lookup. Returns essential fields (hostname, name, mac, is_online, last_seen) to minimize token usage.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def lookup_by_ip(
    ip_address: Annotated[str, Field(description="IPv4 address to look up (e.g., '192.168.1.100')")],
) -> Dict[str, Any]:
    """Lookup client by IP address - returns only essential fields to minimize token usage.

    Args:
        ip_address: IPv4 address to search for (e.g. '192.168.1.100').
    """
    try:
        client_obj = await client_manager.get_client_by_ip(ip_address)
        if client_obj:
            shaped = client_lookup_from_controller(client_obj)
            result = shaped.model_dump(exclude_none=True)
            return {
                "success": True,
                "site": client_manager._connection.site,
                **result,
            }
        return {
            "success": False,
            "error": f"No client found with IP: {ip_address}",
        }
    except Exception as e:
        logger.error("Error looking up client by IP [redacted]: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to look up client by IP {ip_address}: {e}"}


@server.tool(
    name="unifi_list_clients",
    permission_action="read",
    auth="either",
    description=(
        "Returns connected clients with mac, name, hostname, ip, status (online/offline), "
        "connection type (wired/wireless), and for wireless clients: ssid, signal_dbm, "
        "channel, radio. Clients with a DHCP reservation also carry fixed_ip. "
        "Filter by filter_type (all/wired/wireless/thread), set "
        "include_offline=true to add offline/historical clients to the connected ones "
        "(connected clients keep their live status and wireless fields). Use search to filter by "
        "name/hostname/IP/MAC (case-insensitive). For a single client's full raw "
        "object, use unifi_get_client_details. For IP-to-client lookup, use "
        "unifi_lookup_by_ip. Pass an entry's mac to the client tools as "
        "mac_address (unifi_get_client_details, unifi_block_client, "
        "unifi_update_client, unifi_get_client_sessions, "
        "unifi_get_client_dpi_traffic, unifi_get_client_wifi_details, "
        "unifi_recent_events)."
        " filter_type='thread' lists connected Matter-over-Thread end devices (session credentials; "
        "Network 11+). They have no MAC and carry thread_client_id, Thread network, channel, signal, "
        "parent and border router instead, so they cannot be passed to the MAC-based client tools. "
        "filter_type='all' returns wired and Wi-Fi clients and adds thread_client_count when the "
        "controller has Thread clients."
        " API-key inventory uses legacy reads when supported, otherwise limited public inventory. "
        "Public results include source_api=integration and integration_id; missing legacy fields are unknown. "
        "These IDs are scoped to the Integration inventory tool family — do not pass them to other resource tools. "
        "include_offline=true requires session credentials for historical inventory. "
        "Full details and mutations can require session credentials."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_clients(
    filter_type: Annotated[
        Literal["all", "wired", "wireless", "thread"],
        Field(
            description=(
                "Filter clients by connection type: 'all' (default, wired + Wi-Fi), 'wired', 'wireless', "
                "or 'thread' (connected Matter/Thread end devices only)"
            )
        ),
    ] = "all",
    include_offline: Annotated[
        bool,
        Field(description="When true, includes offline/disconnected clients from controller history. Default false"),
    ] = False,
    search: Annotated[
        Optional[str],
        Field(
            description=(
                "Filter by name, hostname, IP, or MAC (case-insensitive substring match). "
                "For Thread clients: name, model, vendor, id, parent/border-router MAC or IPv6 address."
            )
        ),
    ] = None,
    limit: Annotated[int, Field(description="Maximum number of clients to return (default 100)")] = 100,
    fields: Annotated[
        Optional[str],
        Field(
            description=(
                "Comma-separated list of fields to return per client (default: all). "
                "Available: mac, name, hostname, ip, connection_type, status, last_seen, _id, fixed_ip. "
                "Wireless-only: essid, signal_dbm, channel, radio. "
                "With filter_type='thread': thread_client_id, name, model, vendor, connection_type, status, "
                "matter_status, first_seen, last_seen, ipv6_addresses, thread_network_name, thread_network_id, "
                "channel, signal_dbm, parent_mac, parent_name, border_router_mac, border_router_name. "
                "Example: fields='mac,name,ip' returns only those 3 fields."
            )
        ),
        COMMA_SEPARATED,
    ] = None,
) -> Dict[str, Any]:
    """Implementation for listing clients."""
    try:
        inventory = await client_manager.get_client_inventory(filter_type=filter_type, include_offline=include_offline)
        return shape_client_inventory(
            inventory,
            site=client_manager._connection.site,
            filter_type=filter_type,
            search=search,
            limit=limit,
            fields=fields,
        )
    except Exception as e:
        logger.error("Error listing clients: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to list clients: {e}"}


@server.tool(
    name="unifi_get_client_details",
    permission_action="read",
    description=(
        "Returns client data for one client by MAC address. By default (summary=false) "
        "returns the full raw client object — all controller-reported fields, with the "
        "typed/normalized shape (ISO timestamps, derived status, null-safe name/hostname) "
        "layered on top of the merged live /stat/sta + /rest/user data. Set summary=true to "
        "trim to selected sections via include (basic, network, wireless, traffic, "
        "fingerprint, all). For a summary of all clients, use unifi_list_clients."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_client_details(
    mac_address: Annotated[
        str, Field(description="Client MAC address in format AA:BB:CC:DD:EE:FF (from unifi_list_clients)")
    ],
    include: Annotated[
        str,
        Field(
            description=(
                "Comma-separated sections to return when summary=true (default 'basic'). "
                "Sections: basic, network, wireless, traffic, fingerprint, all."
            )
        ),
        COMMA_SEPARATED,
    ] = "basic",
    summary: Annotated[
        bool,
        Field(
            description=(
                "When false (default), returns the full raw client object. "
                "When true, trims the response to the sections named in include."
            )
        ),
    ] = False,
) -> Dict[str, Any]:
    """Implementation for getting client details."""
    try:
        client_obj = await client_manager.get_client_details(mac_address)
        return shape_client_details(
            client_obj,
            site=client_manager._connection.site,
            mac_address=mac_address,
            include=include,
            summary=summary,
        )
    except Exception as e:
        logger.error("Error getting client details for [redacted]: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to get client details for {mac_address}: {e}"}


@server.tool(
    name="unifi_list_blocked_clients",
    permission_action="read",
    auth="either",
    description=(
        "Lists clients/devices currently blocked from the network. Each entry includes "
        "mac, hostname, name, last_seen, blocked. Pass an entry's mac to "
        "unifi_unblock_client as mac_address."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_blocked_clients() -> Dict[str, Any]:
    """Implementation for listing blocked clients."""
    try:
        clients = await client_manager.get_blocked_clients()

        formatted_clients = []
        for c in clients:
            shaped = blocked_client_from_controller(c)
            formatted_clients.append(shaped.model_dump(exclude_none=True))

        return {
            "success": True,
            "site": client_manager._connection.site,
            "count": len(formatted_clients),
            "blocked_clients": formatted_clients,
        }
    except Exception as e:
        logger.error("Error listing blocked clients: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to list blocked clients: {e}"}


@server.tool(
    name="unifi_block_client",
    description="Block a client/device from the network by MAC address",
    permission_category="clients",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def block_client(
    mac_address: Annotated[
        str,
        Field(description="MAC address of the client to block, in format AA:BB:CC:DD:EE:FF (from unifi_list_clients)"),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, executes the block. When false (default), returns a preview of the changes"),
    ] = False,
) -> Dict[str, Any]:
    """Implementation for blocking a client."""
    try:
        BlockClientInput(mac_address=mac_address)
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    try:
        # Fetch client details first
        client_obj = await client_manager.get_client_details(mac_address)
        if not client_obj:
            return {
                "success": False,
                "error": f"Client not found with MAC address: {mac_address}",
            }

        client = client_obj.raw if hasattr(client_obj, "raw") else client_obj
        client_name = client.get("name") or client.get("hostname", "Unknown")
        is_blocked = client.get("blocked", False)

        # Return preview when confirm=false
        if not confirm:
            await client_manager.check_block_client(mac_address)
            return toggle_preview(
                resource_type="client",
                resource_id=mac_address,
                resource_name=client_name,
                current_enabled=not is_blocked,  # enabled = not blocked
                additional_info={
                    "ip": client.get("ip"),
                    "hostname": client.get("hostname"),
                    "action": "block",
                },
            )

        success = await client_manager.block_client(mac_address)
        if success:
            return {
                "success": True,
                "message": f"Client {mac_address} blocked successfully.",
            }
        return {"success": False, "error": f"Failed to block client {mac_address}."}
    except UniFiValidationError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error blocking client [redacted]: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to block client {mac_address}: {e}"}


@server.tool(
    name="unifi_unblock_client",
    description="Unblock a previously blocked client/device by MAC address",
    permission_category="clients",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def unblock_client(
    mac_address: Annotated[
        str,
        Field(
            description="MAC address of the client to unblock, in format AA:BB:CC:DD:EE:FF (from unifi_list_blocked_clients)"
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, executes the unblock. When false (default), returns a preview of the changes"),
    ] = False,
) -> Dict[str, Any]:
    """Implementation for unblocking a client."""
    try:
        UnblockClientInput(mac_address=mac_address)
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    try:
        # Fetch client details first
        client_obj = await client_manager.get_client_details(mac_address)
        if not client_obj:
            return {
                "success": False,
                "error": f"Client not found with MAC address: {mac_address}",
            }

        client = client_obj.raw if hasattr(client_obj, "raw") else client_obj
        client_name = client.get("name") or client.get("hostname", "Unknown")
        is_blocked = client.get("blocked", False)

        # Return preview when confirm=false
        if not confirm:
            return toggle_preview(
                resource_type="client",
                resource_id=mac_address,
                resource_name=client_name,
                current_enabled=not is_blocked,  # enabled = not blocked
                additional_info={
                    "ip": client.get("ip"),
                    "hostname": client.get("hostname"),
                    "action": "unblock",
                },
            )

        success = await client_manager.unblock_client(mac_address)
        if success:
            return {
                "success": True,
                "message": f"Client {mac_address} unblocked successfully.",
            }
        return {"success": False, "error": f"Failed to unblock client {mac_address}."}
    except Exception as e:
        logger.error("Error unblocking client [redacted]: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to unblock client {mac_address}: {e}"}


_NEW_RECORD_WARNING = (
    "The controller has no saved record for this client yet (it only sees it on the network); confirming creates one."
)
_NO_RECORD_NO_FIXED_IP_WARNING = (
    "The controller has no saved record for this client yet, so it has no fixed IP; this change will be refused "
    "unless fixed_ip is set in the same call. The controller also refuses a local DNS record without one."
)
_UNKNOWN_CLIENT_WARNING = (
    "The controller has never seen this MAC address. Check it for typing mistakes: confirming creates a client for it."
)
_WIRED_OVERRIDE_WARNING = (
    "This client is wired: the controller saves the virtual network override, but the client stays in the network "
    "of its switch port."
)


async def _update_client(
    mac_address: str, *, name: Optional[str], note: Optional[str], confirm: bool, create_if_missing: bool = False
) -> Dict[str, Any]:
    """Set a client's name, note or both. Shared, because a tool cannot call another: each takes the write turn."""
    updates = {field: value for field, value in {"name": name, "note": note}.items() if value is not None}
    try:
        UpdateClientInput(mac_address=mac_address, create_if_missing=create_if_missing, **updates)
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}
    if not updates:
        return {"success": False, "error": "Give a name, a note or both."}

    try:
        try:
            client_obj = await client_manager.get_client_details(mac_address)
        except UniFiNotFoundError:
            if not create_if_missing:
                raise
            client_obj = None
        if not client_obj and not create_if_missing:
            return {"success": False, "error": f"Client not found with MAC address: {mac_address}"}
        if not client_obj and not confirm:
            # Like core, which checks the same before it creates a client.
            if canonical_mac(mac_address) is None:
                return {"success": False, "error": "Failed to create client: the MAC address is not valid."}
            if not (name or "").strip():
                return {"success": False, "error": "Failed to create client: a name is required."}
            return create_preview(
                resource_type="client",
                resource_data={"mac": mac_address, **updates},
                resource_name=name,
                warnings=[_UNKNOWN_CLIENT_WARNING],
            )
        client = client_obj.raw if hasattr(client_obj, "raw") else client_obj

        if not confirm:
            return update_preview(
                resource_type="client",
                resource_id=mac_address,
                resource_name=client.get("name") or client.get("hostname", "Unknown"),
                current_state={field: client.get(field) or "" for field in updates},
                updates=updates,
                # Without a record there is nothing to clear, so only a value being set creates one.
                warnings=[_NEW_RECORD_WARNING]
                if any(updates.values()) and await client_manager.lacks_user_record(mac_address)
                else None,
            )

        previous = await client_manager.update_client(mac_address, create_if_missing=create_if_missing, **updates)
        return {
            "success": True,
            "message": f"Updated {' and '.join(updates)} of client {mac_address}."
            if client_obj
            else f"Created client {mac_address}.",
            "previous": previous,
        }
    except Exception as e:
        logger.error("Error updating client [redacted]: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to update client {mac_address}: {e}"}


@server.tool(
    name="unifi_update_client",
    description=(
        "Rename a client device or write its note (the free-text Note in the UniFi client settings), or both. "
        "Pass only the fields you want to change — current values are automatically preserved. "
        "An unknown MAC address is refused, unless create_if_missing is true: that prepares a device before it first "
        "connects. For a fixed IP, local DNS name or virtual network override, use unifi_set_client_ip_settings."
    ),
    permission_category="clients",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
)
async def update_client(
    mac_address: Annotated[
        str,
        Field(description="MAC address of the client, in format AA:BB:CC:DD:EE:FF (from unifi_list_clients)"),
    ],
    name: Annotated[
        Optional[str],
        Field(description="New display name (e.g., 'Living Room TV'). An empty string clears it"),
    ] = None,
    note: Annotated[
        Optional[str],
        Field(
            max_length=CLIENT_NOTE_MAX_LENGTH,
            description="New note, at most 1000 characters (e.g., 'On the wall mount'). Replaces the old note; "
            "an empty string clears it",
        ),
    ] = None,
    create_if_missing: Annotated[
        bool,
        Field(
            description="When true, creates the client if the controller does not know the MAC address yet; "
            "name is then required. When false (default), an unknown MAC address is refused"
        ),
    ] = False,
    confirm: Annotated[
        bool,
        Field(description="When true, applies the update. When false (default), returns a preview of the changes"),
    ] = False,
) -> Dict[str, Any]:
    """Set a client's name, note or both."""
    return await _update_client(mac_address, name=name, note=note, confirm=confirm, create_if_missing=create_if_missing)


@server.tool(
    name="unifi_rename_client",
    description="Deprecated: use unifi_update_client, which sets a client's name and note.",
    permission_category="clients",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
)
async def rename_client(
    mac_address: Annotated[
        str,
        Field(description="MAC address of the client to rename, in format AA:BB:CC:DD:EE:FF (from unifi_list_clients)"),
    ],
    name: Annotated[str, Field(description="New display name for the client (e.g., 'Living Room TV')")],
    confirm: Annotated[
        bool,
        Field(description="When true, executes the rename. When false (default), returns a preview of the changes"),
    ] = False,
) -> Dict[str, Any]:
    """Set a client's name. Kept for callers that know this tool by name."""
    result = await _update_client(mac_address, name=name, note=None, confirm=confirm)
    return {**result, "deprecated": "Use unifi_update_client. This tool will be removed."}


@server.tool(
    name="unifi_force_reconnect_client",
    description="Force a client to reconnect to the network (kick) by MAC address",
    permission_category="clients",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False),
)
async def force_reconnect_client(
    mac_address: Annotated[
        str,
        Field(
            description="MAC address of the client to force reconnect, in format AA:BB:CC:DD:EE:FF (from unifi_list_clients)"
        ),
    ],
    confirm: Annotated[
        bool,
        Field(
            description="When true, executes the forced reconnect. When false (default), returns a preview of the changes"
        ),
    ] = False,
) -> Dict[str, Any]:
    """Implementation for forcing a client to reconnect."""
    try:
        ForceReconnectClientInput(mac_address=mac_address)
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    try:
        # Fetch client details first
        client_obj = await client_manager.get_client_details(mac_address)
        if not client_obj:
            return {
                "success": False,
                "error": f"Client not found with MAC address: {mac_address}",
            }

        client = client_obj.raw if hasattr(client_obj, "raw") else client_obj
        client_name = client.get("name") or client.get("hostname", "Unknown")

        # Return preview when confirm=false
        if not confirm:
            return {
                "success": True,
                "requires_confirmation": True,
                "action": "force_reconnect",
                "resource_type": "client",
                "resource_id": mac_address,
                "resource_name": client_name,
                "preview": {
                    "current": {
                        "ip": client.get("ip"),
                        "hostname": client.get("hostname"),
                        "connection_type": "Wired" if client.get("is_wired") else "Wireless",
                    },
                    "action": "Client will be disconnected and forced to reconnect",
                },
                "message": f"Will force reconnect for client '{client_name}'. Set confirm=true to execute.",
            }

        success = await client_manager.force_reconnect_client(mac_address)
        if success:
            return {
                "success": True,
                "message": f"Client {mac_address} reconnection forced successfully.",
            }
        return {
            "success": False,
            "error": f"Failed to force reconnect for client {mac_address}.",
        }
    except Exception as e:
        logger.error("Error forcing reconnect for client [redacted]: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to force reconnect for client {mac_address}: {e}"}


@server.tool(
    name="unifi_forget_client",
    description="Remove/forget a client from the controller's known client history by MAC address. This permanently deletes the client record including its name, notes, fixed IP settings, and historical stats. The client will reappear as a new unknown device if it reconnects. Only known clients (with a user-table record) can be forgotten; a client that appears only in historical statistics returns an error and nothing is removed.",
    permission_category="clients",
    permission_action="update",
    risk="erases_data",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def forget_client(
    mac_address: Annotated[
        str,
        Field(description="MAC address of the client to forget, in format AA:BB:CC:DD:EE:FF (from unifi_list_clients)"),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, executes the forget. When false (default), returns a preview of the changes"),
    ] = False,
) -> Dict[str, Any]:
    """Implementation for forgetting/removing a client from the controller."""
    try:
        ForgetClientInput(mac_address=mac_address)
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    try:
        # Fetch client details first
        client_obj = await client_manager.get_client_details(mac_address)
        if not client_obj:
            return {
                "success": False,
                "error": f"Client not found with MAC address: {mac_address}",
            }

        client = client_obj.raw if hasattr(client_obj, "raw") else client_obj
        client_name = client.get("name") or client.get("hostname", "Unknown")

        # Return preview when confirm=false
        if not confirm:
            return {
                "success": True,
                "requires_confirmation": True,
                "action": "forget_client",
                "resource_type": "client",
                "resource_id": mac_address,
                "resource_name": client_name,
                "preview": {
                    "current": {
                        "ip": client.get("ip"),
                        "hostname": client.get("hostname"),
                        "connection_type": "Wired" if client.get("is_wired") else "Wireless",
                    },
                    "action": "Client will be permanently removed from controller history. Name, notes, fixed IP settings, and historical stats will be deleted.",
                },
                "message": f"Will forget client '{client_name}' ({mac_address}). Set confirm=true to execute.",
            }

        success = await client_manager.forget_client(mac_address)
        if success:
            return {
                "success": True,
                "message": f"Client {mac_address} ('{client_name}') forgotten successfully.",
            }
        return {"success": False, "error": f"Failed to forget client {mac_address}."}
    except Exception as e:
        logger.error("Error forgetting client [redacted]: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to forget client {mac_address}: {e}"}


@server.tool(
    name="unifi_authorize_guest",
    description="Authorize a guest client to access the guest network by MAC address",
    permission_category="clients",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def authorize_guest(
    mac_address: Annotated[
        str,
        Field(description="MAC address of the guest client to authorize, in format AA:BB:CC:DD:EE:FF"),
    ],
    minutes: Annotated[
        int, Field(description="Duration in minutes the guest is authorized (default 1440 = 24 hours)")
    ] = 1440,
    up_kbps: Annotated[
        Optional[int], Field(description="Upload bandwidth limit in Kbps (e.g., 5000 for 5 Mbps). Omit for unlimited")
    ] = None,
    down_kbps: Annotated[
        Optional[int],
        Field(description="Download bandwidth limit in Kbps (e.g., 10000 for 10 Mbps). Omit for unlimited"),
    ] = None,
    bytes_quota: Annotated[
        Optional[int], Field(description="Total data transfer quota in bytes. Omit for unlimited")
    ] = None,
    confirm: Annotated[
        bool,
        Field(
            description="When true, executes the authorization. When false (default), returns a preview of the changes"
        ),
    ] = False,
) -> Dict[str, Any]:
    """Implementation for authorizing a guest."""
    try:
        AuthorizeGuestInput(
            mac_address=mac_address,
            minutes=minutes,
            up_kbps=up_kbps,
            down_kbps=down_kbps,
            bytes_quota=bytes_quota,
        )
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    try:
        # Fetch client details first
        client_obj = await client_manager.get_client_details(mac_address)
        if not client_obj:
            return {
                "success": False,
                "error": f"Client not found with MAC address: {mac_address}",
            }

        client = client_obj.raw if hasattr(client_obj, "raw") else client_obj
        client_name = client.get("name") or client.get("hostname", "Unknown")

        # Return preview when confirm=false
        if not confirm:
            settings = {"minutes": minutes}
            if up_kbps is not None:
                settings["up_kbps"] = up_kbps
            if down_kbps is not None:
                settings["down_kbps"] = down_kbps
            if bytes_quota is not None:
                settings["bytes_quota"] = bytes_quota

            return {
                "success": True,
                "requires_confirmation": True,
                "action": "authorize_guest",
                "resource_type": "client",
                "resource_id": mac_address,
                "resource_name": client_name,
                "preview": {
                    "current": {
                        "ip": client.get("ip"),
                        "hostname": client.get("hostname"),
                    },
                    "proposed": settings,
                },
                "message": f"Will authorize guest '{client_name}' for {minutes} minutes. Set confirm=true to execute.",
            }

        success = await client_manager.authorize_guest(mac_address, minutes, up_kbps, down_kbps, bytes_quota)
        if success:
            return {
                "success": True,
                "message": f"Guest {mac_address} authorized successfully for {minutes} minutes.",
            }
        return {"success": False, "error": f"Failed to authorize guest {mac_address}."}
    except Exception as e:
        logger.error("Error authorizing guest [redacted]: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to authorize guest {mac_address}: {e}"}


@server.tool(
    name="unifi_unauthorize_guest",
    description="Revoke authorization for a guest client by MAC address",
    permission_category="clients",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def unauthorize_guest(
    mac_address: Annotated[
        str,
        Field(description="MAC address of the guest client to unauthorize, in format AA:BB:CC:DD:EE:FF"),
    ],
    confirm: Annotated[
        bool,
        Field(
            description="When true, revokes guest authorization. When false (default), returns a preview of the changes"
        ),
    ] = False,
) -> Dict[str, Any]:
    """Implementation for unauthorizing a guest."""
    try:
        UnauthorizeGuestInput(mac_address=mac_address)
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    try:
        # Fetch client details first
        client_obj = await client_manager.get_client_details(mac_address)
        if not client_obj:
            return {
                "success": False,
                "error": f"Client not found with MAC address: {mac_address}",
            }

        client = client_obj.raw if hasattr(client_obj, "raw") else client_obj
        client_name = client.get("name") or client.get("hostname", "Unknown")

        # Return preview when confirm=false
        if not confirm:
            return {
                "success": True,
                "requires_confirmation": True,
                "action": "unauthorize_guest",
                "resource_type": "client",
                "resource_id": mac_address,
                "resource_name": client_name,
                "preview": {
                    "current": {
                        "ip": client.get("ip"),
                        "hostname": client.get("hostname"),
                    },
                    "action": "Guest authorization will be revoked",
                },
                "message": f"Will revoke guest authorization for '{client_name}'. Set confirm=true to execute.",
            }

        success = await client_manager.unauthorize_guest(mac_address)
        if success:
            return {
                "success": True,
                "message": f"Guest {mac_address} authorization revoked successfully.",
            }
        return {
            "success": False,
            "error": f"Failed to unauthorize guest {mac_address}.",
        }
    except Exception as e:
        logger.error("Error unauthorizing guest [redacted]: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to unauthorize guest {mac_address}: {e}"}


@server.tool(
    name="unifi_set_client_ip_settings",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
    description="""Set fixed IP address, local DNS record and/or virtual network override for a client device.

Allows configuring:
- Fixed IP: Assign a static IP address to a client (DHCP reservation). The reservation is saved on the
  network whose subnet holds the address, or on network_id when given; an address in no configured
  network, or in several, is refused. The preview shows that network and warns when it differs from
  the network the client last connected to, where the reservation would not apply.
- Local DNS: Create a local DNS hostname for the client (UniFi Network 7.2+)
- Virtual network override: Place a Wi-Fi client in another network than its SSID's, from its next
  reconnect. Only corporate networks are accepted. The controller saves it for a wired client too, but
  the client stays in the network of its switch port. A fixed IP must be in the override network:
  change or release one from another network in the same call.

Each setting can be enabled/disabled independently. Releasing a fixed IP while the client's local DNS
record stays on is refused by the controller; turn the record off in the same call
(local_dns_record_enabled=false).""",
    permission_category="clients",
    permission_action="update",
    risk="none",
)
async def set_client_ip_settings(
    mac_address: Annotated[
        str,
        Field(
            description="MAC address of the client to configure, in format AA:BB:CC:DD:EE:FF (from unifi_list_clients)"
        ),
    ],
    use_fixedip: Annotated[
        Optional[bool],
        Field(description="Enable (true) or disable (false) fixed IP / DHCP reservation for this client"),
    ] = None,
    fixed_ip: Annotated[
        Optional[str],
        Field(description="Static IP address to assign (e.g., '192.168.1.50'). Only used when use_fixedip is true"),
    ] = None,
    local_dns_record_enabled: Annotated[
        Optional[bool],
        Field(description="Enable (true) or disable (false) local DNS record for this client (UniFi Network 7.2+)"),
    ] = None,
    local_dns_record: Annotated[
        Optional[str],
        Field(
            description="Local DNS hostname for this client (e.g., 'mydevice.local'). Only used when local_dns_record_enabled is true"
        ),
    ] = None,
    network_id: Annotated[
        Optional[str],
        Field(
            description="ID of the network the fixed IP belongs to (from unifi_list_networks). Omit to use the "
            "override network set in the same call, which it must match, else the configured network whose subnet "
            "holds fixed_ip"
        ),
    ] = None,
    virtual_network_override_enabled: Annotated[
        Optional[bool],
        Field(description="Enable (true) or disable (false) the virtual network override for this client"),
    ] = None,
    virtual_network_override_id: Annotated[
        Optional[str],
        Field(
            description="ID of the corporate network to place the client in (from unifi_list_networks). Required "
            "when virtual_network_override_enabled is true; given alone, it enables the override"
        ),
    ] = None,
    confirm: Annotated[
        bool,
        Field(description="When true, applies the IP settings. When false (default), returns a preview of the changes"),
    ] = False,
) -> Dict[str, Any]:
    """Set fixed IP, local DNS record and/or virtual network override for a client."""
    try:
        SetClientIpSettingsInput(
            mac_address=mac_address,
            use_fixedip=use_fixedip,
            fixed_ip=fixed_ip,
            local_dns_record_enabled=local_dns_record_enabled,
            local_dns_record=local_dns_record,
            virtual_network_override_enabled=virtual_network_override_enabled,
            virtual_network_override_id=virtual_network_override_id,
        )
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    # Validate that at least one setting is provided
    if all(
        v is None
        for v in [
            use_fixedip,
            fixed_ip,
            local_dns_record_enabled,
            local_dns_record,
            virtual_network_override_enabled,
            virtual_network_override_id,
        ]
    ):
        return {
            "success": False,
            "error": "At least one setting must be provided (use_fixedip, fixed_ip, local_dns_record_enabled, "
            "local_dns_record, virtual_network_override_enabled, or virtual_network_override_id).",
        }

    try:
        # Fetch client details first
        client_obj = await client_manager.get_client_details(mac_address)
        if not client_obj:
            return {
                "success": False,
                "error": f"Client not found with MAC address: {mac_address}",
            }

        client = client_obj.raw if hasattr(client_obj, "raw") else client_obj
        client_name = client.get("name") or client.get("hostname", "Unknown")

        # Return preview when confirm=false
        if not confirm:
            # Build current state from the client object
            current_state = {
                "use_fixedip": client.get("use_fixedip", False),
                "fixed_ip": client.get("fixed_ip"),
                "local_dns_record_enabled": client.get("local_dns_record_enabled", False),
                "local_dns_record": client.get("local_dns_record"),
                # On a record with a reservation, network_id is the reservation's network.
                "network_id": client.get("network_id") if client.get("use_fixedip") else None,
                "virtual_network_override_enabled": client.get("virtual_network_override_enabled", False),
                "virtual_network_override_id": client.get("virtual_network_override_id"),
            }

            # Build updates dict with only provided values
            updates = {}
            if use_fixedip is not None:
                updates["use_fixedip"] = use_fixedip
            if fixed_ip is not None:
                updates["fixed_ip"] = fixed_ip
            if local_dns_record_enabled is not None:
                updates["local_dns_record_enabled"] = local_dns_record_enabled
            if local_dns_record is not None:
                updates["local_dns_record"] = local_dns_record

            warnings = []
            reserving = bool(fixed_ip) and use_fixedip is not False
            # Like core, a network given alone turns the override on.
            overriding = virtual_network_override_enabled is True or (
                virtual_network_override_enabled is None and virtual_network_override_id is not None
            )
            network = override_network = None
            try:
                if overriding:
                    if not virtual_network_override_id:
                        raise ValueError("A network id is required to enable the virtual network override.")
                    override_network = await client_manager.resolve_client_network(virtual_network_override_id)
                if reserving:
                    if override_network:
                        if network_id not in (None, override_network["network_id"]):
                            raise ValueError("The fixed IP network must match the virtual network override.")
                        network_id = override_network["network_id"]
                    network = await client_manager.resolve_fixed_ip_network(fixed_ip, network_id)
                elif (
                    overriding
                    and use_fixedip is None
                    and fixed_ip is None
                    and client.get("use_fixedip")
                    and client.get("fixed_ip")
                ):
                    # The controller refuses an override that leaves the saved fixed IP in another network.
                    await client_manager.resolve_fixed_ip_network(client["fixed_ip"], virtual_network_override_id)
            except ValueError as e:
                return {"success": False, "error": f"Failed to set IP settings for client {mac_address}: {e}"}
            if virtual_network_override_enabled is not None or overriding:
                updates["virtual_network_override_enabled"] = overriding
            if override_network:
                updates["virtual_network_override_id"] = override_network["network_id"]
                updates["virtual_network_override"] = {"name": override_network["name"]}
                if client.get("is_wired"):
                    warnings.append(_WIRED_OVERRIDE_WARNING)
            if network:
                updates["network_id"] = network["network_id"]
                updates["network"] = {"name": network["name"], "subnet": network["subnet"]}
                # An override moves a Wi-Fi client at its next reconnect, so it decides, not the last
                # connection. Turning one off returns the client to its SSID's network, unknown here.
                placed = "the client last connected to"
                if not client.get("is_wired") and (overriding or client.get("virtual_network_override_enabled")):
                    placed = "the client's virtual network override places it in"
                    client_network = current_name = None
                    if override_network:
                        client_network, current_name = override_network["network_id"], override_network["name"]
                    elif virtual_network_override_enabled is None:
                        client_network = client.get("virtual_network_override_id")
                # An offline user record's network_id is its saved reservation's network, not where
                # the client connects: prefer the last-connection fields, and use network_id only
                # from a record without a reservation.
                elif client.get("last_connection_network_id"):
                    client_network = client["last_connection_network_id"]
                    current_name = client.get("last_connection_network_name") or client.get("network")
                elif not client.get("use_fixedip"):
                    client_network = client.get("network_id")
                    current_name = client.get("network")
                else:
                    client_network = current_name = None
                if client_network and client_network != network["network_id"]:
                    current_name = current_name or "another network"
                    warnings.append(
                        f"The fixed IP is in network '{network['name']}', but {placed} "
                        f"'{current_name}'. The reservation applies only while the client is on '{network['name']}'."
                    )
            releasing = use_fixedip is False
            dns_after = (
                local_dns_record_enabled
                if local_dns_record_enabled is not None
                # Like core, any hostname (even an empty one) turns the record on.
                else (True if local_dns_record is not None else current_state["local_dns_record_enabled"])
            )
            if releasing and dns_after:
                warnings.append(
                    "Releasing the fixed IP would leave a local DNS record enabled, which the controller refuses; "
                    "this change will be refused unless local_dns_record_enabled=false is set in the same call."
                )

            # Only a setting being turned on needs a saved record: turning one off writes nothing.
            # Like core, a fixed_ip given alone turns the reservation on, even an empty one. Releasing
            # with a DNS record on is refused first, which the warning above already says.
            needs_fixed_ip = use_fixedip is True or (use_fixedip is None and fixed_ip is not None) or dns_after
            if (
                (needs_fixed_ip or overriding)
                and not (releasing and dns_after)
                and await client_manager.lacks_user_record(mac_address)
            ):
                warnings.append(
                    _NO_RECORD_NO_FIXED_IP_WARNING if needs_fixed_ip and not reserving else _NEW_RECORD_WARNING,
                )

            return update_preview(
                resource_type="client",
                resource_id=mac_address,
                resource_name=client_name,
                current_state=current_state,
                updates=updates,
                warnings=warnings or None,
            )

        success = await client_manager.set_client_ip_settings(
            client_mac=mac_address,
            use_fixedip=use_fixedip,
            fixed_ip=fixed_ip,
            local_dns_record_enabled=local_dns_record_enabled,
            local_dns_record=local_dns_record,
            network_id=network_id,
            virtual_network_override_enabled=virtual_network_override_enabled,
            virtual_network_override_id=virtual_network_override_id,
        )
        if success:
            return {
                "success": True,
                "message": f"IP settings updated for client {mac_address}.",
                "settings": {
                    k: v
                    for k, v in {
                        "use_fixedip": use_fixedip,
                        "fixed_ip": fixed_ip,
                        "local_dns_record_enabled": local_dns_record_enabled,
                        "local_dns_record": local_dns_record,
                        "virtual_network_override_enabled": virtual_network_override_enabled,
                        "virtual_network_override_id": virtual_network_override_id,
                    }.items()
                    if v is not None
                },
            }
        return {
            "success": False,
            "error": f"Failed to update IP settings for client {mac_address}.",
        }
    except Exception as e:
        logger.error("Error setting IP settings for [redacted]: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to set IP settings for client {mac_address}: {e}"}


@server.tool(
    name="unifi_set_client_fixed_ap",
    auth="local_only",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
    description=(
        "Enable or disable a wireless client's fixed access-point association. "
        "Enabling requires the MAC address of an adopted access point. "
        "Disabling preserves the controller's inactive AP MAC. "
        "This legacy write requires Network session authentication."
    ),
    permission_category="clients",
    permission_action="update",
    risk="none",
)
async def set_client_fixed_ap(
    mac_address: Annotated[str, Field(description="MAC address of the wireless client")],
    fixed_ap_enabled: Annotated[bool, Field(description="Whether to enable fixed access-point association")],
    fixed_ap_mac: Annotated[
        Optional[str],
        Field(description="MAC address of the adopted access point; required when enabling, ignored when disabling"),
    ] = None,
    confirm: Annotated[bool, Field(description="When true, apply the change; otherwise return a preview")] = False,
) -> Dict[str, Any]:
    """Set a wireless client's fixed access-point association."""
    try:
        validated = SetClientFixedApInput(
            mac_address=mac_address,
            fixed_ap_enabled=fixed_ap_enabled,
            fixed_ap_mac=fixed_ap_mac,
        )
    except ValidationError as exc:
        return {"success": False, "error": f"Invalid fixed AP settings: {exc.errors()[0]['msg']}"}

    mac_address = validated.mac_address
    fixed_ap_enabled = validated.fixed_ap_enabled
    fixed_ap_mac = validated.fixed_ap_mac
    try:
        client_obj = await client_manager.get_client_details(mac_address)
        client = client_obj.raw if hasattr(client_obj, "raw") else client_obj
        if not isinstance(client, dict):
            return {"success": False, "error": "Failed to retrieve client fixed AP settings"}
        if not confirm:
            updates = {"fixed_ap_enabled": fixed_ap_enabled}
            if fixed_ap_enabled:
                updates["fixed_ap_mac"] = fixed_ap_mac
            return update_preview(
                resource_type="client",
                resource_id=mac_address,
                resource_name=client.get("name") or client.get("hostname"),
                current_state={
                    "fixed_ap_enabled": client.get("fixed_ap_enabled", False),
                    "fixed_ap_mac": client.get("fixed_ap_mac"),
                },
                updates=updates,
            )
        persisted = await client_manager.set_client_fixed_ap(
            client_mac=mac_address,
            fixed_ap_enabled=fixed_ap_enabled,
            fixed_ap_mac=fixed_ap_mac,
        )
        if persisted:
            return {"success": True, "message": "Client fixed AP settings updated.", "settings": persisted}
        return {"success": False, "error": "Failed to update client fixed AP settings"}
    except (FixedApAuthError, FixedApNotFoundError, FixedApOperationError, FixedApValidationError) as exc:
        return {"success": False, "error": str(exc)}
    except Exception as exc:
        logger.error("Failed to set client fixed AP: %s", type(exc).__name__)
        return {"success": False, "error": "Failed to set client fixed AP settings"}
