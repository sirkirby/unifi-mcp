"""
Switch management tools for UniFi Network MCP server.

Provides access to switch port profiles (CRUD), port assignments,
live and historical port statistics, LLDP neighbor discovery, switch capabilities,
port mirroring, link aggregation, PoE control, STP configuration,
and device management commands.
"""

import json
import logging
from typing import Annotated, Any, Dict, List, Optional

from mcp.types import ToolAnnotations
from pydantic import Field, StrictInt, ValidationError

from unifi_core.confirmation import create_preview, delete_preview, update_preview
from unifi_core.exceptions import UniFiMalformedResponseError, UniFiNotFoundError, UniFiValidationError
from unifi_core.network.managers.connection_manager import controller_error_code
from unifi_core.network.managers.stats_manager import PortHistoryUnavailableError, StatsPermissionError
from unifi_core.network.models._actions import (
    ConfigurePortAggregationInput,
    ConfigurePortMirrorInput,
    SetJumboFramesInput,
    SetSwitchPortProfileInput,
)
from unifi_core.network.models.switch import (
    MUTABLE_FIELDS as PP_MUTABLE_FIELDS,
)
from unifi_core.network.models.switch import (
    build_create_payload as pp_build_create_payload,
)
from unifi_core.network.models.switch import (
    from_controller as pp_from_controller,
)
from unifi_core.network.models.switch import (
    to_controller_update as pp_to_update,
)
from unifi_core.network.time_window import parse_window_bound
from unifi_core.write_verification import WriteVerificationResult, format_tool_payload
from unifi_network_mcp.runtime import server, switch_manager

logger = logging.getLogger(__name__)


# ---- Port Profile CRUD ----


@server.tool(
    name="unifi_list_port_profiles",
    permission_action="read",
    description="List all port profiles (port configurations) on the controller. "
    "Port profiles define VLAN assignment, port isolation, PoE mode, STP, 802.1X, "
    "and storm control settings. Profiles are assigned to switch ports via port overrides.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_port_profiles() -> Dict[str, Any]:
    """Lists all port profiles."""
    try:
        profiles = await switch_manager.get_port_profiles()
        formatted = [pp_from_controller(p).model_dump(exclude_none=True) for p in profiles]
        return {
            "success": True,
            "site": switch_manager._connection.site,
            "count": len(formatted),
            "profiles": formatted,
        }
    except Exception as e:
        logger.error("Error listing port profiles: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list port profiles: {e}"}


@server.tool(
    name="unifi_get_port_profile_details",
    permission_action="read",
    description="Get detailed configuration for a specific port profile by ID. "
    "Returns full profile including VLAN, isolation, PoE, STP, 802.1X, storm control, and QoS settings.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_port_profile_details(
    profile_id: Annotated[str, Field(description="The unique identifier (_id) of the port profile")],
) -> Dict[str, Any]:
    """Gets a specific port profile."""
    try:
        if not profile_id:
            return {"success": False, "error": "profile_id is required"}

        profile = await switch_manager.get_port_profile_by_id(profile_id)
        return {
            "success": True,
            "profile_id": profile_id,
            "details": json.loads(json.dumps(profile, default=str)),
        }
    except UniFiNotFoundError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error getting port profile %s: %s", profile_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to get port profile {profile_id}: {e}"}


