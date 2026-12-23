"""Tests for MCP protocol tool discovery."""

from __future__ import annotations

import asyncio
import base64
from importlib.metadata import version
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from unifi_mcp_relay.discovery import (
    LEGACY_MCP_PROTOCOL_REVISION,
    McpHttpClient,
    _build_tools_from_index,
    _build_tools_from_list,
    _relay_client_info,
)
from unifi_mcp_shared.protocol import DEFAULT_MCP_PROTOCOL_REVISION, RELAY_CLIENT_NAME


@pytest.fixture
def mock_mcp_client():
    """Create a mock McpHttpClient that routes requests by method name."""

    def make_mock(side_effect_fn):
        mock_cls = MagicMock()
        mock_instance = MagicMock()
        mock_instance.request = AsyncMock(side_effect=side_effect_fn)
        mock_instance.notify = AsyncMock()
        mock_instance.close = AsyncMock()
        mock_instance.session_id = "session-abc-123"
        mock_instance.protocol_version = LEGACY_MCP_PROTOCOL_REVISION
        mock_cls.return_value = mock_instance
        return mock_cls, mock_instance

    return make_mock


class FakeResponse:
    def __init__(self, payload: dict | None = None, *, headers: dict | None = None, status: int = 200) -> None:
        self._payload = payload or {}
        self.headers = headers or {}
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientResponseError(MagicMock(), (), status=self.status)

    async def json(self) -> dict:
        return self._payload


class FakeSession:
    closed = False

    def __init__(self, responses: list[FakeResponse]) -> None:
        self._responses = list(responses)
        self.posts: list[dict] = []

    def post(self, url: str, *, json: dict, headers: dict, allow_redirects: bool = True):
        self.posts.append({"url": url, "json": json, "headers": headers})
        return self._responses.pop(0)


def test_relay_client_info_matches_current_initialize_metadata():
    info = _relay_client_info()
    # Servers know the relay by this name, and pass it pictures as data.
    assert info["name"] == RELAY_CLIENT_NAME

    assert info["name"] == "unifi-mcp-relay"
    assert info["title"] == "UniFi MCP Relay"
    assert info["version"] == version("unifi-mcp-relay")
    assert info["websiteUrl"] == "https://github.com/sirkirby/unifi-mcp"
    assert [icon["sizes"] for icon in info["icons"]] == [["48x48"], ["96x96"], ["192x192"]]
    assert {icon["mimeType"] for icon in info["icons"]} == {"image/png"}
    assert base64.b64decode(info["icons"][0]["src"].removeprefix("data:image/png;base64,")).startswith(
        b"\x89PNG\r\n\x1a\n"
    )


def test_discovery_filters_support_tools_from_index_and_eager_list():
    index = _build_tools_from_index(
        {
            "tools": [
                {"name": "unifi_tool_index", "schema": {"input": {}}},
                {"name": "unifi_get_support_bundle", "schema": {"input": {}}},
            ]
        },
        "unifi-network-mcp",
    )
    listed = _build_tools_from_list(
        [
            {"name": "protect_get_support_bundle", "inputSchema": {}},
            {"name": "protect_tool_index", "inputSchema": {}},
        ],
        "unifi-protect-mcp",
    )

    assert [tool.name for tool in index] == ["unifi_tool_index"]
    assert [tool.name for tool in listed] == ["protect_tool_index"]


