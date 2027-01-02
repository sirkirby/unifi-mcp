"""Device management-network previews and verified writes with synthetic data."""

import copy
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
import unifi_core.network.managers.device_manager as device_manager_module
from aiounifi.errors import Forbidden, ResponseError
from pydantic import ValidationError
from unifi_core.exceptions import UniFiMalformedResponseError, UniFiNotFoundError, UniFiValidationError
from unifi_core.network.managers.device_manager import DeviceManager
from unifi_core.network.models._actions import SetDeviceManagementNetworkInput
from unifi_core.network.models.devices import management_network_change
from unifi_core.network.reachability import ReachabilityRefusal, Topology, assess_management_network

MAC = "aa:bb:cc:00:00:01"
PARENT_MAC = "aa:bb:cc:00:00:02"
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
CHANGE_READ_PATHS = ["/rest/networkconf", "/stat/device", "/stat/sta", "/rest/portconf"]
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


def manager_with(
    raw,
    network_response=_UNSET,
    *,
    devices=None,
    clients=None,
    profiles=None,
    readback_raw=_UNSET,
    put_response=None,
    expected_put_path="/rest/device/device-1",
):
    """Route a cached read-back row and fresh topology through synthetic controller responses."""
    connection = MagicMock()
    connection.host = None
    connection.port = 443
    connection.ensure_session_connected = AsyncMock(return_value=True)
    response = NETWORKS if network_response is _UNSET else network_response
    reads = {
        "/rest/networkconf": response,
        "/stat/device": copy.deepcopy(devices) if devices is not None else [copy.deepcopy(raw)],
        "/stat/sta": copy.deepcopy(clients) if clients is not None else [],
        "/rest/portconf": copy.deepcopy(profiles) if profiles is not None else [],
    }

    async def request(api_request):
        if api_request.method == "get":
            assert api_request.path in reads
            result = reads[api_request.path]
            if isinstance(result, BaseException):
                raise result
            return copy.deepcopy(result)
        assert api_request.method == "put"
        assert api_request.path == expected_put_path
        if isinstance(put_response, BaseException):
            raise put_response
        return copy.deepcopy(put_response) if put_response is not None else {}

    connection.request = AsyncMock(side_effect=request)
    connection._invalidate_cache = MagicMock()
    manager = DeviceManager(connection)
    readback = raw if readback_raw is _UNSET else readback_raw
    manager.get_device_details = AsyncMock(return_value=MagicMock(mac=MAC, raw=readback))
    return manager, connection


def requests(connection, method):
    return [call.args[0] for call in connection.request.await_args_list if call.args[0].method == method]


def test_input_validates_mac_and_network_id():
    value = SetDeviceManagementNetworkInput(device_mac=MAC, network_id=" management ")
    assert value.network_id == "management"
    assert value.external_dhcp_ack is False
    with pytest.raises(ValidationError):
        SetDeviceManagementNetworkInput(device_mac="hall-ap", network_id="management")
    with pytest.raises(ValidationError):
        SetDeviceManagementNetworkInput(device_mac=MAC, network_id=" ")


def test_input_acknowledgment_covers_dhcp_and_controller_return_route():
    description = SetDeviceManagementNetworkInput.model_fields["external_dhcp_ack"].description
    assert "external DHCP" in description
    assert "route back to the controller" in description
    assert "Core can verify neither" in description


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


def test_static_device_already_on_target_is_a_noop_before_dhcp_enforcement():
    raw = raw_device(mgmt_network_id="management", config_network={"type": "static"})
    assert management_network_change(raw, NETWORKS, "management")["unchanged"] is True


async def test_preview_is_exact_shared_assessment_and_does_not_write():
    raw = raw_device()
    manager, connection = manager_with(raw)

    preview = await manager.preview_device_management_network(MAC, "management")

    change = management_network_change(copy.deepcopy(raw), copy.deepcopy(NETWORKS), "management")
    expected = assess_management_network(
        Topology(devices=[copy.deepcopy(raw)], networks=copy.deepcopy(NETWORKS), clients=[], port_profiles=[]),
        copy.deepcopy(raw),
        copy.deepcopy(change),
    )
    assert preview == {
        "mac": MAC,
        "name": "Hall AP",
        "model": "U7PRO",
        **change,
        "reachability": expected,
    }
    assert preview["reachability"]["uplink"]["delivery"]["status"] == "unknown"
    assert "does not report its uplink" in preview["reachability"]["warning"]
    assert not {"can_confirm", "uplink_check", "warnings"} & preview.keys()
    assert [request.path for request in requests(connection, "get")] == CHANGE_READ_PATHS
    assert requests(connection, "put") == []


