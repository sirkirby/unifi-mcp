"""Every tool of every server, really registered: ``UNIFI_MAX_EFFECT`` refuses exactly the ones over it.

Each server runs in its own process, as it reads the limit once while starting. The tools are called below
argument validation, so no made-up argument can stand in for the refusal, and no console is configured.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SERVERS = ("network", "protect", "access", "drive", "innerspace", "sitemanager")
CALL_EVERY_TOOL = """
import asyncio, importlib, inspect, json, pkgutil, sys
name = sys.argv[1]
package = f"unifi_{name}_mcp"
main = importlib.import_module(f"{package}.main")
tools = importlib.import_module(f"{package}.tools")
for module in pkgutil.iter_modules(tools.__path__):
    importlib.import_module(f"{package}.tools.{module.name}")

async def call_all():
    refused = {}
    for tool in main.server._tool_manager.list_tools():
        needed = {
            key: None for key, given in inspect.signature(tool.fn).parameters.items()
            if given.default is given.empty and given.kind not in (given.VAR_KEYWORD, given.VAR_POSITIONAL)
        }
        try:
            answer = await asyncio.wait_for(tool.fn(**needed), 0.2)
        except (Exception, asyncio.TimeoutError):
            answer = None
        refused[tool.name] = isinstance(answer, dict) and answer.get("refused") == "over_limit"
    return refused

print("RESULT" + json.dumps(asyncio.run(call_all())))
"""
EFFECTS = ("read", "change", "disrupt")


def _effects(server: str) -> dict[str, str]:
    from unifi_mcp_shared.tool_effect import tool_effect

    manifest = json.loads((ROOT / f"apps/{server}/src/unifi_{server}_mcp/tools_manifest.json").read_text())
    return {
        tool["name"]: tool_effect(tool.get("annotations"), tool["permission_action"], tool.get("risk"))
        for tool in manifest["tools"]
        if tool.get("permission_action")
    }


@pytest.mark.parametrize("limit", ["read", "change"])
@pytest.mark.parametrize("server", SERVERS)
def test_a_server_refuses_exactly_the_tools_over_its_limit(server, limit, tmp_path):
    environment = {key: value for key, value in os.environ.items() if not key.startswith("UNIFI_")}
    ran = subprocess.run(
        [sys.executable, "-c", CALL_EVERY_TOOL, server],
        env={**environment, "UNIFI_MAX_EFFECT": limit, "UNIFI_DEFER_CONTROLLER_INIT": "true"},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    line = next((line for line in ran.stdout.splitlines() if line.startswith("RESULT")), None)
    assert line, ran.stderr[-2000:]
    refused = json.loads(line.removeprefix("RESULT"))
    effects = _effects(server)
    assert effects.keys() <= refused.keys(), "every tool in the manifest is registered"
    over = {name for name, effect in effects.items() if EFFECTS.index(effect) > EFFECTS.index(limit)}
    assert {name for name, was in refused.items() if was} == over
