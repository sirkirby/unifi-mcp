"""Reachability blocks and refusals for the reachability-class Network tools."""

from __future__ import annotations

import ipaddress
from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.exceptions import UniFiValidationError
from unifi_core.network import reachability
from unifi_core.network.models.devices import management_network_change
from unifi_core.network.reachability import (
    UNKNOWN,
    ReachabilityRefusal,
    Topology,
    assess_device_ip,
    assess_management_network,
    assess_network,
    assess_outlet,
    assess_port_overrides,
    assess_port_profile,
    assess_radio,
    read_topology,
)

GW, SW, AP, MESH, PDU = (f"aa:bb:cc:00:00:0{i}" for i in range(1, 6))

DEVICES = [
    {"mac": GW, "name": "Gateway", "type": "udm", "ip": "192.168.1.1"},
    {
        "mac": SW,
        "name": "Core Switch",
        "type": "usw",
        "ip": "192.168.1.10",
        "uplink": {"uplink_mac": GW, "uplink_remote_port": 1},
        "port_table": [
            {"port_idx": 1, "is_uplink": True},
            {"port_idx": 2, "portconf_id": "pp-ap"},
            {"port_idx": 3, "portconf_id": "pp-spare"},
            {"port_idx": 5},
        ],
        "port_overrides": [{"port_idx": 1, "name": "to gateway"}],
    },
    {
        "mac": AP,
        "name": "Hall AP",
        "type": "uap",
        "ip": "192.168.1.20",
        "last_uplink": {"uplink_mac": SW, "uplink_remote_port": 2},
        "radio_table": [{"radio": "na", "name": "wifi1"}],
    },
    {
        "mac": MESH,
        "name": "Garden AP",
        "type": "uap",
        "ip": "192.168.1.21",
        "mgmt_network_id": "lan",
        "uplink": {"uplink_mac": AP, "type": "wireless", "radio": "na", "signal": -70},
    },
    {"mac": PDU, "name": "Rack PDU", "type": "usp", "uplink": {"uplink_mac": SW, "uplink_remote_port": 6}},
]
NETWORKS = [
    {"_id": "lan", "name": "Default", "attr_hidden_id": "LAN", "purpose": "corporate", "ip_subnet": "192.168.1.1/24"},
    {"_id": "iot", "name": "IoT", "purpose": "corporate", "ip_subnet": "10.20.0.1/24"},
]
CLIENTS = [
    {"ip": "192.168.1.50", "sw_mac": SW, "sw_port": 5, "network_id": "lan"},
    {"ip": "10.20.0.7", "ap_mac": AP, "network_id": "iot", "radio": "na"},
]


def _topology(**overrides) -> Topology:
    values = {
        "devices": DEVICES,
        "networks": NETWORKS,
        "clients": CLIENTS,
        "source": ipaddress.ip_address("192.168.1.50"),
        "controller": ipaddress.ip_address("192.168.1.1"),
    }
    values.update(overrides)
    return Topology(**values)


def _device(mac):
    return next(d for d in DEVICES if d["mac"] == mac)


# --- topology -------------------------------------------------------------------


def test_uplinks_fall_back_to_last_uplink_and_ports_include_children():
    topology = _topology()
    assert Topology.label(topology.parent(_device(AP))) == "Core Switch"
    assert topology.uplink_ports(_device(SW)) == {
        1: "this switch's uplink",
        2: "uplink of Hall AP",
        6: "uplink of Rack PDU",
    }


def test_management_path_is_the_hosts_attachment_and_everything_above_it():
    macs, ports = _topology().management_path()
    assert macs == {SW, GW}
    assert ports == {SW: {5: "this server's host"}}


def test_management_path_is_unknown_without_clients():
    assert _topology(clients=None).management_path() == UNKNOWN


# --- device IP settings -----------------------------------------------------------


def _change(ip="192.168.1.30", mode="static"):
    requested = (
        {"mode": mode, "ip": ip, "netmask": "255.255.255.0", "gateway": "192.168.1.1"}
        if mode == "static"
        else {"mode": "dhcp"}
    )
    return {"current": {"mode": "dhcp"}, "requested": requested}


def test_a_static_address_outside_the_management_network_is_refused():
    with pytest.raises(ReachabilityRefusal, match="outside 192.168.1.0/24"):
        assess_device_ip(_topology(), _device(AP), _change("10.9.9.9"))


def test_a_static_address_inside_it_reports_the_block():
    result = assess_device_ip(_topology(), _device(AP), _change())
    assert result["management_address"] == {"current": "192.168.1.20", "new": "192.168.1.30"}
    assert result["affected_devices"] == ["Hall AP", "Garden AP"]
    assert result["affected_clients"] == 1
    assert result["operator_path"] == "not touched"
    assert result["uplink"]["parent"] == "Core Switch"
    assert result["checks_passed"] and result["recovery"]


def test_the_switch_this_server_hangs_off_is_on_the_operator_path():
    assert assess_device_ip(_topology(), _device(SW), _change("192.168.1.11"))["operator_path"] == "touched"


def test_an_unknown_management_subnet_is_said_so_not_refused():
    result = assess_device_ip(_topology(networks=None), _device(AP), _change("10.9.9.9"))
    assert "unknown" in result["warning"]


def test_dhcp_reports_the_new_address_as_dhcp_assigned():
    assert assess_device_ip(_topology(), _device(AP), _change(mode="dhcp"))["management_address"]["new"] == (
        "assigned by DHCP"
    )


# --- radios ------------------------------------------------------------------------


def test_a_min_rssi_above_a_mesh_uplink_signal_is_refused():
    with pytest.raises(ReachabilityRefusal, match="Garden AP"):
        assess_radio(_topology(), _device(AP), "na", {"min_rssi_enabled": True, "min_rssi": -65})


def test_a_min_rssi_below_every_mesh_uplink_passes_and_names_the_mesh_device():
    result = assess_radio(_topology(), _device(AP), "na", {"min_rssi_enabled": True, "min_rssi": -80})
    assert result["uplink"]["mesh_dependents"] == ["Garden AP"]
    assert result["checks_passed"]


def test_an_unknown_mesh_signal_is_said_so():
    devices = [*DEVICES[:3], {**_device(MESH), "uplink": {"uplink_mac": AP, "type": "wireless"}}, DEVICES[4]]
    result = assess_radio(_topology(devices=devices), _device(AP), "na", {"min_rssi_enabled": True, "min_rssi": -65})
    assert "signal unknown" in result["warning"]


def test_another_band_has_no_mesh_dependents():
    assert assess_radio(_topology(), _device(AP), "ng", {"channel": 6})["uplink"]["mesh_dependents"] == []


# --- outlets ----------------------------------------------------------------------


def test_an_outlet_load_is_unknown_when_switching_off():
    result = assess_outlet(_topology(), _device(PDU), 3, False)
    assert result["affected_devices"] == UNKNOWN
    assert result["uplink"]["powered_device"] == UNKNOWN
    assert assess_outlet(_topology(), _device(PDU), 3, True)["operator_path"] == "not touched"


# --- switch ports -----------------------------------------------------------------


def _plan(current, merged, changed=(), added=(), removed=()):
    return {
        "current": current,
        "merged": merged,
        "changed_ports": list(changed),
        "added_ports": list(added),
        "removed_ports": list(removed),
    }


@pytest.mark.parametrize(
    ("port", "why"),
    [(1, "this switch's uplink"), (2, "uplink of Hall AP"), (5, "this server's host")],
)
def test_changing_an_uplink_or_the_operators_port_is_refused(port, why):
    plan = _plan([], [{"port_idx": port, "portconf_id": "x"}], added=[port])
    with pytest.raises(ReachabilityRefusal, match=why):
        assess_port_overrides(_topology(), _device(SW), plan)


def test_renaming_an_uplink_port_passes():
    current = [{"port_idx": 1, "name": "to gateway"}]
    plan = _plan(current, [{"port_idx": 1, "name": "gateway"}], changed=[1])
    assert assess_port_overrides(_topology(), _device(SW), plan)["affected_ports"] == []


