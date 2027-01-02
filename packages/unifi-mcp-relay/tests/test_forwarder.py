"""Tests for the ToolForwarder module."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from unifi_mcp_relay.discovery import LEGACY_MCP_PROTOCOL_REVISION, ServerInfo
from unifi_mcp_relay.forwarder import ToolForwarder
from unifi_mcp_relay.protocol import ToolInfo


@pytest.fixture
def server_infos():
    return [
        ServerInfo(
            name="unifi-network-mcp",
            url="http://localhost:3000",
            session_id="session-abc",
            protocol_version="2025-11-25",
            tools=[
                ToolInfo(name="unifi_list_devices", description="List devices", server_origin="unifi-network-mcp"),
                ToolInfo(name="unifi_reboot_device", description="Reboot", server_origin="unifi-network-mcp"),
            ],
        ),
        ServerInfo(
            name="unifi-protect-mcp",
            url="http://localhost:3001",
            session_id="session-xyz",
            protocol_version=LEGACY_MCP_PROTOCOL_REVISION,
            tools=[
                ToolInfo(name="protect_list_cameras", description="List cameras", server_origin="unifi-protect-mcp"),
            ],
        ),
    ]


def test_forwarder_builds_routing_table(server_infos):
    fwd = ToolForwarder(server_infos)
    assert fwd.get_server_url("unifi_list_devices") == "http://localhost:3000"
    assert fwd.get_server_url("unifi_reboot_device") == "http://localhost:3000"
    assert fwd.get_server_url("protect_list_cameras") == "http://localhost:3001"
    assert fwd.get_server_url("nonexistent_tool") is None


def test_forwarder_omits_support_tools_even_if_discovery_supplies_them(server_infos):
    server_infos[0].tools.extend(
        [
            ToolInfo(
                name="unifi_get_support_bundle",
                description="Support",
                server_origin="unifi-network-mcp",
            ),
            ToolInfo(name="unifi_tool_index", description="Index", server_origin="unifi-network-mcp"),
        ]
    )

    fwd = ToolForwarder(server_infos)

    assert fwd.get_server_url("unifi_get_support_bundle") is None
    assert fwd.get_server_url("unifi_tool_index") == "http://localhost:3000"


@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        ("unifi_get_support_bundle", {"probe": "summary"}),
        ("unifi_execute", {"tool": "unifi_get_support_bundle", "arguments": {}}),
        (
            "unifi_batch",
            {"operations": [{"tool": "unifi_list_devices"}, {"tool": "unifi_get_support_bundle"}]},
        ),
    ],
)
async def test_forwarder_rejects_direct_and_indirect_support_calls(server_infos, tool_name, arguments):
    server_infos[0].tools.extend(
        [
            ToolInfo(name="unifi_get_support_bundle", description="Support", server_origin="unifi-network-mcp"),
            ToolInfo(name="unifi_execute", description="Execute", server_origin="unifi-network-mcp"),
            ToolInfo(name="unifi_batch", description="Batch", server_origin="unifi-network-mcp"),
        ]
    )
    fwd = ToolForwarder(server_infos)

    with patch.object(fwd, "_call", new_callable=AsyncMock) as mock_call:
        assert await fwd.forward(tool_name, arguments) is None
        error = await fwd.forward_with_error(tool_name, arguments)

    assert "unavailable through the relay" in error
    mock_call.assert_not_awaited()


async def test_forwarder_filters_support_tools_from_tool_index_results(server_infos):
    server_infos[0].tools.append(
        ToolInfo(name="unifi_tool_index", description="Index", server_origin="unifi-network-mcp")
    )
    fwd = ToolForwarder(server_infos)
    with patch.object(fwd, "_parse_tool_result") as parse:
        parse.return_value = {
            "tools": [
                {"name": "unifi_get_support_bundle"},
                {"name": "unifi_list_devices"},
            ],
            "count": 2,
        }
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(return_value={})
        fwd._clients["http://localhost:3000"] = mock_client

        result = await fwd._call("http://localhost:3000", "unifi_tool_index", {})

    assert result == {"tools": [{"name": "unifi_list_devices"}], "count": 1}


async def test_forwarder_rejects_indirect_tool_index_without_calling_server(server_infos):
    server_infos[0].tools.append(
        ToolInfo(name="unifi_execute", description="Execute", server_origin="unifi-network-mcp")
    )
    fwd = ToolForwarder(server_infos)

    with patch.object(fwd, "_call", new_callable=AsyncMock) as mock_call:
        error = await fwd.forward_with_error(
            "unifi_execute",
            {"tool": "unifi_tool_index", "arguments": {"include_schemas": True}},
        )

    assert "domain tools only" in error
    mock_call.assert_not_awaited()


async def test_batch_status_accepts_only_jobs_started_through_this_forwarder(server_infos):
    server_infos[0].tools.extend(
        [
            ToolInfo(name="unifi_batch", description="Batch", server_origin="unifi-network-mcp"),
            ToolInfo(name="unifi_batch_status", description="Status", server_origin="unifi-network-mcp"),
        ]
    )
    fwd = ToolForwarder(server_infos)

    with patch.object(fwd, "_call", new_callable=AsyncMock) as mock_call:
        mock_call.return_value = {"jobs": [{"jobId": "relay-job", "tool": "unifi_list_devices"}]}
        await fwd.forward_with_error(
            "unifi_batch",
            {"operations": [{"tool": "unifi_list_devices", "arguments": {}}]},
        )

        mock_call.reset_mock()
        mock_call.return_value = {"status": "done", "result": {"success": True}}
        accepted = await fwd.forward_with_error("unifi_batch_status", {"jobId": "relay-job"})
        rejected = await fwd.forward_with_error("unifi_batch_status", {"jobId": "direct-or-stale-job"})

    assert accepted == {"status": "done", "result": {"success": True}}
    assert "only for jobs started through this relay connection" in rejected
    mock_call.assert_awaited_once_with("http://localhost:3000", "unifi_batch_status", {"jobId": "relay-job"})


async def test_batch_cancel_accepts_only_jobs_started_through_this_forwarder(server_infos):
    server_infos[0].tools.extend(
        [
            ToolInfo(name="unifi_batch", description="Batch", server_origin="unifi-network-mcp"),
            ToolInfo(name="unifi_batch_status", description="Status", server_origin="unifi-network-mcp"),
            ToolInfo(name="unifi_batch_cancel", description="Cancel", server_origin="unifi-network-mcp"),
        ]
    )
    fwd = ToolForwarder(server_infos)

    with patch.object(fwd, "_call", new_callable=AsyncMock) as mock_call:
        mock_call.return_value = {"jobs": [{"jobId": "relay-job"}, {"jobId": "relay-job-2"}]}
        await fwd.forward_with_error("unifi_batch", {"operations": [{"tool": "unifi_list_devices"}] * 2})

        mock_call.reset_mock()
        mock_call.return_value = {"jobs": [{"jobId": "relay-job", "cancelled": True, "status": "cancelled"}]}
        accepted = await fwd.forward_with_error("unifi_batch_cancel", {"jobIds": ["relay-job", "relay-job-2"]})
        single = await fwd.forward_with_error("unifi_batch_cancel", {"jobId": "relay-job"})
        foreign = await fwd.forward_with_error("unifi_batch_cancel", {"jobId": "direct-or-stale-job"})
        mixed = await fwd.forward_with_error("unifi_batch_cancel", {"jobIds": ["relay-job", "someone-elses-job"]})
        malformed = await fwd.forward_with_error("unifi_batch_cancel", {"jobIds": [42]})

    assert accepted == {"jobs": [{"jobId": "relay-job", "cancelled": True, "status": "cancelled"}]}
    assert single == accepted
    for rejected in (foreign, mixed, malformed):
        assert rejected == "Batch cancel is available only for jobs started through this relay connection."
    assert [call.args[1] for call in mock_call.await_args_list] == ["unifi_batch_cancel", "unifi_batch_cancel"]


async def test_batch_cancel_scope_is_per_backend(server_infos):
    for info in server_infos:
        prefix = "unifi" if info.url.endswith(":3000") else "protect"
        info.tools.extend(
            [
                ToolInfo(name=f"{prefix}_batch", description="Batch", server_origin=info.name),
                ToolInfo(name=f"{prefix}_batch_cancel", description="Cancel", server_origin=info.name),
            ]
        )
    fwd = ToolForwarder(server_infos)

    with patch.object(fwd, "_call", new_callable=AsyncMock) as mock_call:
        mock_call.return_value = {"jobs": [{"jobId": "network-job"}]}
        await fwd.forward_with_error("unifi_batch", {"operations": [{"tool": "unifi_list_devices"}]})
        mock_call.reset_mock()
        # A job the relay started on Network is not cancellable on another product.
        rejected = await fwd.forward_with_error("protect_batch_cancel", {"jobId": "network-job"})

    assert "only for jobs started through this relay connection" in rejected
    mock_call.assert_not_awaited()


def test_forwarder_creates_one_client_per_server(server_infos):
    fwd = ToolForwarder(server_infos)
    # Two servers -> two clients
    assert len(fwd._clients) == 2
    assert "http://localhost:3000" in fwd._clients
    assert "http://localhost:3001" in fwd._clients


def test_forwarder_pre_sets_session_ids(server_infos):
    fwd = ToolForwarder(server_infos)
    assert fwd._clients["http://localhost:3000"]._session_id == "session-abc"
    assert fwd._clients["http://localhost:3001"]._session_id == "session-xyz"


def test_forwarder_pre_sets_negotiated_protocol_versions(server_infos):
    fwd = ToolForwarder(server_infos)
    assert fwd._clients["http://localhost:3000"]._protocol_version == "2025-11-25"
    assert fwd._clients["http://localhost:3001"]._protocol_version == LEGACY_MCP_PROTOCOL_REVISION


def test_forwarder_tracks_lazy_loaders():
    fwd = ToolForwarder(
        [
            ServerInfo(
                name="unifi-network-mcp",
                url="http://localhost:3000",
                session_id="session-abc",
                protocol_version="2025-11-25",
                lazy_load_tool_name="unifi_load_tools",
                tools=[
                    ToolInfo(name="unifi_tool_index", description="Index", server_origin="unifi-network-mcp"),
                    ToolInfo(name="unifi_load_tools", description="Load", server_origin="unifi-network-mcp"),
                    ToolInfo(name="unifi_list_clients", description="List clients", server_origin="unifi-network-mcp"),
                ],
            )
        ]
    )

    assert fwd._lazy_load_tool_by_url["http://localhost:3000"] == "unifi_load_tools"
    assert fwd._lazy_advertised_tools_by_url["http://localhost:3000"] == {"unifi_list_clients"}


async def test_forwarder_forwards_tool_call(server_infos):
    fwd = ToolForwarder(server_infos)
    with patch.object(fwd, "_call", new_callable=AsyncMock) as mock_call:
        mock_call.return_value = {"success": True, "data": [{"mac": "aa:bb:cc:dd:ee:ff"}]}
        result = await fwd.forward("unifi_list_devices", {"compact": True})
        assert result == {"success": True, "data": [{"mac": "aa:bb:cc:dd:ee:ff"}]}
        mock_call.assert_called_once_with("http://localhost:3000", "unifi_list_devices", {"compact": True})


async def test_forwarder_returns_none_for_unknown_tool(server_infos):
    fwd = ToolForwarder(server_infos)
    result = await fwd.forward("nonexistent_tool", {})
    assert result is None


async def test_forwarder_forward_with_error_returns_none_for_unknown_tool(server_infos):
    fwd = ToolForwarder(server_infos)
    result = await fwd.forward_with_error("nonexistent_tool", {})
    assert "nonexistent_tool" in result


async def test_forwarder_returns_error_string_on_connection_failure(server_infos):
    fwd = ToolForwarder(server_infos)
    with patch.object(fwd, "_call", new_callable=AsyncMock) as mock_call:
        mock_call.side_effect = ConnectionError("Connection refused")
        error = await fwd.forward_with_error("unifi_list_devices", {})
        assert "Connection" in error


async def test_forwarder_forward_with_error_returns_result_on_success(server_infos):
    fwd = ToolForwarder(server_infos)
    with patch.object(fwd, "_call", new_callable=AsyncMock) as mock_call:
        mock_call.return_value = {"success": True}
        result = await fwd.forward_with_error("protect_list_cameras", {})
        assert result == {"success": True}


async def test_forwarder_call_uses_client_request(server_infos):
    """_call delegates to the McpHttpClient.request and parses JSON text content."""
    fwd = ToolForwarder(server_infos)

    import json

    payload = {"success": True, "data": []}
    mock_client = AsyncMock()
    mock_client.request = AsyncMock(return_value={"content": [{"type": "text", "text": json.dumps(payload)}]})
    fwd._clients["http://localhost:3000"] = mock_client

    result = await fwd._call("http://localhost:3000", "unifi_list_devices", {"compact": False})
    assert result == payload
    mock_client.request.assert_called_once_with(
        "tools/call", {"name": "unifi_list_devices", "arguments": {"compact": False}}
    )


async def test_forwarder_loads_lazy_tool_before_first_direct_call():
    fwd = ToolForwarder(
        [
            ServerInfo(
                name="unifi-network-mcp",
                url="http://localhost:3000",
                session_id="session-abc",
                protocol_version="2025-11-25",
                lazy_load_tool_name="unifi_load_tools",
                tools=[
                    ToolInfo(name="unifi_tool_index", description="Index", server_origin="unifi-network-mcp"),
                    ToolInfo(name="unifi_load_tools", description="Load", server_origin="unifi-network-mcp"),
                    ToolInfo(name="unifi_list_clients", description="List clients", server_origin="unifi-network-mcp"),
                ],
            )
        ]
    )
    mock_client = AsyncMock()
    mock_client.request = AsyncMock(
        side_effect=[
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({"loaded": ["unifi_list_clients"], "errors": None}),
                    }
                ]
            },
            {"content": [{"type": "text", "text": json.dumps({"success": True, "data": []})}]},
        ]
    )
    fwd._clients["http://localhost:3000"] = mock_client

    result = await fwd.forward("unifi_list_clients", {"compact": True})

    assert result == {"success": True, "data": []}
    assert mock_client.request.await_args_list[0].args == (
        "tools/call",
        {"name": "unifi_load_tools", "arguments": {"tools": ["unifi_list_clients"]}},
    )
    assert mock_client.request.await_args_list[1].args == (
        "tools/call",
        {"name": "unifi_list_clients", "arguments": {"compact": True}},
    )


async def test_forwarder_caches_successfully_loaded_lazy_tools():
    fwd = ToolForwarder(
        [
            ServerInfo(
                name="unifi-network-mcp",
                url="http://localhost:3000",
                lazy_load_tool_name="unifi_load_tools",
                tools=[
                    ToolInfo(name="unifi_load_tools", description="Load", server_origin="unifi-network-mcp"),
                    ToolInfo(name="unifi_list_clients", description="List clients", server_origin="unifi-network-mcp"),
                ],
            )
        ]
    )
    mock_client = AsyncMock()
    mock_client.request = AsyncMock(
        side_effect=[
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({"loaded": ["unifi_list_clients"], "errors": None}),
                    }
                ]
            },
            {"content": [{"type": "text", "text": json.dumps({"success": True, "data": [1]})}]},
            {"content": [{"type": "text", "text": json.dumps({"success": True, "data": [2]})}]},
        ]
    )
    fwd._clients["http://localhost:3000"] = mock_client

    first = await fwd.forward("unifi_list_clients", {})
    second = await fwd.forward("unifi_list_clients", {})

    assert first == {"success": True, "data": [1]}
    assert second == {"success": True, "data": [2]}
    load_calls = [call for call in mock_client.request.await_args_list if call.args[1]["name"] == "unifi_load_tools"]
    assert len(load_calls) == 1


async def test_forwarder_does_not_load_eager_or_meta_tools():
    fwd = ToolForwarder(
        [
            ServerInfo(
                name="unifi-network-mcp",
                url="http://localhost:3000",
                lazy_load_tool_name="unifi_load_tools",
                tools=[
                    ToolInfo(name="unifi_tool_index", description="Index", server_origin="unifi-network-mcp"),
                    ToolInfo(name="unifi_load_tools", description="Load", server_origin="unifi-network-mcp"),
                    ToolInfo(name="unifi_list_clients", description="List clients", server_origin="unifi-network-mcp"),
                ],
            ),
            ServerInfo(
                name="unifi-protect-mcp",
                url="http://localhost:3001",
                tools=[
                    ToolInfo(
                        name="protect_list_cameras",
                        description="List cameras",
                        server_origin="unifi-protect-mcp",
                    ),
                ],
            ),
        ]
    )
    network_client = AsyncMock()
    network_client.request = AsyncMock(return_value={"content": [{"type": "text", "text": json.dumps({"tools": []})}]})
    protect_client = AsyncMock()
    protect_client.request = AsyncMock(
        return_value={"content": [{"type": "text", "text": json.dumps({"success": True, "data": []})}]}
    )
    fwd._clients["http://localhost:3000"] = network_client
    fwd._clients["http://localhost:3001"] = protect_client

    await fwd.forward("unifi_tool_index", {})
    await fwd.forward("protect_list_cameras", {})

    assert network_client.request.await_args.args[1]["name"] == "unifi_tool_index"
    assert protect_client.request.await_args.args[1]["name"] == "protect_list_cameras"


async def test_forwarder_reports_lazy_load_failure():
    fwd = ToolForwarder(
        [
            ServerInfo(
                name="unifi-network-mcp",
                url="http://localhost:3000",
                lazy_load_tool_name="unifi_load_tools",
                tools=[
                    ToolInfo(name="unifi_load_tools", description="Load", server_origin="unifi-network-mcp"),
                    ToolInfo(name="unifi_list_clients", description="List clients", server_origin="unifi-network-mcp"),
                ],
            )
        ]
    )
    mock_client = AsyncMock()
    mock_client.request = AsyncMock(
        return_value={
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "loaded": [],
                            "errors": [{"tool": "unifi_list_clients", "error": "Failed to load"}],
                        }
                    ),
                }
            ]
        }
    )
    fwd._clients["http://localhost:3000"] = mock_client

    error = await fwd.forward_with_error("unifi_list_clients", {})

    assert "Failed to load lazy tool unifi_list_clients" in error
    assert mock_client.request.await_count == 1


async def test_forwarder_call_prefers_structured_content(server_infos):
    """_call returns MCP structuredContent when current protocol servers provide it."""
    fwd = ToolForwarder(server_infos)

    payload = {"success": True, "data": [{"mac": "aa:bb:cc:dd:ee:ff"}]}
    mock_client = AsyncMock()
    mock_client.request = AsyncMock(
        return_value={
            "structuredContent": payload,
            "content": [{"type": "text", "text": ""}],
            "isError": False,
        }
    )
    fwd._clients["http://localhost:3000"] = mock_client

    result = await fwd._call("http://localhost:3000", "unifi_list_devices", {"compact": False})
    assert result == payload


async def test_forwarder_call_returns_raw_result_when_no_text_content(server_infos):
    """_call returns the raw result dict when content is missing or not text."""
    fwd = ToolForwarder(server_infos)

    mock_client = AsyncMock()
    raw = {"something": "unexpected"}
    mock_client.request = AsyncMock(return_value=raw)
    fwd._clients["http://localhost:3000"] = mock_client

    result = await fwd._call("http://localhost:3000", "unifi_list_devices", {})
    assert result == raw


async def test_forwarder_call_raises_for_unknown_server(server_infos):
    fwd = ToolForwarder(server_infos)
    with pytest.raises(RuntimeError, match="No client"):
        await fwd._call("http://localhost:9999", "some_tool", {})


async def test_forwarder_call_returns_raw_on_bad_json(server_infos):
    """_call falls back to raw result when text content is not valid JSON."""
    fwd = ToolForwarder(server_infos)

    mock_client = AsyncMock()
    raw_result = {"content": [{"type": "text", "text": "not-json-at-all"}]}
    mock_client.request = AsyncMock(return_value=raw_result)
    fwd._clients["http://localhost:3000"] = mock_client

    result = await fwd._call("http://localhost:3000", "unifi_list_devices", {})
    assert result == raw_result


async def test_forwarder_open_and_close_lifecycle(server_infos):
    """open() and close() delegate to each client."""
    fwd = ToolForwarder(server_infos)

    for url, client in fwd._clients.items():
        fwd._clients[url] = AsyncMock()
        fwd._clients[url].open = AsyncMock()
        fwd._clients[url].close = AsyncMock()

    await fwd.open()
    for client in fwd._clients.values():
        client.open.assert_awaited_once()

    await fwd.close()
    for client in fwd._clients.values():
        client.close.assert_awaited_once()


@pytest.mark.parametrize("tool", ["unifi_batch_status", "unifi_batch_cancel"])
async def test_job_ids_sent_as_a_json_string_are_checked_like_a_list(server_infos, tool):
    """The server JSON-decodes a string sent for a list parameter, so the scope check
    must read it the same way rather than skip it."""
    server_infos[0].tools.extend(
        ToolInfo(name=name, description=name, server_origin="unifi-network-mcp")
        for name in ("unifi_batch", "unifi_batch_status", "unifi_batch_cancel")
    )
    fwd = ToolForwarder(server_infos)

    with patch.object(fwd, "_call", new_callable=AsyncMock) as mock_call:
        mock_call.return_value = {"jobs": [{"jobId": "relay-job"}]}
        await fwd.forward_with_error("unifi_batch", {"operations": [{"tool": "unifi_list_devices"}]})
        mock_call.reset_mock()
        mock_call.return_value = {"jobs": []}
        foreign = await fwd.forward_with_error(tool, {"jobIds": json.dumps(["someone-elses-job"])})
        undecodable = await fwd.forward_with_error(tool, {"jobIds": "not json"})
        not_a_list = await fwd.forward_with_error(tool, {"jobIds": {"id": "relay-job"}})
        own = await fwd.forward_with_error(tool, {"jobIds": json.dumps(["relay-job"])})

    for rejected in (foreign, undecodable, not_a_list):
        assert "only for jobs started through this relay connection" in rejected
    assert own == {"jobs": []}
    assert [call.args[1] for call in mock_call.await_args_list] == [tool]


async def test_batch_cancel_is_never_lazy_loaded_even_on_an_older_shared(server_infos):
    server_infos[0].lazy_load_tool_name = "unifi_load_tools"
    server_infos[0].tools.append(
        ToolInfo(name="unifi_batch_cancel", description="Cancel", server_origin="unifi-network-mcp")
    )
    with patch("unifi_mcp_relay.forwarder._is_meta_tool", side_effect=lambda name: name.endswith("_batch")):
        fwd = ToolForwarder(server_infos)

    assert "unifi_batch_cancel" not in fwd._lazy_advertised_tools_by_url["http://localhost:3000"]


def _with_resources(server_infos):
    from unifi_mcp_relay.protocol import ResourceInfo

    server_infos[1].resources = (ResourceInfo(uri="protect://events/stream", name="Events"),)
    return ToolForwarder(server_infos)


async def test_a_resource_read_goes_to_the_named_server_only(server_infos):
    fwd = _with_resources(server_infos)
    protect = fwd._clients["http://localhost:3001"]
    network = fwd._clients["http://localhost:3000"]
    with (
        patch.object(protect, "request", new_callable=AsyncMock) as protect_request,
        patch.object(network, "request", new_callable=AsyncMock) as network_request,
    ):
        protect_request.return_value = {"contents": [{"uri": "protect://events/stream", "text": "[]"}]}
        result = await fwd.read_resource("protect://events/stream", "unifi-protect-mcp")

    assert result == {"contents": [{"uri": "protect://events/stream", "text": "[]"}]}
    protect_request.assert_awaited_once_with("resources/read", {"uri": "protect://events/stream"})
    network_request.assert_not_awaited()


@pytest.mark.parametrize("server", ["unifi-network-mcp", "unifi-access-mcp"])
async def test_a_resource_read_on_a_server_with_no_resources_is_refused_unsent(server_infos, server):
    fwd = _with_resources(server_infos)
    with patch.object(fwd._clients["http://localhost:3000"], "request", new_callable=AsyncMock) as request:
        result = await fwd.read_resource("protect://events/stream", server)
    assert isinstance(result, str)
    request.assert_not_awaited()


async def test_a_failed_resource_read_is_an_error_string(server_infos):
    fwd = _with_resources(server_infos)
    protect = fwd._clients["http://localhost:3001"]
    with patch.object(protect, "request", new_callable=AsyncMock) as request:
        request.side_effect = RuntimeError("MCP error: Unknown resource")
        assert await fwd.read_resource("protect://events/x", "unifi-protect-mcp") == "MCP error: Unknown resource"
        request.side_effect = None
        request.return_value = {"nothing": True}
        assert "without contents" in await fwd.read_resource("protect://events/stream", "unifi-protect-mcp")


@pytest.mark.parametrize("kind", ["tool call", "resource read"])
async def test_wait_idle_ends_once_every_running_request_has_ended(server_infos, kind):
    """Finished, failed or cancelled: each request is counted out, and the last one ends the wait."""
    fwd = _with_resources(server_infos)

    async def start() -> asyncio.Task:
        reached = asyncio.Event()
        reached_by.append(reached)
        coroutine = (
            fwd.forward_with_error("protect_list_cameras", {})
            if kind == "tool call"
            else fwd.read_resource("protect://events/stream", "unifi-protect-mcp")
        )
        task = asyncio.create_task(coroutine)
        await reached.wait()
        return task

    reached_by: list[asyncio.Event] = []
    answers = [asyncio.get_running_loop().create_future() for _ in range(3)]

    async def request(*_args):
        index = len(reached_by) - 1
        reached_by[index].set()
        return await answers[index]

    with patch.object(fwd._clients["http://localhost:3001"], "request", request):
        finished, failed, cancelled = [await start() for _ in range(3)]
        idle = asyncio.create_task(fwd.wait_idle())

        answers[0].set_result({"contents": [], "structuredContent": {}})
        await finished
        answers[1].set_exception(RuntimeError("Server disconnected"))
        assert await failed == "Server disconnected"
        await asyncio.sleep(0)
        assert not idle.done()

        cancelled.cancel()
        await asyncio.gather(cancelled, return_exceptions=True)
        await asyncio.wait_for(idle, timeout=1)
