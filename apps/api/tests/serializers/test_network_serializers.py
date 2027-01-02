"""Network serializer unit tests — one fixture per resource."""

import pytest
from unifi_api.serializers._registry import (
    discover_serializers,
    serializer_registry_singleton,
)


def _registry():
    """Trigger discovery once for the test module."""
    discover_serializers(manifest_tool_names=set())  # validate_manifest can be no-op for tests
    return serializer_registry_singleton()


def test_client_serializer_shape() -> None:
    """Phase 6 PR2 Task 19 — projection moved to a Strawberry type. Same dict
    shape contract as the old serializer; verified via Type.to_dict()."""
    from unifi_api.graphql.types.network.client import Client

    sample_raw = {
        "mac": "aa:bb:cc:dd:ee:ff",
        "last_ip": "10.0.0.5",
        "hostname": "laptop",
        "is_wired": False,
        "is_guest": False,
        "is_online": True,
        "last_seen": 1700000000,
        "first_seen": 1600000000,
    }

    class FakeClient:
        raw = sample_raw

    out = Client.from_manager_output(FakeClient()).to_dict()
    assert out["mac"] == "aa:bb:cc:dd:ee:ff"
    assert out["ip"] == "10.0.0.5"
    assert out["hostname"] == "laptop"
    assert out["is_wired"] is False
    assert out["status"] == "online"


@pytest.mark.parametrize("current,expected", [("192.0.2.20", "192.0.2.20"), (None, "192.0.2.10")])
def test_client_and_lookup_prefer_the_current_address(current, expected):
    from unifi_api.graphql.types.network.client import Client, ClientLookup

    raw = {"last_ip": "192.0.2.10", "ip": current}
    assert Client.from_manager_output(raw).to_dict()["ip"] == expected
    assert ClientLookup.from_manager_output(raw).to_dict()["ip"] == expected


def test_device_serializer_shape() -> None:
    """Phase 6 PR2 Task 20 — projection moved to a Strawberry type. Same dict
    shape contract as the old serializer; verified via Type.to_dict()."""
    from unifi_api.graphql.types.network.device import Device

    sample_raw = {
        "mac": "11:22:33:44:55:66",
        "name": "AP1",
        "model": "U6-Pro",
        "type": "uap",
        "version": "6.5.59",
        "uptime": 3600,
        "state": 1,
    }

    class FakeDevice:
        raw = sample_raw

    out = Device.from_manager_output(FakeDevice()).to_dict()
    assert out["mac"] == "11:22:33:44:55:66"
    assert out["name"] == "AP1"
    assert out["model"] == "U6-Pro"
    assert out["state"] == "connected"


def test_network_serializer_shape() -> None:
    """Phase 6 PR2 Task 21 — projection moved to a Strawberry type. Same dict
    shape contract as the old serializer; verified via Type.to_dict()."""
    from unifi_api.graphql.types.network.network import Network

    class FakeNetwork:
        raw = {
            "_id": "net1",
            "name": "Default",
            "purpose": "corporate",
            "enabled": True,
        }

    out = Network.from_manager_output(FakeNetwork()).to_dict()
    assert out["id"] == "net1"
    assert out["name"] == "Default"
    assert out["purpose"] == "corporate"
    assert out["enabled"] is True


def test_network_serializer_wan_dns_fields() -> None:
    """WAN DNS fields round-trip through the Strawberry from_manager_output -> to_dict.
    Guards against a typo in any raw.get() key (which would silently null the
    GraphQL/REST field; cross-layer symmetry checks the field name, not the .get() key)."""
    from unifi_api.graphql.types.network.network import Network

    class FakeNetwork:
        raw = {
            "_id": "wan2",
            "name": "Xfinity",
            "purpose": "wan",
            "enabled": True,
            "ipv6_enabled": True,
            "wan_type_v6": "disabled",
            "ipv6_setting_preference": "manual",
            "ipv6_wan_delegation_type": "none",
            "wan_dhcpv6_pd_size": 64,
            "wan_dhcpv6_pd_size_auto": False,
            "wan_dns1": "1.1.1.1",
            "wan_dns2": "8.8.8.8",
            "wan_ipv6_dns_preference": "auto",
            "wan_ipv6_dns1": "2001:4860:4860::8888",
            "wan_ipv6_dns2": "2001:4860:4860::8844",
        }

    out = Network.from_manager_output(FakeNetwork()).to_dict()
    assert out["ipv6_enabled"] is True
    assert out["wan_type_v6"] == "disabled"
    assert out["ipv6_setting_preference"] == "manual"
    assert out["ipv6_wan_delegation_type"] == "none"
    assert out["wan_dhcpv6_pd_size"] == 64
    assert out["wan_dhcpv6_pd_size_auto"] is False
    assert out["wan_dns1"] == "1.1.1.1"
    assert out["wan_dns2"] == "8.8.8.8"
    assert out["wan_ipv6_dns_preference"] == "auto"
    assert out["wan_ipv6_dns1"] == "2001:4860:4860::8888"
    assert out["wan_ipv6_dns2"] == "2001:4860:4860::8844"