async def test_preview_requires_a_session_before_reading_device_state():
    manager, connection = manager_with(raw_device())
    connection.ensure_session_connected.return_value = False

    with pytest.raises(UniFiValidationError, match="session authentication"):
        await manager.preview_device_management_network(MAC, "management")
    manager.get_device_details.assert_not_awaited()
    connection.request.assert_not_awaited()


@pytest.mark.parametrize("response", [None, {}, [None]])
async def test_preview_rejects_malformed_network_inventory(response):
    manager, connection = manager_with(raw_device(), network_response=response)
    with pytest.raises(UniFiMalformedResponseError, match="invalid network list"):
        await manager.preview_device_management_network(MAC, "management")
    assert [request.path for request in requests(connection, "get")] == ["/rest/networkconf"]


async def test_preview_invokes_assessment_with_validated_networks_and_profiles(monkeypatch):
    raw = raw_device()
    manager, _ = manager_with(raw, profiles=[{"_id": "profile", "forward": "all"}])
    assessment = MagicMock(wraps=assess_management_network)
    monkeypatch.setattr(device_manager_module, "assess_management_network", assessment)

    await manager.preview_device_management_network(MAC, "management")

    assessment.assert_called_once()
    topology, assessed_device, change = assessment.call_args.args
    assert topology.networks == NETWORKS
    assert topology.devices == [raw]
    assert topology.clients == []
    assert topology.port_profiles == [{"_id": "profile", "forward": "all"}]
    assert assessed_device is topology.device(MAC)
    assert assessed_device == raw
    assert change["unchanged"] is False


async def test_changed_confirm_invokes_the_same_assessment(monkeypatch):
    before = raw_device()
    after = raw_device(mgmt_network_id="management")
    manager, connection = manager_with(before, readback_raw=after)
    assessment = MagicMock(wraps=assess_management_network)
    monkeypatch.setattr(device_manager_module, "assess_management_network", assessment)

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is True
    assessment.assert_called_once()
    topology, assessed_device, _ = assessment.call_args.args
    assert topology.networks == NETWORKS
    assert assessed_device is topology.device(MAC)
    assert assessed_device == before
    assert len(requests(connection, "put")) == 1


async def test_set_writes_only_management_network_and_verifies_readback():
    before = raw_device()
    after = raw_device(mgmt_network_id="management")
    manager, connection = manager_with(before, readback_raw=after)

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is True
    assert result.mutation_applied is True
    assert result.persisted_fields == ("mgmt_network_id",)
    assert result.resource == {"mgmt_network_id": "management", "name": "Management"}
    assert result.metadata == {
        "verification_scope": "controller_saved_setting",
        "device_reachability": "not_verified",
    }
    payload = result.to_dict()
    assert payload["device_reachability"] == "not_verified"
    assert "reachability" not in payload
    put = requests(connection, "put")
    assert len(put) == 1
    assert put[0].path == "/rest/device/device-1"
    assert put[0].data == {"mgmt_network_id": "management"}
    connection._invalidate_cache.assert_called_once()


async def test_set_noop_sends_no_write_and_skips_assessment(monkeypatch):
    assessment = MagicMock()
    monkeypatch.setattr(device_manager_module, "assess_management_network", assessment)
    manager, connection = manager_with(raw_device(mgmt_network_id="management"))

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is True
    assert result.mutation_applied is False
    assert [request.path for request in requests(connection, "get")] == CHANGE_READ_PATHS
    assert requests(connection, "put") == []
    assessment.assert_not_called()
    manager.get_device_details.assert_not_awaited()
    connection._invalidate_cache.assert_not_called()


async def test_static_same_target_noop_sends_no_write_and_skips_assessment(monkeypatch):
    assessment = MagicMock()
    monkeypatch.setattr(device_manager_module, "assess_management_network", assessment)
    raw = raw_device(mgmt_network_id="management", config_network={"type": "static"})
    manager, connection = manager_with(raw)

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is True
    assert result.mutation_applied is False
    assert [request.path for request in requests(connection, "get")] == CHANGE_READ_PATHS
    assert requests(connection, "put") == []
    assessment.assert_not_called()
    manager.get_device_details.assert_not_awaited()
    connection._invalidate_cache.assert_not_called()


