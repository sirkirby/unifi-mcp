"""One dispatcher per effect, so a client's allow, ask and block controls can work."""

from __future__ import annotations

import json
from importlib import resources
from unittest.mock import AsyncMock

import pytest
from mcp.client import Client
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from unifi_mcp_shared import strict_dispatch
from unifi_mcp_shared.meta_tools import MAX_READ_CALLS, register_meta_tools
from unifi_mcp_shared.server import UniFiMCPServer
from unifi_mcp_shared.tool_effect import EFFECTS, tool_effect
from unifi_mcp_shared.tool_index import TOOL_REGISTRY, get_tool_index, register_tool

CASES = json.loads(resources.files("unifi_mcp_shared").joinpath("tool_effect_cases.json").read_text())
# name, readOnlyHint, destructiveHint, action, effect
TOOLS = [
    ("unifi_list_clients", True, None, "read", "read"),
    ("unifi_rename_client", False, False, "update", "change"),
    ("unifi_reboot_device", False, True, "update", "disrupt"),
    ("unifi_delete_group", False, True, "delete", "disrupt"),
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_the_rule_gives_each_case_its_effect(case):
    assert tool_effect(case["annotations"], case["permission_action"], case["risk"]) == case["effect"]


@pytest.fixture
def ran(monkeypatch):
    saved = dict(TOOL_REGISTRY)
    TOOL_REGISTRY.clear()
    calls: list[str] = []
    yield calls
    TOOL_REGISTRY.clear()
    TOOL_REGISTRY.update(saved)


@pytest.fixture
def server(ran):
    server = UniFiMCPServer("effects", version="1.0.0")
    register_meta_tools(
        server=server,
        tool_decorator=server.tool,
        tool_index_handler=AsyncMock(return_value={}),
        start_async_tool=AsyncMock(return_value={"jobId": "job-1"}),
        get_job_status=AsyncMock(return_value={"status": "done"}),
        register_tool=register_tool,
    )
    for name, read_only, destructive, action, _effect in TOOLS:

        def body(tool_name=name):
            async def run() -> dict:
                ran.append(tool_name)
                return {"success": True, "ran": tool_name}

            return run

        annotations = ToolAnnotations(readOnlyHint=read_only, destructiveHint=destructive)
        server.tool(name=name, annotations=annotations)(body())
        hints = {"readOnlyHint": read_only, **({} if destructive is None else {"destructiveHint": destructive})}
        register_tool(name=name, description=name, annotations=hints, permission_action=action)
    return server


async def _call(server, name, arguments):
    async with Client(server) as client:
        return json.loads((await client.call_tool(name, arguments)).content[0].text)


@pytest.mark.parametrize(("name", "effect"), [(tool[0], tool[4]) for tool in TOOLS])
async def test_a_tool_runs_only_through_its_own_effect(server, ran, name, effect):
    for through in EFFECTS:
        result = await _call(server, f"unifi_{through}", {"tool": name})
        if through == effect:
            assert result == {"success": True, "ran": name}
        else:
            assert (result["refused"], result["run_with"]) == ("wrong_tool", f"unifi_{effect}")
    assert ran == [name]


async def test_the_index_names_the_dispatcher_that_runs_each_tool(server):
    for include_schemas in (False, True):
        listed = get_tool_index(registration_mode="eager", include_schemas=include_schemas)["tools"]
        assert {tool["name"]: tool["run_with"] for tool in listed if "run_with" in tool} == {
            tool[0]: f"unifi_{tool[4]}" for tool in TOOLS
        }


async def test_a_client_sees_labelled_dispatchers_and_not_the_old_ones(server):
    async with Client(server) as client:
        listed = {tool.name: tool.annotations for tool in (await client.list_tools()).tools}
    assert not {"unifi_execute", "unifi_batch", "unifi_batch_status", "unifi_batch_cancel"} & set(listed)
    hints = {effect: listed[f"unifi_{effect}"] for effect in EFFECTS}
    assert {effect: (hint.read_only_hint, hint.destructive_hint) for effect, hint in hints.items()} == {
        "read": (True, False),
        "change": (False, False),
        "disrupt": (False, True),
    }


async def test_no_dispatcher_runs_another(server, ran):
    inner = {"tool": "unifi_reboot_device"}
    for through in EFFECTS:
        for nested in ("unifi_disrupt", "unifi_execute", "unifi_batch"):
            result = await _call(server, f"unifi_{through}", {"tool": nested, "arguments": inner})
            assert result["refused"] == "wrong_tool"
    assert ran == []


async def test_several_reads_run_together_and_no_write_among_them_does(server, ran):
    calls = [{"tool": "unifi_list_clients"}, {"tool": "unifi_reboot_device"}, {"tool": "unifi_list_clients"}, {}]
    result = await _call(server, "unifi_read", {"calls": calls})
    assert [row["result"]["success"] for row in result["data"]["results"]] == [True, False, True, False]
    assert ran == ["unifi_list_clients"] * 2


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"tool": "unifi_list_clients", "calls": []},
        {"calls": [{"tool": "unifi_list_clients"}] * (MAX_READ_CALLS + 1)},
        {"tool": "unifi_no_such_tool"},
    ],
    ids=["nothing", "both", "too-many", "unknown"],
)
async def test_a_read_that_cannot_run_is_refused(server, ran, arguments):
    result = await _call(server, "unifi_read", arguments)
    assert result["success"] is False and ran == []


async def test_the_old_names_still_answer_and_say_what_replaces_them(server, ran):
    executed = await _call(server, "unifi_execute", {"tool": "unifi_reboot_device"})
    assert executed["ran"] == "unifi_reboot_device" and "unifi_disrupt" in executed["deprecated"]
    batched = await _call(server, "unifi_batch", {"operations": [{"tool": "unifi_list_clients"}]})
    assert batched["jobs"][0]["jobId"] == "job-1" and "unifi_read" in batched["deprecated"]


async def test_the_old_names_still_answer_with_more_than_one_console(server, monkeypatch):
    # Then a tool whose arguments cannot be checked is refused; the manifest does not list these.
    monkeypatch.setattr(strict_dispatch, "multi_console", lambda: True)
    for name in ("unifi_execute", "unifi_batch", "unifi_batch_status", "unifi_batch_cancel"):
        with pytest.raises(ToolError, match="unknown arguments"):
            await server.call_tool(name, {"no_such_argument": 1})
    answer = await server.call_tool("unifi_batch_status", {"jobId": "job-1"})
    assert "done" in str(answer)


async def test_a_server_that_only_reads_offers_no_way_to_change_things():
    server = UniFiMCPServer("reads", version="1.0.0")
    register_meta_tools(
        server=server,
        tool_decorator=server.tool,
        tool_index_handler=AsyncMock(return_value={}),
        start_async_tool=AsyncMock(),
        get_job_status=AsyncMock(),
        register_tool=lambda **_: None,
        prefix="sitemanager",
        effects=("read",),
    )
    assert {tool.name for tool in await server.list_tools()} == {"sitemanager_tool_index", "sitemanager_read"}
