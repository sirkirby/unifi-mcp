"""Each static route says where it sends its traffic, and a next hop is only offered where it has one."""

import asyncio

import pytest
from fake_controller import FakeController, closed_port, run_stdio_server, tool_payload

WAN_ID = "64b0c0ffee00000000000099"
ROUTES = [
    {
        "_id": "64b0c0ffee00000000000001",
        "enabled": True,
        "name": "Out of the second WAN",
        "static-route_interface": WAN_ID,
        "static-route_network": "198.51.100.0/24",
        "static-route_type": "interface-route",
        "type": "static-route",
    },
    {
        "_id": "64b0c0ffee00000000000002",
        "enabled": True,
        "name": "Lab",
        "static-route_distance": 1,
        "static-route_network": "203.0.113.0/24",
        "static-route_nexthop": "192.0.2.1",
        "static-route_type": "nexthop-route",
        "type": "static-route",
    },
]


async def ask(tmp_path, dispatcher, tool, arguments):
    console = FakeController("network", network_rows={"/rest/routing": ROUTES})
    port = closed_port()
    await console.start(port, tmp_path)
    try:
        run = await asyncio.to_thread(
            run_stdio_server,
            tmp_path,
            module="unifi_network_mcp",
            env_prefix="NETWORK",
            port=port,
            tool=dispatcher,
            arguments={"tool": tool, "arguments": arguments},
            wait_seconds=15.0,
        )
    finally:
        await console.close()
    return tool_payload(run["call"])


async def test_a_route_to_an_interface_names_it(tmp_path):
    payload = await ask(tmp_path, "unifi_read", "unifi_list_routes", {})
    where = [(r["name"], r["route_type"], r["interface"], r["gateway"]) for r in payload["routes"]]
    assert where == [
        ("Out of the second WAN", "interface-route", WAN_ID, None),
        ("Lab", "nexthop-route", None, "192.0.2.1"),
    ]


@pytest.mark.parametrize("route, offered", [(ROUTES[0], False), (ROUTES[1], True)], ids=["interface", "next hop"])
async def test_the_preview_offers_a_next_hop_only_where_the_route_uses_one(tmp_path, route, offered):
    change = {"route_id": route["_id"], "nexthop": "192.0.2.9"}
    payload = await ask(tmp_path, "unifi_disrupt", "unifi_update_route", change)
    assert payload["success"] is offered, payload
    if offered:
        assert payload["requires_confirmation"] is True
    else:
        assert "sends traffic to an interface" in payload["error"]
