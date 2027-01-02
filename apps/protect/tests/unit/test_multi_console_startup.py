"""With console files present the Protect server targets every call at a named console (real import order)."""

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

import unifi_protect_mcp.main as m
from unifi_protect_mcp import runtime
import unifi_protect_mcp.tools.cameras  # registers its tools through the permissioned decorator
import unifi_protect_mcp.tools.events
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
assert home is not lake and lake is not barn
assert (lake.host, lake.site, lake.console_identity.token) == ("192.0.2.12", "default", "mac:02:00:00:00:00:0b")
assert home.console_identity.token == "mac:02:00:00:00:00:0a"
assert (home.console_name, lake.console_name, barn.console_name) == ("home", "lake", "barn")
assert runtime.for_console("lake", "camera_manager") is not runtime.for_console("home", "camera_manager")
# Each console has its own event buffer, fed by its own listener.
home_events = runtime.for_console("home", "event_manager")
lake_events = runtime.for_console("lake", "event_manager")
assert home_events is not lake_events and lake_events._cm is lake
lake_events._buffer.add({"id": "ev-lake", "type": "motion", "camera_id": "cam-lake"})
home_events._buffer.add({"id": "ev-home", "type": "ring", "camera_id": "cam-home"})
# Each console reconnects on its own: the connect hooks main registers are per console.

async def _down(label):
    async def ensure_connected():
        return False
    return ensure_connected

async def main():
    for cm, label in ((home, "HOME-DOWN"), (lake, "LAKE-DOWN"), (barn, "BARN-DOWN")):
        cm.ensure_connected = await _down(label)
    tools = {t.name: t for t in await m.server.list_tools()}
    schema = tools["protect_list_cameras"].input_schema
    assert "console" in schema["required"], schema
    try:
        await m.server.call_tool("protect_list_cameras", {})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a call without a console ran")
    to_lake = normalize_call_tool_result(await m.server.call_tool("protect_list_cameras", {"console": "lake"}))
    assert to_lake["success"] is False and to_lake["target"]["console"] == "lake", to_lake

    # The event buffer of each console answers for that console only, and fan-out names each row's console.
    only_lake = normalize_call_tool_result(await m.server.call_tool("protect_recent_events", {"console": "lake"}))
    assert [e["id"] for e in only_lake["data"]["events"]] == ["ev-lake"], only_lake
    every = normalize_call_tool_result(await m.server.call_tool("protect_recent_events", {"console": "*"}))
    by_console = {r["console"]: [e["id"] for e in r["data"]["events"]] for r in every["data"]["results"]}
    assert by_console == {"home": ["ev-home"], "barn": [], "lake": ["ev-lake"]}, every
    subscribe = normalize_call_tool_result(await m.server.call_tool("protect_subscribe_events", {"console": "home"}))
    # Resource URIs a tool hands out name the console the call ran on.
    assert subscribe["data"]["resource_uri"] == "protect://consoles/home/events/stream", subscribe
    assert subscribe["data"]["summary_uri"] == "protect://consoles/home/events/stream/summary", subscribe
    snapshot = normalize_call_tool_result(
        await m.server.call_tool("protect_get_snapshot", {"camera_id": "cam-home", "console": "lake"})
    )
    assert snapshot["data"]["snapshot_url"] == "protect://consoles/lake/cameras/cam-home/snapshot", snapshot

    # A write names exactly one console and runs only with its own preview's token.
    try:
        await m.server.call_tool("protect_acknowledge_event", {"event_id": "ev-lake", "console": "*", "confirm": True})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a write ran on every console")
    unpreviewed = normalize_call_tool_result(
        await m.server.call_tool("protect_acknowledge_event", {"event_id": "ev-lake", "console": "lake", "confirm": True})
    )
    assert unpreviewed["success"] is False and "preview_token" in unpreviewed["error"], unpreviewed

    with targeted(Target(console="home")):
        home_gate = runtime.get_operation_gate()
    with targeted(Target(console="lake")):
        lake_gate = runtime.get_operation_gate()
    assert home_gate is not lake_gate
    await _registered_by_main(_main_checks)


async def _registered_by_main(checks):
    # Run main_async as the server would, with checks in place of the transports and no controller I/O.
    import unifi_mcp_shared.transport as transport

    async def no_connect(handle=None):
        return False

    async def serve(**_):
        await checks()

    m.connect_at_startup = no_connect
    transport.run_transports = serve
    await m.main_async()


