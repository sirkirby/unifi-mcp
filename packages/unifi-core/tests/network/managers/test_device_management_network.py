"""Device management-network previews and verified writes with synthetic data."""

import copy
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiounifi.errors import ResponseError
from pydantic import ValidationError
from unifi_core.exceptions import UniFiMalformedResponseError, UniFiValidationError
from unifi_core.network.managers.device_manager import DeviceManager
from unifi_core.network.models._actions import SetDeviceManagementNetworkInput
from unifi_core.network.models.devices import management_network_change, management_uplink_check

MAC = "aa:bb:cc:00:00:01"
DEFAULT = {
    "_id": "default",
    "name": "Default",
    "purpose": "corporate",
    "enabled": True,
    "dhcpd_enabled": True,
    "attr_hidden_id": "LAN",
}
MANAGEMENT = {
    "_id": "management",
    "name": "Management",
    "purpose": "corporate",
    "enabled": True,
    "dhcpd_enabled": True,
}
NETWORKS = [DEFAULT, MANAGEMENT]
_UNSET = object()


def raw_device(**overrides):
    raw = {
        "_id": "device-1",
        "mac": MAC,
        "name": "Hall AP",
        "model": "U7PRO",
        "type": "uap",
        "adopted": True,
        "config_network": {"type": "dhcp"},
        "mgmt_network_id": "default",
    }
    raw.update(copy.deepcopy(overrides))
    return raw


def manager_with(raw, network_response=_UNSET):
    connection = MagicMock()
    connection.ensure_session_connected = AsyncMock(return_value=True)
    response = NETWORKS if network_response is _UNSET else network_response
    connection.request = AsyncMock(return_value=copy.deepcopy(response))
    connection._invalidate_cache = MagicMock()
    manager = DeviceManager(connection)
    manager.get_device_details = AsyncMock(return_value=MagicMock(mac=MAC, raw=raw))
    return manager, connection


def test_input_validates_mac_and_network_id():
    value = SetDeviceManagementNetworkInput(device_mac=MAC, network_id=" management ")
    assert value.network_id == "management"
    assert value.external_dhcp_ack is False
    with pytest.raises(ValidationError):
        SetDeviceManagementNetworkInput(device_mac="hall-ap", network_id="management")
    with pytest.raises(ValidationError):
        SetDeviceManagementNetworkInput(device_mac=MAC, network_id=" ")


def test_model_describes_current_and_target_networks():
    change = management_network_change(raw_device(), NETWORKS, "management")

    assert change == {
        "current": {"mgmt_network_id": "default", "name": "Default"},
        "requested": {"mgmt_network_id": "management", "name": "Management"},
        "unchanged": False,
    }


def test_model_detects_noop():
    change = management_network_change(raw_device(mgmt_network_id="management"), NETWORKS, "management")
    assert change["unchanged"] is True


@pytest.mark.parametrize(
    "raw, network_id, target_override, message",
    [
        (raw_device(type="udm"), "management", {}, "gateway"),
        (raw_device(type="usp"), "management", {}, "access points and switches"),
        (raw_device(adopted=False), "management", {}, "adopted"),
        (raw_device(config_network={"type": "static"}), "management", {}, "DHCP"),
        (raw_device(), "missing", {}, "not found"),
        (raw_device(), "management", {"enabled": False}, "disabled"),
        (raw_device(), "management", {"dhcpd_enabled": False}, "DHCP enabled"),
        (raw_device(), "management", {"purpose": "guest"}, "corporate or VLAN-only"),
    ],
)
def test_model_rejects_unsafe_targets(raw, network_id, target_override, message):
    networks = copy.deepcopy(NETWORKS)
    networks[1].update(target_override)
    with pytest.raises(ValueError, match=message):
        management_network_change(raw, networks, network_id)


async def test_preview_reads_but_does_not_write():
    manager, connection = manager_with(raw_device())

    preview = await manager.preview_device_management_network(MAC, "management")

    assert preview["current"]["name"] == "Default"
    assert preview["requested"] == {"mgmt_network_id": "management", "name": "Management"}
    request = connection.request.await_args.args[0]
    assert (request.method, request.path) == ("get", "/rest/networkconf")
    assert connection.request.await_count == 1
    assert preview["can_confirm"] is True
    assert preview["uplink_check"]["status"] == "unknown"
    assert "no uplink" in preview["warnings"][0]


async def test_preview_requires_a_session_before_reading_device_state():
    manager, connection = manager_with(raw_device())
    connection.ensure_session_connected.return_value = False

    with pytest.raises(UniFiValidationError, match="session authentication"):
        await manager.preview_device_management_network(MAC, "management")
    manager.get_device_details.assert_not_awaited()
    connection.request.assert_not_awaited()


