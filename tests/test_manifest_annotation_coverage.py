"""Every tool in the committed manifests declares its MCP behavior hints.

Read-only tools declare ``idempotentHint`` as well, since repeating a read
changes nothing. Mutating tools declare all four hints so clients never fall
back to the spec defaults (destructive, non-idempotent).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from unifi_mcp_shared.tool_effect import tool_effect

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


# Changes reviewed as ordinary, each with the worst that any accepted input can do. The label is a
# permission: a server or a bot limited to ordinary changes runs these and nothing beyond them. So a
# tool is judged by its worst input, not by its usual use, and beside the tools for the same thing:
# one that can switch a rule off belongs with the tool that deletes the rule. A person who always
# allows ordinary changes would not be upset to find any of these made without being asked. Every
# other write is annotated destructive. Review a tool again when it accepts a new input.
ORDINARY_CHANGES = {
    "drive": {
        "drive_create_shared_drive": "An unused, empty drive that only Drive administrators reach.",
    },
    "innerspace": {
        "innerspace_create_attenuation_object_type": "An unused object type in the plan.",
        "innerspace_create_attenuation_objects": "Wrong objects on a floor plan, which only skew its signal estimate.",
        "innerspace_create_wall_type": "An unused wall type in the plan.",
        "innerspace_create_walls": "Wrong walls on a floor plan, which only skew its signal estimate.",
        "innerspace_rename_floor_plan": "A plan with a confusing name.",
        "innerspace_reorder_floor_plans": "Floors stacked in the wrong order in the plan.",
        "innerspace_set_floor_attenuation": "A wrong signal estimate between floors.",
        "innerspace_set_project_unit": "Lengths shown in the other unit.",
        "innerspace_update_attenuation_object_type": "A wrong signal estimate on every plan that uses the type.",
        "innerspace_update_attenuation_objects": "Objects in the wrong place on a plan.",
        "innerspace_update_wall_type": "A wrong signal estimate on every plan that uses the type.",
        "innerspace_update_walls": "Walls in the wrong place on a plan.",
    },
    "network": {
        "unifi_archive_alarm": "One alarm leaves the active list. The archive keeps it.",
        "unifi_archive_all_alarms": "Every alarm leaves the active list. The archive keeps them.",
        "unifi_create_backup": "One more backup file.",
        "unifi_create_client_group": "A group that no policy uses yet.",
        "unifi_create_dns_record": "One name answers with a wrong address until the record is removed.",
        "unifi_create_dynamic_dns": "A provider entry that updates a wrong name.",
        "unifi_create_firewall_group": "A group that no rule uses yet.",
        "unifi_create_firewall_zone": "A zone with no networks in it.",
        "unifi_create_port_profile": "A profile that no port uses yet.",
        "unifi_create_qos_rule": "Traffic slowed down, to almost nothing if the limit is very low.",
        "unifi_create_simple_qos_rule": "Traffic slowed down, to almost nothing if the limit is very low.",
        "unifi_create_usergroup": "A speed limit that no client has yet.",
        "unifi_locate_device": "A blinking light.",
        "unifi_rename_client": "A client with a confusing name.",
        "unifi_rename_device": "A device with a confusing name.",
        "unifi_set_client_ip_settings": "One client gets another address, as it could set itself, or no local name.",
        "unifi_set_device_led": "A light on or off.",
        "unifi_set_site_leds": "Every device light on or off.",
        "unifi_toggle_qos_rule_enabled": "Traffic slowed down, or no longer held back.",
        "unifi_trigger_speedtest": "The internet connection is busy for about a minute.",
        "unifi_update_dns_record": "One name answers with a wrong address, or stops answering.",
        "unifi_update_firewall_zone": "A zone with a confusing name. Nothing else can be changed.",
        "unifi_update_mdns_settings": "Devices stop finding each other across networks. Their connections stay.",
        "unifi_update_qos_rule": "Traffic slowed down, to almost nothing if the limit is very low.",
        "unifi_update_usergroup": "Clients in the group slowed down, to almost nothing if the limit is very low.",
        "unifi_update_vpn_server_alternate_address": "VPN profiles made from now on carry a wrong address.",
    },
    "protect": {
        "protect_acknowledge_event": "An event marked as a favorite.",
        "protect_alarm_arm": "The alarm is on when someone did not expect it.",
        "protect_create_liveview": "Nothing: it only checks the cameras and answers.",
        "protect_delete_recording": "Nothing: it explains why recordings cannot be deleted.",
        "protect_ptz_move": "A camera points elsewhere until it is moved back.",
        "protect_ptz_preset": "A camera points elsewhere until it is moved back.",
        "protect_ptz_zoom": "A camera is zoomed in or out until it is set back.",
        "protect_rename_camera_detection_area": "A detection area with a confusing name.",
        "protect_trigger_chime": "A chime rings.",
        "protect_update_chime": "A chime that rings quietly, or loudly.",
        "protect_update_light": "A light that stays on or off, or no longer turns on when something moves.",
        "protect_update_viewer": "A screen shows another view, or none.",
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

    assert ordinary == set(ORDINARY_CHANGES.get(server, {})), (
        "Annotate a write destructiveHint=True, or add it to ORDINARY_CHANGES with the worst it can do"
    )
    # The one delete that is not destructive deletes nothing: it explains why it cannot.
    deletes = {tool["name"] for tool in writes if tool["permission_action"] == "delete"}
    assert deletes & ordinary <= {"protect_delete_recording"}


def test_the_relay_lists_the_same_ordinary_changes():
    """The relay goes by its own list, because servers already installed keep the labels they were released with."""
    path = ROOT / "apps/worker/worker/src/ordinary-changes.json"
    ordinary = [
        tool["name"]
        for server in MANIFESTS
        for tool in _tools(server)
        if tool.get("permission_action")
        and tool_effect(tool["annotations"], tool["permission_action"], tool.get("risk")) == "change"
    ]

    assert json.loads(path.read_text()) == sorted(ordinary), f"Update {path.relative_to(ROOT)}"
