"""Every tool with a ``confirm`` parameter returns a standard preview.

Preview-token mode mints a token only for a successful preview that sets
``requires_confirmation``, so a tool whose preview omits it can never execute
in that mode. The ``unifi_core.confirmation`` helpers set it; a hand-built
preview dict has to set it itself.

The check reads each tool module's source: the preview path is the body of
``if not confirm:``, or what follows an ``if confirm:`` that has no ``else``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOL_MODULES = sorted(ROOT.glob("apps/*/src/*/tools/*.py"))
PREVIEW_HELPERS = frozenset(
    (
        "preview_response",
        "create_preview",
        "update_preview",
        "delete_preview",
        "toggle_preview",
        # InnerSpace's response helper, which sets requires_confirmation on a core preview.
        "write_preview",
    )
)

# Tools whose every path returns a failure, so they have no preview to tokenise.
NO_PREVIEW_TOOLS = {
    # uiprotect cannot create or delete liveviews; both tools validate and return success=False.
    "protect_create_liveview",
    "protect_delete_liveview",
    # uiprotect cannot delete individual recordings; the tool always returns success=False.
    "protect_delete_recording",
    # An Access console has no address for either that we know to work; both managers refuse.
    "access_create_credential",
    "access_revoke_credential",
}


def _tool_name(fn: ast.AsyncFunctionDef | ast.FunctionDef) -> str | None:
    for decorator in fn.decorator_list:
        if isinstance(decorator, ast.Call):
            for keyword in decorator.keywords:
                if keyword.arg == "name" and isinstance(keyword.value, ast.Constant):
                    return keyword.value.value
    return None


def _confirm_tools() -> dict[str, tuple[Path, ast.AsyncFunctionDef | ast.FunctionDef]]:
    tools = {}
    for path in TOOL_MODULES:
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            if "confirm" not in {a.arg for a in node.args.args + node.args.kwonlyargs}:
                continue
            name = _tool_name(node)
            if name is not None:
                tools[name] = (path, node)
    return tools


def _is_confirm(test: ast.expr) -> bool:
    return isinstance(test, ast.Name) and test.id == "confirm"


def _is_not_confirm(test: ast.expr) -> bool:
    return isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not) and _is_confirm(test.operand)


def _preview_paths(fn: ast.AST) -> list[list[ast.stmt]]:
    paths = []
    for node in ast.walk(fn):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if not isinstance(block, list):
                continue
            for index, stmt in enumerate(block):
                if not isinstance(stmt, ast.If):
                    continue
                if _is_not_confirm(stmt.test):
                    paths.append(stmt.body)
                elif _is_confirm(stmt.test):
                    paths.append(stmt.orelse or block[index + 1 :])
    return paths


def _calls_passing_confirm(fn: ast.AST) -> list[str]:
    return [
        node.func.id
        for node in ast.walk(fn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and any(keyword.arg == "confirm" and _is_confirm(keyword.value) for keyword in node.keywords)
    ]


def _is_standard_preview(path: list[ast.stmt]) -> bool:
    for stmt in path:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call):
                func = node.func
                called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
                if called in PREVIEW_HELPERS:
                    return True
            if isinstance(node, ast.Constant) and node.value == "requires_confirmation":
                return True
    return False


TOOLS = _confirm_tools()


def test_scan_finds_confirm_tools_on_every_server():
    servers = {path.relative_to(ROOT).parts[1] for path, _ in TOOLS.values()}
    assert servers == {"network", "protect", "access", "innerspace", "drive"}
    assert NO_PREVIEW_TOOLS <= TOOLS.keys()


@pytest.mark.parametrize("tool_name", sorted(TOOLS.keys() - NO_PREVIEW_TOOLS))
def test_preview_path_sets_requires_confirmation(tool_name):
    path, fn = TOOLS[tool_name]
    # Two tools can share a function that previews and writes.
    functions = {node.name: node for node in ast.parse(path.read_text()).body if isinstance(node, ast.AsyncFunctionDef)}
    handed_to = next((functions[name] for name in _calls_passing_confirm(fn) if name in functions), fn)
    previews = _preview_paths(handed_to)

    assert previews, f"{tool_name} ({path.relative_to(ROOT)}:{fn.lineno}) has no recognisable preview branch"
    missing = [p[0].lineno for p in previews if p and not _is_standard_preview(p)]
    assert missing == [], (
        f"{tool_name} ({path.relative_to(ROOT)}) builds a preview without requires_confirmation at lines {missing}; "
        "use a unifi_core.confirmation helper"
    )


@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_a_tool_that_writes_never_calls_another(tool_name):
    """Each tool takes the write turn and picks the console itself, so a nested one is refused."""
    path, fn = TOOLS[tool_name]
    tools = {other.name for other_path, other in TOOLS.values() if other_path == path}

    called = {node.func.id for node in ast.walk(fn) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    assert called & tools == set()


@pytest.mark.parametrize("tool_name", sorted(NO_PREVIEW_TOOLS))
def test_no_preview_tools_have_no_preview_branch(tool_name):
    _, fn = TOOLS[tool_name]

    assert _preview_paths(fn) == []
