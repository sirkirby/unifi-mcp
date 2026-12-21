"""Disabling a device others depend on is refused; enabling never is."""

from __future__ import annotations

import pytest
from unifi_core.network.models.devices import device_disable_refusal

AP = {"mac": "aa:aa:aa:aa:aa:01", "type": "uap", "name": "Leaf AP", "uplink": {"uplink_mac": "bb:bb:bb:bb:bb:01"}}
SWITCH = {
    "mac": "bb:bb:bb:bb:bb:01",
    "type": "usw",
    "name": "Core Switch",
    "uplink": {"uplink_mac": "cc:cc:cc:cc:cc:01"},
}
GATEWAY = {"mac": "cc:cc:cc:cc:cc:01", "type": "udm", "name": "Gateway"}


@pytest.mark.parametrize("device_type", ["ugw", "udm", "uxg", "UDM"])
def test_gateway_types_are_refused(device_type):
    reason = device_disable_refusal({"mac": "cc:cc:cc:cc:cc:02", "type": device_type, "name": "GW"}, [])
    assert reason and "gateway" in reason


def test_a_device_with_a_wan_interface_is_a_gateway():
    reason = device_disable_refusal({"mac": "cc:cc:cc:cc:cc:03", "type": "unknown", "wan1": {"ip": "x"}}, [])
    assert reason and "gateway" in reason


def test_an_uplink_parent_is_refused_and_names_its_dependents():
    reason = device_disable_refusal(SWITCH, [AP, SWITCH, GATEWAY])
    assert reason is not None
    assert "1 device(s) uplink through it" in reason
    assert "Leaf AP" in reason


def test_last_uplink_counts_when_uplink_names_no_parent():
    offline_ap = {"mac": "aa:aa:aa:aa:aa:02", "type": "uap", "uplink": {}, "last_uplink": {"uplink_mac": SWITCH["mac"]}}
    assert device_disable_refusal(SWITCH, [offline_ap]) is not None


def test_uplink_wins_over_last_uplink():
    moved_ap = {
        "mac": "aa:aa:aa:aa:aa:03",
        "type": "uap",
        "uplink": {"uplink_mac": "dd:dd:dd:dd:dd:01"},
        "last_uplink": {"uplink_mac": SWITCH["mac"]},
    }
    assert device_disable_refusal(SWITCH, [moved_ap]) is None


def test_mac_comparison_ignores_case_and_separators():
    ap = {"mac": "aa:aa:aa:aa:aa:04", "type": "uap", "uplink": {"uplink_mac": "BBBBBBBBBB01"}}
    assert device_disable_refusal(SWITCH, [ap]) is not None


def test_a_leaf_device_may_be_disabled():
    assert device_disable_refusal(AP, [AP, SWITCH, GATEWAY]) is None


def test_a_device_is_not_its_own_dependent():
    looped = {**SWITCH, "uplink": {"uplink_mac": SWITCH["mac"]}}
    assert device_disable_refusal(looped, [looped]) is None


def test_many_dependents_are_summarized():
    aps = [
        {"mac": f"aa:aa:aa:aa:ab:{i:02x}", "name": f"AP {i}", "uplink": {"uplink_mac": SWITCH["mac"]}} for i in range(7)
    ]
    reason = device_disable_refusal(SWITCH, aps)
    assert reason and "7 device(s)" in reason and "and 2 more" in reason
