"""Every tool in the committed manifests declares its MCP behavior hints.

Read-only tools declare ``idempotentHint`` as well, since repeating a read
changes nothing. Mutating tools declare all four hints so clients never fall
back to the spec defaults (destructive, non-idempotent).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MANIFESTS = {
    "network": ROOT / "apps/network/src/unifi_network_mcp/tools_manifest.json",
    "protect": ROOT / "apps/protect/src/unifi_protect_mcp/tools_manifest.json",
    "access": ROOT / "apps/access/src/unifi_access_mcp/tools_manifest.json",
    "sitemanager": ROOT / "apps/sitemanager/src/unifi_sitemanager_mcp/tools_manifest.json",
    "innerspace": ROOT / "apps/innerspace/src/unifi_innerspace_mcp/tools_manifest.json",
    "drive": ROOT / "apps/drive/src/unifi_drive_mcp/tools_manifest.json",
}
READ_HINTS = ("readOnlyHint", "idempotentHint", "openWorldHint")
WRITE_HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")


# Changes reviewed as ordinary: a person who always allows ordinary changes would not be
# upset to find one made without being asked. Every other write is annotated destructive,
# which is what makes a client ask before it and the relay run it through unifi_disrupt.
ORDINARY_CHANGES = {
    "access": {
        "access_update_device_config",
    },
    "drive": {
        "drive_create_shared_drive",
    },
    "innerspace": {
        "innerspace_create_attenuation_object_type",
        "innerspace_create_attenuation_objects",
        "innerspace_create_wall_type",
        "innerspace_create_walls",
        "innerspace_rename_floor_plan",
        "innerspace_reorder_floor_plans",
        "innerspace_set_floor_attenuation",
        "innerspace_set_project_unit",
        "innerspace_update_attenuation_object_type",
        "innerspace_update_attenuation_objects",
        "innerspace_update_wall_type",
        "innerspace_update_walls",
    },
    "network": {
        "unifi_adopt_device",
        "unifi_archive_alarm",
        "unifi_archive_all_alarms",
        "unifi_authorize_guest",
        "unifi_create_ap_group",
        "unifi_create_backup",
        "unifi_create_client_group",
        "unifi_create_content_filter",
        "unifi_create_dns_record",
        "unifi_create_dynamic_dns",
        "unifi_create_firewall_group",
        "unifi_create_firewall_zone",
        "unifi_create_network",
        "unifi_create_oon_policy",
        "unifi_create_port_profile",
        "unifi_create_qos_rule",
        "unifi_create_route",
        "unifi_create_simple_qos_rule",
        "unifi_create_traffic_route",
        "unifi_create_usergroup",
        "unifi_create_voucher",
        "unifi_create_wlan",
        "unifi_locate_device",
        "unifi_rename_client",
        "unifi_rename_device",
        "unifi_set_client_fixed_ap",
        "unifi_set_client_ip_settings",
        "unifi_set_device_led",
        "unifi_set_device_outdoor_mode",
        "unifi_set_jumbo_frames",
        "unifi_set_site_leds",
        "unifi_toggle_oon_policy",
        "unifi_toggle_qos_rule_enabled",
        "unifi_toggle_traffic_route",
        "unifi_trigger_rf_scan",
        "unifi_trigger_speedtest",
        "unifi_unblock_client",
        "unifi_update_ap_group",
        "unifi_update_autobackup_settings",
        "unifi_update_client_group",
        "unifi_update_content_filter",
        "unifi_update_dns_record",
        "unifi_update_dynamic_dns",
        "unifi_update_firewall_group",
        "unifi_update_firewall_zone",
        "unifi_update_mdns_settings",
        "unifi_update_oon_policy",
        "unifi_update_qos_rule",
        "unifi_update_route",
        "unifi_update_snmp_settings",
        "unifi_update_teleport_settings",
        "unifi_update_traffic_route",
        "unifi_update_usergroup",
        "unifi_update_vpn_server_alternate_address",
    },
    "protect": {
        "protect_delete_recording",
        "protect_acknowledge_event",
        "protect_alarm_arm",
        "protect_alarm_create_rule",
        "protect_alarm_fire_webhook",
        "protect_alarm_update_rule",
        "protect_create_liveview",
        "protect_merge_known_faces",
        "protect_ptz_move",
        "protect_ptz_preset",
        "protect_ptz_zoom",
        "protect_rename_camera_detection_area",
        "protect_toggle_rtsp",
        "protect_trigger_chime",
        "protect_update_ai_policy",
        "protect_update_camera_settings",
        "protect_update_chime",
        "protect_update_known_face",
        "protect_update_known_license_plate",
        "protect_update_light",
        "protect_update_sensor_settings",
        "protect_update_viewer",
    },
}


def _tools(server: str) -> list[dict]:
    return json.loads(MANIFESTS[server].read_text())["tools"]


@pytest.mark.parametrize("server", sorted(MANIFESTS))
def test_every_tool_declares_its_hints(server):
    missing = {}
    for tool in _tools(server):
        annotations = tool.get("annotations") or {}
        required = READ_HINTS if annotations.get("readOnlyHint") is True else WRITE_HINTS
        absent = [hint for hint in required if hint not in annotations]
        if absent:
            missing[tool["name"]] = absent

    assert missing == {}, f"{server} tools with undeclared hints: {missing}"


@pytest.mark.parametrize("server", sorted(MANIFESTS))
def test_read_only_tools_are_idempotent(server):
    not_idempotent = [
        tool["name"]
        for tool in _tools(server)
        if (tool.get("annotations") or {}).get("readOnlyHint") is True
        and tool["annotations"].get("idempotentHint") is not True
    ]

    assert not_idempotent == [], f"{server} read-only tools not marked idempotent: {not_idempotent}"


@pytest.mark.parametrize("server", sorted(MANIFESTS))
def test_only_reviewed_changes_are_not_destructive(server):
    writes = [tool for tool in _tools(server) if tool.get("permission_action") not in (None, "read")]
    ordinary = {tool["name"] for tool in writes if tool["annotations"]["destructiveHint"] is False}

    assert ordinary == ORDINARY_CHANGES.get(server, set()), (
        "Annotate a write destructiveHint=True, or review it as an ordinary change and add it to ORDINARY_CHANGES"
    )
    # The one delete that is not destructive deletes nothing: it explains why it cannot.
    deletes = {tool["name"] for tool in writes if tool["permission_action"] == "delete"}
    assert deletes & ordinary <= {"protect_delete_recording"}
