"""Previews return the same refusals the confirmed writes raise, without writing."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from unifi_core.exceptions import UniFiValidationError


@pytest.mark.asyncio
async def test_firewall_create_preview_refuses_a_management_lockout():
    with patch("unifi_network_mcp.tools.firewall.firewall_manager") as fm:
        fm.check_firewall_policy_lockout = AsyncMock(side_effect=ValueError("Refusing this policy"))
        fm.create_firewall_policy = AsyncMock()
        from unifi_network_mcp.tools.firewall import create_firewall_policy

        result = await create_firewall_policy(
            policy_data={
                "name": "lockout",
                "action": "BLOCK",
                "source": {"zone_id": "z-internal", "matching_target": "ANY"},
                "destination": {"zone_id": "z-gateway", "matching_target": "ANY"},
            },
            confirm=False,
        )

    assert result == {"success": False, "error": "Refusing this policy"}
    fm.create_firewall_policy.assert_not_called()


@pytest.mark.asyncio
async def test_acl_create_preview_refuses_a_device_lockout():
    with patch("unifi_network_mcp.tools.acl.acl_manager") as am:
        am.check_acl_rule_lockout = AsyncMock(side_effect=UniFiValidationError("Refusing this ACL rule"))
        am.create_acl_rule = AsyncMock()
        from unifi_network_mcp.tools.acl import create_acl_rule

        result = await create_acl_rule(name="deny", acl_index=1, action="BLOCK", network_id="lan", confirm=False)

    assert result == {"success": False, "error": "Refusing this ACL rule"}
    am.create_acl_rule.assert_not_called()


@pytest.mark.asyncio
async def test_block_client_preview_refuses_this_servers_own_host():
    with patch("unifi_network_mcp.tools.clients.client_manager") as cm:
        cm.get_client_details = AsyncMock(return_value=SimpleNamespace(raw={"name": "me", "ip": "192.168.1.50"}))
        cm.check_block_client = AsyncMock(side_effect=UniFiValidationError("Refusing to block this client"))
        cm.block_client = AsyncMock()
        from unifi_network_mcp.tools.clients import block_client

        result = await block_client("aa:bb:cc:dd:ee:ff", confirm=False)

    assert result == {"success": False, "error": "Refusing to block this client"}
    cm.block_client.assert_not_called()


@pytest.mark.asyncio
async def test_static_route_preview_refuses_a_destination_inside_a_local_network():
    with patch("unifi_network_mcp.tools.routing.routing_manager") as rm:
        rm.check_route_destination = AsyncMock(side_effect=UniFiValidationError("Refusing this static route"))
        rm.create_route = AsyncMock()
        rm._connection = MagicMock(site="default")
        from unifi_network_mcp.tools.routing import create_route

        result = await create_route(name="steal", network="192.168.1.0/24", nexthop="10.0.0.2", confirm=False)

    assert result == {"success": False, "error": "Refusing this static route"}
    rm.create_route.assert_not_called()


# --- reachability-class tools: the preview carries the block, or the refusal ---------

BLOCK = {"target": "t", "operator_path": "unknown", "recovery": "r"}


@pytest.mark.asyncio
async def test_network_previews_carry_the_reachability_block_or_refuse():
    from unifi_core.network.reachability import ReachabilityRefusal

    current = {"_id": "lan", "name": "Default", "purpose": "corporate"}
    with patch("unifi_network_mcp.tools.network.network_manager") as nm:
        nm.get_network_details = AsyncMock(return_value=current)
        nm.assess_network_change = AsyncMock(return_value=BLOCK)
        from unifi_network_mcp.tools.network import delete_network, update_network

        preview = await update_network(network_id="lan", update_data={"name": "Main"}, confirm=False)
        nm.assess_network_change = AsyncMock(side_effect=ReachabilityRefusal("Refusing to delete network"))
        refused = await delete_network(network_id="lan", confirm=False)

    assert preview["reachability"] == BLOCK
    assert refused == {"success": False, "error": "Refusing to delete network"}


@pytest.mark.asyncio
async def test_switch_port_previews_carry_the_block_or_refuse():
    from unifi_core.network.reachability import ReachabilityRefusal

    plan = {"current": [], "merged": [{"port_idx": 3}], "changed_ports": [], "added_ports": [3]}
    plan.update({"removed_ports": [], "kept_ports": [], "reachability": BLOCK})
    switch = "aa:bb:cc:dd:ee:01"
    with patch("unifi_network_mcp.tools.switch.switch_manager") as sm:
        sm.plan_port_overrides = AsyncMock(return_value=plan)
        from unifi_network_mcp.tools.switch import delete_port_profile, set_switch_port_profile

        preview = await set_switch_port_profile(
            mac_address=switch, port_overrides=[{"port_idx": 3, "portconf_id": "p"}], confirm=False
        )
        sm.plan_port_overrides = AsyncMock(side_effect=ReachabilityRefusal("Refusing this port change"))
        refused = await set_switch_port_profile(
            mac_address=switch, port_overrides=[{"port_idx": 1, "portconf_id": "p"}], confirm=False
        )
        sm.assess_port_profile_change = AsyncMock(side_effect=ReachabilityRefusal("Refusing deleting"))
        refused_delete = await delete_port_profile(profile_id="p", confirm=False)

    assert preview["preview"]["will_create"]["reachability"] == BLOCK
    assert refused == {"success": False, "error": "Refusing this port change"}
    assert refused_delete == {"success": False, "error": "Refusing deleting"}


@pytest.mark.asyncio
async def test_outlet_preview_carries_the_block():
    pdu = {"name": "Rack PDU", "outlets": [{"index": 2, "name": "Modem", "has_relay": True, "relay_state": True}]}
    with patch("unifi_network_mcp.tools.devices.device_manager") as dm:
        dm.get_pdu_outlets = AsyncMock(return_value=pdu)
        dm.assess_outlet_state = AsyncMock(return_value=BLOCK)
        from unifi_network_mcp.tools.devices import set_outlet_state

        preview = await set_outlet_state(
            mac_address="aa:bb:cc:dd:ee:02", outlet_index=2, relay_state=False, confirm=False
        )

    assert preview["reachability"] == BLOCK
    dm.assess_outlet_state.assert_awaited_once_with("aa:bb:cc:dd:ee:02", 2, False)


_ZONE_READ_URL = "https://controller-host-sentinel.example:443/proxy/network/v2/api/site/default/firewall/zone-matrix"
_LOCKOUT_POLICY = {
    "name": "lockout",
    "action": "BLOCK",
    "source": {"zone_id": "z-internal", "matching_target": "ANY"},
    "destination": {"zone_id": "z-gateway", "matching_target": "ANY"},
}


def _manager_whose_zone_read_fails():
    """The real core lockout check over a zone read that fails with a URL-quoting controller error."""
    from aiounifi.errors import RequestError

    from unifi_core.network.managers.firewall_manager import FirewallManager

    manager = FirewallManager(MagicMock())
    manager.get_firewall_zones = AsyncMock(
        side_effect=RequestError(f"Call {_ZONE_READ_URL} received 502 Bad Gateway: session=abc123")
    )
    manager.create_firewall_policy = AsyncMock()
    manager.update_firewall_policy = AsyncMock()
    return manager


def _assert_zone_read_refusal(result, caplog):
    import logging

    assert result["success"] is False
    assert "reading the firewall zones failed (RequestError, HTTP 502)" in result["error"]
    assert "Nothing was changed" in result["error"]
    for leaked in ("controller-host-sentinel", "abc123", "zone-matrix"):
        assert leaked not in result["error"]
        assert leaked not in caplog.text
    assert any(r.levelno >= logging.ERROR for r in caplog.records)
    assert all(r.exc_info is None for r in caplog.records)


@pytest.mark.asyncio
async def test_firewall_create_preview_reports_a_failed_zone_read(caplog):
    import logging

    manager = _manager_whose_zone_read_fails()
    with patch("unifi_network_mcp.tools.firewall.firewall_manager", manager):
        from unifi_network_mcp.tools.firewall import create_firewall_policy

        with caplog.at_level(logging.DEBUG):
            result = await create_firewall_policy(policy_data=dict(_LOCKOUT_POLICY), confirm=False)

    _assert_zone_read_refusal(result, caplog)
    manager.create_firewall_policy.assert_not_called()


@pytest.mark.asyncio
async def test_firewall_update_preview_reports_a_failed_zone_read(caplog):
    import logging

    manager = _manager_whose_zone_read_fails()
    current = {
        "_id": "p1",
        "name": "existing",
        "action": "ALLOW",
        "enabled": True,
        **{k: v for k, v in _LOCKOUT_POLICY.items() if k in ("source", "destination")},
    }
    with (
        patch("unifi_network_mcp.tools.firewall.firewall_manager", manager),
        patch("unifi_network_mcp.tools.firewall._read_policy", AsyncMock(return_value=current)),
    ):
        from unifi_network_mcp.tools.firewall import update_firewall_policy

        with caplog.at_level(logging.DEBUG):
            result = await update_firewall_policy(policy_id="p1", update_data={"action": "BLOCK"}, confirm=False)

    _assert_zone_read_refusal(result, caplog)
    manager.update_firewall_policy.assert_not_called()
