"""Every tool of every server, really registered: ``UNIFI_MAX_EFFECT`` refuses exactly the ones over it.

Each server runs in its own process, as it reads the limit once while starting. No console is configured, and
the process cannot open a connection. One test calls the tools below argument validation, so no made-up argument
can stand in for the refusal. The other starts the server as its command does, in each registration mode, and
calls them as a client would.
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
NO_NETWORK = """
import socket
def refuse(self, address, *rest):
    raise OSError("no connections in this test")
socket.socket.connect = socket.socket.connect_ex = refuse
"""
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
START_AND_CALL = """
import asyncio, importlib, json, sys
from unifi_mcp_shared.meta_tools import normalize_call_tool_result
name, prefix = sys.argv[1:3]
wanted = json.loads(sys.argv[3])
main = importlib.import_module(f"unifi_{name}_mcp.main")

async def answer(tool, arguments):
    try:
        return normalize_call_tool_result(await main.server.call_tool(tool, arguments))
    except Exception as error:
        return {"error": str(error)}

async def call_all(**_):
    answers = {}
    for tool, (arguments, dispatcher) in wanted.items():
        answers[tool] = [
            await answer(tool, arguments),
            await answer(f"{prefix}_{dispatcher}", {"tool": tool, "arguments": arguments}),
        ]
    print("RESULT" + json.dumps(answers, default=str), flush=True)

importlib.import_module("unifi_mcp_shared.transport").run_transports = call_all
main.run_transports = call_all
asyncio.run(main.main_async())
"""
EFFECTS = ("read", "change", "disrupt")
PREFIXES = {"network": "unifi"}
PLACEHOLDERS = {"string": "x", "integer": 1, "number": 1, "boolean": True, "array": [], "object": {}}


def _manifest(server: str) -> list[dict]:
    manifest = json.loads((ROOT / f"apps/{server}/src/unifi_{server}_mcp/tools_manifest.json").read_text())
    return [tool for tool in manifest["tools"] if tool.get("permission_action")]


def _effects(server: str) -> dict[str, str]:
    from unifi_mcp_shared.tool_effect import tool_effect

    return {
        tool["name"]: tool_effect(tool.get("annotations"), tool["permission_action"], tool.get("risk"))
        for tool in _manifest(server)
    }


def _run(script: str, server: str, cwd: Path, *arguments: str, **settings: str):
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("UNIFI_") and k != "CONFIG_PATH"}
    ran = subprocess.run(
        [sys.executable, "-c", NO_NETWORK + script, server, *arguments],
        env={**inherited, "UNIFI_DEFER_CONTROLLER_INIT": "true", **settings},
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=120,
    )
    line = next((line for line in ran.stdout.splitlines() if line.startswith("RESULT")), None)
    assert line, ran.stderr[-2000:]
    return json.loads(line.removeprefix("RESULT"))


@pytest.mark.parametrize("limit", ["read", "change"])
@pytest.mark.parametrize("server", SERVERS)
def test_a_server_refuses_exactly_the_tools_over_its_limit(server, limit, tmp_path):
    refused = _run(CALL_EVERY_TOOL, server, tmp_path, UNIFI_MAX_EFFECT=limit)
    effects = _effects(server)
    assert effects.keys() <= refused.keys(), "every tool in the manifest is registered"
    over = {name for name, effect in effects.items() if EFFECTS.index(effect) > EFFECTS.index(limit)}
    assert {name for name, was in refused.items() if was} == over


@pytest.mark.parametrize("mode", ["eager", "lazy", "meta_only"])
@pytest.mark.parametrize("server", [server for server in SERVERS if server != "sitemanager"])
def test_a_started_server_runs_nothing_over_its_limit(server, mode, tmp_path):
    effects = _effects(server)
    over = {}
    for tool in _manifest(server):
        if effects[tool["name"]] == "disrupt":
            schema = tool["schema"]["input"]
            arguments = {
                key: PLACEHOLDERS.get(schema["properties"][key].get("type")) for key in schema.get("required", [])
            }
            over[tool["name"]] = (arguments, "disrupt")
    answers = _run(
        START_AND_CALL,
        server,
        tmp_path,
        PREFIXES.get(server, server),
        json.dumps(over),
        UNIFI_MAX_EFFECT="change",
        UNIFI_TOOL_REGISTRATION_MODE=mode,
        **{f"UNIFI_{server.upper()}_HOST": "192.0.2.1"},
        **{f"UNIFI_{server.upper()}_USERNAME": "nobody"},
        **{f"UNIFI_{server.upper()}_PASSWORD": "nothing"},
    )
    assert answers.keys() == over.keys()
    # A made-up argument may be turned down before the limit is reached; no tool may get past both.
    stopped_by_limit = [name for name, given in answers.items() if all(a.get("refused") == "over_limit" for a in given)]
    assert len(stopped_by_limit) > len(over) / 2, answers
    for name, given in answers.items():
        for answer in given:
            turned_down = "validation error" in answer["error"] or "invalid arguments" in answer["error"]
            assert answer.get("refused") == "over_limit" or turned_down, (name, answer)
            if answer.get("refused"):
                assert answer["mutation_applied"] is False
