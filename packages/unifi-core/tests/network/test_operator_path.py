"""Writes that would cut this server off from the controller are refused when core can tell."""

from __future__ import annotations

import ipaddress
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.exceptions import UniFiValidationError
from unifi_core.network import operator_path
from unifi_core.network.operator_path import (
    local_subnets,
    operator_source_address,
    route_path_refusal,
    traffic_route_destinations,
    vpn_server_path_refusal,
)

NETWORKS = [
    {"_id": "lan", "name": "Default", "purpose": "corporate", "ip_subnet": "192.168.1.1/24"},
    {"_id": "iot", "name": "IoT", "purpose": "corporate", "ip_subnet": "10.20.0.1/24"},
    {"_id": "off", "name": "Old", "purpose": "corporate", "ip_subnet": "10.99.0.1/24", "enabled": False},
    {"_id": "wg", "name": "WireGuard", "purpose": "remote-user-vpn", "ip_subnet": "10.8.0.1/24"},
    {"_id": "wan", "name": "WAN", "purpose": "wan"},
]
SOURCE = ipaddress.ip_address("192.168.1.50")


@pytest.mark.asyncio
async def test_the_source_address_toward_loopback_is_loopback():
    assert await operator_source_address("127.0.0.1", 443) == ipaddress.ip_address("127.0.0.1")


@pytest.mark.asyncio
@pytest.mark.parametrize("host", [None, ""])
async def test_an_unknown_host_has_no_source_address(host):
    assert await operator_source_address(host, 443) is None


def test_local_subnets_are_enabled_lans_only():
    assert [name for name, _ in local_subnets(NETWORKS)] == ["Default", "IoT"]


def test_disabling_the_vpn_server_this_server_connects_through_is_refused():
    server = {"name": "WireGuard", "ip_subnet": "10.8.0.1/24"}
    reason = vpn_server_path_refusal(server, ipaddress.ip_address("10.8.0.5"))
    assert reason and "10.8.0.5" in reason


@pytest.mark.parametrize("source", [None, "192.168.1.50", "fd00::5"])
def test_another_vpn_server_or_an_unknown_source_passes(source):
    server = {"name": "WireGuard", "ip_subnet": "10.8.0.1/24"}
    assert vpn_server_path_refusal(server, ipaddress.ip_address(source) if source else None) is None


def test_a_static_route_inside_a_local_network_is_refused():
    destination = ipaddress.ip_network("192.168.1.0/25")
    assert route_path_refusal([destination], local_subnets(NETWORKS), "static route", within_only=True)


def test_a_wider_static_route_loses_to_the_connected_route_and_passes():
    destination = ipaddress.ip_network("192.168.0.0/16")
    assert route_path_refusal([destination], local_subnets(NETWORKS), "static route", within_only=True) is None


def test_a_traffic_route_overlapping_a_local_network_is_refused():
    destination = ipaddress.ip_network("192.168.0.0/16")
    assert route_path_refusal([destination], local_subnets(NETWORKS), "traffic route")


def test_a_route_to_a_disabled_network_or_a_vpn_pool_passes():
    destinations = [ipaddress.ip_network("10.99.0.0/24"), ipaddress.ip_network("10.8.0.0/24")]
    assert route_path_refusal(destinations, local_subnets(NETWORKS), "traffic route") is None


def test_traffic_route_destinations_cover_addresses_and_ranges():
    route = {
        "matching_target": "IP",
        "ip_addresses": [{"ip_or_subnet": "1.1.1.1"}, {"ip_or_subnet": "10.20.0.0/24"}],
        "ip_ranges": [{"ip_start": "192.168.1.10", "ip_stop": "192.168.1.11"}],
    }
    assert [str(n) for n in traffic_route_destinations(route)] == [
        "1.1.1.1/32",
        "10.20.0.0/24",
        "192.168.1.10/31",
    ]
    assert traffic_route_destinations({**route, "matching_target": "DOMAIN"}) == []


# --- manager wiring -------------------------------------------------------------


