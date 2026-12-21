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
assert runtime.console_handles() == ("home", "barn", "lake")
home = runtime.for_console("home", "connection_manager")
lake = runtime.for_console("lake", "connection_manager")
barn = runtime.for_console("barn", "connection_manager")
assert home is not lake
assert (lake.host, lake.site, lake.console_identity.token) == ("192.0.2.12", "cabin", "mac:02:00:00:00:00:0b")
assert home.console_identity.token == "mac:02:00:00:00:00:0a"
# Each console names itself in logs, and keeps its own controller type.
assert (home.console_name, lake.console_name, barn.console_name) == ("home", "lake", "barn")
assert (home._controller_type, lake._controller_type, barn._controller_type) == (None, "proxy", None)
# A console file that names no site runs on, and is labelled with, the default site.
assert barn.site == "default" and runtime.console_registry.get("barn").default_site == "default"
assert runtime.for_console("lake", "client_manager") is not runtime.for_console("home", "client_manager")
# The tool index publishes every console, with its recorded identity, for gateways such as the relay.
from unifi_network_mcp.tool_index import get_tool_index
published = get_tool_index(name="unifi_list_clients", include_schemas=True)
assert [(c["console"], c["identity"], c["default_site"]) for c in published["consoles"]] == [
    ("home", "mac:02:00:00:00:00:0a", "default"),
    ("barn", "mac:02:00:00:00:00:0c", "default"),
    ("lake", "mac:02:00:00:00:00:0b", "cabin"),
], published["consoles"]
assert "192.0.2." not in repr(published["consoles"])
assert published["tools"][0]["permission_action"] == "read"

async def _down(label):
    async def ensure_connected():
        return False
    return ensure_connected

async def main():
    for cm, label in ((home, "HOME-DOWN"), (lake, "LAKE-DOWN"), (barn, "BARN-DOWN")):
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
    await _registered_by_main(_support_bundle_checks)


async def _registered_by_main(checks):
    # Run main_async as the server would, with checks in place of the transports and no controller I/O.
    import unifi_mcp_shared.transport as transport

    async def no_connect(**_):
        return False

    async def serve(**_):
        await checks()

    m.connect_controller_at_startup = no_connect
    transport.run_transports = serve
    await m.main_async()


async def _support_bundle_checks():
    await _resource_checks()
    tools = {t.name: t for t in await m.server.list_tools()}
    assert "console" in tools["unifi_get_support_bundle"].input_schema["required"]
    try:
        await m.server.call_tool("unifi_get_support_bundle", {"probe": "summary"})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a support bundle without a console ran")
    lake._unifi_os_override = True  # As a login with the console's own type, proxy, leaves it.
    one = normalize_call_tool_result(
        await m.server.call_tool("unifi_get_support_bundle", {"probe": "summary", "console": "lake"})
    )
    assert one["target"] == {"console": "lake", "site": "cabin"}, one
    assert one["data"]["connection"]["capabilities"]["controller_type"] == "proxy", one
    every = normalize_call_tool_result(
        await m.server.call_tool("unifi_get_support_bundle", {"probe": "summary", "console": "*"})
    )
    by_console = {r["console"]: r for r in every["data"]["results"]}
    assert sorted(by_console) == ["barn", "home", "lake"], every
    assert by_console["barn"]["site"] == "default", every
    assert by_console["lake"]["data"]["connection"]["capabilities"]["controller_type"] == "proxy"
    assert by_console["home"]["data"]["connection"]["capabilities"]["controller_type"] == "unknown"