def test_a_lag_that_takes_in_an_uplink_port_is_refused():
    entry = {"port_idx": 3, "op_mode": "aggregate", "aggregate_members": [1, 3], "lag_idx": 1}
    with pytest.raises(ReachabilityRefusal, match="port 1"):
        assess_port_overrides(_topology(), _device(SW), _plan([], [entry], added=[3]))


def test_mirroring_onto_the_operators_port_is_refused():
    entry = {"port_idx": 3, "op_mode": "mirror", "mirror_port_idx": "5"}
    with pytest.raises(ReachabilityRefusal, match="port 5"):
        assess_port_overrides(_topology(), _device(SW), _plan([], [entry], added=[3]))


def _lag_uplink(**changes):
    return {
        "port_idx": 1,
        "op_mode": "aggregate",
        "aggregate_members": [1, 4],
        "lag_idx": 1,
        "name": "uplink LAG",
        "setting_preference": "manual",
        **changes,
    }


def _merged_write(current, *sent):
    """The reachability block for ``sent`` merged into ``current``, the way the switch manager plans a write."""
    from unifi_core.network.managers.switch_manager import SwitchManager

    plan = SwitchManager._merge_port_overrides(current, [dict(entry) for entry in sent], None)
    return assess_port_overrides(_topology(), _device(SW), plan)


def test_a_lag_uplink_sent_back_unchanged_does_not_block_a_change_to_another_port():
    # A client that reads the whole port list and writes it back with one port changed sends the LAG entry too.
    current = [_lag_uplink(), {"port_idx": 3, "portconf_id": "pp-spare"}]
    result = _merged_write(current, _lag_uplink(), {"port_idx": 3, "portconf_id": "pp-ap"})
    assert result["affected_ports"] == [3]


def test_a_mirror_entry_sent_back_unchanged_touches_nothing():
    mirror = {"port_idx": 3, "op_mode": "mirror", "mirror_port_idx": "5"}
    current = [mirror, {"port_idx": 7, "portconf_id": "pp-spare"}]
    result = _merged_write(current, mirror, {"port_idx": 7, "portconf_id": "pp-ap"})
    assert result["affected_ports"] == [7]


def test_renaming_a_lag_uplink_passes_like_renaming_any_uplink_port():
    result = _merged_write([_lag_uplink()], _lag_uplink(name="gateway LAG"))
    assert result["affected_ports"] == []


def test_changing_what_a_lag_uplink_forwards_is_still_refused():
    with pytest.raises(ReachabilityRefusal, match="port 1"):
        _merged_write([_lag_uplink()], _lag_uplink(portconf_id="pp-spare"))


def test_an_ordinary_port_passes_and_lists_what_is_protected():
    result = assess_port_overrides(
        _topology(), _device(SW), _plan([], [{"port_idx": 3, "portconf_id": "x"}], added=[3])
    )
    assert result["affected_ports"] == [3]
    assert set(result["uplink"]["protected_ports"]) == {"1", "2", "5", "6"}
    assert result["operator_path"] == "not touched"


# --- link speed on a leaf device's uplink port -----------------------------------

LEAF = "aa:bb:cc:00:00:07"
GATEWAY = DEVICES[0]
TRUNK = {
    "_id": "pp-ap",
    "site_id": "site",
    "name": "AP trunk",
    "forward": "all",
    "native_networkconf_id": "lan",
    "tagged_vlan_mgmt": "auto",
    "op_mode": "switch",
    "poe_mode": "auto",
    "setting_preference": "manual",
    "autoneg": True,
    "stp_port_mode": True,
    "isolation": False,
}
PROFILES = [TRUNK, {"_id": "pp-spare", "name": "Spare", "forward": "disabled"}]
LEAF_AP = {"mac": LEAF, "name": "Porch AP", "type": "uap", "last_uplink": {"uplink_mac": SW, "uplink_remote_port": 4}}
LEAF_PORT = {"port_idx": 4, "name": "porch", "portconf_id": "pp-ap"}
PINNED = {"setting_preference": "manual", "autoneg": False, "speed": 1000, "full_duplex": True}
# What the manager writes for a speed pin on a port with a profile: the profile's fields, then the pin.
EXPANDED = {
    **{k: v for k, v in TRUNK.items() if k not in ("_id", "site_id", "name")},
    "port_idx": 4,
    "name": "porch",
    **PINNED,
}


def _leaf_topology(**overrides) -> Topology:
    return _topology(**{"devices": [*DEVICES, LEAF_AP], "port_profiles": PROFILES, **overrides})


def _pin(entry, current=(LEAF_PORT,), port=4):
    return _plan(list(current), [entry], changed=[port])


def test_a_speed_pin_on_a_leaf_devices_uplink_port_passes_and_names_it_as_affected():
    result = assess_port_overrides(_leaf_topology(), _device(SW), _pin(EXPANDED))

    assert result["affected_ports"] == [4]
    assert result["affected_devices"] == ["Porch AP"]
    assert any("port 4" in check and "Porch AP" in check for check in result["checks_passed"])
    assert "Porch AP" in result["warning"]


def test_a_speed_pin_on_a_port_that_already_has_no_profile_passes():
    current = {k: v for k, v in EXPANDED.items() if k not in PINNED} | {"autoneg": True, "setting_preference": "auto"}
    result = assess_port_overrides(_leaf_topology(), _device(SW), _pin(EXPANDED, current=[current]))
    assert result["affected_devices"] == ["Porch AP"]


@pytest.mark.parametrize(("change", "allowed"), [({}, True), ({"native_networkconf_id": "iot"}, False)])
def test_a_leaf_uplink_may_move_to_a_profile_that_differs_only_in_its_link(change, allowed):
    pinned_profile = {**TRUNK, "_id": "pp-ap-1g", "name": "AP trunk 1G", **PINNED, **change}
    topology = _leaf_topology(port_profiles=[*PROFILES, pinned_profile])
    plan = _pin({"port_idx": 4, "name": "porch", "portconf_id": "pp-ap-1g"})

    if allowed:
        assert assess_port_overrides(topology, _device(SW), plan)["affected_devices"] == ["Porch AP"]
    else:
        with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
            assess_port_overrides(topology, _device(SW), plan)


@pytest.mark.parametrize(("policies", "allowed"), [([], True), ([{"qos_marking": {"queue": 5}}], False)])
def test_leaving_out_a_qos_profile_is_a_change_only_when_it_sets_something(policies, allowed):
    qos = {"qos_profile_mode": "custom", "qos_policies": policies}
    topology = _leaf_topology(port_profiles=[{**TRUNK, "qos_profile": qos}])

    if allowed:
        assert assess_port_overrides(topology, _device(SW), _pin(EXPANDED))["affected_devices"] == ["Porch AP"]
    else:
        with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
            assess_port_overrides(topology, _device(SW), _pin(EXPANDED))


# What a profile spells out where a hand-set override says nothing.
SPELLED_OUT = {
    "dot1x_ctrl": "force_authorized",
    "isolation": False,
    "port_security_enabled": False,
    "stormctrl_bcast_enabled": False,
    "stormctrl_mcast_enabled": False,
    "stormctrl_ucast_enabled": False,
    "stp_bpdu_guard_enabled": False,
    "stp_edge_state": "disabled",
    "stp_uplink": False,
}


@pytest.mark.parametrize("speed", [1000, 2500], ids=["same-link", "new-link"])
def test_a_hand_pinned_leaf_uplink_may_move_to_a_profile_that_spells_out_the_defaults(speed):
    by_hand = {k: v for k, v in EXPANDED.items() if k != "isolation"} | {"op_mode": "switch"}
    profile = {**TRUNK, "_id": "pp-ap-1g", **PINNED, **SPELLED_OUT, "speed": speed}
    profile.pop("op_mode", None)
    plan = _pin({"port_idx": 4, "name": "porch", "portconf_id": "pp-ap-1g"}, current=[by_hand])

    result = assess_port_overrides(_leaf_topology(port_profiles=[profile]), _device(SW), plan)

    assert result["affected_devices"] == ["Porch AP"]


