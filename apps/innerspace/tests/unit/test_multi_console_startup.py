"""With console files present the InnerSpace server targets every call at a named console (real import order)."""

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
import unifi_core.innerspace.managers.connection_manager as innerspace_cm

# Identity checks are recorded; the lake console reports another identity.
checked = []

async def confirm(host, port, identity, *, console_name=None, **_):
    checked.append((console_name, identity.token if identity else None))
    if console_name == "lake":
        return f"Console {console_name!r} reports another identity; nothing was sent."
    return None

innerspace_cm.confirm_console_identity = confirm

import unifi_innerspace_mcp.main as m
from unifi_innerspace_mcp import runtime
import unifi_innerspace_mcp.tools.status  # registers its tools through the permissioned decorator
import unifi_innerspace_mcp.tools.floor_plans
import unifi_innerspace_mcp.tools.wall_types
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
assert (home.console_name, lake.console_name) == ("home", "lake")
assert home.console_identity.token == "mac:02:00:00:00:00:0a"
assert (lake.host, lake.port, lake.console_identity.token) == ("192.0.2.12", 8443, "mac:02:00:00:00:00:0b")
assert runtime.for_console("lake", "system_manager") is not runtime.for_console("home", "system_manager")

# Each console keeps its own reconnect cool-down.
home._reconnect_block_until = 10**12
assert lake._reconnect_block_until == 0.0
home._reconnect_block_until = 0.0

logins = []
for cm in (home, lake):
    async def _connect_once(_name=cm.console_name):
        logins.append(_name)
        raise ConnectionError("the probe sends no login")
    cm._connect_once = _connect_once


class _Status:
    def model_dump(self, **_):
        return {"running": True}


async def home_status():
    return _Status()

runtime.for_console("home", "system_manager").get_status = home_status


async def home_asset(plan_id, include_image=False, **_):
    asset = {"plan_id": plan_id, "content_type": "image/png"}
    return {**asset, "image_base64": "UE5HLWhvbWU="} if include_image else asset

runtime.for_console("home", "floor_plan_manager").get_plan_asset = home_asset


async def lake_preview(name, attenuation_db, color, *, transparent=False):
    return {"create": {"name": name}}

runtime.for_console("lake", "wall_type_manager").preview_create_wall_type = lake_preview