@server.tool(
    name="unifi_create_port_profile",
    description="Create a new port profile. forward values: 'native' (access port), 'all' (trunk), "
    "or 'customize' (selective trunk). Port State (Active/Disabled) is a separate controller setting "
    "that these port-profile tools do not currently expose. "
    "tagged_vlan_mgmt is the access-vs-trunk control ('auto'/'block_all'/'custom'): the controller "
    "rewrites forward to agree with it, so an access port needs forward='native' with "
    "tagged_vlan_mgmt='block_all'. Port Mode in the UI maps to stp_edge_state + "
    "stp_bpdu_guard_enabled + stp_uplink (Edge = 'enabled'/true/false). Requires confirmation.",
    permission_category="switch",
    permission_action="create",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
)
async def create_port_profile(
    name: Annotated[str, Field(description="Profile name")],
    forward: Annotated[str, Field(description="Forward mode: 'native' (access), 'all' (trunk), or 'customize'")],
    native_networkconf_id: Annotated[str, Field(description="Network/VLAN ID for native (untagged) traffic")] = "",
    tagged_vlan_mgmt: Annotated[
        str,
        Field(
            description="Tagged VLAN Management — the access-vs-trunk control: "
            "'auto' (allow all), 'block_all' (access port), 'custom'. "
            "An access port needs forward='native' with 'block_all'"
        ),
    ] = "",
    tagged_networkconf_ids: Annotated[
        Optional[List[str]],
        Field(description="Network IDs carried tagged when tagged_vlan_mgmt is 'custom'"),
    ] = None,
    excluded_networkconf_ids: Annotated[
        Optional[List[str]],
        Field(description="Network IDs excluded when tagged_vlan_mgmt is 'custom'"),
    ] = None,
    voice_networkconf_id: Annotated[str, Field(description="Network/VLAN ID for voice traffic")] = "",
    isolation: Annotated[bool, Field(description="Enable port isolation (block inter-client traffic)")] = False,
    poe_mode: Annotated[str, Field(description="PoE mode: 'auto' or 'off'")] = "auto",
    stp_port_mode: Annotated[bool, Field(description="Enable STP on this port")] = True,
    stp_edge_state: Annotated[
        str,
        Field(
            description="STP edge state: 'enabled' for end-device (Edge) ports, 'disabled' for uplinks. "
            "The UI's Port Mode control sets this with stp_bpdu_guard_enabled and stp_uplink"
        ),
    ] = "",
    stp_bpdu_guard_enabled: Annotated[
        Optional[bool],
        Field(description="Shut the port if it receives a BPDU (Edge ports)"),
    ] = None,
    stp_uplink: Annotated[
        Optional[bool],
        Field(description="Treat the port as an STP uplink (Infrastructure ports)"),
    ] = None,
    dot1x_ctrl: Annotated[
        str, Field(description="802.1X control: 'force_authorized', 'auto', 'force_unauthorized'")
    ] = "",
    stormctrl_bcast_enabled: Annotated[
        Optional[bool],
        Field(description="Enable broadcast storm control on ports using this profile"),
    ] = None,
    stormctrl_bcast_rate: Annotated[
        Optional[int],
        Field(description="Broadcast storm-control rate limit in packets per second (0-14,880,000)"),
    ] = None,
    stormctrl_mcast_enabled: Annotated[
        Optional[bool],
        Field(description="Enable multicast storm control on ports using this profile"),
    ] = None,
    stormctrl_mcast_rate: Annotated[
        Optional[int],
        Field(description="Multicast storm-control rate limit in packets per second (0-14,880,000)"),
    ] = None,
    stormctrl_ucast_enabled: Annotated[
        Optional[bool],
        Field(description="Enable unknown-unicast storm control on ports using this profile"),
    ] = None,
    stormctrl_ucast_rate: Annotated[
        Optional[int],
        Field(description="Unknown-unicast storm-control rate limit in packets per second (0-14,880,000)"),
    ] = None,
    autoneg: Annotated[
        Optional[bool],
        Field(description="Negotiate the link (controller default). False pins it to speed and full_duplex"),
    ] = None,
    speed: Annotated[
        Optional[int],
        Field(description="Link speed in Mbps when autoneg is false, e.g. 100, 1000 or 2500"),
    ] = None,
    full_duplex: Annotated[
        Optional[bool],
        Field(description="Full duplex when autoneg is false"),
    ] = None,
    flow_control_enabled: Annotated[
        Optional[bool],
        Field(description="Enable flow control (pause frames) on ports using this profile"),
    ] = None,
    lldpmed_enabled: Annotated[
        Optional[bool],
        Field(description="Enable LLDP-MED on ports using this profile"),
    ] = None,
    confirm: Annotated[
        bool,
        Field(description="When true, creates the profile. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Creates a new port profile."""
    try:
        profile_data = pp_build_create_payload(
            name=name,
            forward=forward,
            native_networkconf_id=native_networkconf_id,
            tagged_vlan_mgmt=tagged_vlan_mgmt,
            tagged_networkconf_ids=tagged_networkconf_ids,
            excluded_networkconf_ids=excluded_networkconf_ids,
            voice_networkconf_id=voice_networkconf_id,
            isolation=isolation,
            poe_mode=poe_mode,
            stp_port_mode=stp_port_mode,
            stp_edge_state=stp_edge_state,
            stp_bpdu_guard_enabled=stp_bpdu_guard_enabled,
            stp_uplink=stp_uplink,
            dot1x_ctrl=dot1x_ctrl,
            stormctrl_bcast_enabled=stormctrl_bcast_enabled,
            stormctrl_bcast_rate=stormctrl_bcast_rate,
            stormctrl_mcast_enabled=stormctrl_mcast_enabled,
            stormctrl_mcast_rate=stormctrl_mcast_rate,
            stormctrl_ucast_enabled=stormctrl_ucast_enabled,
            stormctrl_ucast_rate=stormctrl_ucast_rate,
            autoneg=autoneg,
            speed=speed,
            full_duplex=full_duplex,
            flow_control_enabled=flow_control_enabled,
            lldpmed_enabled=lldpmed_enabled,
        )
    except ValueError as e:
        return {"success": False, "error": f"Invalid port profile data: {e}"}

    if not confirm:
        return create_preview(
            resource_type="port_profile",
            resource_data=profile_data,
            resource_name=name,
        )

    try:
        write_result = await switch_manager.create_port_profile(profile_data)
        return format_tool_payload(
            write_result,
            site=switch_manager._connection.site,
            success_message=f"Port profile '{name}' created successfully.",
        )
    except Exception as e:
        logger.error("Error creating port profile: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to create port profile: {e}"}


@server.tool(
    name="unifi_update_port_profile",
    description="Update an existing port profile. Pass only the fields you want to change — "
    "current values are automatically preserved. "
    "Note: system profiles with attr_no_edit=true cannot be modified. Requires confirmation.",
    permission_category="switch",
    permission_action="update",
    risk="reachability",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def update_port_profile(
    profile_id: Annotated[str, Field(description="The ID of the profile to update")],
    profile_data: Annotated[
        dict,
        Field(
            description="Dictionary of fields to update. Pass only the fields you want to change — "
            "current values are automatically preserved. "
            "Allowed keys: name, forward ('all'/'native'/'customize'), "
            "tagged_vlan_mgmt ('auto'/'block_all'/'custom'), native_networkconf_id, "
            "tagged_networkconf_ids (list), excluded_networkconf_ids (list), "
            "voice_networkconf_id, isolation (bool), "
            "poe_mode ('auto'/'off'/'pasv24'/'passthrough'), stp_port_mode (bool), "
            "stp_edge_state ('enabled'/'disabled'), stp_bpdu_guard_enabled (bool), stp_uplink (bool), "
            "dot1x_ctrl ('force_authorized'/'auto'/'force_unauthorized'/'mac_based'/'multi_host'), "
            "stormctrl_bcast_enabled (bool), stormctrl_bcast_rate (int packets/sec, 0-14,880,000), "
            "stormctrl_mcast_enabled (bool), stormctrl_mcast_rate (int packets/sec, 0-14,880,000), "
            "stormctrl_ucast_enabled (bool), stormctrl_ucast_rate (int packets/sec, 0-14,880,000), "
            "autoneg (bool), speed (int Mbps) and full_duplex (bool); autoneg=false pins the link, "
            "flow_control_enabled (bool), lldpmed_enabled (bool). "
            "The controller rewrites forward to agree with tagged_vlan_mgmt, so change them together. "
            "Port State (Active/Disabled) is a separate controller setting that this tool does not expose"
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, updates the profile. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Updates an existing port profile with partial data."""
    if not profile_id:
        return {"success": False, "error": "profile_id is required"}
    if not profile_data:
        return {"success": False, "error": "profile_data cannot be empty"}

    try:
        validated_data = pp_to_update(profile_data)
    except ValueError as e:
        return {"success": False, "error": f"Invalid port profile update data: {e}"}
    # unifi_get_port_profile_details returns the controller's full raw object, so
    # callers routinely round-trip keys this tool cannot write. Name them rather
    # than dropping them silently.
    ignored_fields = sorted(k for k in profile_data if k not in PP_MUTABLE_FIELDS)
    if not validated_data:
        if ignored_fields:
            return {
                "success": False,
                "error": (
                    f"The following fields are not supported by unifi_update_port_profile: "
                    f"{', '.join(ignored_fields)}. "
                    "unifi_get_port_profile_details returns the controller's full raw object, "
                    "which includes fields this tool cannot write."
                ),
            }
        return {"success": False, "error": "No valid mutable fields provided for update."}

    if not confirm:
        try:
            reachability = await switch_manager.assess_port_profile_change(profile_id, validated_data)
        except UniFiValidationError as e:
            return {"success": False, "error": str(e)}
        except Exception as e:
            logger.error("Error checking port profile %s: %s", profile_id, type(e).__name__)
            return {"success": False, "error": f"Failed to check port profile '{profile_id}': {e}"}
        preview = update_preview(
            resource_type="port_profile",
            resource_id=profile_id,
            resource_name=profile_id,
            current_state={},
            updates=validated_data,
            warnings=(
                [
                    "The following fields are not writable through this tool and will be ignored: "
                    + ", ".join(ignored_fields)
                    + "."
                ]
                if ignored_fields
                else None
            ),
        )
        preview["reachability"] = reachability
        return preview

    try:
        write_result = await switch_manager.update_port_profile(profile_id, validated_data)
        result = format_tool_payload(
            write_result,
            site=switch_manager._connection.site,
            success_message=f"Port profile '{profile_id}' updated successfully.",
        )
        result["profile_id"] = profile_id
        if ignored_fields:
            result["ignored_fields"] = ignored_fields
        return result
    except (UniFiNotFoundError, UniFiValidationError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error updating port profile %s: %s", profile_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to update port profile '{profile_id}': {e}"}


@server.tool(
    name="unifi_delete_port_profile",
    description="Delete a port profile. System profiles with attr_no_delete=true cannot be deleted. "
    "WARNING: Switch ports using this profile will revert to defaults. Requires confirmation.",
    permission_category="switch",
    permission_action="delete",
    risk="reachability",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def delete_port_profile(
    profile_id: Annotated[str, Field(description="The ID of the profile to delete")],
    confirm: Annotated[
        bool,
        Field(description="When true, deletes the profile. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Deletes a port profile."""
    try:
        if not confirm:
            preview = delete_preview(
                resource_type="port_profile",
                resource_id=profile_id,
                resource_data={"profile_id": profile_id},
                resource_name=profile_id,
                warnings=["Switch ports using this profile will revert to defaults."],
            )
            preview["reachability"] = await switch_manager.assess_port_profile_change(profile_id)
            return preview

        success = await switch_manager.delete_port_profile(profile_id)
        if success:
            return {"success": True, "message": f"Port profile '{profile_id}' deleted successfully."}
        return {"success": False, "error": f"Failed to delete port profile '{profile_id}'."}
    except UniFiValidationError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error deleting port profile %s: %s", profile_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to delete port profile '{profile_id}': {e}"}


# ---- Switch Port Read Operations ----


@server.tool(
    name="unifi_get_switch_ports",
    permission_action="read",
    description="Get port assignments for a specific switch. Shows which port profile is assigned "
    "to each port, port names, and PoE mode. Use unifi_list_devices to find switch MAC addresses.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_switch_ports(
    mac_address: Annotated[str, Field(description="MAC address of the switch (from unifi_list_devices)")],
) -> Dict[str, Any]:
    """Gets port override assignments for a switch."""
    try:
        if not mac_address:
            return {"success": False, "error": "mac_address is required"}

        result = await switch_manager.get_switch_ports(mac_address)
        if not result:
            return {"success": False, "error": f"Switch '{mac_address}' not found or has no port data."}

        return {
            "success": True,
            "device_mac": mac_address,
            "details": json.loads(json.dumps(result, default=str)),
        }
    except Exception as e:
        logger.error("Error getting switch ports: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to get switch ports: {type(e).__name__}"}


@server.tool(
    name="unifi_get_port_stats",
    permission_action="read",
    description="Get switch or gateway port statistics. With mac_address alone, returns the live port table "
    "(speed, duplex, PoE, errors, MAC count, rates and enabled state). Pass port_indices for Network 11 "
    "history over up to 24 hours. Each port has samples with timestamps, durations and fractional RX/TX "
    "bytes, packets, errors and drops where reported. Gaps and absent counters are unknown. "
    "The controller may keep no history for a gateway's WAN ports: use unifi_get_gateway_stats for those. "
    "Zero traffic alone cannot establish link state or speed.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_port_stats(
    mac_address: Annotated[str, Field(description="Switch or gateway MAC address from unifi_list_devices")],
    port_indices: Annotated[
        Optional[List[StrictInt]],
        Field(description="For history, a list of distinct port numbers, for example [1, 2]."),
    ] = None,
    start: Annotated[
        Optional[str],
        Field(
            description="Inclusive start, ISO 8601 with offset or epoch seconds/ms. Defaults to one hour before end."
        ),
    ] = None,
    end: Annotated[
        Optional[str], Field(description="Exclusive end, ISO 8601 with offset or epoch seconds/ms. Defaults to now.")
    ] = None,
) -> Dict[str, Any]:
    """Read live port statistics or a bounded history for selected ports."""
    try:
        if not mac_address:
            return {"success": False, "error": "mac_address is required"}

        if port_indices is not None or start is not None or end is not None:
            if not port_indices:
                return {"success": False, "error": "Port history requires port_indices."}
            try:
                start_ms, end_ms = parse_window_bound(start), parse_window_bound(end)
            except ValueError as exc:
                return {"success": False, "error": f"Invalid port history window: {exc}"}
            history = await switch_manager.get_port_stats(
                mac_address, port_indices=port_indices, start_ms=start_ms, end_ms=end_ms
            )
            return {"success": True, "data": history}

        result = await switch_manager.get_port_stats(mac_address)
        if not result:
            return {"success": False, "error": f"Switch '{mac_address}' not found or has no port data."}

        return {
            "success": True,
            "device_mac": mac_address,
            "details": json.loads(json.dumps(result, default=str)),
        }
    except (UniFiValidationError, StatsPermissionError, PortHistoryUnavailableError, UniFiMalformedResponseError) as e:
        return {"success": False, "error": f"Failed to get port stats: {e}"}
    except Exception as e:
        logger.error("Error getting port stats: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to get port stats: {type(e).__name__}. Retry the call."}


@server.tool(
    name="unifi_get_lldp_neighbors",
    permission_action="read",
    description="Get LLDP neighbor discovery table for a switch. Shows what devices are "
    "connected to each port by their LLDP-advertised chassis ID and descriptions. "
    "Use unifi_list_devices to find switch MAC addresses.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_lldp_neighbors(
    mac_address: Annotated[str, Field(description="MAC address of the switch (from unifi_list_devices)")],
) -> Dict[str, Any]:
    """Gets LLDP neighbor table for a switch."""
    try:
        if not mac_address:
            return {"success": False, "error": "mac_address is required"}

        result = await switch_manager.get_lldp_neighbors(mac_address)
        if not result:
            return {"success": False, "error": f"Switch '{mac_address}' not found or has no LLDP data."}

        return {
            "success": True,
            "device_mac": mac_address,
            "details": json.loads(json.dumps(result, default=str)),
        }
    except Exception as e:
        logger.error("Error getting LLDP neighbors: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to get LLDP neighbors: {type(e).__name__}"}


@server.tool(
    name="unifi_get_switch_capabilities",
    permission_action="read",
    description="Get switch hardware capabilities including max ACL rules, max VLANs, "
    "max aggregation sessions, max mirror sessions, STP config, and jumbo frame status. "
    "Use unifi_list_devices to find switch MAC addresses.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_switch_capabilities(
    mac_address: Annotated[str, Field(description="MAC address of the switch (from unifi_list_devices)")],
) -> Dict[str, Any]:
    """Gets switch hardware capabilities."""
    try:
        if not mac_address:
            return {"success": False, "error": "mac_address is required"}

        result = await switch_manager.get_switch_capabilities(mac_address)
        if not result:
            return {"success": False, "error": f"Switch '{mac_address}' not found or has no capability data."}

        return {
            "success": True,
            "device_mac": mac_address,
            "details": json.loads(json.dumps(result, default=str)),
        }
    except Exception as e:
        logger.error("Error getting switch capabilities: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to get switch capabilities: {type(e).__name__}"}


# ---- Switch Port Write Operations ----

_OVERRIDES_MERGE = (
    "Send only the ports to change: each entry, matched by port_idx, replaces that port's whole override "
    "(include every field the port should keep; read them with unifi_get_switch_ports), and every other "
    "port keeps its override. To clear a port's override so it reverts to defaults, list it in "
    "remove_port_idxs. The preview lists each changed port's current and proposed override. "
    "To pin a port's link, set autoneg=false with speed (Mbps) and full_duplex; on a port with a profile the "
    "profile's settings are written into the override, because the controller ignores link settings on a "
    "port that keeps one. After the write the switch is read back, and any key it did not keep is named. "
    "Keys a sent entry leaves out are removed: removed_override_keys lists them per port, and one the switch "
    "still stores is named. A pinned link the switch has not confirmed yet is listed under unconfirmed_links. "
)
_REMOVE_PORT_IDXS_FIELD = Field(
    description="Ports whose override to remove, reverting them to defaults (1-based port_idx values)"
)


async def _port_override_plan(
    mac_address: str,
    port_overrides: List[Dict],
    remove_port_idxs: Optional[List[int]],
    warnings_for=None,
) -> tuple[Dict[str, Any], Optional[List[str]]]:
    """The preview data for a merged write: changed ports with current and proposed entries, added and removed ports."""
    plan = await switch_manager.plan_port_overrides(mac_address, port_overrides, remove_port_idxs)
    current = {e.get("port_idx"): e for e in plan["current"] if isinstance(e, dict)}
    merged = {e.get("port_idx"): e for e in plan["merged"] if isinstance(e, dict)}
    data = {
        "mac_address": mac_address,
        "changed_ports": [
            {"port_idx": port, "current": current[port], "proposed": merged[port]} for port in plan["changed_ports"]
        ],
        "added_ports": [merged[port] for port in plan["added_ports"]],
        "removed_ports": [current[port] for port in plan["removed_ports"]],
        "unchanged_port_count": len(plan["kept_ports"]),
        "reachability": plan.get("reachability"),
    }
    warnings = [
        f"Port {port} pins its link, which the controller ignores on a port with a profile, so the settings of "
        f"profile '{profile}' are written into its override in place of the profile; it forwards as before but "
        "no longer follows later edits to the profile."
        for port, profile in sorted((plan.get("profile_expanded_ports") or {}).items())
    ]
    if warnings_for:
        warnings += warnings_for(plan)
    return data, warnings or None


def _override_outcome(mac_address: str, result: WriteVerificationResult, done: str) -> Dict[str, Any]:
    return format_tool_payload(
        result, site=switch_manager._connection.site, success_message=f"{done} on switch '{mac_address}'."
    )


def _override_failure(action: str, error: Exception) -> Dict[str, Any]:
    if isinstance(error, UniFiValidationError):
        return {"success": False, "error": str(error)}
    if isinstance(error, ValueError):
        return {"success": False, "error": f"Failed to {action}: {error}"}
    detail = controller_error_code(error) or type(error).__name__
    logger.error("Error with port overrides (%s): %s", action, detail)
    return {"success": False, "error": f"Failed to {action}: {detail}"}


def _aggregation_warnings(plan: Dict[str, Any]) -> List[str]:
    """Name member ports that keep their own override while aggregated."""
    merged = {e.get("port_idx"): e for e in plan["merged"] if isinstance(e, dict)}
    warnings = []
    for port, entry in merged.items():
        if entry.get("op_mode") != "aggregate":
            continue
        members = entry.get("aggregate_members") or []
        kept = [m for m in members if m != port and m in merged]
        if kept:
            warnings.append(
                f"Member port(s) {', '.join(map(str, kept))} of the LAG on port {port} keep their own override. "
                "Controllers differ on whether member entries stay while aggregated; list them in "
                "remove_port_idxs to clear them."
            )
    return warnings


@server.tool(
    name="unifi_set_switch_port_profile",
    description="Assign port profiles and other per-port overrides on a switch. "
    + _OVERRIDES_MERGE
    + "Requires confirmation.",
    permission_category="switch",
    permission_action="update",
    risk="reachability",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def set_switch_port_profile(
    mac_address: Annotated[str, Field(description="MAC address of the switch")],
    port_overrides: Annotated[
        List[Dict],
        Field(
            description="Override entries for the ports to change. Each needs port_idx (int, 1-based) and "
            "usually portconf_id (str, profile ID). Optional: name, poe_mode, op_mode ('switch'/'mirror'/'aggregate')"
        ),
    ],
    remove_port_idxs: Annotated[Optional[List[int]], _REMOVE_PORT_IDXS_FIELD] = None,
    confirm: Annotated[
        bool,
        Field(description="When true, applies the changes. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Changes port overrides for a switch, keeping the ports not named."""
    try:
        SetSwitchPortProfileInput(device_mac=mac_address, port_overrides=port_overrides)
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    if confirm:
        try:
            result = await switch_manager.set_port_overrides(
                mac_address, port_overrides, remove_port_idxs=remove_port_idxs
            )
        except Exception as e:
            return _override_failure("set port overrides", e)
        return _override_outcome(mac_address, result, "Port overrides updated")
    try:
        data, warnings = await _port_override_plan(mac_address, port_overrides, remove_port_idxs)
    except Exception as e:
        return _override_failure("set port overrides", e)
    return create_preview(
        resource_type="switch_port_assignment", resource_data=data, resource_name=mac_address, warnings=warnings
    )


@server.tool(
    name="unifi_power_cycle_port",
    description="Power cycle PoE on a specific switch port. This briefly cuts power to the "
    "connected PoE device, causing it to reboot. Requires confirmation.",
    permission_category="switch",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def power_cycle_port(
    mac_address: Annotated[str, Field(description="MAC address of the switch")],
    port_idx: Annotated[int, Field(description="1-based port number to power cycle")],
    confirm: Annotated[
        bool,
        Field(description="When true, power cycles the port. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Power cycles PoE on a specific port."""
    if not confirm:
        return create_preview(
            resource_type="poe_power_cycle",
            resource_data={"mac_address": mac_address, "port_idx": port_idx},
            resource_name=f"{mac_address}:port{port_idx}",
            warnings=[f"This will briefly cut PoE power to port {port_idx}, rebooting any connected PoE device."],
        )

    try:
        success = await switch_manager.power_cycle_port(mac_address, port_idx)
        if success:
            return {"success": True, "message": f"Power cycled port {port_idx} on switch '{mac_address}'."}
        return {"success": False, "error": f"Failed to power cycle port {port_idx} on '{mac_address}'."}
    except Exception as e:
        logger.error("Error power cycling port: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to power cycle port: {type(e).__name__}"}


# ---- Advanced Switch Configuration ----


@server.tool(
    name="unifi_configure_port_mirror",
    description="Configure port mirroring on a switch. Mirrors traffic from one port to a "
    "destination port for packet capture/analysis. Most switches support only 1 mirror session. "
    "Set op_mode='mirror' and mirror_port_idx on the source port's override. "
    + _OVERRIDES_MERGE
    + "Requires confirmation.",
    permission_category="switch",
    permission_action="update",
    risk="reachability",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def configure_port_mirror(
    mac_address: Annotated[str, Field(description="MAC address of the switch")],
    port_overrides: Annotated[
        List[Dict],
        Field(
            description="Override entries for the ports to change. The source port must have "
            "op_mode='mirror' and mirror_port_idx='<destination_port_idx>'"
        ),
    ],
    remove_port_idxs: Annotated[Optional[List[int]], _REMOVE_PORT_IDXS_FIELD] = None,
    confirm: Annotated[
        bool,
        Field(description="When true, applies the mirror config. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Configures port mirroring."""
    try:
        ConfigurePortMirrorInput(device_mac=mac_address, port_overrides=port_overrides)
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    if confirm:
        try:
            result = await switch_manager.set_port_overrides(
                mac_address, port_overrides, remove_port_idxs=remove_port_idxs
            )
        except Exception as e:
            return _override_failure("configure port mirror", e)
        return _override_outcome(mac_address, result, "Port mirror configured")
    try:
        data, warnings = await _port_override_plan(mac_address, port_overrides, remove_port_idxs)
    except Exception as e:
        return _override_failure("configure port mirror", e)
    return create_preview(resource_type="port_mirror", resource_data=data, resource_name=mac_address, warnings=warnings)


@server.tool(
    name="unifi_configure_port_aggregation",
    description="Configure link aggregation (LACP/LAG) on a switch. Bonds consecutive ports "
    "for increased bandwidth. Most switches support up to 8 aggregate sessions. "
    "Ports must be sequential and same speed. "
    "The master port override must include: op_mode='aggregate', aggregate_members=[list of port indices], "
    "and lag_idx=<group number starting at 1>. The controller manages member ports (all except the master) "
    "while aggregated; a member port that already has its own override keeps it unless listed in "
    "remove_port_idxs, and the preview warns about any that do. " + _OVERRIDES_MERGE + "Requires confirmation.",
    permission_category="switch",
    permission_action="update",
    risk="reachability",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def configure_port_aggregation(
    mac_address: Annotated[str, Field(description="MAC address of the switch")],
    port_overrides: Annotated[
        List[Dict],
        Field(
            description="Override entries for the ports to change. The master port must have "
            "op_mode='aggregate', aggregate_members=[port_idx, port_idx+1, ...], and lag_idx=<int>"
        ),
    ],
    remove_port_idxs: Annotated[Optional[List[int]], _REMOVE_PORT_IDXS_FIELD] = None,
    confirm: Annotated[
        bool,
        Field(description="When true, applies the LAG config. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Configures link aggregation."""
    try:
        ConfigurePortAggregationInput(device_mac=mac_address, port_overrides=port_overrides)
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    if confirm:
        try:
            result = await switch_manager.set_port_overrides(
                mac_address, port_overrides, remove_port_idxs=remove_port_idxs
            )
        except Exception as e:
            return _override_failure("configure port aggregation", e)
        return _override_outcome(mac_address, result, "Link aggregation configured")
    try:
        data, warnings = await _port_override_plan(mac_address, port_overrides, remove_port_idxs, _aggregation_warnings)
    except Exception as e:
        return _override_failure("configure port aggregation", e)
    return create_preview(
        resource_type="port_aggregation", resource_data=data, resource_name=mac_address, warnings=warnings
    )


@server.tool(
    name="unifi_update_switch_stp",
    description="Update STP (Spanning Tree Protocol) configuration for a switch. "
    "stp_priority valid values: 4096, 8192, 12288, ..., 61440 (default: 32768). "
    "stp_version: 'stp' or 'rstp' (default). Requires confirmation.",
    permission_category="switch",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def update_switch_stp(
    mac_address: Annotated[str, Field(description="MAC address of the switch")],
    stp_priority: Annotated[
        int,
        Field(description="STP bridge priority (4096-61440 in steps of 4096, default 32768)"),
    ] = 32768,
    stp_version: Annotated[
        str,
        Field(description="STP version: 'stp' or 'rstp' (default)"),
    ] = "rstp",
    confirm: Annotated[
        bool,
        Field(description="When true, applies the STP config. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Updates STP configuration for a switch."""
    config = {"stp_priority": str(stp_priority), "stp_version": stp_version}

    if not confirm:
        return create_preview(
            resource_type="switch_stp",
            resource_data={"mac_address": mac_address, **config},
            resource_name=mac_address,
        )

    try:
        success = await switch_manager.update_device_config(mac_address, config)
        if success:
            return {"success": True, "message": f"STP config updated on switch '{mac_address}'."}
        return {"success": False, "error": f"Failed to update STP config on '{mac_address}'."}
    except Exception as e:
        logger.error("Error updating STP: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to update STP: {type(e).__name__}"}


@server.tool(
    name="unifi_set_jumbo_frames",
    description="Enable or disable jumbo frames on a switch. "
    "Note: the UniFi controller requires jumbo frames to be enabled via the UI at least once "
    "before the API can toggle it. If you get JumboFrameChangeNotAllowed, enable it in the UI first. "
    "Requires confirmation.",
    permission_category="switch",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
)
async def set_jumbo_frames(
    mac_address: Annotated[str, Field(description="MAC address of the switch")],
    enabled: Annotated[bool, Field(description="True to enable jumbo frames, False to disable")],
    confirm: Annotated[
        bool,
        Field(description="When true, applies the change. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Enables or disables jumbo frames on a switch."""
    try:
        SetJumboFramesInput(device_mac=mac_address, enabled=enabled)
    except ValidationError as e:
        return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}

    if not confirm:
        return create_preview(
            resource_type="jumbo_frames",
            resource_data={"mac_address": mac_address, "jumboframe_enabled": enabled},
            resource_name=mac_address,
        )

    try:
        success = await switch_manager.update_device_config(mac_address, {"jumboframe_enabled": enabled})
        if success:
            state = "enabled" if enabled else "disabled"
            return {"success": True, "message": f"Jumbo frames {state} on switch '{mac_address}'."}
        return {"success": False, "error": f"Failed to set jumbo frames on '{mac_address}'."}
    except Exception as e:
        logger.error("Error setting jumbo frames: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to set jumbo frames: {type(e).__name__}"}
