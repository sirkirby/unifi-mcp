"""Network server category mappings and tool module map.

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
NETWORK_CATEGORY_MAP = {
    "firewall": "firewall_policies",
    "qos": "qos_rules",
    "vpn_client": "vpn_clients",
    "vpn_server": "vpn_servers",
    "vpn": "vpn",
    "network": "networks",
    "wlan": "wlans",
    "device": "devices",
    "client": "clients",
    "guest": "guests",
    "traffic_route": "traffic_routes",
    "port_forward": "port_forwards",
    "event": "events",
    "voucher": "vouchers",
    "usergroup": "usergroups",
    "route": "routes",
    "nat": "nat_rules",
    "snmp": "snmp",
    "acl": "acl_rules",
    "client_group": "client_groups",
    "content_filter": "content_filters",
    "oon_policy": "oon_policies",
    "dpi": "dpi",
    "switch": "switch",
    "system": "system",
    "dns": "dns",
    "dynamic_dns": "dynamic_dns",
    "gateway_settings": "gateway_settings",
    "matter": "matter",
}

# Backward-compatible alias
CATEGORY_MAP = NETWORK_CATEGORY_MAP


# ---------------------------------------------------------------------------
# Tool module map (lazy loading)
# ---------------------------------------------------------------------------

# Network-specific manifest path
_MANIFEST_PATH = Path(__file__).parent / "tools_manifest.json"
_MANIFEST_FALLBACK = Path("apps/network/src/unifi_network_mcp/tools_manifest.json")


def _manifest_path() -> Path:
    return _MANIFEST_PATH if _MANIFEST_PATH.exists() else _MANIFEST_FALLBACK


def _build_tool_module_map() -> Dict[str, str]:
    """Build tool-to-module mapping for the network app."""
    manifest = _manifest_path()
    return build_tool_module_map("unifi_network_mcp.tools", manifest_path=str(manifest))


# Build the tool map at module load time
TOOL_MODULE_MAP: Dict[str, str] = _build_tool_module_map()


# Read-only tools lazy mode lists directly, so a client that permits only
# readOnlyHint tools can call them without the non-read-only *_execute. The
# other tools in their modules stay unlisted until loaded.
# Incident evidence, and the client lookup that ties a camera MAC to its uplink.
LAZY_DIRECT_TOOLS: tuple[str, ...] = ("unifi_get_incident_evidence", "unifi_get_client_details")


@cache
def policy_gates() -> frozenset[tuple[str, str]]:
    """(permission_category, permission_action) pairs the manifest's tools gate on."""
    return policy_gates_from_manifest(_manifest_path())