@pytest.mark.parametrize(
    "setting",
    [
        {"dot1x_ctrl": "auto"},
        {"isolation": True},
        {"port_security_enabled": True},
        {"stp_bpdu_guard_enabled": True},
        {"stp_port_mode": False},
        {"op_mode": "mirror"},
        {"lldpmed_enabled": True},
        # No default is known for these, so even a value that looks like one counts.
        {"eee_enabled": False},
        {"dot1x_idle_timeout": 300},
    ],
    ids=lambda s: next(iter(s)),
)
def test_a_setting_not_known_to_be_the_default_counts_when_the_other_side_is_silent(setting):
    by_hand = {k: v for k, v in EXPANDED.items() if k not in setting}
    profile = {**TRUNK, "_id": "pp-ap-1g", **PINNED, **SPELLED_OUT, **setting}
    plan = _pin({"port_idx": 4, "name": "porch", "portconf_id": "pp-ap-1g"}, current=[by_hand])

    with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
        assess_port_overrides(_leaf_topology(port_profiles=[profile]), _device(SW), plan)


def test_the_leaf_devices_wireless_clients_count_as_affected():
    clients = [*CLIENTS, {"ip": "10.20.0.8", "ap_mac": LEAF, "network_id": "iot"}]
    result = assess_port_overrides(_leaf_topology(clients=clients), _device(SW), _pin(EXPANDED))
    assert result["affected_clients"] == 1


@pytest.mark.parametrize(
    "change",
    [{"native_networkconf_id": "iot"}, {"forward": "disabled"}, {"poe_mode": "off"}],
    ids=["vlan", "forward", "poe"],
)
def test_a_forwarding_or_power_change_on_a_leaf_uplink_is_still_refused(change):
    with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
        assess_port_overrides(_leaf_topology(), _device(SW), _pin({**EXPANDED, **change}))


def test_a_speed_pin_on_a_port_whose_device_has_devices_behind_it_is_refused():
    # Hall AP on port 2 carries the Garden AP over mesh.
    entry = {**EXPANDED, "port_idx": 2}
    with pytest.raises(ReachabilityRefusal, match="uplink of Hall AP"):
        assess_port_overrides(
            _leaf_topology(), _device(SW), _pin(entry, current=[{**LEAF_PORT, "port_idx": 2}], port=2)
        )


@pytest.mark.parametrize(("state", "refused"), [(0, False), (1, True), (None, True)])
def test_only_an_offline_device_behind_the_leaf_is_not_counted(state, refused):
    # An unplugged spare keeps naming the AP it last meshed with; it has no link to lose.
    spare = {"mac": "aa:bb:cc:00:00:08", "name": "Spare", "uplink": {"uplink_mac": LEAF, "type": "wireless"}}
    topology = _leaf_topology(devices=[*DEVICES, LEAF_AP, {**spare, "state": state}])
    if refused:
        with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
            assess_port_overrides(topology, _device(SW), _pin(EXPANDED))
    else:
        assert assess_port_overrides(topology, _device(SW), _pin(EXPANDED))["affected_ports"] == [4]


def test_an_online_device_past_an_offline_one_still_counts():
    # The controller can list the middle device as offline while the one past it still reports in.
    spare, beyond = "aa:bb:cc:00:00:08", "aa:bb:cc:00:00:09"
    devices = [
        *DEVICES,
        LEAF_AP,
        {"mac": spare, "name": "Spare", "state": 0, "uplink": {"uplink_mac": LEAF}},
        {"mac": beyond, "name": "Shed AP", "state": 1, "uplink": {"uplink_mac": spare}},
    ]
    with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
        assess_port_overrides(_leaf_topology(devices=devices), _device(SW), _pin(EXPANDED))


STRAY = {"mac": "aa:bb:cc:00:00:0c", "name": "Desk switch", "type": "usw", "state": 1}
UNLISTED = {"uplink_mac": "aa:bb:cc:00:00:ee", "uplink_remote_port": 1}


@pytest.mark.parametrize(
    "extra",
    [
        [STRAY],
        [{**STRAY, "uplink": UNLISTED}],
        # Its own parent is listed, but offline and with no uplink of its own.
        [
            {**STRAY, "uplink": {"uplink_mac": "aa:bb:cc:00:00:0d"}},
            {"mac": "aa:bb:cc:00:00:0d", "name": "Old switch", "type": "usw", "state": 0},
        ],
    ],
    ids=["no-uplink", "unlisted-parent", "behind-an-offline-unplaced-device"],
)
def test_a_speed_pin_is_refused_while_an_online_device_cannot_be_placed(extra):
    with pytest.raises(ReachabilityRefusal, match="Desk switch.*does not say where it connects"):
        assess_port_overrides(_leaf_topology(devices=[*DEVICES, LEAF_AP, *extra]), _device(SW), _pin(EXPANDED))


@pytest.mark.parametrize("extra", [{**STRAY, "state": 0}, {**STRAY, "name": "Modem", "type": "uci"}])
def test_an_offline_device_or_a_modem_without_an_uplink_does_not_block_a_speed_pin(extra):
    result = assess_port_overrides(_leaf_topology(devices=[*DEVICES, LEAF_AP, extra]), _device(SW), _pin(EXPANDED))

    assert result["affected_devices"] == ["Porch AP"]


def test_a_speed_pin_passes_on_the_top_switch_of_a_site_without_a_gateway():
    switch = {k: v for k, v in _device(SW).items() if k not in ("uplink", "last_uplink")}
    below = [d for d in DEVICES if d["mac"] not in (GW, SW)]
    result = assess_port_overrides(_leaf_topology(devices=[switch, *below, LEAF_AP]), switch, _pin(EXPANDED))

    assert result["affected_devices"] == ["Porch AP"]


def test_an_unplaced_device_does_not_affect_an_ordinary_port():
    topology = _leaf_topology(devices=[*DEVICES, LEAF_AP, STRAY])
    result = assess_port_overrides(topology, _device(SW), _plan([], [{"port_idx": 3, "portconf_id": "x"}], added=[3]))

    assert result["affected_ports"] == [3]


def test_a_speed_pin_on_a_member_of_a_lag_already_set_on_another_port_is_refused():
    lag = {"port_idx": 3, "op_mode": "aggregate", "aggregate_members": [3, 4]}

    with pytest.raises(ReachabilityRefusal, match="port 4"):
        assess_port_overrides(_leaf_topology(), _device(SW), _plan([lag, LEAF_PORT], [lag, EXPANDED], changed=[4]))


def test_a_speed_pin_on_the_switchs_own_uplink_is_refused():
    current = {"port_idx": 1, "name": "to gateway", "portconf_id": "pp-ap"}
    entry = {**EXPANDED, "port_idx": 1, "name": "to gateway"}
    with pytest.raises(ReachabilityRefusal, match="this switch's uplink"):
        assess_port_overrides(_leaf_topology(), _device(SW), _pin(entry, current=[current], port=1))


def test_a_speed_pin_on_the_port_this_server_reaches_the_controller_through_is_refused():
    # This server is a wireless client of the leaf AP.
    clients = [{"ip": "192.168.1.50", "ap_mac": LEAF, "network_id": "lan"}]
    with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
        assess_port_overrides(_leaf_topology(clients=clients), _device(SW), _pin(EXPANDED))


def test_a_speed_pin_is_refused_when_the_operator_path_is_unknown():
    with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
        assess_port_overrides(_leaf_topology(clients=None), _device(SW), _pin(EXPANDED))


def test_a_speed_pin_is_refused_when_the_profiles_could_not_be_read():
    with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
        assess_port_overrides(_leaf_topology(port_profiles=None), _device(SW), _pin(EXPANDED))