@pytest.mark.asyncio
async def test_discover_tools_uses_current_initialize_flow_before_tools_list(mock_mcp_client):
    """Current discovery initializes, sends initialized, then lists tools."""

    calls: list[str] = []

    def route_request(method, params=None):
        calls.append(method)
        if method == "initialize":
            assert params["protocolVersion"] == DEFAULT_MCP_PROTOCOL_REVISION
            return {
                "protocolVersion": DEFAULT_MCP_PROTOCOL_REVISION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "unifi-network-mcp", "version": "1.0.0"},
            }
        if method == "tools/list":
            return {"tools": []}
        raise ValueError(f"Unexpected method: {method}")

    mock_cls, mock_instance = mock_mcp_client(route_request)

    async def route_notify(method, params=None):
        calls.append(method)

    mock_instance.notify.side_effect = route_notify

    with patch("unifi_mcp_relay.discovery.McpHttpClient", mock_cls):
        from unifi_mcp_relay.discovery import discover_tools

        result = await discover_tools("http://localhost:3000")

    assert result is not None
    assert result.name == "unifi-network-mcp"
    # Resources are listed last; this server lists none (the mock refuses the method).
    assert calls == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "resources/list",
        "resources/templates/list",
    ]
    mock_instance.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_http_client_sends_negotiated_protocol_version_after_initialize():
    session = FakeSession(
        [
            FakeResponse(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "protocolVersion": DEFAULT_MCP_PROTOCOL_REVISION,
                        "serverInfo": {"name": "server"},
                    },
                },
                headers={"mcp-session-id": "session-123"},
            ),
            FakeResponse(status=202),
            FakeResponse({"jsonrpc": "2.0", "id": 2, "result": {"tools": []}}),
        ]
    )
    client = McpHttpClient("http://localhost:3000")
    client._session = session

    await client.request("initialize", {"protocolVersion": DEFAULT_MCP_PROTOCOL_REVISION})
    await client.notify("notifications/initialized")
    await client.request("tools/list")

    assert session.posts[0]["headers"].get("MCP-Protocol-Version") is None
    assert session.posts[1]["headers"]["MCP-Protocol-Version"] == DEFAULT_MCP_PROTOCOL_REVISION
    assert session.posts[1]["headers"]["MCP-Session-Id"] == "session-123"
    assert session.posts[2]["headers"]["MCP-Protocol-Version"] == DEFAULT_MCP_PROTOCOL_REVISION
    assert session.posts[2]["headers"]["MCP-Session-Id"] == "session-123"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "init_result",
    [
        {"protocolVersion": LEGACY_MCP_PROTOCOL_REVISION},
        {"serverInfo": {"name": "old-server"}},
    ],
)
async def test_http_client_preserves_older_or_omitted_protocol_version(init_result):
    session = FakeSession(
        [
            FakeResponse({"jsonrpc": "2.0", "id": 1, "result": init_result}),
            FakeResponse({"jsonrpc": "2.0", "id": 2, "result": {"tools": []}}),
        ]
    )
    client = McpHttpClient("http://localhost:3000")
    client._session = session

    await client.request("initialize", {"protocolVersion": DEFAULT_MCP_PROTOCOL_REVISION})
    await client.request("tools/list")

    assert client.protocol_version == LEGACY_MCP_PROTOCOL_REVISION
    assert session.posts[1]["headers"]["MCP-Protocol-Version"] == LEGACY_MCP_PROTOCOL_REVISION