async def _resource_checks():
    import json
    # Each resource URI names its console: the event resources are listed once per console.
    listed = sorted(str(r.uri) for r in await m.server.list_resources())
    assert listed == sorted(
        f"network://consoles/{h}/{path}" for h in ("home", "barn", "lake") for path in ("events/stream", "events/stream/summary")
    ), listed
    runtime.for_console("lake", "event_manager")._buffer.add({"_id": "ev-lake", "key": "EVT_LAKE"})
    runtime.for_console("home", "event_manager")._buffer.add({"_id": "ev-home", "key": "EVT_HOME"})
    (lake_stream,) = await m.server.read_resource("network://consoles/lake/events/stream")
    assert [e["id"] for e in json.loads(lake_stream.content)] == ["ev-lake"], lake_stream
    (home_summary,) = await m.server.read_resource("network://consoles/home/events/stream/summary")
    assert json.loads(home_summary.content)["by_key"] == {"EVT_HOME": 1}, home_summary
    for refused, code in (
        ("network://events/stream", "target_required"),
        ("network://consoles/attic/events/stream", "unknown_console"),
        ("network://consoles/*/events/stream", "invalid_target"),
    ):
        try:
            await m.server.read_resource(refused)
        except Exception as error:
            assert f"(refused: {code})" in str(error), (refused, error)
        else:
            raise AssertionError(f"{refused} was read")
    # The subscribe tool hands out the URIs of the console it ran on.
    import unifi_network_mcp.tools.events  # noqa: F401

    async def connected():
        return True

    lake.ensure_connected = connected  # The tool reads the buffer only; nothing leaves the probe.
    subscribe = normalize_call_tool_result(await m.server.call_tool("unifi_subscribe_events", {"console": "lake"}))
    assert subscribe.get("resource_uri") == "network://consoles/lake/events/stream", subscribe
    assert subscribe["summary_uri"] == "network://consoles/lake/events/stream/summary", subscribe


asyncio.run(main())
print("multi-console-probe-ok")
"""


_BARN = "UNIFI_HOST=192.0.2.13\nUNIFI_PASSWORD=SENTINEL-barn-password\nUNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0c\n"


def _run(tmp_path, lake_body: str, **others: str):
    consoles = tmp_path / "network.d"
    consoles.mkdir()
    for handle, body in {"lake": lake_body, **others}.items():
        path = consoles / f"{handle}.env"
        path.write_text(body, encoding="utf-8")
        path.chmod(0o600)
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
        "UNIFI_SITE=cabin\nUNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\nUNIFI_CONTROLLER_TYPE=PROXY\n",
        barn=_BARN,
    )
    assert result.returncode == 0, result.stderr
    assert "multi-console-probe-ok" in result.stdout
    assert "SENTINEL" not in result.stderr


def test_an_unusable_console_file_refuses_startup(tmp_path):
    result = _run(tmp_path, "UNIFI_HOST=192.0.2.12\nUNIFI_PASSWORD=SENTINEL-lake-password\n")
    assert result.returncode == 2
    assert "UNIFI_CONSOLE_IDENTITY" in result.stderr
    assert "SENTINEL" not in result.stderr


def test_an_unknown_controller_type_refuses_startup(tmp_path):
    result = _run(
        tmp_path,
        "UNIFI_HOST=192.0.2.12\nUNIFI_PASSWORD=SENTINEL-lake-password\n"
        "UNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\nUNIFI_CONTROLLER_TYPE=udmpro\n",
    )
    assert result.returncode == 2
    assert "UNIFI_CONTROLLER_TYPE" in result.stderr and "'lake'" in result.stderr
    assert "SENTINEL" not in result.stderr


def test_a_conflicting_password_setting_is_named_as_the_problem(tmp_path):
    secret_file = tmp_path / "lake-password"
    secret_file.write_text("SENTINEL-file-password\n", encoding="utf-8")
    result = _run(
        tmp_path,
        "UNIFI_HOST=192.0.2.12\nUNIFI_PASSWORD=SENTINEL-lake-password\n"
        f"UNIFI_PASSWORD_FILE={secret_file}\nUNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\n",
    )
    assert result.returncode == 2
    assert "sets UNIFI_PASSWORD and UNIFI_PASSWORD_FILE; keep one" in result.stderr
    assert "SENTINEL" not in result.stderr