async def checks():
    tools = {t.name: t for t in await m.server.list_tools()}
    assert "console" in tools["innerspace_get_status"].input_schema["required"]
    write_schema = tools["innerspace_create_wall_type"].input_schema
    assert "console" in write_schema["required"] and "preview_token" in write_schema["properties"], write_schema
    assert write_schema["properties"]["console"]["enum"] == ["home", "lake"], write_schema
    # Each plan image URI names its console, and a read reaches that console only.
    templates = sorted(t.uri_template for t in await m.server.list_resource_templates())
    assert templates == [
        "innerspace://consoles/{console}/plans/{plan_id}/image",
        "innerspace://consoles/{console}/plans/{plan_id}/image.jpg",
    ], templates
    (image,) = await m.server.read_resource("innerspace://consoles/home/plans/plan-1/image")
    assert image.content == b"PNG-home", image
    for refused, code in (
        ("innerspace://plans/plan-1/image", "target_required"),
        ("innerspace://consoles/attic/plans/plan-1/image", "unknown_console"),
    ):
        try:
            await m.server.read_resource(refused)
        except Exception as error:
            assert f"(refused: {code})" in str(error), (refused, error)
        else:
            raise AssertionError(f"{refused} was read")
    try:
        await m.server.call_tool("innerspace_get_status", {})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a call without a console ran")

    to_home = normalize_call_tool_result(await m.server.call_tool("innerspace_get_status", {"console": "home"}))
    assert to_home["success"] and to_home["target"]["console"] == "home", to_home
    asset = normalize_call_tool_result(
        await m.server.call_tool("innerspace_get_plan_asset", {"plan_id": "plan-1", "console": "home"})
    )
    assert asset["data"]["resource_uri"] == "innerspace://consoles/home/plans/plan-1/image", asset

    # The lake console reports another identity: refused, and no login is attempted.
    every = normalize_call_tool_result(await m.server.call_tool("innerspace_get_status", {"console": "*"}))
    rows = {r["console"]: r for r in every["data"]["results"]}
    assert sorted(rows) == ["home", "lake"], every
    assert rows["home"]["success"], every
    assert not rows["lake"]["success"] and "another identity" in rows["lake"]["error"], every
    assert ("lake", "mac:02:00:00:00:00:0b") in checked, checked
    assert "lake" not in logins, logins

    # Writes name exactly one console, and confirm only with the token from that console's preview.
    args = {"name": "Glass", "attenuation_db": 4, "color": "#00aaff"}
    try:
        await m.server.call_tool("innerspace_create_wall_type", {**args, "console": "*"})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a write ran on every console")
    preview = normalize_call_tool_result(
        await m.server.call_tool("innerspace_create_wall_type", {**args, "console": "lake"})
    )
    assert preview.get("requires_confirmation") and preview["target"]["console"] == "lake", preview
    elsewhere = normalize_call_tool_result(
        await m.server.call_tool(
            "innerspace_create_wall_type",
            {**args, "confirm": True, "preview_token": preview["preview_token"], "console": "home"},
        )
    )
    assert elsewhere["success"] is False and "preview_token" in elsewhere["error"], elsewhere

    with targeted(Target(console="home")):
        home_gate = runtime.get_operation_gate()
    with targeted(Target(console="lake")):
        lake_gate = runtime.get_operation_gate()
    assert home_gate is not lake_gate


async def main():
    # Run main_async as the server would, with the checks in place of the transports.
    import unifi_mcp_shared.transport as transport

    closed = []
    for cm in (home, lake):
        original_close = cm.close
        async def close(_name=cm.console_name, _close=original_close):
            closed.append(_name)
            await _close()
        cm.close = close

    async def serve(**_):
        # Startup connects every console in the background: both identities are checked, only home logs in.
        for task in asyncio.all_tasks():
            if task.get_name().startswith("innerspace-startup-"):
                await task
        assert {name for name, _ in checked} == {"home", "lake"}, checked
        assert logins == ["home"], logins
        await checks()

    transport.run_transports = serve
    await m.main_async()
    assert sorted(closed) == ["home", "lake"], closed


asyncio.run(main())
print("multi-console-probe-ok")
"""
)

_SINGLE_PROBE = (
    _GUARD
    + """
import unifi_innerspace_mcp.main as m
from unifi_innerspace_mcp import runtime
import unifi_innerspace_mcp.tools.status

assert runtime.console_registry is None and runtime.own_console_handle() is None
assert runtime.connection_manager.console_identity is None and runtime.connection_manager.console_name is None
assert m.connection_manager is runtime.connection_manager

async def main():
    tools = {t.name: t for t in await m.server.list_tools()}
    assert "console" not in tools["innerspace_get_status"].input_schema.get("properties", {})

