"""Relay interoperability with a real MCP SDK 2.x HTTP server."""

from __future__ import annotations

import asyncio
import logging
import socket
from contextlib import asynccontextmanager
from typing import AsyncIterator

import pytest
import uvicorn
from aiohttp import web
from aiohttp.test_utils import TestServer
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from unifi_mcp_relay.discovery import McpHttpClient, discover_all, discover_tools
from unifi_mcp_relay.forwarder import ToolForwarder
from unifi_mcp_shared.protocol import DEFAULT_MCP_PROTOCOL_REVISION
from unifi_mcp_shared.transport import BearerTokenMiddleware


@asynccontextmanager
async def running_sdk_v2_server(
    *,
    idle_timeout: float | None = None,
    calls: list[str] | None = None,
    auth_token: str | None = None,
    authorizations: list[str | None] | None = None,
) -> AsyncIterator[str]:
    mcp_server = MCPServer("relay-sdk-v2-test", version="2.1.1")

    @mcp_server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            openWorldHint=False,
        )
    )
    async def relay_sdk_v2_echo(value: str) -> dict:
        """Echo a value through a structured MCP tool result."""
        if calls is not None:
            calls.append(value)
        return {"success": True, "data": {"value": value}}

    app = mcp_server.streamable_http_app(
        json_response=True,
        session_idle_timeout=idle_timeout,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    if authorizations is not None:
        inner = app

        async def app(scope, receive, send):
            if scope["type"] == "http":
                header = dict(scope["headers"]).get(b"authorization")
                authorizations.append(None if header is None else header.decode())
            await inner(scope, receive, send)

    if auth_token is not None:
        app = BearerTokenMiddleware(app, auth_token, logger=logging.getLogger(__name__))
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]

    http_server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="on"))
    task = asyncio.create_task(http_server.serve(sockets=[sock]))
    try:
        for _ in range(100):
            if http_server.started:
                break
            await asyncio.sleep(0.01)
        else:
            raise RuntimeError("SDK v2 test server did not start")
        yield f"http://127.0.0.1:{port}"
    finally:
        http_server.should_exit = True
        await task
        sock.close()


@pytest.mark.asyncio
async def test_relay_discovers_and_forwards_to_sdk_v2_server() -> None:
    async with running_sdk_v2_server() as server_url:
        info = await discover_tools(server_url)

        assert info is not None
        assert info.name == "relay-sdk-v2-test"
        assert info.protocol_version == DEFAULT_MCP_PROTOCOL_REVISION
        assert [tool.name for tool in info.tools] == ["relay_sdk_v2_echo"]
        assert info.tools[0].annotations == {
            "readOnlyHint": True,
            "openWorldHint": False,
        }

        forwarder = ToolForwarder([info])
        try:
            result = await forwarder.forward("relay_sdk_v2_echo", {"value": "ready"})
        finally:
            await forwarder.close()

        assert result == {"success": True, "data": {"value": "ready"}}


@pytest.mark.asyncio
async def test_relay_recovers_after_sdk_idle_session_expiry() -> None:
    calls: list[str] = []
    async with running_sdk_v2_server(idle_timeout=0.2, calls=calls) as server_url:
        info = await discover_tools(server_url)
        assert info is not None
        assert info.session_id is not None
        forwarder = ToolForwarder([info])
        client = forwarder._clients[server_url]
        try:
            # Let the real SDK reap the discovered legacy session.
            await asyncio.sleep(0.4)
            results = await asyncio.gather(
                *(forwarder.forward("relay_sdk_v2_echo", {"value": str(i)}) for i in range(3))
            )
            assert client.session_id != info.session_id
            assert results == [{"success": True, "data": {"value": str(i)}} for i in range(3)]
            assert sorted(calls) == ["0", "1", "2"]

            # Expiry can recur without reconnecting the relay.
            previous_id = client.session_id
            await asyncio.sleep(0.4)
            assert await forwarder.forward("relay_sdk_v2_echo", {"value": "again"}) == {
                "success": True,
                "data": {"value": "again"},
            }
            assert client.session_id != previous_id
            assert calls.count("again") == 1
        finally:
            await forwarder.close()


@pytest.mark.asyncio
async def test_relay_sends_each_server_its_own_token(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="unifi-mcp-relay")
    seen: list[str | None] = []
    async with (
        running_sdk_v2_server(auth_token="SENTINEL-one") as first,
        running_sdk_v2_server(auth_token="SENTINEL-two") as second,
        running_sdk_v2_server(authorizations=seen) as open_server,
    ):
        tokens = {first: "SENTINEL-one", second: "SENTINEL-two"}
        servers = await discover_all([first, second, open_server], tokens)
        assert [info.url for info in servers] == [first, second, open_server]
        forwarder = ToolForwarder(servers, tokens=tokens)
        await forwarder.open()
        try:
            for info in servers:
                result = await forwarder.forward("relay_sdk_v2_echo", {"value": info.key}, server=info.key)
                assert info.key in str(result)
        finally:
            await forwarder.close()
        assert seen and set(seen) == {None}

        for wrong in (None, "SENTINEL-two"):
            assert await discover_tools(first, wrong) is None
        assert "UNIFI_RELAY_SERVER_TOKENS" in caplog.text
        assert "SENTINEL" not in repr(servers) + caplog.text


@pytest.mark.asyncio
async def test_a_token_does_not_follow_a_redirect() -> None:
    reached: list[str] = []

    async def redirect(request: web.Request) -> web.Response:
        raise web.HTTPTemporaryRedirect("/other/mcp")

    async def other(request: web.Request) -> web.Response:
        reached.append(request.headers.get("Authorization", ""))
        return web.json_response({})

    app = web.Application()
    app.router.add_post("/first/mcp", redirect)
    app.router.add_post("/other/mcp", other)
    async with TestServer(app) as server:
        client = McpHttpClient(str(server.make_url("/first")), auth_token="SENTINEL")
        try:
            with pytest.raises(RuntimeError, match="redirect"):
                await client.request("tools/list")
            with pytest.raises(RuntimeError, match="redirect"):
                await client.notify("notifications/initialized")
        finally:
            await client.close()
    assert reached == []
