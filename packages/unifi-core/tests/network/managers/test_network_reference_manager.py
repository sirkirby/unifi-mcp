"""Network references read from the session objects that name the network."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from unifi_core.exceptions import (
    UniFiAuthError,
    UniFiConnectionError,
    UniFiMalformedResponseError,
    UniFiNotFoundError,
)
from unifi_core.network.managers.connection_manager import REST_USER_ROW_CAP
from unifi_core.network.managers.network_reference_manager import NetworkReferenceManager

NETWORK = "net-1"
OTHER = "net-2"
ADDRESSED_NETWORKS = [
    {"_id": NETWORK, "name": "LAN", "ip_subnet": "192.0.2.1/24"},
    {"_id": OTHER, "name": "IoT", "ip_subnet": "198.51.100.1/24"},
]
STALE_ID = "0123456789abcdef01234567"


def _manager(
    *,
    networks=None,
    wlans=None,
    profiles=None,
    devices=None,
    policies=None,
    saved_clients=None,
    live_clients=None,
    saved_clients_error=None,
    live_clients_error=None,
    wlan_error=None,
    connected=True,
    connection_error=None,
):
    network_manager = SimpleNamespace(
        get_networks=AsyncMock(return_value=networks if networks is not None else [{"_id": NETWORK, "name": "LAN"}]),
        get_wlans=AsyncMock(return_value=wlans or [], side_effect=wlan_error),
    )
    switch_manager = SimpleNamespace(get_port_profiles=AsyncMock(return_value=profiles or []))
    device_manager = SimpleNamespace(get_devices=AsyncMock(return_value=devices or []))
    firewall_manager = SimpleNamespace(get_firewall_policies=AsyncMock(return_value=policies or []))
    client_manager = SimpleNamespace(
        get_all_clients=AsyncMock(return_value=saved_clients or [], side_effect=saved_clients_error),
        get_clients=AsyncMock(return_value=live_clients or [], side_effect=live_clients_error),
    )
    connection = SimpleNamespace(ensure_connected=AsyncMock(return_value=connected, side_effect=connection_error))
    return NetworkReferenceManager(
        connection,
        network_manager=network_manager,
        switch_manager=switch_manager,
        device_manager=device_manager,
        firewall_manager=firewall_manager,
        client_manager=client_manager,
    )


def _policy(policy_id, *, source=(), destination=()):
    return {
        "_id": policy_id,
        "name": policy_id,
        "source": {"network_ids": list(source)},
        "destination": {"network_ids": list(destination)},
    }


@pytest.mark.asyncio
async def test_unknown_network_is_not_found():
    manager = _manager()

    with pytest.raises(UniFiNotFoundError):
        await manager.get_network_references("missing")


@pytest.mark.asyncio
async def test_the_read_requires_the_session_first():
    manager = _manager(connection_error=UniFiAuthError("session credentials are required"))

    with pytest.raises(UniFiAuthError):
        await manager.get_network_references(NETWORK)

    assert manager._networks.get_networks.await_count == 0


@pytest.mark.asyncio
async def test_a_controller_that_does_not_answer_is_a_connection_error():
    manager = _manager(connected=False)

    with pytest.raises(UniFiConnectionError):
        await manager.get_network_references(NETWORK)


@pytest.mark.asyncio
async def test_a_malformed_network_list_is_a_malformed_response():
    manager = _manager()
    manager._networks.get_networks = AsyncMock(side_effect=RuntimeError("malformed"))

    with pytest.raises(UniFiMalformedResponseError):
        await manager.get_network_references(NETWORK)


@pytest.mark.asyncio
async def test_wlan_counts_when_a_private_preshared_key_names_the_network():
    manager = _manager(
        wlans=[
            {"_id": "wlan-1", "name": "Office", "networkconf_id": OTHER},
            {
                "_id": "wlan-2",
                "name": "Guests",
                "networkconf_id": OTHER,
                "private_preshared_keys": [{"networkconf_id": NETWORK, "password": "x"}],
            },
        ]
    )

    result = await manager.get_network_references(NETWORK)

    assert [entry["id"] for entry in result["references"]["wlans"]] == ["wlan-2"]
    assert result["counts"]["wlans"] == 1


@pytest.mark.asyncio
async def test_port_profile_reports_every_role_and_counts_only_uses():
    manager = _manager(
        profiles=[
            {"_id": "p-1", "name": "Native", "native_networkconf_id": NETWORK},
            {"_id": "p-2", "name": "Tagged", "tagged_networkconf_ids": [NETWORK]},
            {"_id": "p-3", "name": "Excluded", "excluded_networkconf_ids": [NETWORK]},
            {"_id": "p-4", "name": "Unrelated", "native_networkconf_id": OTHER},
        ]
    )

    result = await manager.get_network_references(NETWORK)

    assert [(entry["id"], entry["role"]) for entry in result["references"]["port_profiles"]] == [
        ("p-1", ["native"]),
        ("p-2", ["tagged"]),
        ("p-3", ["excluded"]),
    ]
    assert result["counts"]["port_profiles"] == 2


@pytest.mark.asyncio
async def test_device_port_override_names_the_device_by_name_and_mac():
    manager = _manager(
        devices=[
            {
                "_id": "dev-1",
                "name": "Switch",
                "mac": "aa:bb:cc:dd:ee:01",
                "port_overrides": [
                    {"port_idx": 3, "native_networkconf_id": NETWORK},
                    {"port_idx": 4, "native_networkconf_id": OTHER},
                ],
            }
        ]
    )

    result = await manager.get_network_references(NETWORK)

    assert result["references"]["device_port_overrides"] == [
        {
            "device_id": "dev-1",
            "device_name": "Switch",
            "device_mac": "aa:bb:cc:dd:ee:01",
            "port_idx": 3,
            "role": ["native"],
        }
    ]
    assert result["counts"]["device_port_overrides"] == 1


@pytest.mark.asyncio
async def test_an_exclusion_alone_is_not_counted_as_a_use():
    manager = _manager(
        devices=[{"_id": "dev-1", "port_overrides": [{"port_idx": 5, "excluded_networkconf_ids": [NETWORK]}]}]
    )

    result = await manager.get_network_references(NETWORK)

    assert result["references"]["device_port_overrides"][0]["role"] == ["excluded"]
    assert result["counts"]["device_port_overrides"] == 0


@pytest.mark.asyncio
async def test_firewall_policy_direction_covers_both_sides():
    manager = _manager(
        policies=[
            _policy("p-src", source=[NETWORK]),
            _policy("p-dst", destination=[NETWORK]),
            _policy("p-both", source=[NETWORK], destination=[NETWORK]),
            _policy("p-none", source=[OTHER], destination=[OTHER]),
        ]
    )

    result = await manager.get_network_references(NETWORK)

    assert {entry["id"]: entry["direction"] for entry in result["references"]["firewall_policies"]} == {
        "p-src": "source",
        "p-dst": "destination",
        "p-both": "both",
    }


def _listed(result):
    return [(entry["mac"], entry["reason"]) for entry in result["references"]["clients"]]


@pytest.mark.asyncio
async def test_clients_name_why_each_one_is_listed():
    manager = _manager(
        saved_clients=[
            {"mac": "aa:aa:aa:aa:aa:01", "name": "Laptop", "hostname": "laptop"},
            {"mac": "aa:aa:aa:aa:aa:02", "virtual_network_override_id": NETWORK},
            {"mac": "aa:aa:aa:aa:aa:03", "use_fixedip": True, "network_id": NETWORK},
            {"mac": "aa:aa:aa:aa:aa:04"},
            {"mac": "aa:aa:aa:aa:aa:05", "use_fixedip": False, "virtual_network_override_id": OTHER},
        ],
        live_clients=[
            SimpleNamespace(raw={"mac": "aa:aa:aa:aa:aa:01", "network_id": NETWORK}),
            {"mac": "aa:aa:aa:aa:aa:04", "network_id": OTHER},
            {"mac": "aa:aa:aa:aa:aa:06", "hostname": "phone", "network_id": NETWORK},
        ],
    )

    result = await manager.get_network_references(NETWORK)

    assert _listed(result) == [
        ("aa:aa:aa:aa:aa:01", "connected"),
        ("aa:aa:aa:aa:aa:02", "network_override"),
        ("aa:aa:aa:aa:aa:03", "fixed_ip"),
        ("aa:aa:aa:aa:aa:06", "connected"),
    ]
    assert result["references"]["clients"][0]["name"] == "Laptop"
    assert result["references"]["clients"][0]["hostname"] == "laptop"
    assert result["references"]["clients"][3]["hostname"] == "phone"
    assert result["counts"]["clients"] == 4
    assert result["partial"] == []


@pytest.mark.parametrize(
    ("network_id", "expected"),
    [
        (NETWORK, ["aa:aa:aa:aa:aa:01", "aa:aa:aa:aa:aa:02", "aa:aa:aa:aa:aa:03"]),
        (OTHER, ["aa:aa:aa:aa:aa:04"]),
    ],
)
@pytest.mark.asyncio
async def test_a_fixed_ip_belongs_to_the_network_whose_subnet_holds_it(network_id, expected):
    manager = _manager(
        networks=ADDRESSED_NETWORKS,
        saved_clients=[
            {"mac": "aa:aa:aa:aa:aa:01", "use_fixedip": True, "fixed_ip": "192.0.2.10", "network_id": STALE_ID},
            {"mac": "aa:aa:aa:aa:aa:02", "use_fixedip": True, "fixed_ip": "192.0.2.11"},
            {"mac": "aa:aa:aa:aa:aa:03", "use_fixedip": True, "fixed_ip": "192.0.2.12", "network_id": OTHER},
            {"mac": "aa:aa:aa:aa:aa:04", "use_fixedip": True, "fixed_ip": "198.51.100.10", "network_id": NETWORK},
        ],
    )

    result = await manager.get_network_references(network_id)

    assert _listed(result) == [(mac, "fixed_ip") for mac in expected]


@pytest.mark.parametrize("fixed_ip", ["203.0.113.10", "", None])
@pytest.mark.asyncio
async def test_a_fixed_ip_outside_every_subnet_follows_the_saved_network_id(fixed_ip):
    manager = _manager(
        networks=ADDRESSED_NETWORKS,
        saved_clients=[
            {"mac": "aa:aa:aa:aa:aa:01", "use_fixedip": True, "fixed_ip": fixed_ip, "network_id": NETWORK},
            {"mac": "aa:aa:aa:aa:aa:02", "use_fixedip": True, "fixed_ip": fixed_ip, "network_id": STALE_ID},
            {"mac": "aa:aa:aa:aa:aa:03", "use_fixedip": True, "fixed_ip": fixed_ip},
        ],
    )

    result = await manager.get_network_references(NETWORK)

    assert _listed(result) == [("aa:aa:aa:aa:aa:01", "fixed_ip")]


@pytest.mark.asyncio
async def test_connected_comes_from_the_live_network_id():
    manager = _manager(
        saved_clients=[
            {"mac": "aa:aa:aa:aa:aa:01", "network_id": NETWORK},
            {"mac": "AA:AA:AA:AA:AA:02", "network_id": STALE_ID},
            {"mac": "aa:aa:aa:aa:aa:03", "network_id": NETWORK},
        ],
        live_clients=[
            {"mac": "aa:aa:aa:aa:aa:02", "network_id": NETWORK},
            {"mac": "aa:aa:aa:aa:aa:03", "network_id": OTHER},
        ],
    )

    result = await manager.get_network_references(NETWORK)

    assert _listed(result) == [("aa:aa:aa:aa:aa:02", "connected")]


@pytest.mark.parametrize("failed_read", ["saved_clients_error", "live_clients_error"])
@pytest.mark.asyncio
async def test_clients_are_unavailable_when_either_read_fails(failed_read):
    manager = _manager(
        saved_clients=[{"mac": "aa:aa:aa:aa:aa:01", "virtual_network_override_id": NETWORK}] * REST_USER_ROW_CAP,
        **{failed_read: RuntimeError("boom")},
    )

    result = await manager.get_network_references(NETWORK)

    assert result["unavailable"] == ["clients"]
    assert result["partial"] == []
    assert "clients" not in result["references"]
    assert "clients" not in result["counts"]


@pytest.mark.parametrize(
    ("rows", "partial"),
    [(REST_USER_ROW_CAP - 1, []), (REST_USER_ROW_CAP, ["clients"]), (REST_USER_ROW_CAP + 1, ["clients"])],
)
@pytest.mark.asyncio
async def test_a_saved_client_list_at_the_row_cap_is_partial(rows, partial):
    manager = _manager(saved_clients=[{"mac": f"client-{index}"} for index in range(rows)])

    result = await manager.get_network_references(NETWORK)

    assert result["partial"] == partial
    assert result["unavailable"] == []
    assert result["counts"]["clients"] == 0


@pytest.mark.asyncio
async def test_include_clients_false_skips_the_client_read():
    manager = _manager()

    result = await manager.get_network_references(NETWORK, include_clients=False)

    assert "clients" not in result["references"]
    assert "clients" not in result["counts"]
    assert manager._clients.get_all_clients.await_count == 0
    assert manager._clients.get_clients.await_count == 0


@pytest.mark.asyncio
async def test_failed_family_is_unavailable_and_not_counted():
    manager = _manager(wlan_error=RuntimeError("boom"))

    result = await manager.get_network_references(NETWORK)

    assert result["unavailable"] == ["wlans"]
    assert "wlans" not in result["references"]
    assert "wlans" not in result["counts"]
    assert result["counts"]["port_profiles"] == 0


@pytest.mark.asyncio
async def test_a_malformed_entry_makes_its_family_unavailable():
    manager = _manager(wlans=[SimpleNamespace()])

    result = await manager.get_network_references(NETWORK)

    assert result["unavailable"] == ["wlans"]
    assert "wlans" not in result["counts"]


@pytest.mark.asyncio
async def test_empty_result_reports_zero_counts_for_every_family():
    manager = _manager()

    result = await manager.get_network_references(NETWORK)

    assert result["network_id"] == NETWORK
    assert result["name"] == "LAN"
    assert result["unavailable"] == []
    assert result["partial"] == []
    assert result["counts"] == {
        "wlans": 0,
        "port_profiles": 0,
        "device_port_overrides": 0,
        "firewall_policies": 0,
        "clients": 0,
    }