async def test_static_real_change_uses_fresh_static_row_and_is_refused(monkeypatch):
    assessment = MagicMock()
    monkeypatch.setattr(device_manager_module, "assess_management_network", assessment)
    cached = raw_device()
    fresh = raw_device(config_network={"type": "static"})
    manager, connection = manager_with(cached, devices=[fresh])

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is False
    assert "DHCP" in result.error
    assert [request.path for request in requests(connection, "get")] == CHANGE_READ_PATHS
    assert requests(connection, "put") == []
    assessment.assert_not_called()
    manager.get_device_details.assert_not_awaited()
    connection._invalidate_cache.assert_not_called()


async def test_empty_id_default_noop_sends_no_write_and_skips_assessment(monkeypatch):
    assessment = MagicMock()
    monkeypatch.setattr(device_manager_module, "assess_management_network", assessment)
    raw = raw_device(mgmt_network_id="")
    change = management_network_change(raw, NETWORKS, "default")
    assert change["unchanged"] is True
    assert change["current"] == {"mgmt_network_id": "default", "name": "Default"}
    manager, connection = manager_with(raw)

    result = await manager.set_device_management_network(MAC, "default")

    assert result.success is True
    assert result.mutation_applied is False
    assert [request.path for request in requests(connection, "get")] == CHANGE_READ_PATHS
    assert requests(connection, "put") == []
    assessment.assert_not_called()
    manager.get_device_details.assert_not_awaited()
    connection._invalidate_cache.assert_not_called()


async def test_fresh_noop_controls_preview_identity_current_state_and_confirm(monkeypatch):
    assessment = MagicMock()
    monkeypatch.setattr(device_manager_module, "assess_management_network", assessment)
    cached = raw_device(name="Cached AP", model="CACHED", mgmt_network_id="default")
    fresh = raw_device(name="Fresh AP", model="FRESH", mgmt_network_id="management")
    manager, connection = manager_with(cached, devices=[fresh])

    preview = await manager.preview_device_management_network(MAC, "management")
    result = await manager.set_device_management_network(MAC, "management")

    assert preview == {
        "mac": MAC,
        "name": "Fresh AP",
        "model": "FRESH",
        "current": {"mgmt_network_id": "management", "name": "Management"},
        "requested": {"mgmt_network_id": "management", "name": "Management"},
        "unchanged": True,
    }
    assert result.success is True
    assert result.mutation_applied is False
    assert result.resource == {"mgmt_network_id": "management", "name": "Management"}
    assert requests(connection, "put") == []
    assessment.assert_not_called()
    manager.get_device_details.assert_not_awaited()
    connection._invalidate_cache.assert_not_called()


async def test_confirmed_write_uses_fresh_id_and_readback_follows_invalidation():
    cached = raw_device(_id="cached-device-id")
    fresh = raw_device(_id="fresh-device-id")
    after = raw_device(_id="fresh-device-id", mgmt_network_id="management")
    manager, connection = manager_with(
        cached,
        devices=[fresh],
        readback_raw=after,
        expected_put_path="/rest/device/fresh-device-id",
    )

    def readback_after_invalidation(device_mac):
        assert device_mac == MAC
        connection._invalidate_cache.assert_called_once()
        return MagicMock(mac=MAC, raw=after)

    manager.get_device_details.side_effect = readback_after_invalidation

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is True
    assert result.mutation_applied is True
    put = requests(connection, "put")
    assert len(put) == 1
    assert put[0].path == "/rest/device/fresh-device-id"
    assert put[0].data == {"mgmt_network_id": "management"}
    manager.get_device_details.assert_awaited_once_with(MAC)
    connection._invalidate_cache.assert_called_once()


async def test_fresh_row_not_found_despite_cached_record():
    manager, connection = manager_with(raw_device(), devices=[])

    with pytest.raises(UniFiNotFoundError, match="device"):
        await manager.preview_device_management_network(MAC, "management")
    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is False
    assert result.error == f"device '{MAC}' not found"
    assert requests(connection, "put") == []
    manager.get_device_details.assert_not_awaited()
    connection._invalidate_cache.assert_not_called()