def _connection(**responses):
    conn = MagicMock()
    conn.site = "default"
    conn.host = "controller.test"
    conn.port = 443
    conn.ensure_connected = AsyncMock(return_value=True)
    conn.get_cached = MagicMock(return_value=None)

    async def request(api_request):
        if api_request.path in responses:
            return responses[api_request.path]
        raise AssertionError(f"unexpected request {api_request.method} {api_request.path}")

    conn.request = AsyncMock(side_effect=request)
    return conn


@pytest.fixture
def source(monkeypatch):
    lookup = AsyncMock(return_value=SOURCE)
    for module in ("client_manager", "vpn_manager"):
        monkeypatch.setattr(f"unifi_core.network.managers.{module}.connection_source_address", lookup)
    monkeypatch.setattr(operator_path, "connection_source_address", lookup)
    return lookup


@pytest.mark.asyncio
async def test_blocking_the_client_this_server_runs_on_is_refused(source):
    from unifi_core.network.managers.client_manager import ClientManager

    mgr = ClientManager(_connection())
    mgr.get_client_details = AsyncMock(
        return_value=SimpleNamespace(raw={"mac": "aa:bb:cc:dd:ee:ff", "ip": "192.168.1.50"})
    )
    with pytest.raises(UniFiValidationError, match="cut this server off"):
        await mgr.block_client("aa:bb:cc:dd:ee:ff")
    mgr._connection.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_blocking_another_client_is_not_refused(source):
    from unifi_core.network.managers.client_manager import ClientManager

    mgr = ClientManager(_connection())
    mgr.get_client_details = AsyncMock(
        return_value=SimpleNamespace(raw={"mac": "aa:bb:cc:dd:ee:ff", "last_ip": "192.168.1.9"})
    )
    await mgr.check_block_client("aa:bb:cc:dd:ee:ff")


@pytest.mark.asyncio
async def test_disabling_the_vpn_server_this_server_uses_is_refused_but_enabling_is_not(source):
    from unifi_core.network.managers.vpn_manager import VpnManager

    source.return_value = ipaddress.ip_address("10.8.0.5")
    mgr = VpnManager(_connection())
    server = {"_id": "wg", "name": "WireGuard", "ip_subnet": "10.8.0.1/24", "enabled": True}
    mgr.get_vpn_server_details = AsyncMock(return_value=server)
    mgr._update_vpn_config = AsyncMock(return_value=SimpleNamespace(success=True))
    with pytest.raises(UniFiValidationError, match="client pool"):
        await mgr.update_vpn_server_state("wg", False)
    mgr._update_vpn_config.assert_not_awaited()
    await mgr.update_vpn_server_state("wg", True)
    mgr._update_vpn_config.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_static_route_into_a_local_network_is_refused_before_writing():
    from unifi_core.network.managers.routing_manager import RoutingManager

    mgr = RoutingManager(_connection(**{"/rest/networkconf": NETWORKS}))
    with pytest.raises(UniFiValidationError, match="Default"):
        await mgr.create_route("steal", "192.168.1.0/24", "10.20.0.2")
    assert all(call.args[0].method == "get" for call in mgr._connection.request.await_args_list)


@pytest.mark.asyncio
async def test_a_disabled_static_route_is_not_judged():
    from unifi_core.network.managers.routing_manager import RoutingManager

    mgr = RoutingManager(_connection(**{"/rest/routing": [{"_id": "r1"}]}))
    await mgr.create_route("parked", "192.168.1.0/24", "10.20.0.2", enabled=False)


@pytest.mark.asyncio
async def test_a_traffic_route_to_a_local_network_is_refused():
    from unifi_core.network.managers.traffic_route_manager import (
        TrafficRouteManager,
        TrafficRoutePreflightError,
    )

    network_manager = MagicMock()
    network_manager.get_networks = AsyncMock(return_value=NETWORKS)
    mgr = TrafficRouteManager(_connection(), network_manager)
    route = {"enabled": True, "matching_target": "IP", "ip_addresses": [{"ip_or_subnet": "10.20.0.0/16"}]}
    with pytest.raises(TrafficRoutePreflightError, match="IoT"):
        await mgr.check_traffic_route_destinations(route)
    # An already-enabled route with the same destinations is not re-judged.
    await mgr.check_traffic_route_destinations({**route, "description": "renamed"}, existing=route)
