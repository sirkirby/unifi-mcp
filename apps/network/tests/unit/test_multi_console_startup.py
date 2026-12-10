"""With console files present the Network server targets every call at a named console (real import order)."""

from __future__ import annotations

import os
import subprocess
import sys

_PROBE = """\
import asyncio, socket, sys

def _no_network(event, args):
    if event == "socket.connect" and args[0].family in (socket.AF_INET, socket.AF_INET6):
        raise ConnectionRefusedError("the probe must not open a network connection")
if sys.platform != "win32":
    sys.addaudithook(_no_network)

import unifi_network_mcp.main as m
from unifi_network_mcp import runtime
import unifi_network_mcp.tools.clients  # registers its tools through the permissioned decorator
from unifi_core.targeting import Target
from unifi_mcp_shared.console_targeting import targeted
from unifi_mcp_shared.response_serialization import normalize_call_tool_result
from mcp.server.mcpserver.exceptions import ToolError

assert runtime.console_registry.mode == "multi"
assert runtime.own_console_handle() == "home"
assert runtime.console_handles() == ("home", "lake")
home = runtime.for_console("home", "connection_manager")
lake = runtime.for_console("lake", "connection_manager")
assert home is not lake
assert (lake.host, lake.site, lake.console_identity.token) == ("192.0.2.12", "cabin", "mac:02:00:00:00:00:0b")
assert home.console_identity.token == "mac:02:00:00:00:00:0a"
assert runtime.for_console("lake", "client_manager") is not runtime.for_console("home", "client_manager")

async def _down(label):
    async def ensure_connected():
        return False
    return ensure_connected

async def main():
    for cm, label in ((home, "HOME-DOWN"), (lake, "LAKE-DOWN")):
        cm.ensure_connected = await _down(label)
        cm.not_connected_message = (lambda text: lambda: text)(label)
    tools = {t.name: t for t in await m.server.list_tools()}
    schema = tools["unifi_list_clients"].input_schema
    assert "console" in schema["required"], schema
    try:
        await m.server.call_tool("unifi_list_clients", {})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a call without a console ran")
    to_lake = normalize_call_tool_result(await m.server.call_tool("unifi_list_clients", {"console": "lake"}))
    assert "LAKE-DOWN" in to_lake["error"] and to_lake["target"]["console"] == "lake", to_lake
    both = normalize_call_tool_result(await m.server.call_tool("unifi_list_clients", {"console": "*"}))
    errors = {r["console"]: r["error"] for r in both["data"]["results"]}
    assert "HOME-DOWN" in errors["home"] and "LAKE-DOWN" in errors["lake"], both
    with targeted(Target(console="home")):
        home_gate = runtime.get_operation_gate()
    with targeted(Target(console="lake")):
        lake_gate = runtime.get_operation_gate()
    assert home_gate is not lake_gate
    bundle = await runtime.get_support_bundle_handler()("summary")
    assert bundle["console"] == "home" and "lake" in bundle["note"], bundle

asyncio.run(main())
print("multi-console-probe-ok")
"""


def _run(tmp_path, lake_body: str):
    consoles = tmp_path / "network.d"
    consoles.mkdir()
    lake = consoles / "lake.env"
    lake.write_text(lake_body, encoding="utf-8")
    lake.chmod(0o600)
    probe = tmp_path / "probe.py"
    probe.write_text(_PROBE, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("UNIFI_") and k != "CONFIG_PATH"}
    env.update(
        {
            "UNIFI_NETWORK_HOST": "192.0.2.11",
            "UNIFI_NETWORK_USERNAME": "home-user",
            "UNIFI_NETWORK_PASSWORD": "SENTINEL-home-password",
            "UNIFI_NETWORK_CONSOLE_NAME": "home",
            "UNIFI_NETWORK_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0a",
            "UNIFI_NETWORK_CONSOLES_DIR": str(consoles),
        }
    )
    return subprocess.run(
        [sys.executable, str(probe)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False
    )


def test_every_call_names_a_console_and_reaches_only_that_console(tmp_path):
    result = _run(
        tmp_path,
        "UNIFI_HOST=192.0.2.12\nUNIFI_USERNAME=lake-user\nUNIFI_PASSWORD=SENTINEL-lake-password\n"
        "UNIFI_SITE=cabin\nUNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\n",
    )
    assert result.returncode == 0, result.stderr
    assert "multi-console-probe-ok" in result.stdout
    assert "SENTINEL" not in result.stderr


def test_an_unusable_console_file_refuses_startup(tmp_path):
    result = _run(tmp_path, "UNIFI_HOST=192.0.2.12\nUNIFI_PASSWORD=SENTINEL-lake-password\n")
    assert result.returncode == 2
    assert "UNIFI_CONSOLE_IDENTITY" in result.stderr
    assert "SENTINEL" not in result.stderr