@pytest.mark.parametrize("response", [None, {}, [None]])
async def test_preview_rejects_malformed_network_inventory(response):
    manager, _ = manager_with(raw_device(), network_response=response)
    with pytest.raises(UniFiMalformedResponseError, match="invalid network list"):
        await manager.preview_device_management_network(MAC, "management")


async def test_set_writes_only_management_network_and_verifies_readback():
    before = raw_device()
    after = raw_device(mgmt_network_id="management")
    manager, connection = manager_with(before)
    connection.request.side_effect = [copy.deepcopy(NETWORKS), {}]
    manager.get_device_details.side_effect = [MagicMock(mac=MAC, raw=before), MagicMock(mac=MAC, raw=after)]

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is True
    assert result.mutation_applied is True
    assert result.persisted_fields == ("mgmt_network_id",)
    assert result.resource == {"mgmt_network_id": "management", "name": "Management"}
    assert result.metadata == {"verification_scope": "controller_saved_setting", "reachability": "not_verified"}
    put = connection.request.await_args_list[1].args[0]
    assert (put.method, put.path) == ("put", "/rest/device/device-1")
    assert put.data == {"mgmt_network_id": "management"}
    connection._invalidate_cache.assert_called_once()


async def test_set_noop_sends_no_write():
    manager, connection = manager_with(raw_device(mgmt_network_id="management"))

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is True
    assert result.mutation_applied is False
    assert connection.request.await_count == 1
    assert connection.request.await_args.args[0].method == "get"


async def test_controller_rejection_is_not_an_uncertain_write():
    manager, connection = manager_with(raw_device())
    connection.request.side_effect = [
        copy.deepcopy(NETWORKS),
        ResponseError("Call https://controller.invalid received 400"),
    ]

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is False
    assert "rejected" in result.error


async def test_readback_failure_is_unknown_and_does_not_log_controller_text(caplog):
    manager, connection = manager_with(raw_device())
    connection.request.side_effect = [copy.deepcopy(NETWORKS), {}]
    manager.get_device_details.side_effect = [
        MagicMock(mac=MAC, raw=raw_device()),
        RuntimeError("sensitive-controller-detail"),
    ]

    with caplog.at_level(logging.ERROR):
        result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is None
    assert "readback failed" in result.error
    assert "sensitive-controller-detail" not in caplog.text


async def test_readback_mismatch_reports_dropped_field():
    manager, connection = manager_with(raw_device())
    connection.request.side_effect = [copy.deepcopy(NETWORKS), {}]
    manager.get_device_details.side_effect = [
        MagicMock(mac=MAC, raw=raw_device()),
        MagicMock(mac=MAC, raw=raw_device()),
    ]

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is True
    assert result.dropped_fields == ("mgmt_network_id",)


def test_missing_management_network_means_default_and_noops():
    raw = raw_device()
    del raw["mgmt_network_id"]

    change = management_network_change(raw, NETWORKS, "default")

    assert change["unchanged"] is True
    assert change["current"] == {"mgmt_network_id": "default", "name": "Default"}


def test_vlan_only_target_requires_external_dhcp_acknowledgment():
    networks = copy.deepcopy(NETWORKS)
    networks[1]["purpose"] = "vlan-only"
    with pytest.raises(ValueError, match="external DHCP"):
        management_network_change(raw_device(), networks, "management")

    change = management_network_change(raw_device(), networks, "management", external_dhcp_ack=True)
    assert change["unchanged"] is False


def test_mesh_uplink_returns_an_explicit_warning():
    check = management_uplink_check(
        raw_device(last_uplink={"type": "wireless"}),
        None,
        MANAGEMENT,
    )
    assert check["status"] == "unknown"
    assert "mesh or non-wired" in check["warning"]


async def test_preview_returns_a_verified_switch_uplink():
    raw = raw_device(last_uplink={"type": "wire", "uplink_mac": "aa:bb:cc:00:00:02", "uplink_remote_port": 1})
    manager, _ = manager_with(raw)
    manager.get_device_details.side_effect = [
        MagicMock(mac=MAC, raw=raw),
        MagicMock(raw={"port_table": [{"port_idx": 1, "forward": "all"}]}),
    ]

    preview = await manager.preview_device_management_network(MAC, "management")

    assert preview["can_confirm"] is True
    assert preview["uplink_check"]["status"] == "verified"
    assert preview["uplink_check"]["port_idx"] == 1
    assert preview["warnings"] == []


async def test_blocked_uplink_is_reported_and_never_written():
    raw = raw_device(last_uplink={"type": "wire", "uplink_mac": "aa:bb:cc:00:00:02", "uplink_remote_port": 1})
    manager, connection = manager_with(raw)
    manager.get_device_details.side_effect = [
        MagicMock(mac=MAC, raw=raw),
        MagicMock(raw={"port_table": [{"port_idx": 1, "forward": "native", "native_networkconf_id": "default"}]}),
    ]

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is False
    assert "does not carry" in result.error
    assert connection.request.await_count == 1
    assert connection.request.await_args.args[0].method == "get"