@pytest.mark.asyncio
async def test_discover_tools_lazy_mode(mock_mcp_client):
    """Discover tools via lazy mode: initialize -> tools/list (meta-tools) -> _tool_index call."""

    # Simulate a lazy-mode server: tools/list returns meta-tools only,
    # and the tool_index call returns the full catalog.
    tool_index_result = {
        "tools": [
            {
                "name": "unifi_list_clients",
                "title": "List Clients",
                "description": "List all connected clients",
                "schema": {"input": {"type": "object", "properties": {"compact": {"type": "boolean"}}}},
                "annotations": {"readOnlyHint": True, "openWorldHint": False},
            },
            {
                "name": "unifi_get_device_details",
                "description": "Get details for a specific device",
                "schema": {"input": {"type": "object", "properties": {"device_id": {"type": "string"}}}},
                "annotations": {"readOnlyHint": True, "openWorldHint": False},
            },
        ],
        "count": 2,
    }

    def route_request(method, params=None):
        if method == "initialize":
            assert params["protocolVersion"] == DEFAULT_MCP_PROTOCOL_REVISION
            assert params["clientInfo"]["name"] == "unifi-mcp-relay"
            assert params["clientInfo"]["title"] == "UniFi MCP Relay"
            assert params["clientInfo"]["version"] == version("unifi-mcp-relay")
            assert params["clientInfo"]["websiteUrl"] == "https://github.com/sirkirby/unifi-mcp"
            assert [icon["sizes"] for icon in params["clientInfo"]["icons"]] == [["48x48"], ["96x96"], ["192x192"]]
            assert {icon["mimeType"] for icon in params["clientInfo"]["icons"]} == {"image/png"}
            assert base64.b64decode(
                params["clientInfo"]["icons"][0]["src"].removeprefix("data:image/png;base64,")
            ).startswith(b"\x89PNG\r\n\x1a\n")
            return {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": "unifi-network-mcp", "version": "1.0.0"},
            }
        elif method == "tools/list":
            return {
                "tools": [
                    {
                        "name": "unifi_tool_index",
                        "description": "Discover available tools",
                        "inputSchema": {"type": "object", "properties": {}},
                    },
                    {
                        "name": "unifi_execute",
                        "description": "Execute a tool by name",
                        "inputSchema": {"type": "object", "properties": {"tool_name": {"type": "string"}}},
                    },
                    {
                        "name": "unifi_load_tools",
                        "description": "Load lazy tools",
                        "inputSchema": {"type": "object", "properties": {"tools": {"type": "array"}}},
                    },
                ]
            }
        elif method == "tools/call":
            assert params["name"] == "unifi_tool_index"
            return {
                "content": [{"type": "text", "text": __import__("json").dumps(tool_index_result)}],
                "isError": False,
            }
        raise ValueError(f"Unexpected method: {method}")

    mock_cls, mock_instance = mock_mcp_client(route_request)

    with patch("unifi_mcp_relay.discovery.McpHttpClient", mock_cls):
        from unifi_mcp_relay.discovery import discover_tools

        result = await discover_tools("http://localhost:3000")

    assert result is not None
    assert result.name == "unifi-network-mcp"
    assert result.url == "http://localhost:3000"
    assert result.session_id == "session-abc-123"
    assert result.protocol_version == LEGACY_MCP_PROTOCOL_REVISION
    assert result.lazy_load_tool_name == "unifi_load_tools"
    assert len(result.tools) == 2

    # Verify tools are properly converted to ToolInfo with server_origin
    tool_names = {t.name for t in result.tools}
    assert tool_names == {"unifi_list_clients", "unifi_get_device_details"}

    clients_tool = next(t for t in result.tools if t.name == "unifi_list_clients")
    assert clients_tool.title == "List Clients"
    assert clients_tool.description == "List all connected clients"
    assert clients_tool.input_schema == {"type": "object", "properties": {"compact": {"type": "boolean"}}}
    assert clients_tool.annotations == {"readOnlyHint": True, "openWorldHint": False}
    assert clients_tool.server_origin == "unifi-network-mcp"

    # Verify client was closed
    mock_instance.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_discover_tools_identifies_tool_index_by_suffix(mock_mcp_client):
    """Discovery finds protect_tool_index by _tool_index suffix, not hardcoded prefix."""

    tool_index_result = {
        "tools": [
            {
                "name": "protect_list_cameras",
                "description": "List all cameras",
                "schema": {"input": {"type": "object", "properties": {}}},
                "annotations": {"readOnlyHint": True},
            },
        ],
        "count": 1,
    }

    def route_request(method, params=None):
        if method == "initialize":
            return {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": "unifi-protect-mcp", "version": "0.2.0"},
            }
        elif method == "tools/list":
            return {
                "tools": [
                    {
                        "name": "protect_tool_index",
                        "description": "Discover available tools",
                        "inputSchema": {"type": "object", "properties": {}},
                    },
                    {
                        "name": "protect_execute",
                        "description": "Execute a tool",
                        "inputSchema": {"type": "object", "properties": {}},
                    },
                    {
                        "name": "protect_load_tools",
                        "description": "Load lazy tools",
                        "inputSchema": {"type": "object", "properties": {"tools": {"type": "array"}}},
                    },
                ]
            }
        elif method == "tools/call":
            assert params["name"] == "protect_tool_index"
            return {
                "content": [{"type": "text", "text": __import__("json").dumps(tool_index_result)}],
                "isError": False,
            }
        raise ValueError(f"Unexpected method: {method}")

    mock_cls, mock_instance = mock_mcp_client(route_request)

    with patch("unifi_mcp_relay.discovery.McpHttpClient", mock_cls):
        from unifi_mcp_relay.discovery import discover_tools

        result = await discover_tools("http://localhost:3001")

    assert result is not None
    assert result.name == "unifi-protect-mcp"
    assert result.lazy_load_tool_name == "protect_load_tools"
    assert len(result.tools) == 1
    assert result.tools[0].name == "protect_list_cameras"
    assert result.tools[0].server_origin == "unifi-protect-mcp"


