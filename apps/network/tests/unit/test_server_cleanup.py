"""Server teardown releases the controller after normal and failed startup."""

import asyncio
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "initialize", "registration", "transport"])
async def test_server_always_closes_its_connection(monkeypatch, failure):
    from unifi_network_mcp import main, runtime

    initialize = AsyncMock(return_value=False)
    registration = AsyncMock()
    close = AsyncMock()

    async def serve(**_kwargs) -> None:
        # The controller connects in the background; serve until that is done.
        for task in asyncio.all_tasks():
            if task.get_name() == "network-startup-connect":
                await task

    transport = AsyncMock(side_effect=serve)
    stages = {"initialize": initialize, "registration": registration, "transport": transport}
    if failure:
        stages[failure].side_effect = RuntimeError("startup failure")
    monkeypatch.setattr(main.connection_manager, "initialize", initialize)
    monkeypatch.setattr(main.connection_manager, "cleanup", close)
    monkeypatch.setattr(runtime.event_manager, "stop_listening", AsyncMock())
    monkeypatch.setattr("unifi_mcp_shared.setup_required.controller_host_configured", lambda *a, **kw: True)
    monkeypatch.setattr("unifi_mcp_shared.tool_registration.register_tools_for_mode", registration)
    monkeypatch.setattr("unifi_mcp_shared.transport.run_transports", transport)
    monkeypatch.setattr(
        "unifi_mcp_shared.transport.resolve_http_config", lambda *a, **kw: (False, "http", "127.0.0.1", 3000)
    )
    if failure in ("registration", "transport"):
        with pytest.raises(RuntimeError, match="startup failure"):
            await main.main_async()
    else:
        # A failed controller connect runs in the background and must not stop the server.
        await main.main_async()
        initialize.assert_awaited_once()
    close.assert_awaited_once()
