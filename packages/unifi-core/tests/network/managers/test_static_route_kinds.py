"""What a caller learns about a static route, and can change on it, depends on where the route sends its traffic."""

import pytest
from fake_controller import FAKE_PASSWORD, FAKE_USERNAME, FakeController, closed_port
from unifi_core.exceptions import UniFiValidationError
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.network.managers.routing_manager import RoutingManager

# As Network 11 stores them: a route to an interface has no next hop and no distance.
INTERFACE_ROUTE = {
    "_id": "64b0c0ffee00000000000001",
    "enabled": True,
    "gateway_device": "02:00:00:00:00:01",
    "gateway_type": "default",
    "name": "Out of the second WAN",
    "static-route_interface": "64b0c0ffee00000000000099",
    "static-route_network": "198.51.100.0/24",
    "static-route_type": "interface-route",
    "type": "static-route",
}
NEXT_HOP_ROUTE = {
    "_id": "64b0c0ffee00000000000002",
    "enabled": True,
    "name": "Lab",
    "static-route_distance": 1,
    "static-route_network": "203.0.113.0/24",
    "static-route_nexthop": "192.0.2.1",
    "static-route_type": "nexthop-route",
    "type": "static-route",
}


@pytest.fixture
async def console(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "direct")
    console = FakeController("network", network_rows={"/rest/routing": [INTERFACE_ROUTE, NEXT_HOP_ROUTE]})
    port = closed_port()
    await console.start(port, tmp_path)
    connection = ConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=port)
    console.routing = RoutingManager(connection)
    yield console
    await connection.close()
    await console.close()


async def test_a_next_hop_is_refused_on_a_route_that_would_ignore_it(console):
    with pytest.raises(UniFiValidationError, match="interface-route.*uses no next hop"):
        await console.routing.update_route(INTERFACE_ROUTE["_id"], static_route_nexthop="192.0.2.7")
    assert console.writes == []


@pytest.mark.parametrize(
    "route, change, stored",
    [
        (INTERFACE_ROUTE, {"name": "Backup WAN"}, {"name": "Backup WAN"}),
        (NEXT_HOP_ROUTE, {"static_route_nexthop": "192.0.2.7"}, {"static-route_nexthop": "192.0.2.7"}),
    ],
)
async def test_other_changes_reach_the_console_and_keep_the_rest_of_the_route(console, route, change, stored):
    assert await console.routing.update_route(route["_id"], **change)
    [(method, path, body)] = console.writes
    assert method == "PUT" and path.endswith("/rest/routing/" + route["_id"])
    assert body == {**route, **stored}