def test_a_speed_pin_on_a_leaf_uplink_without_an_override_is_judged_against_its_live_profile():
    switch = {**_device(SW), "port_table": [{"port_idx": 4, "portconf_id": "pp-ap"}]}
    plan = _plan([], [EXPANDED], added=[4])
    assert assess_port_overrides(_leaf_topology(), switch, plan)["affected_devices"] == ["Porch AP"]
    with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
        assess_port_overrides(_leaf_topology(), {**switch, "port_table": [{"port_idx": 4}]}, plan)


def test_a_speed_pin_on_an_own_uplink_that_also_feeds_a_leaf_is_refused():
    switch = {**_device(SW), "port_table": [{"port_idx": 4, "is_uplink": True}]}
    with pytest.raises(ReachabilityRefusal, match="this switch's uplink"):
        assess_port_overrides(_leaf_topology(), switch, _pin(EXPANDED))


def test_a_speed_pin_on_a_port_shared_with_this_servers_host_is_refused():
    clients = [{"ip": "192.168.1.50", "sw_mac": SW, "sw_port": 4, "network_id": "lan"}]
    with pytest.raises(ReachabilityRefusal, match="port 4"):
        assess_port_overrides(_leaf_topology(clients=clients), _device(SW), _pin(EXPANDED))


def test_a_speed_pin_on_this_servers_own_port_is_refused():
    current = {**LEAF_PORT, "port_idx": 5}
    with pytest.raises(ReachabilityRefusal, match="this server's host"):
        assess_port_overrides(
            _leaf_topology(), _device(SW), _pin({**EXPANDED, "port_idx": 5}, current=[current], port=5)
        )


def test_a_speed_pin_on_a_leaf_uplink_taken_into_a_lag_is_refused():
    lag = {"port_idx": 3, "op_mode": "aggregate", "aggregate_members": [3, 4], "lag_idx": 1}
    plan = _plan([LEAF_PORT], [EXPANDED, lag], changed=[4], added=[3])
    with pytest.raises(ReachabilityRefusal, match="port 4"):
        assess_port_overrides(_leaf_topology(), _device(SW), plan)


def test_a_host_missing_from_the_client_list_is_reported_as_unknown_not_as_clear():
    # A server behind NAT (a container bridge) reaches the controller from an address no client record holds.
    topology = _leaf_topology(source=ipaddress.ip_address("172.17.0.2"))
    result = assess_port_overrides(topology, _device(SW), _pin(EXPANDED))

    assert result["operator_path"] == UNKNOWN
    assert "this server's host" in result["warning"]
    assert not any("this server" in check for check in result["checks_passed"])


def test_a_speed_pin_on_an_ordinary_port_is_described_as_one():
    current = {**LEAF_PORT, "port_idx": 3}
    result = assess_port_overrides(
        _leaf_topology(), _device(SW), _pin({**EXPANDED, "port_idx": 3}, current=[current], port=3)
    )
    assert result["affected_devices"] == []
    assert result["checks_passed"][0] == "no changed port is an uplink of this switch or of a device behind it"


def test_the_warning_says_the_link_may_stay_down_at_a_speed_the_device_cannot_use():
    warning = assess_port_overrides(_leaf_topology(), _device(SW), _pin(EXPANDED))["warning"]
    assert "stays down" in warning


def test_removing_a_leaf_uplinks_override_is_still_refused():
    plan = _plan([LEAF_PORT], [], removed=[4])
    with pytest.raises(ReachabilityRefusal, match="uplink of Porch AP"):
        assess_port_overrides(_leaf_topology(), _device(SW), plan)


def test_mirroring_onto_a_leaf_uplink_is_still_refused():
    entry = {"port_idx": 3, "op_mode": "mirror", "mirror_port_idx": "4"}
    with pytest.raises(ReachabilityRefusal, match="port 4"):
        assess_port_overrides(_leaf_topology(), _device(SW), _plan([LEAF_PORT], [entry], added=[3]))


# --- equivalent profile assignments on uplinks -----------------------------------

EQUIVALENT_PROFILE = {"portconf_id": "pp-equivalent"}


def _assignment_topology(**profile_settings):
    return _leaf_topology(
        port_profiles=[
            *PROFILES,
            {**TRUNK, **SPELLED_OUT, "_id": "pp-equivalent", "name": "Equivalent trunk", **profile_settings},
        ],
    )


@pytest.mark.parametrize("port", [1, 2], ids=["own-uplink", "uplink-with-descendants"])
def test_equivalent_profile_assignment_can_use_the_live_profile(port):
    switch = {
        **_device(SW),
        "port_table": [{"port_idx": port, "is_uplink": port == 1, "portconf_id": "pp-ap"}],
    }
    plan = _plan([], [{"port_idx": port, **EQUIVALENT_PROFILE}], added=[port])

    result = assess_port_overrides(_assignment_topology(), switch, plan)

    assert result["affected_ports"] == [port]
    assert any(f"port {port}" in check and "keeps the settings it runs" in check for check in result["checks_passed"])
    assert "may lose their link" in result["warning"]
    if port == 1:
        assert result["operator_path"] == "touched"
    else:
        assert result["affected_devices"] == ["Hall AP", "Garden AP"]


def test_equivalent_profile_assignment_can_replace_manual_settings_with_profile_defaults():
    current = {k: v for k, v in EXPANDED.items() if k != "isolation"} | {"port_idx": 1}
    topology = _assignment_topology(**PINNED, qos_profile={"qos_profile_mode": "custom", "qos_policies": []})
    plan = _pin({"port_idx": 1, **EQUIVALENT_PROFILE}, current=[current], port=1)

    result = assess_port_overrides(topology, _device(SW), plan)

    assert any("keeps the settings it runs" in check for check in result["checks_passed"])


@pytest.mark.parametrize("keep_override", [True, False], ids=["kept-override", "omitted-override"])
def test_equivalent_profile_assignment_compares_the_replacement_override(keep_override):
    current = {"port_idx": 1, "portconf_id": "pp-ap", "native_networkconf_id": "lan"}
    entry = {"port_idx": 1, **EQUIVALENT_PROFILE}
    if keep_override:
        entry["native_networkconf_id"] = "lan"
    plan = _pin(entry, current=[current], port=1)
    topology = _assignment_topology(native_networkconf_id="iot")

    if keep_override:
        assert assess_port_overrides(topology, _device(SW), plan)["affected_ports"] == [1]
    else:
        with pytest.raises(ReachabilityRefusal, match="this switch's uplink.*native_networkconf_id"):
            assess_port_overrides(topology, _device(SW), plan)


@pytest.mark.parametrize("port", [1, 2])
@pytest.mark.parametrize(
    "settings",
    [{"poe_mode": "off"}, {"autoneg": False, "speed": 1000}, {"eee_enabled": False}],
    ids=["power", "link", "unknown-default"],
)
def test_profile_assignment_names_effective_changes_when_it_is_refused(port, settings):
    current = {"port_idx": port, "portconf_id": "pp-ap"}
    plan = _pin({"port_idx": port, **EQUIVALENT_PROFILE}, current=[current], port=port)

    with pytest.raises(ReachabilityRefusal, match=rf"port {port}.*{', '.join(sorted(settings))}"):
        assess_port_overrides(_assignment_topology(**settings), _device(SW), plan)


@pytest.mark.parametrize(
    ("current_profile", "target_profile", "problem"),
    [
        (None, "pp-ap", "current effective settings could not be read"),
        ("unknown", "pp-ap", "current effective settings could not be read"),
        ("pp-ap", "unknown", "requested port profile could not be read"),
        ("pp-ap", "pp-equivalent", "requested port profile could not be read"),
    ],
    ids=["no-baseline", "missing-current-profile", "missing-target-profile", "profile-read-failed"],
)
def test_equivalent_profile_assignment_requires_both_sides_to_be_readable(current_profile, target_profile, problem):
    profiles = None if target_profile == "pp-equivalent" else PROFILES
    current = [{"port_idx": 1, "portconf_id": current_profile}] if current_profile else []
    plan = _plan(current, [{"port_idx": 1, "portconf_id": target_profile}], changed=[1])

    with pytest.raises(ReachabilityRefusal, match=problem):
        assess_port_overrides(_leaf_topology(port_profiles=profiles), _device(SW), plan)


