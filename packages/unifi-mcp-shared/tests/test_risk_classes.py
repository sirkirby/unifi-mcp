"""Risk classes on permissioned tools: the destructive gate, forced previews and the manifest checks.

Tools are registered on a real ``StrictKwargFastMCP`` with a real
``PolicyGateChecker`` and called through ``call_tool``, so argument
validation and the env var gates run as they do in a server.
"""

import json
import logging
import os
import pathlib
from unittest.mock import AsyncMock, Mock

import pytest
from mcp.types import ToolAnnotations
from unifi_core import jobs
from unifi_core.policy_gate import PolicyGateChecker
from unifi_mcp_shared import preview_token
from unifi_mcp_shared.meta_tools import register_meta_tools
from unifi_mcp_shared.permissioned_tool import create_permissioned_tool, preview_token_tools
from unifi_mcp_shared.risk_classes import (
    risk_classification_problems,
    risk_wording_problems,
    unclassified_tools,
)
from unifi_mcp_shared.strict_dispatch import StrictKwargFastMCP
from unifi_mcp_shared.tool_index import TOOL_REGISTRY, ToolMetadata, policy_gates_from_manifest

DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
NOT_DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
ARGS = ["slot", "confirm"]


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    for key in list(os.environ):
        if (
            key.startswith(("UNIFI_POLICY_", "UNIFI_PERMISSIONS_"))
            or "PREVIEW_TOKEN" in key
            or key.endswith(("TOOL_PERMISSION_MODE", "READ_ONLY"))
            or key == "UNIFI_AUTO_CONFIRM"
        ):
            monkeypatch.delenv(key)
    monkeypatch.setattr(preview_token, "_mode_enabled", False)


def _manifest(tmp_path: pathlib.Path, tools: dict[str, list[str]]) -> pathlib.Path:
    path = tmp_path / "tools_manifest.json"
    entries = [
        {"name": name, "schema": {"input": {"type": "object", "properties": {a: {} for a in args}}}}
        for name, args in tools.items()
    ]
    path.write_text(json.dumps({"tools": entries}), encoding="utf-8")
    return path


class Harness:
    """A Drive-like server with one tool per risk class."""

    def __init__(self, tmp_path: pathlib.Path, names: list[str]):
        self.server = StrictKwargFastMCP("test", tools_manifest_path=_manifest(tmp_path, {n: ARGS for n in names}))
        self.index: dict[str, dict] = {}
        self.executed: list[str] = []
        self.checker = PolicyGateChecker("drive", {"storage": "storage"})
        self.tool = create_permissioned_tool(
            original_tool_decorator=self.server.tool,
            policy_gate_checker=self.checker,
            server_prefix="drive",
            register_tool_fn=lambda name, **meta: self.index.__setitem__(name, meta),
            diagnostics_enabled_fn=lambda: False,
            wrap_tool_fn=lambda func, name: func,
            logger=logging.getLogger("test"),
        )

    def add(self, name: str, *, risk: str | None, action: str = "create", annotations=DESTRUCTIVE) -> None:
        kwargs = {"risk": risk} if risk is not None else {}

        @self.tool(
            name=name,
            description="d",
            permission_category="storage",
            permission_action=action,
            annotations=annotations,
            **kwargs,
        )
        async def run(slot: int, confirm: bool = False):
            if not confirm:
                return {
                    "success": True,
                    "requires_confirmation": True,
                    "preview": {"slot": slot},
                    "message": "Will run.",
                }
            self.executed.append(name)
            return {"success": True, "data": {"slot": slot}}

    async def call(self, name: str, arguments: dict) -> dict:
        return (await self.server.call_tool(name, arguments)).structured_content


async def _preview_then_confirm(harness: Harness, name: str) -> dict:
    preview = await harness.call(name, {"slot": 3, "confirm": False})
    assert preview["requires_confirmation"] is True, preview
    return await harness.call(name, {"slot": 3, "confirm": True, "preview_token": preview["preview_token"]})


# --- Registration -----------------------------------------------------------------


@pytest.mark.parametrize("risk", ["erases_data", "reachability"])
def test_risk_class_requires_destructive_hint(tmp_path, risk):
    harness = Harness(tmp_path, ["t"])
    with pytest.raises(ValueError, match="destructiveHint=True"):
        harness.add("t", risk=risk, annotations=NOT_DESTRUCTIVE)