async def test_confirm_preserves_specific_validation_refusal():
    manager, connection = manager_with(raw_device(), network_response=[DEFAULT, {**MANAGEMENT, "enabled": False}])

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is False
    assert result.error == "The target management network is disabled."
    assert connection.request.await_count == 1


async def test_external_dhcp_acknowledgment_is_in_preview_warnings():
    manager, _ = manager_with(raw_device(), network_response=[DEFAULT, {**MANAGEMENT, "purpose": "vlan-only"}])

    preview = await manager.preview_device_management_network(MAC, "management", external_dhcp_ack=True)

    assert any("External DHCP" in warning for warning in preview["warnings"])
    assert preview["can_confirm"] is True


async def test_set_default_readback_accepts_omitted_management_id():
    before = raw_device(mgmt_network_id="management")
    after = raw_device()
    del after["mgmt_network_id"]
    manager, connection = manager_with(before)
    connection.request.side_effect = [copy.deepcopy(NETWORKS), {}]
    manager.get_device_details.side_effect = [
        MagicMock(mac=MAC, raw=before),
        MagicMock(mac=MAC, raw=after),
    ]

    result = await manager.set_device_management_network(MAC, "default")

    assert result.success is True
    assert result.mutation_applied is True
    assert result.persisted_fields == ("mgmt_network_id",)
    assert result.resource == {"mgmt_network_id": "default", "name": "Default"}
    put = connection.request.await_args_list[1].args[0]
    assert put.data == {"mgmt_network_id": "default"}


def test_custom_uplink_carries_native_target():
    upstream = {
        "port_table": [
            {
                "port_idx": 1,
                "tagged_vlan_mgmt": "custom",
                "native_networkconf_id": "default",
                "tagged_networkconf_ids": ["management"],
            }
        ]
    }

    check = management_uplink_check(
        raw_device(uplink={"type": "wire", "uplink_remote_port": 1}),
        upstream,
        DEFAULT,
    )

    assert check["status"] == "verified"
    assert "native" in check["detail"]


@pytest.mark.parametrize(
    ("tagged_networkconf_ids", "expected"),
    [([], "blocked"), (None, "unknown"), (["management"], "verified")],
)
def test_custom_uplink_requires_explicit_tagged_membership(tagged_networkconf_ids, expected):
    upstream = {
        "port_table": [
            {
                "port_idx": 1,
                "tagged_vlan_mgmt": "custom",
                "native_networkconf_id": "default",
                "tagged_networkconf_ids": tagged_networkconf_ids,
            }
        ]
    }

    check = management_uplink_check(
        raw_device(uplink={"type": "wire", "uplink_remote_port": 1}),
        upstream,
        MANAGEMENT,
    )

    assert check["status"] == expected


async def test_current_uplink_wins_over_last_uplink():
    current_mac = "aa:bb:cc:00:00:03"
    raw = raw_device(
        uplink={"type": "wire", "uplink_mac": current_mac, "uplink_remote_port": 2},
        last_uplink={"type": "wire", "uplink_mac": "aa:bb:cc:00:00:02", "uplink_remote_port": 1},
    )
    manager, _ = manager_with(raw)
    manager.get_device_details.side_effect = [
        MagicMock(mac=MAC, raw=raw),
        MagicMock(
            raw={
                "port_table": [
                    {"port_idx": 1, "forward": "native", "native_networkconf_id": "default"},
                    {"port_idx": 2, "forward": "all"},
                ]
            }
        ),
    ]

    preview = await manager.preview_device_management_network(MAC, "management")

    assert manager.get_device_details.await_args_list[1].args[0] == current_mac
    assert preview["uplink_check"]["status"] == "verified"
    assert preview["uplink_check"]["port_idx"] == 2


def test_dhcp_relay_refusal_is_explicit():
    relay = {**MANAGEMENT, "dhcpd_enabled": False, "dhcp_relay_enabled": True}

    with pytest.raises(ValueError, match="DHCP relay.*not supported"):
        management_network_change(raw_device(), [DEFAULT, relay], "management", external_dhcp_ack=True)


async def test_vlan_only_noop_does_not_require_acknowledgment():
    networks = [DEFAULT, {**MANAGEMENT, "purpose": "vlan-only"}]
    manager, connection = manager_with(raw_device(mgmt_network_id="management"), network_response=networks)

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is True
    assert result.mutation_applied is False
    assert connection.request.await_count == 1
    assert connection.request.await_args.args[0].method == "get"