def setup_lazy_loading(server, tool_decorator: Callable) -> LazyToolLoader:
    """Setup lazy tool loading for the network app.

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
    "unifi_adopt_device": "none",
    "unifi_archive_alarm": "none",
    "unifi_archive_all_alarms": "none",
    "unifi_authorize_guest": "none",
    "unifi_block_client": "none",
    "unifi_configure_port_aggregation": "reachability",
    "unifi_configure_port_mirror": "reachability",
    "unifi_create_acl_rule": "none",
    "unifi_create_ap_group": "none",
    "unifi_create_backup": "none",
    "unifi_create_client_group": "none",
    "unifi_create_content_filter": "none",
    "unifi_create_dns_record": "none",
    "unifi_create_dynamic_dns": "none",
    "unifi_create_firewall_group": "none",
    "unifi_create_firewall_policy": "none",
    "unifi_create_firewall_zone": "none",
    "unifi_create_ips_suppression": "none",
    "unifi_create_nat_rule": "none",
    "unifi_create_network": "none",
    "unifi_create_oon_policy": "none",
    "unifi_create_port_forward": "none",
    "unifi_create_port_profile": "none",
    "unifi_create_qos_rule": "none",
    "unifi_create_route": "none",
    "unifi_create_simple_port_forward": "none",
    "unifi_create_simple_qos_rule": "none",
    "unifi_create_traffic_route": "none",
    "unifi_create_usergroup": "none",
    "unifi_create_voucher": "none",
    "unifi_create_wlan": "none",
    "unifi_delete_acl_rule": "none",
    "unifi_delete_ap_group": "none",
    "unifi_delete_backup": "erases_data",
    "unifi_delete_client_group": "none",
    "unifi_delete_content_filter": "none",
    "unifi_delete_dns_record": "none",
    "unifi_delete_dynamic_dns": "none",
    "unifi_delete_firewall_group": "none",
    "unifi_delete_firewall_policy": "none",
    "unifi_delete_firewall_zone": "none",
    "unifi_delete_ips_suppression": "none",
    "unifi_delete_nat_rule": "none",
    "unifi_delete_network": "reachability",
    "unifi_delete_oon_policy": "none",
    "unifi_delete_port_forward": "none",
    "unifi_delete_port_profile": "reachability",
    "unifi_delete_vpn_client": "none",
    "unifi_delete_wlan": "none",
    "unifi_force_provision_device": "none",
    "unifi_force_reconnect_client": "none",
    "unifi_forget_client": "erases_data",
    "unifi_locate_device": "none",
    "unifi_power_cycle_port": "none",
    "unifi_reboot_device": "none",
    "unifi_rename_client": "none",
    "unifi_rename_device": "none",
    "unifi_reorder_firewall_policies": "none",
    "unifi_revoke_voucher": "none",
    "unifi_set_acl_rule_order": "none",
    "unifi_set_client_fixed_ap": "none",
    "unifi_set_client_ip_settings": "none",
    "unifi_set_device_ip_settings": "reachability",
    "unifi_set_device_led": "none",
    "unifi_set_device_outdoor_mode": "none",
    "unifi_set_firewall_policy_order": "none",
    "unifi_set_jumbo_frames": "none",
    "unifi_set_outlet_state": "reachability",
    "unifi_set_site_leds": "none",
    "unifi_set_switch_port_profile": "reachability",
    "unifi_toggle_device": "none",
    "unifi_toggle_firewall_policy": "none",
    "unifi_toggle_nat_rule": "none",
    "unifi_toggle_oon_policy": "none",
    "unifi_toggle_port_forward": "none",
    "unifi_toggle_qos_rule_enabled": "none",
    "unifi_toggle_traffic_route": "none",
    "unifi_toggle_wlan": "none",
    "unifi_trigger_rf_scan": "none",
    "unifi_trigger_speedtest": "none",
    "unifi_unauthorize_guest": "none",
    "unifi_unblock_client": "none",
    "unifi_update_acl_rule": "none",
    "unifi_update_ap_group": "none",
    "unifi_update_autobackup_settings": "none",
    "unifi_update_client": "none",
    "unifi_update_client_group": "none",
    "unifi_update_content_filter": "none",
    "unifi_update_device_radio": "reachability",
    "unifi_update_dns_record": "none",
    "unifi_update_dynamic_dns": "none",
    "unifi_update_firewall_group": "none",
    "unifi_update_firewall_policy": "none",
    "unifi_update_firewall_zone": "none",
    "unifi_update_gateway_settings": "none",
    "unifi_update_mdns_settings": "none",
    "unifi_update_nat_rule": "none",
    "unifi_update_network": "reachability",
    "unifi_update_oon_policy": "none",
    "unifi_update_port_forward": "none",
    "unifi_update_port_profile": "reachability",
    "unifi_update_qos_rule": "none",
    "unifi_update_route": "none",
    "unifi_update_snmp_settings": "none",
    "unifi_update_switch_stp": "none",
    "unifi_update_teleport_settings": "none",
    "unifi_update_threat_management_settings": "none",
    "unifi_update_traffic_route": "none",
    "unifi_update_usergroup": "none",
    "unifi_update_vpn_client_state": "none",
    "unifi_update_vpn_server_alternate_address": "none",
    "unifi_update_vpn_server_state": "none",
    "unifi_update_wlan": "none",
    "unifi_upgrade_device": "none",
}