@pytest.mark.asyncio
async def test_discover_tools_eager_mode_fallback(mock_mcp_client):
    """When no _tool_index tool is found, fall back to using tools/list directly (eager mode)."""

    def route_request(method, params=None):
        if method == "initialize":
            return {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "custom-mcp-server", "version": "0.1.0"},
            }
        elif method == "tools/list":
            return {
                "tools": [
                    {
                        "name": "my_custom_tool",
                        "title": "My Custom Tool",
                        "description": "A custom tool",
                        "inputSchema": {"type": "object", "properties": {"arg": {"type": "string"}}},
                        "annotations": {"readOnlyHint": True, "destructiveHint": False},
                    },
                    {
                        "name": "another_tool",
                        "description": "Another tool",
                        "inputSchema": {"type": "object", "properties": {}},
                    },
                ]
            }
        raise ValueError(f"Unexpected method: {method}")

    mock_cls, mock_instance = mock_mcp_client(route_request)

    with patch("unifi_mcp_relay.discovery.McpHttpClient", mock_cls):
        from unifi_mcp_relay.discovery import discover_tools

        result = await discover_tools("http://localhost:4000")

    assert result is not None
    assert result.name == "custom-mcp-server"
    assert len(result.tools) == 2

    custom_tool = next(t for t in result.tools if t.name == "my_custom_tool")
    assert custom_tool.title == "My Custom Tool"
    assert custom_tool.annotations == {"readOnlyHint": True, "destructiveHint": False}
    assert custom_tool.server_origin == "custom-mcp-server"

    another_tool = next(t for t in result.tools if t.name == "another_tool")
    assert another_tool.annotations is None
    assert another_tool.server_origin == "custom-mcp-server"


@pytest.mark.asyncio
async def test_discover_tools_warmed_lazy_mode_still_uses_full_index(mock_mcp_client):
    """A partially loaded lazy server must retain its full indexed catalog."""

    def route_request(method, params=None):
        if method == "initialize":
            return {
                "protocolVersion": LEGACY_MCP_PROTOCOL_REVISION,
                "serverInfo": {"name": "unifi-network-mcp", "version": "1.0.0"},
            }
        if method == "tools/list":
            return {
                "tools": [
                    {"name": "unifi_tool_index", "description": "Index", "inputSchema": {"type": "object"}},
                    {"name": "unifi_execute", "description": "Execute", "inputSchema": {"type": "object"}},
                    {"name": "unifi_batch", "description": "Batch", "inputSchema": {"type": "object"}},
                    {"name": "unifi_batch_status", "description": "Status", "inputSchema": {"type": "object"}},
                    {"name": "unifi_load_tools", "description": "Load", "inputSchema": {"type": "object"}},
                    {
                        "name": "unifi_list_clients",
                        "description": "Already loaded directly",
                        "inputSchema": {"type": "object"},
                    },
                ]
            }
        if method == "tools/call":
            assert params == {"name": "unifi_tool_index", "arguments": {"include_schemas": True}}
            return {
                "content": [
                    {
                        "type": "text",
                        "text": __import__("json").dumps(
                            {
                                "tools": [
                                    {
                                        "name": "unifi_list_clients",
                                        "description": "List clients",
                                        "schema": {"input": {"type": "object"}},
                                        "annotations": {"readOnlyHint": True, "openWorldHint": False},
                                    },
                                    {
                                        "name": "unifi_list_devices",
                                        "description": "List devices",
                                        "schema": {"input": {"type": "object"}},
                                        "annotations": {"readOnlyHint": True, "openWorldHint": False},
                                    },
                                ]
                            }
                        ),
                    }
                ]
            }
        raise AssertionError(f"Unexpected call: {method}")

    mock_cls, mock_instance = mock_mcp_client(route_request)
    with patch("unifi_mcp_relay.discovery.McpHttpClient", mock_cls):
        from unifi_mcp_relay.discovery import discover_tools

        result = await discover_tools("http://localhost:3000")

    assert result is not None
    assert result.lazy_load_tool_name == "unifi_load_tools"
    assert [call.args[0] for call in mock_instance.request.await_args_list] == [
        "initialize",
        "tools/list",
        "tools/call",
        "resources/list",
        "resources/templates/list",
    ]
    assert {tool.name for tool in result.tools} == {"unifi_list_clients", "unifi_list_devices"}
    assert all(tool.annotations == {"readOnlyHint": True, "openWorldHint": False} for tool in result.tools)


