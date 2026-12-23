"""Only the operator can select a local support file."""

import inspect
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("http", "enabled"),
    [
        ({"enabled": 1, "force": True}, True),
        ({"enabled": " true ", "force": True}, True),
        ({"enabled": "  On ", "force": True}, True),
        ({"enabled": " false ", "force": True}, False),
        ({}, False),
    ],
)
async def test_support_file_respects_http_configuration(monkeypatch, http, enabled):
    from unifi_mcp_shared.transport import resolve_http_config
    from unifi_network_mcp import runtime
    from unifi_network_mcp.tools import system

    config = {"support_file": "/private-name.tgz", "http": http}
    assert resolve_http_config(config, logger=logging.getLogger(__name__))[0] is enabled
    monkeypatch.setattr(runtime, "get_config", lambda: SimpleNamespace(server=config))
    monkeypatch.setattr(runtime, "console_handles", lambda: (None,))
    manager = AsyncMock()
    manager.summarize_support_file.return_value = {"interface": "eth2"}
    monkeypatch.setattr(system, "system_manager", manager)

    result = await system.summarize_support_file("eth2")
    if enabled:
        assert result["success"] is False and "stdio-only" in result["error"]
        manager.summarize_support_file.assert_not_awaited()
    else:
        assert result == {"success": True, "data": {"interface": "eth2"}}
        manager.summarize_support_file.assert_awaited_once()


@pytest.mark.asyncio
async def test_support_file_is_local_opt_in(monkeypatch):
    from unifi_network_mcp import runtime
    from unifi_network_mcp.tools import system

    config = {"http": {"enabled": False}}
    monkeypatch.setattr(runtime, "get_config", lambda: SimpleNamespace(server=config))
    monkeypatch.setattr(runtime, "console_handles", lambda: (None,))
    manager = AsyncMock()
    monkeypatch.setattr(system, "system_manager", manager)
    assert set(inspect.signature(system.summarize_support_file).parameters) == {"interface", "boot", "start", "end"}
    result = await system.summarize_support_file("eth2")
    assert not result["success"] and "UNIFI_NETWORK_SUPPORT_FILE" in result["error"]
    config["support_file"] = "/private-name.tgz"
    config["http"]["enabled"] = True
    assert not (await system.summarize_support_file("eth2"))["success"]
    config["http"]["enabled"] = False
    monkeypatch.setattr(runtime, "console_handles", lambda: ("a", "b"))
    assert not (await system.summarize_support_file("eth2"))["success"]
    manager.summarize_support_file.assert_not_awaited()

    monkeypatch.setattr(runtime, "console_handles", lambda: (None,))
    manager.summarize_support_file.return_value = {"interface": "eth2"}
    result = await system.summarize_support_file("eth2", "previous")
    assert result == {"success": True, "data": {"interface": "eth2"}}
    manager.summarize_support_file.assert_awaited_once_with("/private-name.tgz", "eth2", "previous", None, None)
    manager.summarize_support_file.side_effect = OSError("private-name")
    result = await system.summarize_support_file("eth2")
    assert result["success"] is False and "private-name" not in repr(result)


@pytest.mark.asyncio
async def test_support_file_does_not_wait_for_a_controller():
    from unifi_network_mcp.reconnect import reconnecting_tool_decorator

    connection = SimpleNamespace(host="192.0.2.1", ensure_connected=AsyncMock(return_value=False))
    registered = []
    local = AsyncMock(return_value={"success": True})
    reconnecting_tool_decorator(lambda **kw: registered.append, connection)(name="unifi_summarize_support_file")(local)
    assert len(registered) == 1
    assert await registered[0]() == {"success": True}
    connection.ensure_connected.assert_not_awaited()
