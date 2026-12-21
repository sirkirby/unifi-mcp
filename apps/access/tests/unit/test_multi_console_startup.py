"""With console files present the Access server targets every call at a named console (real import order)."""

from __future__ import annotations

import os
import subprocess
import sys

_GUARD = """\
import asyncio, socket, sys

def _no_network(event, args):
    if event == "socket.connect" and args[0].family in (socket.AF_INET, socket.AF_INET6):
        raise ConnectionRefusedError("the probe must not open a network connection")
if sys.platform != "win32":
    sys.addaudithook(_no_network)
"""

_PROBE = (
    _GUARD
    + """
import unifi_access_mcp.main as m
from unifi_access_mcp import runtime
import unifi_access_mcp.tools.doors  # registers its tools through the permissioned decorator
import unifi_access_mcp.tools.events
from unifi_core.targeting import Target
from unifi_mcp_shared.console_targeting import targeted
from unifi_mcp_shared.response_serialization import normalize_call_tool_result
from mcp.server.mcpserver.exceptions import ToolError
from unittest.mock import MagicMock
from unifi_access_api.client import UnifiAccessApiClient

assert runtime.console_registry.mode == "multi"
assert runtime.own_console_handle() == "home"
assert runtime.console_handles() == ("home", "barn", "lake")
home = runtime.for_console("home", "connection_manager")
lake = runtime.for_console("lake", "connection_manager")
barn = runtime.for_console("barn", "connection_manager")
assert home is not lake and lake is not barn
assert (lake.host, lake.console_identity.token) == ("192.0.2.12", "mac:02:00:00:00:00:0b")
assert home.console_identity.token == "mac:02:00:00:00:00:0a"
assert (home.console_name, lake.console_name, barn.console_name) == ("home", "lake", "barn")
# A console file may pin its developer API port too.
assert lake.api_ssl_fingerprint is not None and barn.api_ssl_fingerprint is None
assert runtime.for_console("lake", "door_manager") is not runtime.for_console("home", "door_manager")
home_events = runtime.for_console("home", "event_manager")
lake_events = runtime.for_console("lake", "event_manager")
assert home_events is not lake_events and lake_events._cm is lake
lake_events._buffer.add({"id": "ev-lake", "event": "access.door.unlock"})
home_events._buffer.add({"id": "ev-home", "event": "access.logs.add"})
# The SDK names the console it warns about by handle, not by address.
UnifiAccessApiClient(host="https://192.0.2.12:12445", api_token="token", session=MagicMock())

async def main():
    tools = {t.name: t for t in await m.server.list_tools()}
    assert "console" in tools["access_list_doors"].input_schema["required"]
    try:
        await m.server.call_tool("access_list_doors", {})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a call without a console ran")

    # The event buffer of each console answers for that console only, and fan-out names each row's console.
    only_lake = normalize_call_tool_result(await m.server.call_tool("access_recent_events", {"console": "lake"}))
    assert [e["id"] for e in only_lake["data"]["events"]] == ["ev-lake"], only_lake
    assert only_lake["target"]["console"] == "lake"
    every = normalize_call_tool_result(await m.server.call_tool("access_recent_events", {"console": "*"}))
    rows = {r["console"]: r for r in every["data"]["results"]}
    assert set(rows) == {"home", "barn", "lake"}, every
    assert [e["id"] for e in rows["home"]["data"]["events"]] == ["ev-home"], every
    assert [e["id"] for e in rows["lake"]["data"]["events"]] == ["ev-lake"], every
    # No API key reaches this console, so its empty buffer is an error rather than "no events".
    assert "data" not in rows["barn"] and "UNIFI_ACCESS_API_KEY" in str(rows["barn"]), every
    subscribe = normalize_call_tool_result(await m.server.call_tool("access_subscribe_events", {"console": "home"}))
    # Resource URIs a tool hands out name the console the call ran on.
    assert subscribe["data"]["resource_uri"] == "access://consoles/home/events/stream", subscribe
    assert subscribe["data"]["summary_uri"] == "access://consoles/home/events/stream/summary", subscribe

    # A write names exactly one console and runs only with its own preview's token.
    try:
        await m.server.call_tool("access_unlock_door", {"door_id": "d1", "console": "*", "confirm": True})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a write ran on every console")
    unpreviewed = normalize_call_tool_result(
        await m.server.call_tool("access_unlock_door", {"door_id": "d1", "console": "lake", "confirm": True})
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
        f"access://consoles/{h}/{path}" for h in ("home", "barn", "lake") for path in ("events/stream", "events/stream/summary")
    ), listed
    templates = sorted(t.uri_template for t in await m.server.list_resource_templates())
    assert templates == ["access://consoles/{console}/events/stream", "access://consoles/{console}/events/stream/summary"]
    # A read reaches the console its URI names: each buffer answers for its own console.
    import json
    (lake_stream,) = await m.server.read_resource("access://consoles/lake/events/stream")
    assert [e["id"] for e in json.loads(lake_stream.content)] == ["ev-lake"], lake_stream
    for refused, code in (
        ("access://events/stream", "target_required"),
        ("access://consoles/attic/events/stream", "unknown_console"),
        ("access://consoles/*/events/stream", "invalid_target"),
    ):
        try:
            await m.server.read_resource(refused)
        except Exception as error:
            assert f"(refused: {code})" in str(error), (refused, error)
        else:
            raise AssertionError(f"{refused} was read")
    # Each console's connection starts its own event listener when it reconnects.
    for handle in ("home", "lake", "barn"):
        assert len(runtime.for_console(handle, "connection_manager")._reconnect_callbacks) == 1
    tools = {t.name: t for t in await m.server.list_tools()}
    assert "console" in tools["access_get_support_bundle"].input_schema["required"]
    one = normalize_call_tool_result(
        await m.server.call_tool("access_get_support_bundle", {"probe": "summary", "console": "lake"})
    )
    assert one["target"] == {"console": "lake", "site": "default"}, one
    every = normalize_call_tool_result(
        await m.server.call_tool("access_get_support_bundle", {"probe": "summary", "console": "*"})
    )
    assert sorted(r["console"] for r in every["data"]["results"]) == ["barn", "home", "lake"], every


asyncio.run(main())
print("multi-console-probe-ok")
"""
)