@pytest.mark.parametrize(
    "linked_entry",
    [
        {"port_idx": 3, "op_mode": "aggregate", "aggregate_members": [1, 3]},
        {"port_idx": 3, "op_mode": "mirror", "mirror_port_idx": "1"},
    ],
    ids=["aggregation", "mirroring"],
)
def test_equivalent_assignment_cannot_exempt_a_port_touched_by_another_override(linked_entry):
    current = [{"port_idx": 1, "portconf_id": "pp-ap"}]
    plan = _plan(current, [{"port_idx": 1, **EQUIVALENT_PROFILE}, linked_entry], changed=[1], added=[3])

    with pytest.raises(ReachabilityRefusal, match="port 1"):
        assess_port_overrides(_assignment_topology(), _device(SW), plan)


def test_equivalent_assignment_refused_for_member_of_stored_lag():
    lag = {"port_idx": 3, "op_mode": "aggregate", "aggregate_members": [1, 3]}
    current = [lag, {"port_idx": 1, "portconf_id": "pp-ap"}]
    plan = _plan(current, [{"port_idx": 1, **EQUIVALENT_PROFILE}], changed=[1])

    with pytest.raises(ReachabilityRefusal, match="port 1"):
        assess_port_overrides(_assignment_topology(), _device(SW), plan)


def test_equivalent_assignment_refused_for_target_of_stored_mirror():
    mirror = {"port_idx": 3, "op_mode": "mirror", "mirror_port_idx": 1}
    current = [mirror, {"port_idx": 1, "portconf_id": "pp-ap"}]
    plan = _plan(current, [{"port_idx": 1, **EQUIVALENT_PROFILE}], changed=[1])

    with pytest.raises(ReachabilityRefusal, match="port 1"):
        assess_port_overrides(_assignment_topology(), _device(SW), plan)


@pytest.mark.parametrize(
    ("current_extra", "profile_extra"),
    [
        ({"excluded_networkconf_ids": []}, {"voice_networkconf_id": None}),
        ({"excluded_networkconf_ids": None}, {"excluded_networkconf_ids": [], "voice_networkconf_id": None}),
    ],
    ids=["empty-list-and-none-vs-missing", "explicit-none-vs-empty-list"],
)
def test_equivalent_profile_assignment_normalises_absent_network_defaults(current_extra, profile_extra):
    current = {"port_idx": 1, "portconf_id": "pp-ap", **current_extra}
    plan = _pin({"port_idx": 1, **EQUIVALENT_PROFILE}, current=[current], port=1)

    result = assess_port_overrides(_assignment_topology(**profile_extra), _device(SW), plan)

    assert result["affected_ports"] == [1]
    assert any("port 1" in check and "keeps the settings it runs" in check for check in result["checks_passed"])


# --- port profiles ----------------------------------------------------------------


def test_changing_a_profile_an_uplink_port_uses_is_refused_but_a_rename_is_not():
    with pytest.raises(ReachabilityRefusal, match="Hall AP"):
        assess_port_profile(_topology(), "pp-ap", {"native_networkconf_id": "iot"})
    assert assess_port_profile(_topology(), "pp-ap", {"name": "AP trunk"})["checks_passed"] == [
        "only the profile name changes"
    ]


def test_deleting_a_profile_an_uplink_uses_is_refused():
    with pytest.raises(ReachabilityRefusal, match="deleting this port profile"):
        assess_port_profile(_topology(), "pp-ap", None)


def test_deleting_a_profile_on_ordinary_ports_passes():
    result = assess_port_profile(_topology(), "pp-spare", None)
    assert result["affected_ports"] == {"Core Switch": [3]}


# --- networks ---------------------------------------------------------------------


def test_deleting_the_management_network_is_refused():
    with pytest.raises(ReachabilityRefusal, match="management traffic of 5 device"):
        assess_network(_topology(), NETWORKS[0], None)


def test_re_vlaning_the_management_network_is_refused_but_renaming_is_not():
    with pytest.raises(ReachabilityRefusal, match="VLAN"):
        assess_network(_topology(), NETWORKS[0], {"vlan_enabled": True, "vlan": "20"})
    with pytest.raises(ReachabilityRefusal):
        assess_network(_topology(), NETWORKS[0], {"enabled": False})
    assert assess_network(_topology(), NETWORKS[0], {"name": "Main"})["operator_path"] == "touched"


def test_a_network_carrying_only_this_server_is_protected():
    topology = _topology(source=ipaddress.ip_address("10.20.0.9"), clients=[])
    with pytest.raises(ReachabilityRefusal, match="this server's host"):
        assess_network(topology, NETWORKS[1], {"ip_subnet": "10.30.0.1/24"})


def test_an_unrelated_network_can_be_deleted():
    result = assess_network(_topology(), NETWORKS[1], None)
    assert result["operator_path"] == "not touched"
    assert result["affected_clients"] == 1
    assert result["management_address"] == {"current": "10.20.0.1/24", "new": "removed"}


def test_unknown_networks_leave_the_operator_path_unknown():
    assert assess_network(_topology(networks=None, clients=None), NETWORKS[1], None)["operator_path"] == UNKNOWN


# --- device management networks --------------------------------------------------


MGMT_PARENT = "aa:bb:cc:10:00:01"
MGMT_DEVICE = "aa:bb:cc:10:00:02"
MGMT_CHILD = "aa:bb:cc:10:00:03"
MGMT_NETWORKS = [
    {
        "_id": "default",
        "name": "Default",
        "attr_hidden_id": "LAN",
        "purpose": "corporate",
        "dhcpd_enabled": True,
    },
    {"_id": "management", "name": "Management", "purpose": "corporate", "dhcpd_enabled": True},
]


def _management_device(**overrides):
    device = {
        "mac": MGMT_DEVICE,
        "name": "Hall AP",
        "type": "uap",
        "ip": "192.0.2.20",
        "mgmt_network_id": "default",
        "uplink": {"type": "wire", "uplink_mac": MGMT_PARENT, "uplink_remote_port": 1},
    }
    device.update(overrides)
    return device


def _management_change(target="management"):
    current = "default"
    return {
        "current": {"mgmt_network_id": current, "name": "Default"},
        "requested": {"mgmt_network_id": target, "name": "Management" if target == "management" else "Default"},
        "unchanged": current == target,
    }


def _management_topology(device=None, port=None, profiles=None, clients=None, source=None, controller=None):
    device = device or _management_device()
    parent = {
        "mac": MGMT_PARENT,
        "name": "Core Switch",
        "type": "udm",
        "ip": "192.0.2.1",
        "port_table": [port] if port is not None else [],
    }
    child = {
        "mac": MGMT_CHILD,
        "name": "Mesh AP",
        "type": "uap",
        "uplink": {"type": "wireless", "uplink_mac": MGMT_DEVICE},
    }
    return Topology(
        devices=[parent, device, child],
        networks=[dict(network) for network in MGMT_NETWORKS],
        clients=clients if clients is not None else [],
        source=source,
        controller=controller,
        port_profiles=profiles,
    )


def _management_assessment(port, **topology_overrides):
    return assess_management_network(
        _management_topology(port=port, **topology_overrides),
        _management_device(),
        _management_change(),
    )


def _delivery(result):
    return result["uplink"]["delivery"]


