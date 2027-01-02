"""``UNIFI_MAX_EFFECT``: what a server refuses, over MCP and on every way of calling a tool."""

from __future__ import annotations

import json
import logging
from unittest.mock import AsyncMock

import pytest
from mcp.types import ToolAnnotations
from unifi_core.policy_gate import PolicyGateChecker
from unifi_mcp_shared.effect_limit import EFFECT_LIMIT_VAR, effect_limit, within_limit
from unifi_mcp_shared.meta_tools import register_meta_tools
from unifi_mcp_shared.permissioned_tool import create_permissioned_tool
from unifi_mcp_shared.server import UniFiMCPServer
from unifi_mcp_shared.tool_effect import EFFECTS
from unifi_mcp_shared.tool_index import TOOL_REGISTRY, get_tool_index, register_tool

# name, readOnlyHint, destructiveHint, action, risk, effect
TOOLS = [
    ("unifi_list_clients", True, None, "read", None, "read"),
    ("unifi_rename_client", False, False, "update", "none", "change"),
    ("unifi_block_client", False, True, "update", "none", "disrupt"),
    ("unifi_reboot_device", False, True, "update", "reachability", "disrupt"),
    ("unifi_delete_group", False, True, "delete", "none", "disrupt"),
]


@pytest.fixture(autouse=True)
def registry():
    saved = dict(TOOL_REGISTRY)
    TOOL_REGISTRY.clear()
    yield
    TOOL_REGISTRY.clear()
    TOOL_REGISTRY.update(saved)


def _server(ran: list[str]) -> UniFiMCPServer:
    server = UniFiMCPServer("limits", version="1.0.0")
    register_meta_tools(
        server=server,
        tool_decorator=server.tool,
        tool_index_handler=AsyncMock(return_value={}),
        start_async_tool=AsyncMock(return_value={"jobId": "job-1"}),
        get_job_status=AsyncMock(return_value={"status": "done"}),
        register_tool=register_tool,
    )
    tool = create_permissioned_tool(
        original_tool_decorator=server.tool,
        policy_gate_checker=PolicyGateChecker("network"),
        server_prefix="NETWORK",
        register_tool_fn=register_tool,
        diagnostics_enabled_fn=lambda: False,
        wrap_tool_fn=lambda func, name: func,
        logger=logging.getLogger("test"),
    )
    for name, read_only, destructive, action, risk, _ in TOOLS:

        def body(tool_name=name):
            async def run(confirm: bool = False) -> dict:
                ran.append(tool_name)
                return {"success": True}

            return run

        tool(
            name=name,
            description=name,
            permission_category="clients",
            permission_action=action,
            annotations=ToolAnnotations(readOnlyHint=read_only, destructiveHint=destructive),
            **({"risk": risk} if risk else {}),
        )(body())
    return server


def _answer(result) -> dict:
    return result.structured_content or json.loads(result.content[0].text)


@pytest.mark.parametrize("limit", [None, "", *EFFECTS, " Change "])
@pytest.mark.parametrize("through", ["name", "dispatcher", "execute"])
async def test_only_tools_within_the_limit_run(monkeypatch, limit, through):
    monkeypatch.delenv(EFFECT_LIMIT_VAR, raising=False)
    if limit is not None:
        monkeypatch.setenv(EFFECT_LIMIT_VAR, limit)
    top = (limit or "").strip().lower() or "disrupt"
    ran: list[str] = []
    server = _server(ran)
    for name, *_, effect in TOOLS:
        ran.clear()
        # Unconfirmed: a tool over the limit gives no preview either.
        call = {"name": (name, {}), "execute": ("unifi_execute", {"tool": name})}.get(
            through, (f"unifi_{effect}", {"tool": name})
        )
        answer = _answer(await server.call_tool(*call))
        if within_limit(effect, top):
            assert ran == [name], answer
        else:
            assert (ran, answer["success"], answer["refused"]) == ([], False, "over_limit")
            assert EFFECT_LIMIT_VAR in answer["error"] and "Nothing was sent" in answer["error"]


async def test_the_limit_opens_nothing_that_was_closed(monkeypatch):
    monkeypatch.setenv(EFFECT_LIMIT_VAR, "disrupt")
    monkeypatch.setenv("UNIFI_READ_ONLY", "true")
    ran: list[str] = []
    answer = _answer(await _server(ran).call_tool("unifi_rename_client", {"confirm": True}))
    assert not ran and "read-only mode" in answer["error"]


@pytest.mark.parametrize("value", ["none", "look", "true", "read,change"])
def test_a_value_that_is_no_limit_stops_the_server_without_repeating_it(monkeypatch, value):
    monkeypatch.setenv(EFFECT_LIMIT_VAR, value)
    with pytest.raises(ValueError, match="must be read, change or disrupt$"):
        _server([])


@pytest.mark.parametrize("include_schemas", [False, True])
def test_the_index_marks_exactly_what_is_refused(monkeypatch, include_schemas):
    _server([])
    without = get_tool_index(registration_mode="eager", include_schemas=include_schemas)
    assert "limit" not in without and not any("over_limit" in tool for tool in without["tools"])
    for limit in EFFECTS:
        monkeypatch.setenv(EFFECT_LIMIT_VAR, limit)
        index = get_tool_index(registration_mode="eager", include_schemas=include_schemas)
        marked = {tool["name"] for tool in index["tools"] if tool.get("over_limit")}
        assert marked == {name for name, *_, effect in TOOLS if not within_limit(effect, effect_limit())}
        assert ("limit" in index) is (limit != "disrupt")
