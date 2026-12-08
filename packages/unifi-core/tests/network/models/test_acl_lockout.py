"""A MAC ACL rule that would cut UniFi devices off from each other is refused."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.exceptions import UniFiValidationError
from unifi_core.network.models.acl import acl_lockout_refusal, default_lan_ids, device_macs_on_network

GATEWAY = "aa:bb:cc:00:00:01"
AP = "aa:bb:cc:00:00:02"
CLIENT = "11:22:33:44:55:66"


def _rule(source=(), destination=(), **overrides):
    rule = {
        "action": "BLOCK",
        "enabled": True,
        "mac_acl_network_id": "lan",
        "traffic_source": {"specific_mac_addresses": list(source), "type": "CLIENT_MAC"},
        "traffic_destination": {"specific_mac_addresses": list(destination), "type": "CLIENT_MAC"},
    }
    rule.update(overrides)
    return rule


def test_blocking_everything_to_everything_is_refused():
    reason = acl_lockout_refusal(_rule(), [GATEWAY, AP])
    assert reason and "2 UniFi device(s)" in reason


def test_blocking_an_ap_from_the_gateway_is_refused():
    assert acl_lockout_refusal(_rule([AP], [GATEWAY]), [GATEWAY, AP]) is not None


def test_a_vendor_mask_that_covers_devices_is_refused():
    side = {"specific_mac_addresses": ["aa:bb:cc:99:99:99"], "mac_mask": "ff:ff:ff:00:00:00"}
    rule = {**_rule(), "traffic_source": side}
    assert acl_lockout_refusal(rule, [GATEWAY, AP]) is not None


def test_blocking_a_client_from_everything_passes():
    assert acl_lockout_refusal(_rule([CLIENT]), [GATEWAY, AP]) is None


def test_blocking_everything_from_a_client_passes():
    assert acl_lockout_refusal(_rule(destination=[CLIENT]), [GATEWAY, AP]) is None


@pytest.mark.parametrize("overrides", [{"action": "ALLOW"}, {"enabled": False}])
def test_allow_and_disabled_rules_pass(overrides):
    assert acl_lockout_refusal(_rule(**overrides), [GATEWAY, AP]) is None


def test_no_devices_on_the_network_means_nothing_to_strand():
    assert acl_lockout_refusal(_rule(), []) is None


def test_devices_are_placed_on_their_management_network():
    networks = [{"_id": "lan", "attr_hidden_id": "LAN", "name": "Default"}, {"_id": "iot", "name": "IoT"}]
    devices = [{"mac": GATEWAY}, {"mac": AP, "mgmt_network_id": "mgmt"}]
    defaults = default_lan_ids(networks)
    assert device_macs_on_network(devices, "lan", defaults) == [GATEWAY]
    assert device_macs_on_network(devices, "mgmt", defaults) == [AP]
    assert device_macs_on_network(devices, "iot", defaults) == []


@pytest.fixture
def manager():
    from unifi_core.network.managers.acl_manager import AclManager

    conn = MagicMock()
    conn.site = "default"
    conn.ensure_connected = AsyncMock(return_value=True)
    conn.get_cached = MagicMock(return_value=None)

    async def request(api_request):
        if api_request.path == "/stat/device":
            return [{"mac": GATEWAY}, {"mac": AP}]
        if api_request.path == "/rest/networkconf":
            return [{"_id": "lan", "attr_hidden_id": "LAN"}, {"_id": "iot", "name": "IoT"}]
        raise AssertionError(f"unexpected write {api_request.method} {api_request.path}")

    conn.request = AsyncMock(side_effect=request)
    return AclManager(conn)


@pytest.mark.asyncio
async def test_create_refuses_a_default_deny_on_the_management_lan(manager):
    rule = {**_rule(), "name": "deny all", "acl_index": 1, "type": "MAC"}
    with pytest.raises(UniFiValidationError, match="UniFi device"):
        await manager.create_acl_rule(rule)


@pytest.mark.asyncio
async def test_a_default_deny_on_an_iot_network_is_allowed(manager):
    await manager.check_acl_rule_lockout(_rule(mac_acl_network_id="iot"))