@pytest.mark.asyncio
async def test_discover_tools_overlays_direct_annotations_missing_from_legacy_index(mock_mcp_client):
    """A current relay must preserve annotations from older eager servers."""

    def route_request(method, params=None):
        if method == "initialize":
            return {
                "protocolVersion": LEGACY_MCP_PROTOCOL_REVISION,
                "serverInfo": {"name": "unifi-network-mcp", "version": "0.27.0"},
            }
        if method == "tools/list":
            return {
                "tools": [
                    {"name": "unifi_tool_index", "description": "Index", "inputSchema": {"type": "object"}},
                    {
                        "name": "unifi_list_clients",
                        "title": "List Clients",
                        "description": "Direct eager description",
                        "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}},
                        "annotations": {"readOnlyHint": True, "openWorldHint": False},
                    },
                ]
            }
        if method == "tools/call":
            assert params == {"name": "unifi_tool_index", "arguments": {"include_schemas": True}}
            return {
                "content": [
                    {
                        "type": "text",
                        "text": __import__("json").dumps(
                            {
                                "tools": [
                                    {
                                        "name": "unifi_list_clients",
                                        "description": "Indexed description",
                                        "schema": {"input": {"type": "object"}},
                                    }
                                ]
                            }
                        ),
                    }
                ]
            }
        raise AssertionError(f"Unexpected call: {method}")

    mock_cls, _ = mock_mcp_client(route_request)
    with patch("unifi_mcp_relay.discovery.McpHttpClient", mock_cls):
        from unifi_mcp_relay.discovery import discover_tools

        result = await discover_tools("http://localhost:3000")

    assert result is not None
    assert [tool.name for tool in result.tools] == ["unifi_list_clients"]
    tool = result.tools[0]
    assert tool.description == "Indexed description"
    assert tool.title == "List Clients"
    assert tool.input_schema == {"type": "object"}
    assert tool.annotations == {"readOnlyHint": True, "openWorldHint": False}


@pytest.mark.asyncio
async def test_discover_tools_meta_only_mode_calls_index_without_load_tools(mock_mcp_client):
    """Four canonical meta-tools without load-tools is meta-only, not eager."""

    def route_request(method, params=None):
        if method == "initialize":
            return {
                "protocolVersion": LEGACY_MCP_PROTOCOL_REVISION,
                "serverInfo": {"name": "unifi-network-mcp", "version": "1.0.0"},
            }
        if method == "tools/list":
            return {
                "tools": [
                    {"name": name, "description": name, "inputSchema": {"type": "object"}}
                    for name in (
                        "unifi_tool_index",
                        "unifi_execute",
                        "unifi_batch",
                        "unifi_batch_status",
                    )
                ]
            }
        if method == "tools/call":
            assert params == {"name": "unifi_tool_index", "arguments": {"include_schemas": True}}
            return {
                "content": [
                    {
                        "type": "text",
                        "text": __import__("json").dumps(
                            {
                                "tools": [
                                    {
                                        "name": "unifi_list_clients",
                                        "description": "List clients",
                                        "schema": {"input": {"type": "object"}},
                                        "annotations": {"readOnlyHint": True, "openWorldHint": False},
                                    }
                                ]
                            }
                        ),
                    }
                ]
            }
        raise AssertionError(f"Unexpected call: {method}")

    mock_cls, mock_instance = mock_mcp_client(route_request)
    with patch("unifi_mcp_relay.discovery.McpHttpClient", mock_cls):
        from unifi_mcp_relay.discovery import discover_tools

        result = await discover_tools("http://localhost:3000")

    assert result is not None
    assert result.lazy_load_tool_name is None
    assert [call.args[0] for call in mock_instance.request.await_args_list] == [
        "initialize",
        "tools/list",
        "tools/call",
        "resources/list",
        "resources/templates/list",
    ]
    assert result.tools[0].annotations == {"readOnlyHint": True, "openWorldHint": False}