def test_risk_class_requires_confirm(tmp_path):
    harness = Harness(tmp_path, ["t"])
    with pytest.raises(ValueError, match="confirm parameter"):

        @harness.tool(
            name="t",
            description="d",
            permission_category="storage",
            permission_action="create",
            annotations=DESTRUCTIVE,
            risk="erases_data",
        )
        async def run(slot: int):
            return {"success": True}


def test_risk_class_on_a_read_only_tool_is_refused(tmp_path):
    harness = Harness(tmp_path, ["t"])
    with pytest.raises(ValueError, match="permission_action"):

        @harness.tool(name="t", description="d", annotations=READ_ONLY, risk="reachability")
        async def run(slot: int, confirm: bool = False):
            return {"success": True}


@pytest.mark.parametrize("risk", ["none", "erases_data", "reachability"])
@pytest.mark.parametrize("action", ["udpate", "Read", "execute"])
def test_risk_class_needs_a_write_action(tmp_path, risk, action):
    # A typo'd action would otherwise be scheduled as a read and skip exclusive writes.
    harness = Harness(tmp_path, ["t"])
    with pytest.raises(ValueError, match="create, update or delete permission_action"):
        harness.add("t", risk=risk, action=action)


@pytest.mark.parametrize("action", ["create", "UPDATE", "delete"])
def test_risk_none_registers_on_any_write_action(tmp_path, action):
    harness = Harness(tmp_path, ["t"])
    harness.add("t", risk="none", action=action, annotations=NOT_DESTRUCTIVE)
    assert harness.index["t"]["risk"] == "none"


def test_unknown_risk_class_is_refused(tmp_path):
    harness = Harness(tmp_path, ["t"])
    with pytest.raises(ValueError, match="unknown risk"):
        harness.add("t", risk="spicy")


def test_risk_none_needs_nothing_and_changes_nothing(tmp_path):
    harness = Harness(tmp_path, ["plain"])
    harness.add("plain", risk="none", annotations=NOT_DESTRUCTIVE)
    assert harness.index["plain"]["risk"] == "none"
    assert "destructive_gate" not in harness.index["plain"]
    assert "plain" not in preview_token_tools()


def test_erases_data_records_its_gate_variables(tmp_path):
    harness = Harness(tmp_path, ["pool"])
    harness.add("pool", risk="erases_data")
    meta = harness.index["pool"]
    assert meta["risk"] == "erases_data"
    assert meta["destructive_gate"] == ["UNIFI_POLICY_DRIVE_STORAGE_DESTRUCTIVE", "UNIFI_POLICY_DRIVE_DESTRUCTIVE"]
    assert "preview_token" in meta["input_schema"]["properties"]
    assert "pool" in preview_token_tools()


# --- The destructive gate ------------------------------------------------------------


@pytest.mark.asyncio
async def test_erases_data_refuses_the_preview_when_the_gate_is_unset(tmp_path):
    harness = Harness(tmp_path, ["pool_off"])
    harness.add("pool_off", risk="erases_data")
    result = await harness.call("pool_off", {"slot": 3, "confirm": False})
    assert result["success"] is False
    assert "UNIFI_POLICY_DRIVE_DESTRUCTIVE=true" in result["error"]
    assert harness.executed == []


@pytest.mark.asyncio
async def test_create_gate_does_not_open_an_erasing_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_STORAGE_CREATE", "true")
    harness = Harness(tmp_path, ["pool_create_on"])
    harness.add("pool_create_on", risk="erases_data")
    result = await harness.call("pool_create_on", {"slot": 3, "confirm": True})
    assert result["success"] is False
    assert "erases data" in result["error"]


