"""The relay registers each local server's consoles and classification, and routes a call to the server named."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from unifi_mcp_relay.client import RelayClient
from unifi_mcp_relay.config import RelayConfig
from unifi_mcp_relay.discovery import (
    ServerInfo,
    assign_server_keys,
    discover_tools,
    legacy_console_server,
    server_consoles,
)
from unifi_mcp_relay.forwarder import ToolForwarder
from unifi_mcp_relay.protocol import ToolCallMessage, ToolInfo

HOME = {"console": "home", "identity": "mac:02:00:00:00:00:0a", "default_site": "default"}
LAKE = {"console": "lake", "identity": "mac:02:00:00:00:00:0b", "default_site": "cabin"}


def _console_schema(*handles: str, write: bool = False) -> dict:
    one = {"type": "string", "enum": list(handles)}
    console = (
        one if write else {"anyOf": [{"type": "string", "enum": [*handles, "*"]}, {"type": "array", "items": one}]}
    )
    return {"type": "object", "properties": {"console": console}, "required": ["console"]}


def _tool(name: str, schema: dict | None = None) -> ToolInfo:
    return ToolInfo(name=name, description=name, input_schema=schema or {"type": "object", "properties": {}})


class TestServerConsoles:
    def test_a_server_that_publishes_nothing_is_one_unnamed_console(self):
        assert server_consoles(None, [_tool("unifi_list_clients")]) == (None, None)

    def test_a_multi_console_server_registers_its_published_list_in_order(self):
        tools = [
            _tool("unifi_list_clients", _console_schema("home", "lake")),
            _tool("unifi_update_wlan", _console_schema("home", "lake", write=True)),
        ]
        consoles, error = server_consoles([LAKE, HOME], tools)
        assert error is None
        assert consoles == (LAKE, HOME)

    def test_a_lone_named_console_takes_no_console_argument(self):
        assert server_consoles([HOME], [_tool("unifi_list_clients")]) == ((HOME,), None)

    def test_identities_are_registered_in_their_canonical_form(self):
        consoles, _ = server_consoles([{**HOME, "identity": "mac:02-00-00-00-00-0A"}], [_tool("t")])
        assert consoles[0]["identity"] == "mac:02:00:00:00:00:0a"

    @pytest.mark.parametrize(
        ("published", "schemas"),
        [
            # The schema accepts a console the list does not name, or the reverse.
            ([HOME, LAKE], [_console_schema("home", "lake", "barn")]),
            ([HOME, LAKE, {**HOME, "console": "barn", "identity": "mac:02:00:00:00:00:0c"}], [_console_schema("home")]),
            # Tools take a console, but the index publishes only one.
            ([HOME], [_console_schema("home", "lake")]),
            # Several consoles published, but no tool takes one.
            ([HOME, LAKE], [{"type": "object", "properties": {}}]),
            # The list itself is unusable.
            ([], [{"type": "object", "properties": {}}]),
            ("home", [{"type": "object", "properties": {}}]),
            ([{**HOME, "console": "Home"}], [{"type": "object", "properties": {}}]),
            ([HOME, HOME], [_console_schema("home")]),
            ([{**HOME, "identity": "mac:00:00:00:00:00:00"}], [{"type": "object", "properties": {}}]),
        ],
    )
    def test_a_mismatch_is_refused_not_guessed(self, published, schemas):
        consoles, error = server_consoles(published, [_tool(f"t{i}", s) for i, s in enumerate(schemas)])
        assert consoles is None and error

    def test_a_server_older_than_console_publishing_is_legacy_not_an_error(self):
        tools = [_tool("unifi_list_clients", _console_schema("home", "lake"))]

        assert server_consoles(None, tools) == (None, None)
        assert legacy_console_server(None, tools) is True
        assert legacy_console_server(None, [_tool("t")]) is False
        assert legacy_console_server([HOME, LAKE], tools) is False

    def test_an_invalid_default_site_is_dropped_not_trusted(self):
        consoles, _ = server_consoles([{**HOME, "default_site": " lab "}], [_tool("t")])
        assert consoles[0]["default_site"] is None


@pytest.mark.asyncio
async def test_discovery_reads_consoles_and_classification_from_the_index():
    index = {
        "tools": [
            {
                "name": "unifi_list_clients",
                "description": "List clients",
                "schema": {"input": _console_schema("home", "lake")},
                "permission_action": "read",
            },
            {
                "name": "unifi_update_wlan",
                "description": "Update a WLAN",
                "schema": {"input": _console_schema("home", "lake", write=True)},
                "permission_action": "update",
                "risk": "none",
            },
        ],
        "consoles": [HOME, LAKE],
    }

    def route(method, params=None):
        if method == "initialize":
            return {"protocolVersion": "2025-03-26", "serverInfo": {"name": "unifi-network-mcp"}}
        if method == "tools/list":
            return {"tools": [{"name": "unifi_tool_index", "description": "index", "inputSchema": {}}]}
        return {"content": [{"type": "text", "text": json.dumps(index)}]}

    client = MagicMock()
    client.request = AsyncMock(side_effect=route)
    client.notify = AsyncMock()
    client.close = AsyncMock()
    with patch("unifi_mcp_relay.discovery.McpHttpClient", MagicMock(return_value=client)):
        info = await discover_tools("http://192.0.2.10:3000")

    assert info.consoles == (HOME, LAKE) and info.console_error is None
    classified = {tool.name: (tool.permission_action, tool.risk) for tool in info.tools}
    assert classified == {"unifi_list_clients": ("read", None), "unifi_update_wlan": ("update", "none")}
    assert info.registration().to_wire() == {"server": "unifi-network-mcp", "consoles": [HOME, LAKE]}


@pytest.mark.asyncio
async def test_a_server_whose_index_lists_no_consoles_registers_as_legacy_not_an_error():
    # A Network server from before console publishing: its tools take console,
    # its index has no consoles list.
    index = {
        "tools": [
            {
                "name": "unifi_list_clients",
                "description": "List clients",
                "schema": {"input": _console_schema("home", "lake")},
                "permission_action": "read",
            }
        ]
    }

    def route(method, params=None):
        if method == "initialize":
            return {"protocolVersion": "2025-03-26", "serverInfo": {"name": "unifi-network-mcp"}}
        if method == "tools/list":
            return {"tools": [{"name": "unifi_tool_index", "description": "index", "inputSchema": {}}]}
        return {"content": [{"type": "text", "text": json.dumps(index)}]}

    client = MagicMock()
    client.request = AsyncMock(side_effect=route)
    client.notify = AsyncMock()
    client.close = AsyncMock()
    with patch("unifi_mcp_relay.discovery.McpHttpClient", MagicMock(return_value=client)):
        info = await discover_tools("http://192.0.2.10:3000")

    assert info.consoles is None and info.console_error is None and info.legacy_console is True
    assert info.registration().to_wire() == {"server": "unifi-network-mcp", "consoles": None, "legacy_console": True}


def test_servers_sharing_a_name_get_distinct_keys_stamped_on_their_tools():
    first = ServerInfo(name="unifi-network-mcp", url="http://192.0.2.10:3000", tools=[_tool("unifi_list_clients")])
    second = ServerInfo(name="unifi-network-mcp", url="http://192.0.2.11:3000", tools=[_tool("unifi_list_clients")])
    assign_server_keys([first, second])
    assert (first.server_key, second.server_key) == ("unifi-network-mcp", "unifi-network-mcp#2")
    assert second.tools[0].server_origin == "unifi-network-mcp#2"


class TestForwardingToANamedServer:
    @pytest.fixture
    def forwarder(self):
        servers = [
            ServerInfo(name="unifi-network-mcp", url="http://192.0.2.10:3000", tools=[_tool("unifi_list_clients")]),
            ServerInfo(name="unifi-network-mcp", url="http://192.0.2.11:3000", tools=[_tool("unifi_list_clients")]),
        ]
        assign_server_keys(servers)
        return ToolForwarder(servers)

    def test_the_named_server_runs_the_call(self, forwarder):
        assert forwarder.get_server_url("unifi_list_clients", "unifi-network-mcp") == "http://192.0.2.10:3000"
        assert forwarder.get_server_url("unifi_list_clients", "unifi-network-mcp#2") == "http://192.0.2.11:3000"

    @pytest.mark.parametrize("server", ["unifi-protect-mcp", "", 7, ["unifi-network-mcp"]])
    def test_an_unknown_or_malformed_server_is_never_redirected(self, forwarder, server):
        assert forwarder.get_server_url("unifi_list_clients", server) is None

    async def test_a_tool_the_named_server_lacks_is_refused(self, forwarder):
        error = await forwarder.forward_with_error("unifi_update_wlan", {}, server="unifi-network-mcp")
        assert error == "Unknown tool on that server: unifi_update_wlan"

    async def test_arguments_reach_the_server_unchanged(self, forwarder):
        with patch.object(forwarder, "_call", AsyncMock(return_value={"success": True})) as call:
            arguments = {"console": "lake", "confirm": True, "preview_token": "tok"}
            await forwarder.forward_with_error("unifi_list_clients", arguments, server="unifi-network-mcp#2")
        call.assert_awaited_once_with("http://192.0.2.11:3000", "unifi_list_clients", arguments)


@pytest.mark.asyncio
async def test_the_client_hands_the_named_server_to_the_handler():
    client = RelayClient(RelayConfig(relay_url="https://relay.example", relay_token="t", location_name="lake-house"))
    handler = AsyncMock(return_value=({"success": True}, None))
    client._tool_call_handler = handler
    ws = AsyncMock()
    await client._handle_tool_call(ToolCallMessage(call_id="c", tool_name="t", arguments={}, server="s#2"), ws)
    handler.assert_awaited_once_with("t", {}, server="s#2")


@pytest.mark.asyncio
async def test_a_change_in_consoles_alone_is_sent_to_the_worker():
    from unifi_mcp_relay.main import RelaySidecar, _catalog_snapshot

    config = RelayConfig(relay_url="https://relay.example", relay_token="t", location_name="lake-house")
    sidecar = RelaySidecar(config)
    tools = [_tool("unifi_list_clients")]
    for tool in tools:
        tool.server_origin = "unifi-network-mcp"

    async def discover(consoles):
        info = ServerInfo(name="unifi-network-mcp", url="http://192.0.2.10:3000", tools=tools, consoles=consoles)
        with patch("unifi_mcp_relay.main.discover_all", AsyncMock(return_value=[info])):
            with patch("unifi_mcp_relay.main.ToolForwarder", MagicMock(return_value=AsyncMock())):
                await sidecar._discover_catalog()

    await discover(None)
    before = _catalog_snapshot(sidecar._catalog, sidecar._servers)
    await discover((HOME,))
    assert _catalog_snapshot(sidecar._catalog, sidecar._servers) != before
    assert [server.to_wire() for server in sidecar._servers] == [{"server": "unifi-network-mcp", "consoles": [HOME]}]