@pytest.mark.asyncio
async def test_discover_all_concurrent(mock_mcp_client):
    """discover_all runs multiple servers concurrently and collects results."""

    call_count = 0

    def route_request(method, params=None):
        nonlocal call_count
        if method == "initialize":
            call_count += 1
            return {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": f"server-{call_count}", "version": "1.0.0"},
            }
        elif method == "tools/list":
            return {
                "tools": [
                    {
                        "name": f"tool_{call_count}",
                        "description": "A tool",
                        "inputSchema": {"type": "object", "properties": {}},
                    }
                ]
            }
        raise ValueError(f"Unexpected method: {method}")

    mock_cls, mock_instance = mock_mcp_client(route_request)

    with patch("unifi_mcp_relay.discovery.McpHttpClient", mock_cls):
        from unifi_mcp_relay.discovery import discover_all

        results = await discover_all(["http://localhost:3000", "http://localhost:3001"])

    # Both servers should be discovered (results may vary due to mock sharing)
    assert len(results) >= 1


@pytest.mark.asyncio
async def test_discover_all_handles_failures(mock_mcp_client):
    """discover_all logs failures and returns only successful results."""

    def route_request(method, params=None):
        raise ConnectionError("Connection refused")

    mock_cls, mock_instance = mock_mcp_client(route_request)

    with patch("unifi_mcp_relay.discovery.McpHttpClient", mock_cls):
        from unifi_mcp_relay.discovery import discover_all

        results = await discover_all(["http://localhost:3000", "http://localhost:3001"])

    assert results == []


def recovered_session_responses() -> list[FakeResponse]:
    return [
        FakeResponse(
            {"result": {"protocolVersion": DEFAULT_MCP_PROTOCOL_REVISION}},
            headers={"mcp-session-id": "fresh"},
        ),
        FakeResponse(status=202),
    ]


@pytest.mark.asyncio
async def test_http_client_recovers_expired_session_without_stale_headers():
    session = FakeSession(
        [
            FakeResponse(status=404),
            *recovered_session_responses(),
            FakeResponse({"result": {"ok": True}}),
        ]
    )
    client = McpHttpClient("http://localhost:3000", "expired", LEGACY_MCP_PROTOCOL_REVISION)
    client._session = session

    assert await client.request("tools/call", {"name": "mutate", "arguments": {"confirm": True}}) == {"ok": True}
    assert [post["json"]["method"] for post in session.posts] == [
        "tools/call",
        "initialize",
        "notifications/initialized",
        "tools/call",
    ]
    assert "MCP-Session-Id" not in session.posts[1]["headers"]
    assert "MCP-Protocol-Version" not in session.posts[1]["headers"]
    assert session.posts[-1]["headers"]["MCP-Session-Id"] == "fresh"
    assert session.posts[-1]["headers"]["MCP-Protocol-Version"] == DEFAULT_MCP_PROTOCOL_REVISION
    assert session.posts[0]["json"]["params"] == session.posts[-1]["json"]["params"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 429, 500, 503])
async def test_http_client_does_not_replay_other_http_errors(status):
    session = FakeSession([FakeResponse(status=status)])
    client = McpHttpClient("http://localhost:3000", "existing", DEFAULT_MCP_PROTOCOL_REVISION)
    client._session = session
    with pytest.raises(aiohttp.ClientResponseError) as error:
        await client.request("tools/call", {"name": "mutate"})
    assert error.value.status == status
    assert len(session.posts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [asyncio.TimeoutError(), aiohttp.ServerDisconnectedError()])
async def test_http_client_does_not_replay_uncertain_transport_failures(error):
    client = McpHttpClient("http://localhost:3000", "existing", DEFAULT_MCP_PROTOCOL_REVISION)
    with patch.object(client, "_request_once", AsyncMock(side_effect=error)) as send:
        with pytest.raises(type(error)):
            await client.request("tools/call", {"name": "mutate"})
    send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("method,session_id", [("initialize", "existing"), ("tools/call", None)])