def test_verified_management_delivery_has_complete_context_and_recovery():
    result = assess_management_network(
        _management_topology(
            port={"port_idx": 1, "forward": "all"},
            clients=[{"ip": "192.0.2.50", "sw_mac": MGMT_CHILD, "sw_port": 3}],
            source=ipaddress.ip_address("192.0.2.20"),
            controller=ipaddress.ip_address("192.0.2.1"),
        ),
        _management_device(),
        _management_change(),
    )

    assert result == {
        "target": "management network of Hall AP",
        "management_address": {"current": "Default", "new": "Management"},
        "affected_devices": ["Hall AP", "Mesh AP"],
        "affected_clients": 1,
        "operator_path": "touched",
        "uplink": {
            "parent": "Core Switch",
            "parent_port": 1,
            "dependents": ["Mesh AP"],
            "delivery": {
                "target_network_id": "management",
                "status": "verified",
                "detail": "Every port up to the gateway carries the target network.",
                "ports": [{"device": "Core Switch", "port": 1, "target_network": "tagged"}],
            },
        },
        "checks_passed": ["Every port up to the gateway carries the target network."],
        "warning": (
            "If Hall AP cannot obtain an address and reach the controller on 'Management', it and every device "
            "behind it lose contact with the controller."
        ),
        "recovery": (
            "Move Hall AP back to its previous management network 'Default' while it still reports in; "
            "otherwise reset it on site and re-adopt it."
        ),
    }


CUSTOM = {"forward": "customize", "tagged_vlan_mgmt": "custom", "native_networkconf_id": "default"}


@pytest.mark.parametrize(
    "port",
    [
        {"forward": "all"},
        {"forward": "all", "tagged_vlan_mgmt": "auto", "native_networkconf_id": "default"},
        {"tagged_vlan_mgmt": "auto"},
        {"forward": "customize", "tagged_vlan_mgmt": "auto", "native_networkconf_id": "guest"},
        {**CUSTOM, "excluded_networkconf_ids": []},
        {**CUSTOM, "excluded_networkconf_ids": ["guest"], "tagged_networkconf_ids": None},
        {**CUSTOM, "tagged_networkconf_ids": ["management"]},
    ],
)
def test_a_port_that_tags_the_target_is_verified(port):
    result = _management_assessment({"port_idx": 1, **port})
    assert _delivery(result)["status"] == "verified"
    assert result["checks_passed"] == ["Every port up to the gateway carries the target network."]


@pytest.mark.parametrize(
    ("port", "detail"),
    [
        ({"disabled": True, "forward": "all", "portconf_id": "profile"}, "is disabled"),
        ({"forward": "disabled", "tagged_vlan_mgmt": "block_all"}, "is disabled"),
        ({"forward": "native", "native_networkconf_id": "default"}, "only carries another network"),
        ({"forward": "customize", "tagged_vlan_mgmt": "block_all", "native_networkconf_id": "default"}, "only carries"),
        ({**CUSTOM, "excluded_networkconf_ids": ["management"], "tagged_networkconf_ids": ["management"]}, "excludes"),
        ({**CUSTOM, "tagged_networkconf_ids": []}, "does not include"),
    ],
)
def test_a_port_that_does_not_carry_the_target_is_refused(port, detail):
    with pytest.raises(ReachabilityRefusal, match=detail):
        _management_assessment({"port_idx": 1, **port}, profiles=[{"_id": "profile", "forward": "all"}])


@pytest.mark.parametrize(
    "port",
    [
        {"forward": "native", "tagged_vlan_mgmt": "block_all"},
        {"forward": "all", "tagged_vlan_mgmt": "auto"},
        {"forward": "customize", "tagged_vlan_mgmt": "auto"},
        {"forward": "customize", "tagged_vlan_mgmt": "custom", "excluded_networkconf_ids": []},
    ],
)
def test_the_target_as_native_network_of_the_devices_own_port_is_refused(port):
    with pytest.raises(ReachabilityRefusal, match="expects that network untagged"):
        _management_assessment({"port_idx": 1, **port, "native_networkconf_id": "management"})


@pytest.mark.parametrize(
    ("port", "detail"),
    [
        ({"forward": "all", "tagged_vlan_mgmt": "block_all"}, "contradict"),
        ({"forward": "all", "tagged_vlan_mgmt": "custom"}, "contradict"),
        ({"forward": "native", "tagged_vlan_mgmt": "auto"}, "contradict"),
        ({"forward": "all", "excluded_networkconf_ids": ["management"]}, "contradict"),
        ({"forward": "native"}, "does not report which one"),
        ({"forward": "something-new"}, "no forwarding mode"),
        ({}, "no forwarding mode"),
        ({**CUSTOM, "excluded_networkconf_ids": None, "tagged_networkconf_ids": ["management"]}, "could not be read"),
        ({**CUSTOM, "tagged_networkconf_ids": None}, "does not report which networks"),
        ({"portconf_id": "missing", "forward": "all"}, "profile that could not be read"),
    ],
)
def test_a_port_that_cannot_be_read_stays_confirmable_with_a_warning(port, detail):
    result = _management_assessment({"port_idx": 1, **port}, profiles=[])
    assert _delivery(result)["status"] == UNKNOWN
    assert detail in result["warning"]
    assert result["checks_passed"] == []


@pytest.mark.parametrize(
    ("profile", "status"),
    [
        ({"forward": "all", "tagged_vlan_mgmt": "auto", "native_networkconf_id": "default"}, "verified"),
        ({"forward": "native", "tagged_vlan_mgmt": "block_all", "native_networkconf_id": "default"}, "blocked"),
        ({**CUSTOM, "excluded_networkconf_ids": ["management"]}, "blocked"),
    ],
)
def test_a_port_that_follows_a_profile_is_judged_by_the_profile(profile, status):
    """The live row of such a port says ``forward: all`` whatever the profile says."""
    topology = _management_topology(
        port={"port_idx": 1, "portconf_id": "profile", "forward": "all"}, profiles=[{"_id": "profile", **profile}]
    )
    if status == "blocked":
        with pytest.raises(ReachabilityRefusal):
            assess_management_network(topology, _management_device(), _management_change())
        return
    result = assess_management_network(topology, _management_device(), _management_change())
    assert _delivery(result)["status"] == status


def test_an_override_on_top_of_a_profile_counts():
    topology = _management_topology(
        port={"port_idx": 1, "portconf_id": "profile", "forward": "all"},
        profiles=[{"_id": "profile", "forward": "all", "native_networkconf_id": "default"}],
    )
    topology.devices[0]["port_overrides"] = [
        {"port_idx": 1, "portconf_id": "profile", "native_networkconf_id": "management"}
    ]
    with pytest.raises(ReachabilityRefusal, match="expects that network untagged"):
        assess_management_network(topology, _management_device(), _management_change())


@pytest.mark.parametrize(
    ("uplink", "port", "warning"),
    [
        (None, {"port_idx": 1, "forward": "all"}, "does not report its uplink"),
        ({"type": "wireless", "uplink_mac": MGMT_PARENT}, {"port_idx": 1, "forward": "all"}, "is not wired"),
        (
            {"type": "wire", "uplink_mac": "aa:bb:cc:10:00:ff", "uplink_remote_port": 1},
            {"port_idx": 1, "forward": "all"},
            "could not be read",
        ),
        ({"type": "wire", "uplink_mac": MGMT_PARENT, "uplink_remote_port": 1}, None, "was not found"),
    ],
)
def test_a_path_that_cannot_be_followed_stays_confirmable_with_a_warning(uplink, port, warning):
    device = _management_device(uplink=uplink)
    result = assess_management_network(_management_topology(device=device, port=port), device, _management_change())
    assert _delivery(result)["status"] == UNKNOWN
    assert warning in result["warning"]
    assert result["checks_passed"] == []


def test_current_uplink_without_parent_mac_falls_back_to_last_uplink():
    device = _management_device(
        uplink={"type": "wire", "uplink_remote_port": 9},
        last_uplink={"type": "wire", "uplink_mac": MGMT_PARENT, "uplink_remote_port": 1},
    )
    result = assess_management_network(
        _management_topology(device=device, port={"port_idx": 1, "forward": "all"}), device, _management_change()
    )
    assert result["uplink"]["parent"] == "Core Switch"
    assert _delivery(result)["status"] == "verified"