@pytest.mark.asyncio
async def test_action_gate_still_applies_when_the_destructive_gate_is_on(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_STORAGE_CREATE", "false")
    harness = Harness(tmp_path, ["pool_create_off"])
    harness.add("pool_create_off", risk="erases_data")
    result = await harness.call("pool_create_off", {"slot": 3, "confirm": False})
    assert result["success"] is False
    assert "UNIFI_POLICY_DRIVE_STORAGE_CREATE=true" in result["error"]


@pytest.mark.asyncio
async def test_enabled_erasing_tool_runs_after_its_own_preview(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    harness = Harness(tmp_path, ["pool_on"])
    harness.add("pool_on", risk="erases_data")
    result = await _preview_then_confirm(harness, "pool_on")
    assert result == {"success": True, "data": {"slot": 3}}
    assert harness.executed == ["pool_on"]


# --- Forced previews -----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("risk", ["erases_data", "reachability"])
async def test_confirm_without_a_token_is_refused_with_the_server_mode_off(tmp_path, monkeypatch, risk):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    name = f"no_token_{risk}"
    harness = Harness(tmp_path, [name])
    harness.add(name, risk=risk)
    result = await harness.call(name, {"slot": 3, "confirm": True})
    assert result["success"] is False
    assert "this tool requires a preview_token" in result["error"]
    assert harness.executed == []


@pytest.mark.asyncio
async def test_token_from_other_arguments_is_refused(tmp_path):
    harness = Harness(tmp_path, ["reach_args"])
    harness.add("reach_args", risk="reachability")
    preview = await harness.call("reach_args", {"slot": 3, "confirm": False})
    result = await harness.call("reach_args", {"slot": 4, "confirm": True, "preview_token": preview["preview_token"]})
    assert result["success"] is False
    assert "different arguments" in result["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("risk", ["erases_data", "reachability"])
async def test_bypass_mode_neither_confirms_nor_skips_the_token(tmp_path, monkeypatch, risk):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    monkeypatch.setenv("UNIFI_TOOL_PERMISSION_MODE", "bypass")
    name = f"bypass_{risk}"
    harness = Harness(tmp_path, [name])
    harness.add(name, risk=risk)

    omitted = await harness.call(name, {"slot": 3})
    assert omitted["requires_confirmation"] is True
    assert harness.executed == []

    confirmed = await harness.call(name, {"slot": 3, "confirm": True})
    assert confirmed["success"] is False
    assert harness.executed == []

    assert (await _preview_then_confirm(harness, name))["success"] is True


@pytest.mark.asyncio
async def test_bypass_mode_still_confirms_an_ordinary_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_TOOL_PERMISSION_MODE", "bypass")
    harness = Harness(tmp_path, ["plain_bypass"])
    harness.add("plain_bypass", risk="none", annotations=NOT_DESTRUCTIVE)
    assert (await harness.call("plain_bypass", {"slot": 3}))["success"] is True
    assert harness.executed == ["plain_bypass"]


@pytest.mark.asyncio
@pytest.mark.parametrize("risk", ["erases_data", "reachability"])
async def test_a_batch_job_cannot_run_a_risky_tool(tmp_path, monkeypatch, risk):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    name = f"batch_{risk}"
    harness = Harness(tmp_path, [name])
    harness.add(name, risk=risk)
    token = jobs._current_job.set("job-1")
    try:
        result = await harness.call(name, {"slot": 3, "confirm": False})
    finally:
        jobs._current_job.reset(token)
    assert result["success"] is False
    assert "cannot run in a batch" in result["error"]


# --- Manifest checks -----------------------------------------------------------------

TOOLS = [
    {"name": "list_pools", "permission_action": "read", "description": "List pools"},
    {"name": "create_pool", "permission_action": "create", "risk": "erases_data", "description": "Erases the disk."},
    {"name": "set_ip", "permission_action": "update", "risk": "reachability", "description": "May be unreachable."},
    {"name": "rename", "permission_action": "update", "risk": "none", "description": "Rename a pool."},
]
REVIEWED = {"create_pool": "erases_data", "set_ip": "reachability", "rename": "none"}


def test_matching_manifest_and_map_have_no_problems():
    assert risk_classification_problems(TOOLS, REVIEWED) == []
    assert unclassified_tools(TOOLS, REVIEWED) == []
    assert risk_wording_problems(TOOLS) == []


def test_an_unclassified_write_tool_is_a_problem():
    reviewed = {k: v for k, v in REVIEWED.items() if k != "rename"}
    assert risk_classification_problems(TOOLS, reviewed) == ["rename can change state but has no RISK_CLASSES entry"]
    assert unclassified_tools(TOOLS, reviewed) == ["rename"]


def test_a_pending_placeholder_counts_as_unclassified():
    reviewed = {**REVIEWED, "rename": "unclassified-pending"}
    assert unclassified_tools(TOOLS, reviewed) == ["rename"]
    assert "rename is classified 'unclassified-pending'" in risk_classification_problems(TOOLS, reviewed)[0]


def test_registration_and_map_must_agree():
    reviewed = {**REVIEWED, "rename": "reachability"}
    assert risk_classification_problems(TOOLS, reviewed) == [
        "rename registers risk='none' but RISK_CLASSES says 'reachability'"
    ]


def test_a_write_tool_must_declare_its_class_at_registration():
    # A missing risk kwarg is not read as "none": the classification has to be explicit.
    tools = [{**t, "risk": None} if t["name"] == "rename" else t for t in TOOLS]
    assert risk_classification_problems(tools, REVIEWED) == [
        "rename can change state but declares no risk class at registration; add risk=..."
    ]


def test_registration_and_map_must_agree_on_an_explicit_class():
    tools = [{**t, "risk": "reachability"} if t["name"] == "rename" else t for t in TOOLS]
    assert risk_classification_problems(tools, REVIEWED) == [
        "rename registers risk='reachability' but RISK_CLASSES says 'none'"
    ]


def test_stale_map_entries_are_problems():
    reviewed = {**REVIEWED, "list_pools": "none", "gone": "none"}
    assert risk_classification_problems(TOOLS, reviewed) == [
        "gone is in RISK_CLASSES but is not a create, update or delete tool in the manifest",
        "list_pools is in RISK_CLASSES but is not a create, update or delete tool in the manifest",
    ]


def test_wording_that_describes_a_risk_needs_the_class():
    tools = [
        {"name": "add_disk", "permission_action": "update", "description": "Drive ERASES the disk."},
        {"name": "move_mgmt", "permission_action": "update", "description": "Change the management network."},
        {"name": "readopt", "permission_action": "update", "risk": "erases_data", "description": "Needs re-adoption."},
        {"name": "list", "permission_action": "read", "description": "Lists disks it could erase."},
    ]
    assert risk_wording_problems(tools) == [
        "add_disk says it erases data but declares risk='none'",
        "move_mgmt says it can cut a device off but declares risk='none'",
    ]


def test_policy_gates_include_the_destructive_gate_of_an_erasing_category(tmp_path):
    path = tmp_path / "tools_manifest.json"
    path.write_text(json.dumps({"tools": TOOLS_WITH_CATEGORIES}), encoding="utf-8")
    assert policy_gates_from_manifest(path) == frozenset(
        {("storage", "create"), ("storage", "destructive"), ("devices", "update")}
    )


TOOLS_WITH_CATEGORIES = [
    {"name": "create_pool", "permission_category": "storage", "permission_action": "create", "risk": "erases_data"},
    {"name": "set_ip", "permission_category": "devices", "permission_action": "update", "risk": "reachability"},
]


# --- Batch submission ----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("risk", ["erases_data", "reachability"])
async def test_batch_refuses_a_risky_tool_before_starting_a_job(monkeypatch, risk):
    name = f"drive_batch_{risk}"
    monkeypatch.setitem(TOOL_REGISTRY, name, ToolMetadata(name=name, description="d", input_schema={}, risk=risk))
    monkeypatch.setitem(
        TOOL_REGISTRY, "drive_plain", ToolMetadata(name="drive_plain", description="d", input_schema={}, risk="none")
    )
    registered = {}

    def decorator(**kwargs):
        def wrap(func):
            registered[kwargs["name"]] = func
            return func

        return wrap

    start = AsyncMock(return_value={"jobId": "job-1"})
    register_meta_tools(
        server=Mock(),
        tool_decorator=decorator,
        tool_index_handler=AsyncMock(),
        start_async_tool=start,
        get_job_status=AsyncMock(),
        register_tool=Mock(),
        prefix="drive",
    )
    result = await registered["drive_batch"]([{"tool": name, "arguments": {}}, {"tool": "drive_plain"}])
    assert [job["tool"] for job in result["jobs"]] == ["drive_plain"]
    assert result["errors"][0]["index"] == 0
    assert "cannot run in a batch" in result["errors"][0]["error"]
    assert "drive_execute" in result["errors"][0]["error"]
    assert start.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "error"),
    [
        ({"tool": ["drive_plain"]}, "'tool' must be a tool name string"),
        ({"tool": {"name": "drive_plain"}}, "'tool' must be a tool name string"),
        ({"tool": 7}, "'tool' must be a tool name string"),
        ({"arguments": {}}, "Missing 'tool' field"),
        ("drive_plain", "Each operation must be an object"),
    ],
)
async def test_batch_reports_a_malformed_operation_by_index(monkeypatch, operation, error):
    monkeypatch.setitem(
        TOOL_REGISTRY, "drive_plain", ToolMetadata(name="drive_plain", description="d", input_schema={}, risk="none")
    )
    registered = {}

    def decorator(**kwargs):
        def wrap(func):
            registered[kwargs["name"]] = func
            return func

        return wrap

    start = AsyncMock(return_value={"jobId": "job-1"})
    register_meta_tools(
        server=Mock(),
        tool_decorator=decorator,
        tool_index_handler=AsyncMock(),
        start_async_tool=start,
        get_job_status=AsyncMock(),
        register_tool=Mock(),
        prefix="drive",
    )
    result = await registered["drive_batch"]([{"tool": "drive_plain"}, operation, {"tool": "drive_plain"}])
    assert [job["index"] for job in result["jobs"]] == [0, 2]
    assert len(result["errors"]) == 1
    assert result["errors"][0]["index"] == 1
    assert error in result["errors"][0]["error"]
    assert start.await_count == 2


# --- Routine tools whose dangerous inputs need the destructive gate ---------------------


def _add_gated_inputs(harness: Harness, name: str, **kwargs) -> None:
    @harness.tool(
        name=name,
        description="d",
        permission_category="storage",
        permission_action="update",
        annotations=NOT_DESTRUCTIVE,
        **kwargs,
    )
    async def run(slot: int, confirm: bool = False):
        if not confirm:
            return {"success": True, "requires_confirmation": True, "preview": {"slot": slot}, "message": "m"}
        harness.executed.append(name)
        return {"success": True, "data": {"slot": slot}}


def test_destructive_inputs_lists_the_gate_without_changing_the_class(tmp_path):
    harness = Harness(tmp_path, ["retention"])
    _add_gated_inputs(harness, "retention", risk="none", destructive_inputs=True)
    meta = harness.index["retention"]
    assert meta["risk"] == "none"
    assert meta["destructive_gate"] == ["UNIFI_POLICY_DRIVE_STORAGE_DESTRUCTIVE", "UNIFI_POLICY_DRIVE_DESTRUCTIVE"]
    assert "retention" not in preview_token_tools()


@pytest.mark.asyncio
async def test_destructive_inputs_never_gates_the_tool_itself(tmp_path):
    # Core refuses the dangerous inputs; the routine calls still run with the gate closed.
    harness = Harness(tmp_path, ["retention_run"])
    _add_gated_inputs(harness, "retention_run", risk="none", destructive_inputs=True)
    preview = await harness.call("retention_run", {"slot": 3, "confirm": False})
    assert preview["requires_confirmation"] is True
    result = await harness.call("retention_run", {"slot": 3, "confirm": True})
    assert result["success"] is True and harness.executed == ["retention_run"]


@pytest.mark.parametrize("risk", [None, "erases_data", "reachability"])
def test_destructive_inputs_needs_risk_none(tmp_path, risk):
    harness = Harness(tmp_path, ["t"])
    kwargs = {"destructive_inputs": True}
    if risk is not None:
        kwargs["risk"] = risk
    with pytest.raises(ValueError, match="destructive_inputs=True, so it must declare risk='none'"):

        @harness.tool(
            name="t",
            description="d",
            permission_category="storage",
            permission_action="update",
            annotations=DESTRUCTIVE,
            **kwargs,
        )
        async def run(slot: int, confirm: bool = False):
            return {"success": True}


def test_destructive_inputs_must_be_a_bool(tmp_path):
    harness = Harness(tmp_path, ["t"])
    with pytest.raises(ValueError, match="use True or omit it"):
        _add_gated_inputs(harness, "t", risk="none", destructive_inputs="yes")


def test_destructive_inputs_false_is_the_same_as_omitting_it(tmp_path):
    harness = Harness(tmp_path, ["t"])
    _add_gated_inputs(harness, "t", risk="none", destructive_inputs=False)
    assert "destructive_gate" not in harness.index["t"]


def test_policy_gates_include_the_destructive_gate_of_a_category_with_gated_inputs(tmp_path):
    path = tmp_path / "tools_manifest.json"
    tools = [
        {
            "name": "set_retention",
            "permission_category": "system",
            "permission_action": "update",
            "risk": "none",
            "destructive_gate": ["UNIFI_POLICY_X_SYSTEM_DESTRUCTIVE", "UNIFI_POLICY_X_DESTRUCTIVE"],
        },
        {"name": "rename", "permission_category": "devices", "permission_action": "update", "risk": "none"},
    ]
    path.write_text(json.dumps({"tools": tools}), encoding="utf-8")
    assert policy_gates_from_manifest(path) == frozenset(
        {("system", "update"), ("system", "destructive"), ("devices", "update")}
    )