async def test_http_client_does_not_recover_404_without_an_established_session(method, session_id):
    session = FakeSession([FakeResponse(status=404)])
    client = McpHttpClient("http://localhost:3000", session_id)
    client._session = session
    with pytest.raises(aiohttp.ClientResponseError):
        await client.request(method)
    assert len(session.posts) == 1


@pytest.mark.asyncio
async def test_http_client_retries_expired_request_at_most_once():
    session = FakeSession([FakeResponse(status=404), *recovered_session_responses(), FakeResponse(status=404)])
    client = McpHttpClient("http://localhost:3000", "expired", DEFAULT_MCP_PROTOCOL_REVISION)
    client._session = session
    with pytest.raises(aiohttp.ClientResponseError):
        await client.request("tools/call", {"name": "mutate"})
    assert len(session.posts) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_notification", [False, True])
async def test_http_client_can_recover_on_later_call_after_failed_handshake(fail_notification):
    initial = recovered_session_responses()[:1] if fail_notification else []
    session = FakeSession(
        [
            FakeResponse(status=404),
            *initial,
            FakeResponse(status=503),
            FakeResponse(status=404),
            *recovered_session_responses(),
            FakeResponse({"result": {"ok": True}}),
        ]
    )
    client = McpHttpClient("http://localhost:3000", "expired", LEGACY_MCP_PROTOCOL_REVISION)
    client._session = session
    with pytest.raises(aiohttp.ClientResponseError):
        await client.request("tools/call", {"name": "mutate"})
    assert client.session_id == "expired"
    assert client.protocol_version == LEGACY_MCP_PROTOCOL_REVISION
    assert await client.request("tools/call", {"name": "mutate"}) == {"ok": True}


@pytest.mark.asyncio
async def test_concurrent_expired_requests_share_one_recovery():
    client = McpHttpClient("http://localhost:3000", "expired", DEFAULT_MCP_PROTOCOL_REVISION)
    expired_requests = 0
    both_expired = asyncio.Event()
    handshake_started = asyncio.Event()
    finish_handshake = asyncio.Event()
    initialized = 0

    async def send(method, params, headers):
        nonlocal expired_requests, initialized
        if headers.get("MCP-Session-Id") == "expired":
            expired_requests += 1
            if expired_requests == 2:
                both_expired.set()
            await both_expired.wait()
            raise aiohttp.ClientResponseError(MagicMock(), (), status=404)
        if method == "initialize":
            initialized += 1
            handshake_started.set()
            await finish_handshake.wait()
            client._session_id = "fresh"
            client._protocol_version = DEFAULT_MCP_PROTOCOL_REVISION
            return {}
        assert headers["MCP-Session-Id"] == "fresh"
        return params

    with patch.object(client, "_request_once", side_effect=send), patch.object(client, "notify", AsyncMock()) as notify:
        async with asyncio.timeout(3):
            first = asyncio.create_task(client.request("tools/call", {"n": 1}))
            second = asyncio.create_task(client.request("tools/call", {"n": 2}))
            await handshake_started.wait()
            # New calls must not see the half-initialized session.
            third = asyncio.create_task(client.request("tools/call", {"n": 3}))
            await asyncio.sleep(0)
            assert not third.done()
            finish_handshake.set()
            assert await asyncio.gather(first, second, third) == [{"n": 1}, {"n": 2}, {"n": 3}]
    assert initialized == 1
    notify.assert_awaited_once_with("notifications/initialized")


def test_a_multi_console_server_collapses_to_one_entry_per_resource():
    from unifi_mcp_relay.discovery import resources_by_own_uri

    listed = [
        {"uri": "protect://consoles/barn/events/stream", "name": "Event Stream (barn)", "mimeType": "application/json"},
        {"uri": "protect://consoles/lake/events/stream", "name": "Event Stream (lake)", "mimeType": "application/json"},
    ]
    templates = [
        {"uriTemplate": "protect://consoles/{console}/events/stream", "name": "Event Stream", "title": "Events"},
        {"uriTemplate": "protect://consoles/{console}/cameras/{camera_id}/snapshot", "name": "Snapshot"},
    ]

    resources = resources_by_own_uri(listed, templates)

    assert [(r.uri, r.name, r.template) for r in resources] == [
        ("protect://cameras/{camera_id}/snapshot", "Snapshot", True),
        ("protect://events/stream", "Event Stream", False),
    ]
    assert resources[1].title == "Events"