def test_current_uplink_wins_over_last_uplink():
    device = _management_device(
        uplink={"type": "wire", "uplink_mac": MGMT_PARENT, "uplink_remote_port": 2},
        last_uplink={"type": "wire", "uplink_mac": "aa:bb:cc:10:00:04", "uplink_remote_port": 1},
    )
    topology = _management_topology(device=device)
    topology.devices[0]["port_table"] = [
        {"port_idx": 1, "forward": "native", "native_networkconf_id": "default"},
        {"port_idx": 2, "forward": "all"},
    ]
    result = assess_management_network(topology, device, _management_change())
    assert _delivery(result)["ports"] == [{"device": "Core Switch", "port": 2, "target_network": "tagged"}]


@pytest.mark.parametrize(
    ("port", "status"),
    [
        ({"forward": "all"}, "verified"),
        ({"forward": "native", "native_networkconf_id": "default"}, "verified"),
        ({**CUSTOM, "tagged_networkconf_ids": ["management"]}, "verified"),
        ({"forward": "all", "native_networkconf_id": "management"}, UNKNOWN),
        ({"forward": "customize", "tagged_networkconf_ids": ["default"]}, UNKNOWN),
    ],
)
def test_moving_back_to_the_default_network_needs_it_untagged(port, status):
    device = _management_device(mgmt_network_id="management")
    result = assess_management_network(
        _management_topology(device=device, port={"port_idx": 1, **port}), device, _management_change("default")
    )
    assert _delivery(result)["status"] == status


MGMT_MIDDLE = "aa:bb:cc:10:00:05"


def _two_hops(gateway_port, middle_uplink_port, device_port=None, *, device_type="uap", own_port=None):
    """Hall device -> middle switch -> gateway."""
    device = _management_device(
        type=device_type,
        uplink={"type": "wire", "uplink_mac": MGMT_MIDDLE, "uplink_remote_port": 1, "port_idx": 5},
        port_table=[{"port_idx": 5, **own_port}] if own_port is not None else [],
    )
    topology = _management_topology(device=device, port={"port_idx": 8, **gateway_port})
    topology.devices.append(
        {
            "mac": MGMT_MIDDLE,
            "name": "Middle Switch",
            "type": "usw",
            "uplink": {"type": "wire", "uplink_mac": MGMT_PARENT, "uplink_remote_port": 8, "port_idx": 2},
            "port_table": [
                {"port_idx": 1, **(device_port or {"forward": "all"})},
                {"port_idx": 2, **middle_uplink_port},
            ],
        }
    )
    return assess_management_network(topology, device, _management_change())


ALL = {"forward": "all"}
NATIVE_DEFAULT = {"forward": "native", "native_networkconf_id": "default"}
NATIVE_TARGET = {"forward": "native", "native_networkconf_id": "management"}


def test_every_port_up_to_the_gateway_is_checked():
    assert _delivery(_two_hops(ALL, ALL))["ports"] == [
        {"device": "Middle Switch", "port": 1, "target_network": "tagged"},
        {"device": "Core Switch", "port": 8, "target_network": "tagged"},
        {"device": "Middle Switch", "port": 2, "target_network": "tagged"},
    ]


@pytest.mark.parametrize(
    ("gateway_port", "middle_port", "refused"),
    [(NATIVE_DEFAULT, ALL, "Port 8 of Core Switch"), (ALL, NATIVE_DEFAULT, "Port 2 of Middle Switch")],
)
def test_a_port_further_up_that_blocks_the_target_is_refused(gateway_port, middle_port, refused):
    with pytest.raises(ReachabilityRefusal, match=refused):
        _two_hops(gateway_port, middle_port)


def test_the_target_as_native_network_further_up_is_fine_when_both_ends_agree():
    assert _delivery(_two_hops(NATIVE_TARGET, NATIVE_TARGET))["status"] == "verified"


def test_two_ends_with_different_native_networks_are_unknown():
    result = _two_hops(NATIVE_TARGET, ALL)
    assert _delivery(result)["status"] == UNKNOWN
    assert "different native networks" in result["warning"]


def test_a_port_further_up_that_cannot_be_read_is_unknown():
    assert _delivery(_two_hops({}, ALL))["status"] == UNKNOWN


def test_a_block_wins_over_an_unreadable_port():
    with pytest.raises(ReachabilityRefusal, match="Port 2 of Middle Switch"):
        _two_hops({}, NATIVE_DEFAULT)


def test_a_switchs_own_uplink_port_is_checked():
    assert _delivery(_two_hops(ALL, ALL, device_type="usw", own_port=ALL))["status"] == "verified"
    with pytest.raises(ReachabilityRefusal, match="Port 5 of Hall AP"):
        _two_hops(ALL, ALL, device_type="usw", own_port=NATIVE_DEFAULT)
    assert "uplink port of Hall AP was not found" in _two_hops(ALL, ALL, device_type="usw")["warning"]


def test_a_mesh_parent_adds_no_warning_about_a_switch_port_it_does_not_have():
    parent = _management_device(mgmt_network_id="default")
    device = {"mac": MGMT_CHILD, "name": "Mesh AP", "type": "uap"}
    topology = _management_topology(device=parent, port={"port_idx": 1, "forward": "all"})
    result = assess_management_network(
        topology, {**device, "uplink": {"type": "wireless", "uplink_mac": MGMT_DEVICE}}, _management_change()
    )
    assert _delivery(result)["status"] == UNKNOWN
    assert _delivery(result)["detail"] == ("The uplink of Mesh AP is not wired, so what it carries cannot be checked.")


def test_a_site_without_a_gateway_is_unknown():
    topology = _management_topology(port={"port_idx": 1, "forward": "all"})
    topology.devices[0]["type"] = "usw"
    result = assess_management_network(topology, _management_device(), _management_change())
    assert _delivery(result)["status"] == UNKNOWN
    assert "Core Switch does not report its uplink" in result["warning"]


@pytest.mark.parametrize("isolated", [True, False, None])
def test_an_isolated_target_network_is_warned_about(isolated):
    topology = _management_topology(port={"port_idx": 1, "forward": "all"})
    topology.networks[:] = [{**n, "network_isolation_enabled": isolated} for n in topology.networks]
    result = assess_management_network(topology, _management_device(), _management_change())
    assert ("isolated from other networks" in result["warning"]) is (isolated is True)


@pytest.mark.parametrize("current_id", [None, ""])
def test_omitted_and_empty_management_ids_resolve_to_default(current_id):
    device = _management_device(mgmt_network_id=current_id)
    change = management_network_change(
        {**device, "adopted": True, "config_network": {"type": "dhcp"}}, MGMT_NETWORKS, "management"
    )
    result = assess_management_network(
        _management_topology(device=device, port={"port_idx": 1, "forward": "all"}), device, change
    )
    assert result["management_address"] == {"current": "Default", "new": "Management"}


@pytest.mark.asyncio
async def test_topology_profile_reads_are_opt_in_and_normalized():
    writes = []
    connection = _connection(writes)
    topology = await read_topology(connection)
    assert topology.port_profiles is None
    assert [call.args[0].path for call in connection.request.await_args_list] == [
        "/stat/device",
        "/stat/sta",
        "/rest/networkconf",
    ]

    connection.request.reset_mock()
    topology = await read_topology(connection, port_profiles=True)
    assert topology.port_profiles == PROFILES
    assert topology.port_profile("pp-ap") == PROFILES[0]
    assert connection.request.await_args_list[-1].args[0].path == "/rest/portconf"
    assert writes == []


@pytest.mark.asyncio
async def test_topology_profile_read_failure_is_unknown_and_safely_logged(caplog):
    connection = _connection([])
    original_request = connection.request.side_effect

    async def request(api_request):
        if api_request.path == "/rest/portconf":
            raise RuntimeError("synthetic-controller-detail")
        return await original_request(api_request)

    connection.request.side_effect = request
    with caplog.at_level("DEBUG"):
        topology = await read_topology(connection, port_profiles=True)
    assert topology.port_profiles is None
    assert "RuntimeError" in caplog.text
    assert "synthetic-controller-detail" not in caplog.text


# --- manager wiring ---------------------------------------------------------------


