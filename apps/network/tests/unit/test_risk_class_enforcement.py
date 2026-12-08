"""Every Network tool with a risk class enforces it through the real permission decorator.

Tool tests elsewhere call the undecorated tool bodies (see tests/conftest.py), so
they cannot show enforcement. Here each tool the manifest classes as
``reachability`` or ``erases_data`` is wrapped by ``create_permissioned_tool``
with its manifest registration, and a stand-in body records whether it ran:

- a confirmed call without a preview token never reaches the body, in confirm
  and in bypass mode;
- bypass mode never confirms on the caller's behalf;
- the full handshake works: the preview issues a token, the confirmed call with
  that token runs, and the token is single use and bound to the arguments;
- a data-erasing tool is refused outright while its destructive gate is closed.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from unifi_core.policy_gate import PolicyGateChecker
from unifi_mcp_shared import preview_token as preview_token_module
from unifi_mcp_shared.permissioned_tool import create_permissioned_tool
from unifi_network_mcp.categories import NETWORK_CATEGORY_MAP

_SRC = Path(__file__).resolve().parents[2] / "src" / "unifi_network_mcp"
_MANIFEST = json.loads((_SRC / "tools_manifest.json").read_text())
_TOOLS = _MANIFEST["tools"] if isinstance(_MANIFEST["tools"], list) else list(_MANIFEST["tools"].values())
RISK_TOOLS = sorted(
    (entry for entry in _TOOLS if entry.get("risk") in ("reachability", "erases_data")), key=lambda e: e["name"]
)


def _function_for(tool_name: str) -> Any:
    """The module function registered under *tool_name* (found by its decorator's name= keyword)."""
    module_name = _MANIFEST["module_map"][tool_name]
    module = importlib.import_module(module_name)
    tree = ast.parse(Path(module.__file__).read_text())
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        for decorator in node.decorator_list:
            if isinstance(decorator, ast.Call) and any(
                kw.arg == "name" and isinstance(kw.value, ast.Constant) and kw.value.value == tool_name
                for kw in decorator.keywords
            ):
                return getattr(module, node.name)
    raise AssertionError(f"no function registered as {tool_name} in {module_name}")


class _Body:
    """Stand-in tool body with the real signature; records every call."""

    def __init__(self, real: Any) -> None:
        self.calls: list[dict] = []
        self.__signature__ = inspect.signature(real)
        self.__name__ = real.__name__
        self.__doc__ = real.__doc__

    async def __call__(self, *args, **kwargs):
        bound = self.__signature__.bind(*args, **kwargs)
        bound.apply_defaults()
        self.calls.append(dict(bound.arguments))
        if bound.arguments.get("confirm"):
            return {"success": True, "executed": True}
        return {"success": True, "requires_confirmation": True, "message": "Preview."}


def _wrap(entry: dict) -> tuple[Any, _Body]:
    body = _Body(_function_for(entry["name"]))
    decorator = create_permissioned_tool(
        original_tool_decorator=lambda *a, **k: lambda fn: fn,
        policy_gate_checker=PolicyGateChecker(server_prefix="network", category_map=NETWORK_CATEGORY_MAP),
        server_prefix="network",
        register_tool_fn=MagicMock(),
        diagnostics_enabled_fn=lambda: False,
        wrap_tool_fn=lambda fn, name: fn,
        logger=MagicMock(),
    )
    gated = decorator(
        name=entry["name"],
        description=entry.get("description", ""),
        annotations=entry["annotations"],
        permission_category=entry["permission_category"],
        permission_action=entry["permission_action"],
        risk=entry["risk"],
    )(body)
    return gated, body


def _required_arguments(body: _Body) -> dict:
    """A placeholder for every required argument; the stand-in body ignores their values."""
    return {
        name: f"arg-{name}"
        for name, param in body.__signature__.parameters.items()
        if name != "confirm" and param.default is inspect.Parameter.empty
    }


@pytest.fixture
def gates_open(monkeypatch):
    """Allow every action gate; the destructive gate is opened per test."""
    for action in ("CREATE", "UPDATE", "DELETE"):
        monkeypatch.setenv(f"UNIFI_POLICY_NETWORK_{action}", "true")
    monkeypatch.delenv("UNIFI_POLICY_NETWORK_DESTRUCTIVE", raising=False)
    monkeypatch.delenv("UNIFI_NETWORK_TOOL_PERMISSION_MODE", raising=False)
    monkeypatch.delenv("UNIFI_TOOL_PERMISSION_MODE", raising=False)
    # create_permissioned_tool records the process-wide preview-token mode; keep it test-local.
    monkeypatch.setattr(preview_token_module, "_mode_enabled", preview_token_module.preview_token_mode_enabled())


def _open_destructive_gate(entry: dict, monkeypatch) -> None:
    if entry["risk"] == "erases_data":
        monkeypatch.setenv("UNIFI_POLICY_NETWORK_DESTRUCTIVE", "true")


def test_the_manifest_classifies_the_expected_risk_tools():
    names = {entry["name"] for entry in RISK_TOOLS}
    assert "unifi_delete_backup" in names
    assert "unifi_update_device_radio" in names
    assert len(RISK_TOOLS) == 11


@pytest.mark.parametrize("mode", [None, "bypass"])
@pytest.mark.parametrize("entry", RISK_TOOLS, ids=lambda e: e["name"])
async def test_confirm_without_a_token_never_runs(entry, mode, gates_open, monkeypatch):
    _open_destructive_gate(entry, monkeypatch)
    if mode:
        monkeypatch.setenv("UNIFI_NETWORK_TOOL_PERMISSION_MODE", mode)
    gated, body = _wrap(entry)

    result = await gated(**_required_arguments(body), confirm=True)

    assert result["success"] is False
    assert "requires a preview_token" in result["error"]
    assert body.calls == []


@pytest.mark.parametrize("entry", RISK_TOOLS, ids=lambda e: e["name"])
async def test_bypass_mode_never_confirms_on_the_callers_behalf(entry, gates_open, monkeypatch):
    _open_destructive_gate(entry, monkeypatch)
    monkeypatch.setenv("UNIFI_NETWORK_TOOL_PERMISSION_MODE", "bypass")
    gated, body = _wrap(entry)

    result = await gated(**_required_arguments(body))

    assert result.get("requires_confirmation") is True
    assert [call.get("confirm") for call in body.calls] == [False]


@pytest.mark.parametrize("entry", RISK_TOOLS, ids=lambda e: e["name"])
async def test_the_preview_token_handshake_runs_once_for_the_previewed_arguments(entry, gates_open, monkeypatch):
    _open_destructive_gate(entry, monkeypatch)
    gated, body = _wrap(entry)
    arguments = _required_arguments(body)

    if arguments:
        # A token is bound to the arguments it previewed.
        first = next(iter(arguments))
        token = (await gated(**arguments, confirm=False))["preview_token"]
        changed = await gated(**{**arguments, first: "something-else"}, confirm=True, preview_token=token)
        assert changed["success"] is False and "refused" in changed["error"]

    token = (await gated(**arguments, confirm=False))["preview_token"]
    executed = await gated(**arguments, confirm=True, preview_token=token)
    replayed = await gated(**arguments, confirm=True, preview_token=token)

    assert executed == {"success": True, "executed": True}
    assert replayed["success"] is False and "refused" in replayed["error"]
    assert [call.get("confirm") for call in body.calls].count(True) == 1


@pytest.mark.parametrize("entry", [e for e in RISK_TOOLS if e["risk"] == "erases_data"], ids=lambda e: e["name"])
async def test_a_data_erasing_tool_is_refused_while_its_destructive_gate_is_closed(entry, gates_open):
    gated, body = _wrap(entry)

    preview = await gated(**_required_arguments(body), confirm=False)

    assert preview["success"] is False
    assert "DESTRUCTIVE" in preview["error"]
    assert body.calls == []