asyncio.run(main())
print("single-console-probe-ok")
"""
)


def _run(tmp_path, probe: str, consoles: dict[str, str] | None):
    directory = tmp_path / "innerspace.d"
    if consoles is not None:
        directory.mkdir()
        directory.chmod(0o700)
        for handle, body in consoles.items():
            path = directory / f"{handle}.env"
            path.write_text(body, encoding="utf-8")
            path.chmod(0o600)
    script = tmp_path / "probe.py"
    script.write_text(probe, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("UNIFI_") and k != "CONFIG_PATH"}
    env.update(
        {
            "UNIFI_INNERSPACE_HOST": "192.0.2.11",
            "UNIFI_INNERSPACE_USERNAME": "home-user",
            "UNIFI_INNERSPACE_PASSWORD": "SENTINEL-home-password",
            "UNIFI_INNERSPACE_CONSOLES_DIR": str(directory),
            "UNIFI_TOOL_REGISTRATION_MODE": "eager",
        }
    )
    if consoles is not None:
        env.update(
            {"UNIFI_INNERSPACE_CONSOLE_NAME": "home", "UNIFI_INNERSPACE_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0a"}
        )
    return subprocess.run(
        [sys.executable, str(script)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False
    )


_LAKE = (
    "UNIFI_HOST=192.0.2.12\nUNIFI_PORT=8443\nUNIFI_USERNAME=lake-user\nUNIFI_PASSWORD=SENTINEL-lake-password\n"
    "UNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\n"
)


def test_every_call_names_a_console_and_reaches_only_that_console(tmp_path):
    result = _run(tmp_path, _PROBE, {"lake": _LAKE})
    assert result.returncode == 0, result.stderr
    assert "multi-console-probe-ok" in result.stdout
    assert "SENTINEL" not in result.stderr
    # Logs name consoles by handle, never by address.
    assert "192.0.2.1" not in result.stderr


def test_without_console_files_nothing_changes(tmp_path):
    result = _run(tmp_path, _SINGLE_PROBE, None)
    assert result.returncode == 0, result.stderr
    assert "single-console-probe-ok" in result.stdout


def test_an_unusable_console_file_refuses_startup(tmp_path):
    result = _run(tmp_path, _SINGLE_PROBE, {"lake": "UNIFI_HOST=192.0.2.12\nUNIFI_PASSWORD=SENTINEL-lake-password\n"})
    assert result.returncode == 2
    assert "UNIFI_CONSOLE_IDENTITY" in result.stderr
    assert "SENTINEL" not in result.stderr


def test_a_console_file_with_settings_innerspace_does_not_use_refuses_startup(tmp_path):
    result = _run(tmp_path, _SINGLE_PROBE, {"lake": _LAKE + "UNIFI_SITE=cabin\nUNIFI_API_KEY=SENTINEL-key\n"})
    assert result.returncode == 2
    assert "UNIFI_API_KEY, UNIFI_SITE" in result.stderr and "'lake'" in result.stderr
    assert "SENTINEL" not in result.stderr


def test_a_conflicting_password_setting_is_named_as_the_problem(tmp_path):
    secret_file = tmp_path / "lake-password"
    secret_file.write_text("SENTINEL-file-password\n", encoding="utf-8")
    lake = _LAKE + f"UNIFI_PASSWORD_FILE={secret_file}\n"
    result = _run(tmp_path, _SINGLE_PROBE, {"lake": lake})
    assert result.returncode == 2
    assert "sets UNIFI_PASSWORD and UNIFI_PASSWORD_FILE; keep one" in result.stderr
    assert "UNIFI_HOST or UNIFI_PORT" not in result.stderr
    assert "SENTINEL" not in result.stderr


_LONE_PROBE = (
    _GUARD
    + """
import unifi_innerspace_mcp.main as m
from unifi_innerspace_mcp import runtime
from unifi_mcp_shared.console_targeting import published_consoles

assert runtime.console_registry is None
print("published", published_consoles())
"""
)


def test_a_named_lone_console_is_published_for_gateways(tmp_path):
    # An empty console directory: one console, named by setup with its identity recorded.
    result = _run(tmp_path, _LONE_PROBE, {})
    assert result.returncode == 0, result.stderr
    assert "published [{'console': 'home', 'identity': 'mac:02:00:00:00:00:0a', 'default_site': None}]" in result.stdout
    assert "192.0.2" not in result.stdout


def test_an_unnamed_lone_console_is_not_published(tmp_path):
    result = _run(tmp_path, _LONE_PROBE, None)
    assert result.returncode == 0, result.stderr
    assert "published None" in result.stdout