def _connection(writes):
    conn = MagicMock()
    conn.site = "default"
    conn.host = "192.0.2.1"
    conn.port = 443
    conn.ensure_connected = AsyncMock(return_value=True)
    conn.get_cached = MagicMock(return_value=None)
    reads = {"/stat/device": DEVICES, "/stat/sta": CLIENTS, "/rest/networkconf": NETWORKS, "/rest/portconf": PROFILES}

    async def request(api_request):
        if api_request.method == "get" and api_request.path in reads:
            return reads[api_request.path]
        if api_request.method == "get" and api_request.path == f"/stat/device/{SW}":
            return [{**_device(SW), "_id": "sw-id"}]
        writes.append((api_request.method, api_request.path))
        return {}

    conn.request = AsyncMock(side_effect=request)
    return conn


@pytest.fixture(autouse=True)
def _source(monkeypatch):
    monkeypatch.setattr(
        reachability, "connection_source_address", AsyncMock(return_value=ipaddress.ip_address("192.0.2.50"))
    )


@pytest.mark.asyncio
async def test_switch_override_writes_refuse_before_the_put():
    from unifi_core.network.managers.switch_manager import SwitchManager

    writes: list = []
    mgr = SwitchManager(_connection(writes))
    with pytest.raises(ReachabilityRefusal):
        await mgr.set_port_overrides(SW, [{"port_idx": 2, "portconf_id": "x"}])
    plan = await mgr.plan_port_overrides(SW, [{"port_idx": 3, "portconf_id": "x"}])
    assert plan["reachability"]["affected_ports"] == [3]
    assert writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("profile_changed_after_preview", [False, True], ids=["verified-write", "refused-on-confirm"])
async def test_manager_rechecks_equivalent_profile_assignment_before_writing(profile_changed_after_preview):
    from unifi_core.network.managers.switch_manager import SwitchManager

    conn = _connection([])
    switch = {**_device(SW), "_id": "sw-id", "port_overrides": [{"port_idx": 1, "portconf_id": "pp-ap"}]}
    profiles = _assignment_topology().port_profiles
    reads = {
        "/stat/device": [GATEWAY, switch],
        f"/stat/device/{SW}": [switch],
        "/stat/sta": CLIENTS,
        "/rest/networkconf": NETWORKS,
        "/rest/portconf": profiles,
    }
    puts = []

    async def request(api_request):
        if api_request.method == "put":
            puts.append(api_request.data)
            reads[f"/stat/device/{SW}"] = [{**switch, "port_overrides": api_request.data["port_overrides"]}]
            return {}
        return reads[api_request.path]

    conn.request = AsyncMock(side_effect=request)
    manager = SwitchManager(conn, readback_sleep=AsyncMock())
    sent = [{"port_idx": 1, **EQUIVALENT_PROFILE}]

    preview = await manager.plan_port_overrides(SW, sent)
    assert preview["reachability"]["affected_ports"] == [1]
    assert puts == []

    if profile_changed_after_preview:
        reads["/rest/portconf"] = _assignment_topology(poe_mode="off").port_profiles
        with pytest.raises(ReachabilityRefusal, match="poe_mode"):
            await manager.set_port_overrides(SW, sent)
        assert puts == []
    else:
        result = await manager.set_port_overrides(SW, sent)
        assert result.success is True
        assert result.persisted_fields == ("port_overrides[1].portconf_id",)
        assert puts == [{"port_overrides": [{"port_idx": 1, "portconf_id": "pp-equivalent"}]}]


@pytest.mark.asyncio
@pytest.mark.parametrize("profiles_readable", [True, False])
async def test_the_manager_pins_a_leaf_uplink_only_when_it_can_read_the_profiles(profiles_readable):
    from unifi_core.network.managers.switch_manager import SwitchManager

    conn = _connection([])
    switch = {**_device(SW), "_id": "sw-id", "port_overrides": [dict(LEAF_PORT)]}
    reads = {
        "/stat/device": [GATEWAY, switch, LEAF_AP],
        f"/stat/device/{SW}": [switch],
        "/stat/sta": CLIENTS,
        "/rest/networkconf": NETWORKS,
        "/rest/portconf": PROFILES,
    }
    puts = []

    async def request(api_request):
        if api_request.method == "put":
            puts.append(api_request.data["port_overrides"])
            switch["port_overrides"] = api_request.data["port_overrides"]
            switch["port_table"] = [{"port_idx": 4, "up": True, "speed": 1000}]
            return {}
        if api_request.path == "/rest/portconf" and not profiles_readable:
            raise RuntimeError("unreadable")
        return reads[api_request.path]

    conn.request = AsyncMock(side_effect=request)
    manager = SwitchManager(conn, readback_sleep=AsyncMock())

    if profiles_readable:
        result = await manager.set_port_overrides(SW, [{**LEAF_PORT, **PINNED}])
        assert result.success is True
        assert puts == [[EXPANDED]]
    else:
        with pytest.raises(UniFiValidationError, match="profile"):
            await manager.set_port_overrides(SW, [{**LEAF_PORT, **PINNED}])
        assert puts == []


@pytest.mark.asyncio
async def test_port_profile_writes_refuse_before_writing():
    from unifi_core.network.managers.switch_manager import SwitchManager

    writes: list = []
    mgr = SwitchManager(_connection(writes))
    mgr.get_port_profile_by_id = AsyncMock(return_value={"_id": "pp-ap", "name": "AP"})
    with pytest.raises(ReachabilityRefusal):
        await mgr.update_port_profile("pp-ap", {"poe_mode": "off"})
    with pytest.raises(ReachabilityRefusal):
        await mgr.delete_port_profile("pp-ap")
    assert writes == []


@pytest.mark.asyncio
async def test_network_delete_refuses_the_management_lan():
    from unifi_core.network.managers.network_manager import NetworkManager

    writes: list = []
    mgr = NetworkManager(_connection(writes))
    mgr.get_network_details = AsyncMock(return_value=NETWORKS[0])
    with pytest.raises(ReachabilityRefusal):
        await mgr.delete_network("lan")
    assert writes == []


@pytest.mark.asyncio
async def test_device_ip_and_radio_writes_refuse_before_writing():
    from unifi_core.network.managers.device_manager import DeviceManager

    writes: list = []
    mgr = DeviceManager(_connection(writes))
    ap = MagicMock(raw={**_device(AP), "_id": "ap-id", "config_network": {"type": "dhcp"}})
    mgr.get_device_details = AsyncMock(return_value=ap)
    mgr.get_devices = AsyncMock(return_value=[])
    with pytest.raises(ReachabilityRefusal):
        await mgr.set_device_ip_settings(AP, "static", ip="10.9.9.9", netmask="255.255.255.0", gateway="10.9.9.1")
    with pytest.raises(ReachabilityRefusal):
        await mgr.update_device_radio(AP, "na", {"min_rssi_enabled": True, "min_rssi": -60})
    preview = await mgr.preview_device_ip_settings(AP, "static", ip="192.168.1.30", netmask="24", gateway="192.168.1.1")
    assert preview["reachability"]["management_address"]["new"] == "192.168.1.30"
    assert writes == []


@pytest.mark.parametrize("port", [1, 2, 5, 6])
def test_naming_a_protected_port_with_no_override_yet_passes(port):
    # A name-only entry added for a port that has no override yet reconfigures
    # nothing, exactly like renaming an existing entry.
    plan = _plan([], [{"port_idx": port, "name": "uplink"}], added=[port])
    assert assess_port_overrides(_topology(), _device(SW), plan)["affected_ports"] == []


def test_removing_a_name_only_override_from_an_uplink_passes():
    plan = _plan([{"port_idx": 1, "name": "to gateway"}], [], removed=[1])
    assert assess_port_overrides(_topology(), _device(SW), plan)["affected_ports"] == []


def test_removing_an_override_with_settings_from_an_uplink_is_still_refused():
    plan = _plan([{"port_idx": 1, "name": "to gateway", "portconf_id": "pp-ap"}], [], removed=[1])
    with pytest.raises(ReachabilityRefusal, match="this switch's uplink"):
        assess_port_overrides(_topology(), _device(SW), plan)