def test_network_serializer_firewall_zone_and_wan_monitor_fields() -> None:
    from unifi_api.graphql.types.network.network import Network

    raw = {
        "_id": "wan1",
        "name": "WAN",
        "purpose": "wan",
        "enabled": True,
        "firewall_zone_id": "zone-v2-1",
        "wan_sla": "sla-1",
        "report_wan_event": False,
    }

    out = Network.from_manager_output(raw).to_dict()
    assert out["firewall_zone_id"] == "zone-v2-1"
    assert out["wan_sla"] == "sla-1"
    assert out["report_wan_event"] is False


def test_firewall_rule_serializer_shape() -> None:
    """Phase 6 PR2 Task 22 — projection moved to a Strawberry type. Same dict
    shape contract as the old serializer; verified via Type.to_dict()."""
    from unifi_api.graphql.types.network.firewall import FirewallRule

    class FakeRule:
        raw = {
            "_id": "rule1",
            "name": "Block IoT",
            "action": "BLOCK",
            "enabled": True,
            "predefined": False,
        }

    out = FirewallRule.from_manager_output(FakeRule()).to_dict()
    assert out["id"] == "rule1"
    assert out["name"] == "Block IoT"
    assert out["action"] == "BLOCK"


def test_wlan_serializer_shape() -> None:
    """Phase 6 PR2 Task 21 — projection moved to a Strawberry type. Same dict
    shape contract as the old serializer; verified via Type.to_dict()."""
    from unifi_api.graphql.types.network.wlan import Wlan

    class FakeWlan:
        raw = {
            "_id": "wlan1",
            "name": "MyWiFi",
            "enabled": True,
            "security": "wpapsk",
        }

    out = Wlan.from_manager_output(FakeWlan()).to_dict()
    assert out["id"] == "wlan1"
    assert out["name"] == "MyWiFi"
    assert out["security"] == "wpapsk"
    assert out["enabled"] is True


def test_wlan_projection_redacts_passphrase() -> None:
    from unifi_api.graphql.types.network.wlan import Wlan
    from unifi_core.redaction import REDACTED

    out = Wlan.from_manager_output(
        {"_id": "wlan1", "name": "MyWiFi", "enabled": True, "x_passphrase": "wifi-secret"}
    ).to_dict()

    assert out["x_passphrase"] == REDACTED


@pytest.mark.parametrize("setting_preference", ["auto", "manual"])
def test_wlan_projection_maps_setting_preference(setting_preference: str) -> None:
    from unifi_api.graphql.types.network.wlan import Wlan

    out = Wlan.from_manager_output(
        {
            "_id": "wlan1",
            "name": "MyWiFi",
            "enabled": True,
            "setting_preference": setting_preference,
        }
    ).to_dict()

    assert out["setting_preference"] == setting_preference


def test_wlan_projection_maps_roaming_fields() -> None:
    """802.11k + per-band roaming assistant must survive the controller -> Strawberry
    projection. The cross-layer symmetry test only proves the attributes exist; it would
    not catch from_manager_output forgetting to read one out of the raw dict."""
    from unifi_api.graphql.types.network.wlan import Wlan

    out = Wlan.from_manager_output(
        {
            "_id": "wlan1",
            "name": "MyWiFi",
            "enabled": True,
            # False and the negative RSSIs are deliberate: they catch a truthiness
            # filter or a `or None` that would pass with True/positive values.
            "rrm_enabled": False,
            "roaming_assistant_na_enabled": True,
            "roaming_assistant_na_rssi": -77,
            "roaming_assistant_6e_enabled": True,
            "roaming_assistant_6e_rssi": -88,
        }
    ).to_dict()

    assert out["rrm_enabled"] is False, "rrm_enabled=False must not be dropped"
    assert out["roaming_assistant_na_enabled"] is True
    assert out["roaming_assistant_na_rssi"] == -77
    assert out["roaming_assistant_6e_enabled"] is True
    assert out["roaming_assistant_6e_rssi"] == -88