async def test_controller_http_400_rejection_is_sanitized_and_not_uncertain(caplog):
    manager, connection = manager_with(
        raw_device(),
        put_response=ResponseError("Call https://192.0.2.1 received 400 synthetic-controller-detail"),
    )

    with caplog.at_level(logging.ERROR):
        result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is False
    assert result.error == "Controller device management network update request failed (ResponseError, HTTP 400)."
    assert "synthetic-controller-detail" not in result.error
    assert "synthetic-controller-detail" not in caplog.text
    assert "ResponseError" in caplog.text


async def test_controller_http_403_rejection_has_permission_hint_and_is_sanitized(caplog):
    manager, connection = manager_with(
        raw_device(),
        put_response=Forbidden("Call https://192.0.2.1 received 403 synthetic-controller-detail"),
    )

    with caplog.at_level(logging.ERROR):
        result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is False
    assert result.error.startswith("Controller device management network update request failed (Forbidden, HTTP 403).")
    assert "The Network account lacks permission for this operation" in result.error
    assert "Full Admin role" in result.error
    assert "synthetic-controller-detail" not in result.error
    assert "synthetic-controller-detail" not in caplog.text


async def test_transport_failure_is_uncertain_and_does_not_log_controller_text(caplog):
    manager, _ = manager_with(raw_device(), put_response=RuntimeError("synthetic-controller-detail"))

    with caplog.at_level(logging.ERROR):
        result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is None
    assert "outcome uncertain" in result.error
    assert "synthetic-controller-detail" not in result.error
    assert "synthetic-controller-detail" not in caplog.text


async def test_readback_failure_is_unknown_and_does_not_log_controller_text(caplog):
    manager, connection = manager_with(raw_device())

    def fail_first_readback(device_mac):
        assert device_mac == MAC
        connection._invalidate_cache.assert_called_once()
        raise RuntimeError("synthetic-controller-detail")

    manager.get_device_details.side_effect = fail_first_readback

    with caplog.at_level(logging.ERROR):
        result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is None
    assert "readback failed" in result.error
    assert "synthetic-controller-detail" not in result.error
    assert "synthetic-controller-detail" not in caplog.text
    manager.get_device_details.assert_awaited_once_with(MAC)


async def test_readback_mismatch_reports_dropped_field():
    before = raw_device()
    manager, _ = manager_with(before, readback_raw=raw_device())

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


def test_vlan_only_target_requires_dhcp_and_return_route_acknowledgment():
    networks = copy.deepcopy(NETWORKS)
    networks[1]["purpose"] = "vlan-only"
    with pytest.raises(ValueError) as error:
        management_network_change(raw_device(), networks, "management")
    assert "external DHCP" in str(error.value)
    assert "route back to the controller" in str(error.value)
    assert "Core can verify neither" in str(error.value)

    change = management_network_change(raw_device(), networks, "management", external_dhcp_ack=True)
    assert change["unchanged"] is False


async def test_preview_returns_a_verified_switch_uplink_without_legacy_fields():
    raw = raw_device(last_uplink={"type": "wire", "uplink_mac": PARENT_MAC, "uplink_remote_port": 1})
    parent = {
        "mac": PARENT_MAC,
        "name": "Core Switch",
        "type": "udm",
        "port_table": [{"port_idx": 1, "forward": "all"}],
    }
    manager, connection = manager_with(raw, devices=[raw, parent])

    preview = await manager.preview_device_management_network(MAC, "management")

    delivery = preview["reachability"]["uplink"]["delivery"]
    assert delivery["status"] == "verified"
    assert delivery["ports"] == [{"device": "Core Switch", "port": 1, "target_network": "tagged"}]
    assert not {"can_confirm", "uplink_check", "warnings"} & preview.keys()
    assert requests(connection, "put") == []


async def test_blocked_uplink_is_reported_and_never_written():
    raw = raw_device(last_uplink={"type": "wire", "uplink_mac": PARENT_MAC, "uplink_remote_port": 1})
    parent = {
        "mac": PARENT_MAC,
        "name": "Core Switch",
        "type": "udm",
        "port_table": [{"port_idx": 1, "forward": "native", "native_networkconf_id": "default"}],
    }
    manager, connection = manager_with(raw, devices=[raw, parent])

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is False
    assert "only carries another network" in result.error
    assert requests(connection, "put") == []
    connection._invalidate_cache.assert_not_called()


