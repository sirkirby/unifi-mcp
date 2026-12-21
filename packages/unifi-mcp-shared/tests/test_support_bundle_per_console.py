"""The support bundle with more than one console: it takes ``console`` like any read, when the app opts in."""

from __future__ import annotations

import json
import time
from unittest.mock import AsyncMock, Mock

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from unifi_core.support_bundle import Product
from unifi_core.targeting import ConsoleIdentity, ConsoleProfile, ConsoleRegistry, Target
from unifi_mcp_shared import console_targeting
from unifi_mcp_shared.console_targeting import current_target, set_console_registry, targeted
from unifi_mcp_shared.meta_tools import register_meta_tools
from unifi_mcp_shared.response_serialization import normalize_call_tool_result
from unifi_mcp_shared.strict_dispatch import StrictKwargFastMCP
from unifi_mcp_shared.support_bundle import LiveProbeGate
from unifi_mcp_shared.tool_index import _with_console

SUPPORT = "unifi_get_support_bundle"


def _registry(*handles: str) -> ConsoleRegistry:
    return ConsoleRegistry(
        ConsoleProfile(
            console=handle,
            host=f"192.0.2.{index + 1}",
            identity=ConsoleIdentity(kind="mac", value=f"02:00:00:00:00:{index + 1:02x}"),
            default_site="default",
        )
        for index, handle in enumerate(handles)
    )


@pytest.fixture(autouse=True)
def _forget_targeted_tools():
    """Registration records targeted tools process-wide; each test registers its own server."""
    console_targeting._targeted_tools.pop(SUPPORT, None)
    yield
    console_targeting._targeted_tools.pop(SUPPORT, None)


@pytest.fixture
def two_consoles():
    registry = _registry("home", "office")
    set_console_registry(registry)
    try:
        yield registry
    finally:
        set_console_registry(None)


def _server(tmp_path, seen: list, *, per_console: bool) -> tuple[StrictKwargFastMCP, Mock]:
    manifest = tmp_path / "tools_manifest.json"
    manifest.write_text(
        json.dumps({"tools": [{"name": SUPPORT, "schema": {"input": {"properties": {"probe": {}, "resource": {}}}}}]})
    )
    server = StrictKwargFastMCP("support-test", tools_manifest_path=manifest)

    async def handler(*, probe, resource):
        target = current_target()
        seen.append(target)
        return {"success": True, "data": {"probe": probe, "seen": target.console if target else None}}

    register_tool = Mock()
    register_meta_tools(
        server=server,
        tool_decorator=server.tool,
        tool_index_handler=AsyncMock(return_value={}),
        start_async_tool=AsyncMock(),
        get_job_status=AsyncMock(),
        register_tool=register_tool,
        support_bundle_handler=handler,
        support_bundle_per_console=per_console,
    )
    return server, register_tool


async def _call(server, arguments) -> dict:
    return normalize_call_tool_result(await server.call_tool(SUPPORT, arguments))


class TestPerConsole:
    async def test_names_one_console_and_says_which(self, tmp_path, two_consoles):
        seen: list = []
        server, _ = _server(tmp_path, seen, per_console=True)
        result = await _call(server, {"probe": "summary", "console": "office"})
        assert seen == [Target("office", "default")]
        assert result["data"]["seen"] == "office"
        assert result["target"] == {"console": "office", "site": "default"}

    async def test_every_console_gets_its_own_bundle(self, tmp_path, two_consoles):
        seen: list = []
        server, _ = _server(tmp_path, seen, per_console=True)
        result = await _call(server, {"console": "*"})
        assert [(entry["console"], entry["data"]["seen"]) for entry in result["data"]["results"]] == [
            ("home", "home"),
            ("office", "office"),
        ]

    async def test_a_console_is_required(self, tmp_path, two_consoles):
        seen: list = []
        server, _ = _server(tmp_path, seen, per_console=True)
        with pytest.raises(ToolError):
            await _call(server, {"probe": "summary"})
        assert seen == []

    async def test_index_and_registered_schema_advertise_console(self, tmp_path, two_consoles):
        server, register_tool = _server(tmp_path, [], per_console=True)
        registered = next(c.kwargs for c in register_tool.call_args_list if c.kwargs["name"] == SUPPORT)
        assert "console" in registered["input_schema"]["required"]
        entry = {"name": SUPPORT, "schema": {"input": registered["input_schema"] | {"required": []}}}
        assert "console" in _with_console(entry)["schema"]["input"]["required"]


class TestNotOptedIn:
    async def test_takes_no_console_and_runs_untargeted(self, tmp_path, two_consoles):
        """An app that reports on one console only keeps the tool it had: no console argument."""
        seen: list = []
        server, register_tool = _server(tmp_path, seen, per_console=False)
        result = await _call(server, {"probe": "summary"})
        assert seen == [None]
        assert result["success"] is True
        with pytest.raises(ToolError):
            await _call(server, {"probe": "summary", "console": "home"})
        registered = next(c.kwargs for c in register_tool.call_args_list if c.kwargs["name"] == SUPPORT)
        assert "console" not in registered["input_schema"]["properties"]

    async def test_one_console_takes_no_console(self, tmp_path):
        seen: list = []
        server, _ = _server(tmp_path, seen, per_console=True)
        await _call(server, {"probe": "summary"})
        assert seen == [None]


class TestLiveProbeCooldownIsPerConsole:
    async def test_probing_one_console_does_not_cool_down_another(self):
        from tests.test_support_bundle import _service

        service, adapter = _service(Product.NETWORK, live_probe_gate=LiveProbeGate(monotonic=time.monotonic))
        outcomes = []
        for console in ("home", "office", "home"):
            with targeted(Target(console)):
                outcomes.append(await service.generate(probe="connectivity"))
        assert [outcome["success"] for outcome in outcomes[:2]] == [True, True]
        assert outcomes[2]["error"] == "Failed to generate support bundle: this live probe is in cooldown."
        assert adapter.collect.await_count == 2
