"""Generic enforcement tests for every tool an app's manifest classes as ``reachability`` or ``erases_data``.

Tool tests elsewhere call undecorated tool bodies (see tool_module_isolation.py),
so they cannot show enforcement. These tests wrap each risk-class tool with the
real ``create_permissioned_tool`` using its manifest registration and a stand-in
body that records whether it ran, then check:

- a confirmed call without a preview token never reaches the body, in confirm
  and in bypass mode;
- bypass mode never confirms on the caller's behalf;
- the preview issues a token, the confirmed call with that token runs once, and
  the token is single use and bound to the previewed arguments;
- a data-erasing tool is refused outright while its destructive gate is closed.

An app opts in with a test module that defines ``RISK_APP`` and imports the
tests and the ``pytest_generate_tests`` hook from here::

    from risk_class_enforcement import RiskApp, pytest_generate_tests, test_...  # noqa: F401
    RISK_APP = RiskApp(src=..., server_prefix="drive", category_map=DRIVE_CATEGORY_MAP)

The tool list is read from the manifest, so a new risk-class tool is covered
the moment it is generated into the manifest. An app with none yet reports the
parametrized tests as skipped for an empty parameter set.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from unifi_core.policy_gate import PolicyGateChecker
from unifi_mcp_shared import preview_token as preview_token_module
from unifi_mcp_shared.permissioned_tool import create_permissioned_tool

RISK_CLASSES = ("reachability", "erases_data")


@dataclass(frozen=True)
class RiskApp:
    """One app's manifest and gate wiring, as its ``main`` passes them to the permission decorator."""

    src: Path
    server_prefix: str
    category_map: dict
    manifest: dict = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "manifest", json.loads((self.src / "tools_manifest.json").read_text()))

    @property
    def tools(self) -> list[dict]:
        tools = self.manifest["tools"]
        return tools if isinstance(tools, list) else list(tools.values())

    @property
    def classified_tools(self) -> list[dict]:
        """Every tool the manifest records a risk class for (``none`` included)."""
        return [entry for entry in self.tools if "risk" in entry]

    @property
    def risk_tools(self) -> list[dict]:
        return sorted((e for e in self.tools if e.get("risk") in RISK_CLASSES), key=lambda e: e["name"])

    @property
    def erasing_tools(self) -> list[dict]:
        return [entry for entry in self.risk_tools if entry["risk"] == "erases_data"]

    @property
    def env_prefix(self) -> str:
        return f"UNIFI_POLICY_{self.server_prefix.upper()}"


def pytest_generate_tests(metafunc) -> None:
    """Parametrize the tests below from the calling module's ``RISK_APP``."""
    app: RiskApp | None = getattr(metafunc.module, "RISK_APP", None)
    if app is None:
        return
    if "risk_tool" in metafunc.fixturenames:
        metafunc.parametrize("risk_tool", app.risk_tools, ids=lambda e: e["name"])
    if "erasing_tool" in metafunc.fixturenames:
        metafunc.parametrize("erasing_tool", app.erasing_tools, ids=lambda e: e["name"])
    if "permission_mode" in metafunc.fixturenames:
        metafunc.parametrize("permission_mode", ["confirm", "bypass"])


def _function_for(app: RiskApp, tool_name: str) -> Any:
    """The module function registered under *tool_name* (found by its decorator's ``name=`` keyword)."""
    module = importlib.import_module(app.manifest["module_map"][tool_name])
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
    raise AssertionError(f"no function registered as {tool_name} in {module.__name__}")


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


def _wrap(app: RiskApp, entry: dict) -> tuple[Any, _Body]:
    body = _Body(_function_for(app, entry["name"]))
    decorator = create_permissioned_tool(
        original_tool_decorator=lambda *a, **k: lambda fn: fn,
        policy_gate_checker=PolicyGateChecker(server_prefix=app.server_prefix, category_map=app.category_map),
        server_prefix=app.server_prefix,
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


def _open_gates(app: RiskApp, monkeypatch, *, destructive: bool) -> None:
    """Allow every action gate, set the destructive gate as asked, and start in confirm mode."""
    for action in ("CREATE", "UPDATE", "DELETE"):
        monkeypatch.setenv(f"{app.env_prefix}_{action}", "true")
    if destructive:
        monkeypatch.setenv(f"{app.env_prefix}_DESTRUCTIVE", "true")
    else:
        monkeypatch.delenv(f"{app.env_prefix}_DESTRUCTIVE", raising=False)
    monkeypatch.delenv(f"UNIFI_{app.server_prefix.upper()}_TOOL_PERMISSION_MODE", raising=False)
    monkeypatch.delenv("UNIFI_TOOL_PERMISSION_MODE", raising=False)
    # create_permissioned_tool records the process-wide preview-token mode; keep it test-local.
    monkeypatch.setattr(preview_token_module, "_mode_enabled", preview_token_module.preview_token_mode_enabled())


def _set_mode(app: RiskApp, monkeypatch, mode: str) -> None:
    if mode == "bypass":
        monkeypatch.setenv(f"UNIFI_{app.server_prefix.upper()}_TOOL_PERMISSION_MODE", "bypass")


def test_the_manifest_walk_sees_the_classified_write_tools(request):
    """Guard against a silently empty walk: the manifest must carry risk classes to read."""
    app: RiskApp = request.module.RISK_APP
    assert app.classified_tools, f"{app.server_prefix} manifest records no risk class; the walk would test nothing"
    assert {entry["risk"] for entry in app.classified_tools} <= {"none", *RISK_CLASSES}


async def test_confirm_without_a_token_never_runs(request, risk_tool, permission_mode, monkeypatch):
    app: RiskApp = request.module.RISK_APP
    _open_gates(app, monkeypatch, destructive=True)
    _set_mode(app, monkeypatch, permission_mode)
    gated, body = _wrap(app, risk_tool)

    result = await gated(**_required_arguments(body), confirm=True)

    assert result["success"] is False
    assert "requires a preview_token" in result["error"]
    assert body.calls == []


async def test_bypass_mode_never_confirms_on_the_callers_behalf(request, risk_tool, monkeypatch):
    app: RiskApp = request.module.RISK_APP
    _open_gates(app, monkeypatch, destructive=True)
    _set_mode(app, monkeypatch, "bypass")
    gated, body = _wrap(app, risk_tool)

    result = await gated(**_required_arguments(body))

    assert result.get("requires_confirmation") is True
    assert [call.get("confirm") for call in body.calls] == [False]


async def test_the_preview_token_handshake_runs_once_for_the_previewed_arguments(request, risk_tool, monkeypatch):
    app: RiskApp = request.module.RISK_APP
    _open_gates(app, monkeypatch, destructive=True)
    gated, body = _wrap(app, risk_tool)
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


async def test_a_data_erasing_tool_is_refused_while_its_destructive_gate_is_closed(request, erasing_tool, monkeypatch):
    app: RiskApp = request.module.RISK_APP
    _open_gates(app, monkeypatch, destructive=False)
    gated, body = _wrap(app, erasing_tool)

    preview = await gated(**_required_arguments(body), confirm=False)

    assert preview["success"] is False
    assert "DESTRUCTIVE" in preview["error"]
    assert body.calls == []