async def _main_checks():
    # Each resource URI names its console: fixed resources are listed once per console.
    listed = sorted(str(r.uri) for r in await m.server.list_resources())
    assert listed == sorted(
        f"protect://consoles/{h}/{path}"
        for h in ("home", "barn", "lake")
        for path in ("events/stream", "events/stream/summary", "cameras/snapshots")
    ), listed
    templates = sorted(t.uri_template for t in await m.server.list_resource_templates())
    assert templates == [
        "protect://consoles/{console}/cameras/snapshots",
        "protect://consoles/{console}/cameras/{camera_id}/snapshot",
        "protect://consoles/{console}/events/stream",
        "protect://consoles/{console}/events/stream/summary",
    ], templates
    # A read reaches the console its URI names: each buffer answers for its own console.
    import json
    (lake_stream,) = await m.server.read_resource("protect://consoles/lake/events/stream")
    assert [e["id"] for e in json.loads(lake_stream.content)] == ["ev-lake"], lake_stream
    (home_stream,) = await m.server.read_resource("protect://consoles/home/events/stream")
    assert [e["id"] for e in json.loads(home_stream.content)] == ["ev-home"], home_stream
    for refused, code in (
        ("protect://events/stream", "target_required"),
        ("protect://consoles/attic/events/stream", "unknown_console"),
        ("protect://consoles/*/events/stream", "invalid_target"),
    ):
        try:
            await m.server.read_resource(refused)
        except Exception as error:
            assert f"(refused: {code})" in str(error), (refused, error)
        else:
            raise AssertionError(f"{refused} was read")
    # Each console's connection runs its own event-listener hook after it connects.
    assert all(len(runtime.for_console(h, "connection_manager")._connect_hooks) == 1 for h in ("home", "lake", "barn"))
    tools = {t.name: t for t in await m.server.list_tools()}
    assert "console" in tools["protect_get_support_bundle"].input_schema["required"]
    try:
        await m.server.call_tool("protect_get_support_bundle", {"probe": "summary"})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a support bundle without a console ran")
    one = normalize_call_tool_result(
        await m.server.call_tool("protect_get_support_bundle", {"probe": "summary", "console": "lake"})
    )
    assert one["target"] == {"console": "lake", "site": "default"}, one
    every = normalize_call_tool_result(
        await m.server.call_tool("protect_get_support_bundle", {"probe": "summary", "console": "*"})
    )
    assert sorted(r["console"] for r in every["data"]["results"]) == ["barn", "home", "lake"], every


asyncio.run(main())
print("multi-console-probe-ok")
"""


_BARN = "UNIFI_HOST=192.0.2.13\nUNIFI_PASSWORD=SENTINEL-barn-password\nUNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0c\n"


def _run(tmp_path, lake_body: str, **others: str):
    consoles = tmp_path / "protect.d"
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
            "UNIFI_PROTECT_HOST": "192.0.2.11",
            "UNIFI_PROTECT_USERNAME": "home-user",
            "UNIFI_PROTECT_PASSWORD": "SENTINEL-home-password",
            "UNIFI_PROTECT_CONSOLE_NAME": "home",
            "UNIFI_PROTECT_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0a",
            "UNIFI_PROTECT_CONSOLES_DIR": str(consoles),
            "UNIFI_TOOL_REGISTRATION_MODE": "eager",
        }
    )
    return subprocess.run(
        [sys.executable, str(probe)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False
    )


def test_every_call_names_a_console_and_reaches_only_that_console(tmp_path):
    result = _run(
        tmp_path,
        "UNIFI_HOST=192.0.2.12\nUNIFI_USERNAME=lake-user\nUNIFI_PASSWORD=SENTINEL-lake-password\n"
        "UNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\n",
        barn=_BARN,
    )
    assert result.returncode == 0, result.stderr
    assert "multi-console-probe-ok" in result.stdout
    assert "SENTINEL" not in result.stderr
    # Logs name consoles by handle, never by address.
    assert "192.0.2." not in result.stderr, result.stderr


def test_an_unusable_console_file_refuses_startup(tmp_path):
    result = _run(tmp_path, "UNIFI_HOST=192.0.2.12\nUNIFI_PASSWORD=SENTINEL-lake-password\n")
    assert result.returncode == 2
    assert "UNIFI_CONSOLE_IDENTITY" in result.stderr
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
