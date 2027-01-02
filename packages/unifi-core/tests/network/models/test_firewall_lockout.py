"""A firewall policy that would cut off device management is refused."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.network.models.firewall import firewall_lockout_refusal

ZONES = [
    {"_id": "z-internal", "name": "Internal", "zone_key": "internal"},
    {"_id": "z-gateway", "name": "Gateway", "zone_key": "gateway"},
    {"_id": "z-external", "name": "External", "zone_key": "external"},
    {"_id": "z-vpn", "name": "Vpn", "zone_key": "vpn"},
]


def _policy(**overrides):
    policy = {
        "action": "BLOCK",
        "enabled": True,
        "protocol": "all",
        "ip_version": "BOTH",
        "source": {"zone_id": "z-internal", "matching_target": "ANY", "port_matching_type": "ANY"},
        "destination": {"zone_id": "z-gateway", "matching_target": "ANY", "port_matching_type": "ANY"},
    }
    for key, value in overrides.items():
        if key in ("source", "destination"):
            policy[key] = {**policy[key], **value}
        else:
            policy[key] = value
    return policy


def test_blocking_internal_to_gateway_on_any_port_is_refused():
    reason = firewall_lockout_refusal(_policy(), ZONES)
    assert reason and "management ports" in reason


@pytest.mark.parametrize("port", ["443", "22", "8080", "80,443", "1-1024", "8000-9000"])
def test_a_port_list_that_covers_a_management_port_is_refused(port):
    policy = _policy(destination={"port_matching_type": "SPECIFIC", "port": port})
    assert firewall_lockout_refusal(policy, ZONES) is not None


@pytest.mark.parametrize("port", ["53", "80,8443", "1000-2000"])
def test_other_ports_pass(port):
    policy = _policy(destination={"port_matching_type": "SPECIFIC", "port": port})
    assert firewall_lockout_refusal(policy, ZONES) is None


@pytest.mark.parametrize("port", ["53", "53,67-68", "22,443", "1-1024", ""])
def test_an_inverted_port_list_that_leaves_out_a_management_port_is_refused(port):
    policy = _policy(destination={"port_matching_type": "SPECIFIC", "port": port, "match_opposite_ports": True})
    assert firewall_lockout_refusal(policy, ZONES) is not None


@pytest.mark.parametrize("port", ["22,443,8080", "1-1024,8080", "1-65535"])
def test_an_inverted_port_list_that_covers_every_management_port_passes(port):
    policy = _policy(destination={"port_matching_type": "SPECIFIC", "port": port, "match_opposite_ports": True})
    assert firewall_lockout_refusal(policy, ZONES) is None


@pytest.mark.parametrize("protocol", ["udp", "icmp", "all"])
def test_an_inverted_protocol_that_still_matches_tcp_is_refused(protocol):
    policy = _policy(protocol=protocol, match_opposite_protocol=True)
    assert firewall_lockout_refusal(policy, ZONES) is not None


@pytest.mark.parametrize("protocol", ["tcp", "tcp_udp"])
def test_an_inverted_protocol_that_leaves_tcp_out_passes(protocol):
    policy = _policy(protocol=protocol, match_opposite_protocol=True)
    assert firewall_lockout_refusal(policy, ZONES) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"protocol": "tcp", "match_opposite_protocol": "false"},
        {
            "destination": {
                "port_matching_type": "SPECIFIC",
                "port": "22,443,8080",
                "match_opposite_ports": "false",
            }
        },
    ],
)
def test_a_flag_that_is_not_a_boolean_does_not_invert_the_match(overrides):
    assert firewall_lockout_refusal(_policy(**overrides), ZONES) is not None


def test_reject_and_the_vpn_zone_count_too():
    assert firewall_lockout_refusal(_policy(action="REJECT", source={"zone_id": "z-vpn"}), ZONES) is not None


@pytest.mark.parametrize(
    "overrides",
    [
        {"action": "ALLOW"},
        {"enabled": False},
        {"protocol": "udp"},
        {"protocol": "icmp"},
        {"ip_version": "IPV6"},
        {"source": {"zone_id": "z-external"}},
        {"destination": {"zone_id": "z-internal"}},
        {"source": {"matching_target": "IP"}},
        {"source": {"matching_target": "CLIENT"}},
        {"destination": {"matching_target": "IP"}},
        {"source": {"port_matching_type": "SPECIFIC", "port": "1234"}},
        {"destination": {"port_matching_type": "OBJECT", "port_group_id": "g1"}},
        {"destination": {"port_matching_type": "OBJECT", "port_group_id": "g1", "match_opposite_ports": True}},
    ],
)
def test_narrower_or_harmless_policies_pass(overrides):
    assert firewall_lockout_refusal(_policy(**overrides), ZONES) is None


def test_zones_match_by_name_when_there_is_no_zone_key():
    zones = [{"_id": "a", "name": "Internal"}, {"_id": "b", "name": "Gateway"}]
    policy = _policy(source={"zone_id": "a"}, destination={"zone_id": "b"})
    assert firewall_lockout_refusal(policy, zones) is not None


def test_a_custom_zone_named_gateway_is_not_the_gateway_zone():
    zones = [*ZONES, {"_id": "z-custom", "name": "Gateway", "zone_key": ""}]
    assert firewall_lockout_refusal(_policy(destination={"zone_id": "z-custom"}), zones) is None


def test_missing_fields_default_to_matching_everything():
    policy = {"action": "BLOCK", "source": {"zone_id": "z-internal"}, "destination": {"zone_id": "z-gateway"}}
    assert firewall_lockout_refusal(policy, ZONES) is not None


@pytest.fixture
def manager():
    from unifi_core.network.managers.firewall_manager import FirewallManager

    conn = MagicMock()
    conn.site = "default"
    conn.ensure_connected = AsyncMock(return_value=True)
    conn.request = AsyncMock()
    conn.get_cached = MagicMock(return_value=None)
    mgr = FirewallManager(conn)
    mgr.get_firewall_zones = AsyncMock(return_value=ZONES)
    return mgr


@pytest.mark.asyncio
async def test_create_refuses_before_any_write(manager):
    with pytest.raises(ValueError, match="management ports"):
        await manager.create_firewall_policy({**_policy(), "name": "lockout"})
    manager._connection.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_inverting_a_port_match_through_update_is_refused(manager):
    dns_only = {"port_matching_type": "SPECIFIC", "port": "53", "match_opposite_ports": False}
    current = {**_policy(protocol="tcp_udp", destination=dns_only), "_id": "p1", "name": "dns"}
    with pytest.raises(ValueError, match="management ports"):
        await manager.update_firewall_policy("p1", {"destination": {"match_opposite_ports": True}}, current=current)
    manager._connection.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_enabling_a_lockout_policy_through_update_is_refused(manager):
    current = {**_policy(enabled=False), "_id": "p1", "name": "dormant"}
    with pytest.raises(ValueError, match="management ports"):
        await manager.update_firewall_policy("p1", {"enabled": True}, current=current)
    manager._connection.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_allow_policy_does_not_read_zones(manager):
    await manager.check_firewall_policy_lockout(_policy(action="ALLOW"))
    manager.get_firewall_zones.assert_not_awaited()