async def test_fresh_blocked_uplink_wins_over_cached_verified_uplink(monkeypatch):
    assessment = MagicMock(wraps=assess_management_network)
    monkeypatch.setattr(device_manager_module, "assess_management_network", assessment)
    cached = raw_device(uplink={"type": "wire", "uplink_mac": PARENT_MAC, "uplink_remote_port": 1})
    fresh = raw_device(uplink={"type": "wire", "uplink_mac": PARENT_MAC, "uplink_remote_port": 2})
    parent = {
        "mac": PARENT_MAC,
        "name": "Core Switch",
        "type": "udm",
        "port_table": [
            {"port_idx": 1, "forward": "all"},
            {"port_idx": 2, "forward": "native", "native_networkconf_id": "default"},
        ],
    }
    manager, connection = manager_with(cached, devices=[fresh, parent])

    with pytest.raises(ReachabilityRefusal, match="only carries another network"):
        await manager.preview_device_management_network(MAC, "management")
    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is False
    assert "only carries another network" in result.error
    assert len(assessment.call_args_list) == 2
    for call in assessment.call_args_list:
        topology, assessed_device, _ = call.args
        assert assessed_device is topology.device(MAC)
        assert assessed_device == fresh
    assert requests(connection, "put") == []
    manager.get_device_details.assert_not_awaited()
    connection._invalidate_cache.assert_not_called()


async def test_unknown_uplink_is_confirmable_and_carries_a_warning():
    preview_manager, _ = manager_with(raw_device())
    preview = await preview_manager.preview_device_management_network(MAC, "management")
    assert preview["reachability"]["uplink"]["delivery"]["status"] == "unknown"
    assert "does not report its uplink" in preview["reachability"]["warning"]

    manager, connection = manager_with(raw_device(), readback_raw=raw_device(mgmt_network_id="management"))
    result = await manager.set_device_management_network(MAC, "management")
    assert result.success is True
    assert result.mutation_applied is True
    assert len(requests(connection, "put")) == 1


async def test_confirm_preserves_specific_validation_refusal():
    manager, connection = manager_with(raw_device(), network_response=[DEFAULT, {**MANAGEMENT, "enabled": False}])

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is False
    assert result.mutation_applied is False
    assert result.error == "The target management network is disabled."
    assert [request.path for request in requests(connection, "get")] == CHANGE_READ_PATHS


async def test_vlan_only_preview_warns_about_dhcp_and_controller_return_route():
    manager, _ = manager_with(raw_device(), network_response=[DEFAULT, {**MANAGEMENT, "purpose": "vlan-only"}])

    preview = await manager.preview_device_management_network(MAC, "management", external_dhcp_ack=True)

    warning = preview["reachability"]["warning"]
    assert "External DHCP" in warning
    assert "Core cannot verify it" in warning
    assert "route from the target VLAN back to the controller is unverified" in warning
    assert "warnings" not in preview


async def test_set_default_readback_accepts_omitted_management_id():
    before = raw_device(mgmt_network_id="management")
    after = raw_device()
    del after["mgmt_network_id"]
    manager, connection = manager_with(before, readback_raw=after)

    result = await manager.set_device_management_network(MAC, "default")

    assert result.success is True
    assert result.mutation_applied is True
    assert result.persisted_fields == ("mgmt_network_id",)
    assert result.resource == {"mgmt_network_id": "default", "name": "Default"}
    put = requests(connection, "put")
    assert len(put) == 1
    assert put[0].data == {"mgmt_network_id": "default"}


def test_dhcp_relay_refusal_is_explicit():
    relay = {**MANAGEMENT, "dhcpd_enabled": False, "dhcp_relay_enabled": True}

    with pytest.raises(ValueError, match="DHCP relay.*not supported"):
        management_network_change(raw_device(), [DEFAULT, relay], "management", external_dhcp_ack=True)


async def test_vlan_only_noop_does_not_require_acknowledgment_or_assessment(monkeypatch):
    assessment = MagicMock()
    monkeypatch.setattr(device_manager_module, "assess_management_network", assessment)
    networks = [DEFAULT, {**MANAGEMENT, "purpose": "vlan-only"}]
    manager, connection = manager_with(raw_device(mgmt_network_id="management"), network_response=networks)

    result = await manager.set_device_management_network(MAC, "management")

    assert result.success is True
    assert result.mutation_applied is False
    assert [request.path for request in requests(connection, "get")] == CHANGE_READ_PATHS
    assert requests(connection, "put") == []
    assessment.assert_not_called()
    manager.get_device_details.assert_not_awaited()
    connection._invalidate_cache.assert_not_called()