_ONE_CONSOLE_PROBE = (
    _GUARD
    + """
import unifi_access_mcp.main as m
from unifi_access_mcp import runtime
from unittest.mock import MagicMock
from unifi_access_api.client import UnifiAccessApiClient

assert runtime.console_registry is None
UnifiAccessApiClient(host="https://192.0.2.11:12445", api_token="token", session=MagicMock())
print("one-console-probe-ok")
"""
)

_PIN = "AA:" * 31 + "AA"
_BARN = "UNIFI_HOST=192.0.2.13\nUNIFI_PASSWORD=SENTINEL-barn-password\nUNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0c\n"


def _run(tmp_path, probe_text: str, consoles: dict[str, str] | None = None):
    directory = tmp_path / "access.d"
    if consoles:
        directory.mkdir()
        for handle, body in consoles.items():
            path = directory / f"{handle}.env"
            path.write_text(body, encoding="utf-8")
            path.chmod(0o600)
    probe = tmp_path / "probe.py"
    probe.write_text(probe_text, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("UNIFI_") and k != "CONFIG_PATH"}
    env.update(
        {
            "UNIFI_ACCESS_HOST": "192.0.2.11",
            "UNIFI_ACCESS_USERNAME": "home-user",
            "UNIFI_ACCESS_PASSWORD": "SENTINEL-home-password",
            "UNIFI_ACCESS_CONSOLES_DIR": str(directory),
            "UNIFI_TOOL_REGISTRATION_MODE": "eager",
        }
    )
    if consoles:
        env.update({"UNIFI_ACCESS_CONSOLE_NAME": "home", "UNIFI_ACCESS_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0a"})
    return subprocess.run(
        [sys.executable, str(probe)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False
    )


def test_every_call_names_a_console_and_reaches_only_that_console(tmp_path):
    result = _run(
        tmp_path,
        _PROBE,
        {
            "lake": "UNIFI_HOST=192.0.2.12\nUNIFI_USERNAME=lake-user\nUNIFI_PASSWORD=SENTINEL-lake-password\n"
            f"UNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\nUNIFI_SSL_FINGERPRINT={_PIN}\n"
            f"UNIFI_API_SSL_FINGERPRINT={_PIN}\n",
            "barn": _BARN,
        },
    )
    assert result.returncode == 0, result.stderr
    assert "multi-console-probe-ok" in result.stdout
    assert "SENTINEL" not in result.stderr
    assert "SSL certificate verification disabled for https://<console 'lake'>:12445" in result.stderr
    # Logs name consoles by handle, never by address.
    assert "192.0.2." not in result.stderr, result.stderr


def test_one_console_keeps_its_address_out_of_the_sdk_log(tmp_path):
    result = _run(tmp_path, _ONE_CONSOLE_PROBE)
    assert result.returncode == 0, result.stderr
    assert "one-console-probe-ok" in result.stdout
    assert "SSL certificate verification disabled for https://<console>:12445" in result.stderr
    assert "192.0.2." not in result.stderr, result.stderr


def test_an_unusable_console_file_refuses_startup(tmp_path):
    result = _run(tmp_path, _PROBE, {"lake": "UNIFI_HOST=192.0.2.12\nUNIFI_PASSWORD=SENTINEL-lake-password\n"})
    assert result.returncode == 2
    assert "UNIFI_CONSOLE_IDENTITY" in result.stderr
    assert "SENTINEL" not in result.stderr


def test_a_console_file_with_a_bad_api_pin_refuses_startup(tmp_path):
    result = _run(
        tmp_path,
        _PROBE,
        {
            "lake": "UNIFI_HOST=192.0.2.12\nUNIFI_PASSWORD=SENTINEL-lake-password\n"
            "UNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\nUNIFI_API_SSL_FINGERPRINT=not-a-pin\n"
        },
    )
    assert result.returncode == 2
    assert "UNIFI_API_SSL_FINGERPRINT" in result.stderr and "'lake'" in result.stderr
    assert "not-a-pin" not in result.stderr


def test_a_conflicting_password_setting_is_named_as_the_problem(tmp_path):
    secret_file = tmp_path / "lake-password"
    secret_file.write_text("SENTINEL-file-password\n", encoding="utf-8")
    result = _run(
        tmp_path,
        _PROBE,
        {
            "lake": "UNIFI_HOST=192.0.2.12\nUNIFI_PASSWORD=SENTINEL-lake-password\n"
            f"UNIFI_PASSWORD_FILE={secret_file}\nUNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\n"
        },
    )
    assert result.returncode == 2
    assert "sets UNIFI_PASSWORD and UNIFI_PASSWORD_FILE; keep one" in result.stderr
    assert "SENTINEL" not in result.stderr


_IPV6_PROBE = (
    _GUARD
    + """
from unifi_access_mcp import runtime

v6 = runtime.for_console("v6", "connection_manager")
assert v6.host == "2001:db8::12", v6.host
assert v6._origin(v6.port) == "https://[2001:db8::12]:443"
assert v6._origin(v6._api_port) == "https://[2001:db8::12]:12445"
print("ipv6-probe-ok")
"""
)


def test_a_console_file_at_an_ipv6_address_builds_valid_urls(tmp_path):
    result = _run(
        tmp_path,
        _IPV6_PROBE,
        {
            "v6": "UNIFI_HOST=[2001:db8::12]\nUNIFI_USERNAME=v6-user\nUNIFI_PASSWORD=SENTINEL-v6-password\n"
            "UNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0c\n"
        },
    )
    assert result.returncode == 0, result.stderr
    assert "ipv6-probe-ok" in result.stdout
    assert "SENTINEL" not in result.stderr
    assert "2001:db8" not in result.stderr