def test_a_single_console_server_keeps_its_resources_as_listed():
    from unifi_mcp_relay.discovery import resources_by_own_uri

    resources = resources_by_own_uri(
        [{"uri": "access://events/stream", "name": "Access Events", "_meta": {"k": "v"}, "annotations": "bad"}],
        [{"uriTemplate": "innerspace://plans/{plan_id}/image", "name": "Plan Image", "mimeType": "image/png"}],
    )

    assert [(r.uri, r.template, r.mime_type, r.meta, r.annotations) for r in resources] == [
        ("access://events/stream", False, None, {"k": "v"}, None),
        ("innerspace://plans/{plan_id}/image", True, "image/png", None, None),
    ]


def test_an_entry_the_worker_could_not_serve_is_left_out():
    from unifi_mcp_relay.discovery import resources_by_own_uri

    resources = resources_by_own_uri(
        [
            {"uri": "Not A URI", "name": "x"},
            {"uri": "protect://consoles/barn", "name": "no resource after the console"},
            {"uri": "protect://events/stream"},
            {"uri": "protect://events/stream", "name": ""},
        ],
        [],
    )

    assert resources == ()


@pytest.mark.asyncio
async def test_discover_resources_follows_cursors_and_never_fails_discovery():
    from unifi_mcp_relay.discovery import discover_resources

    pages = {
        None: {"resources": [{"uri": "access://events/stream", "name": "Events"}], "nextCursor": "2"},
        "2": {"resources": [{"uri": "access://events/stream/summary", "name": "Summary"}]},
    }

    async def request(method, params=None):
        if method == "resources/list":
            return pages[(params or {}).get("cursor")]
        return {"resourceTemplates": []}

    client = MagicMock()
    client.request = AsyncMock(side_effect=request)
    found = await discover_resources(client, "unifi-access-mcp")
    assert [r.uri for r in found] == ["access://events/stream", "access://events/stream/summary"]

    client.request = AsyncMock(side_effect=RuntimeError("MCP error: Method not found"))
    assert await discover_resources(client, "unifi-access-mcp") == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["resources/list", "resources/templates/list"])
async def test_one_resource_list_failing_keeps_the_other(failing):
    from unifi_mcp_relay.discovery import discover_resources

    answers = {
        "resources/list": {"resources": [{"uri": "protect://events/stream", "name": "Events"}]},
        "resources/templates/list": {
            "resourceTemplates": [{"uriTemplate": "protect://cameras/{camera_id}/snapshot", "name": "Snapshot"}]
        },
    }

    async def request(method, params=None):
        if method == failing:
            raise RuntimeError("MCP error: Method not found")
        return answers[method]

    client = MagicMock()
    client.request = AsyncMock(side_effect=request)
    found = await discover_resources(client, "unifi-protect-mcp")

    kept = {
        "resources/list": "protect://cameras/{camera_id}/snapshot",
        "resources/templates/list": "protect://events/stream",
    }
    assert [r.uri for r in found] == [kept[failing]]


@pytest.mark.asyncio
async def test_discover_tools_registers_the_servers_resources(mock_mcp_client):
    def route_request(method, params=None):
        if method == "initialize":
            return {"protocolVersion": DEFAULT_MCP_PROTOCOL_REVISION, "serverInfo": {"name": "unifi-access-mcp"}}
        if method == "tools/list":
            return {"tools": [{"name": "access_list_doors", "inputSchema": {}}]}
        if method == "resources/list":
            return {"resources": [{"uri": "access://events/stream", "name": "Events"}]}
        if method == "resources/templates/list":
            return {"resourceTemplates": []}
        raise ValueError(method)

    mock_cls, _ = mock_mcp_client(route_request)
    with patch("unifi_mcp_relay.discovery.McpHttpClient", mock_cls):
        from unifi_mcp_relay.discovery import discover_tools

        info = await discover_tools("http://localhost:3002")

    assert [r.uri for r in info.resources] == ["access://events/stream"]
    assert [r.uri for r in info.registration().resources] == ["access://events/stream"]
