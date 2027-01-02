"""With console files present the Drive server targets every call at a named console (real import order)."""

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
import unifi_core.drive.managers.connection_manager as drive_cm

# Identity checks are recorded; the lake console reports another identity.
checked = []

async def confirm(host, port, identity, *, console_name=None, **_):
    checked.append((console_name, identity.token if identity else None))
    if console_name == "lake":
        return f"Console {console_name!r} reports another identity; nothing was sent."
    return None

drive_cm.confirm_console_identity = confirm

import unifi_drive_mcp.main as m
from unifi_drive_mcp import runtime
import unifi_drive_mcp.tools.system  # registers its tools through the permissioned decorator
import unifi_drive_mcp.tools.file_services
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
assert lake.username == "lake-user" and lake.password == "SENTINEL-lake-password"
assert runtime.for_console("lake", "system_manager") is not runtime.for_console("home", "system_manager")

# Each console keeps its own login cool-down.
home._block_logins()
assert home._login_block_remaining() > 0 and lake._login_block_remaining() == 0
home._login_block_count, home._login_block_until = 0, 0.0

sent = []
for cm in (home, lake):
    async def _send(method, path, url, body, *, csrf=True, _name=cm.console_name):
        sent.append((_name, method, path))
        raise AssertionError("no request may be sent in the probe")
    cm._send = _send


class _Info:
    def model_dump(self, **_):
        return {"name": "home-nas"}


async def home_info():
    return _Info()

runtime.for_console("home", "system_manager").get_system_info = home_info


class _Change:
    changes_anything = True
    enabled_before = False
    enabled_after = True
    warnings = None


async def plan(service, enabled):
    return _Change()

runtime.for_console("lake", "file_service_manager").plan_set_file_service = plan


async def main():
    tools = {t.name: t for t in await m.server.list_tools()}
    schema = tools["drive_get_system_info"].input_schema
    assert "console" in schema["required"], schema
    write_schema = tools["drive_set_file_service"].input_schema
    assert "console" in write_schema["required"] and "preview_token" in write_schema["properties"], write_schema
    assert write_schema["properties"]["console"]["enum"] == ["home", "lake"], write_schema
    try:
        await m.server.call_tool("drive_get_system_info", {})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a call without a console ran")

    to_home = normalize_call_tool_result(await m.server.call_tool("drive_get_system_info", {"console": "home"}))
    assert to_home["success"] and to_home["data"] == {"name": "home-nas"}, to_home
    assert to_home["target"]["console"] == "home", to_home

    # The lake console reports another identity: refused before any login.
    to_lake = normalize_call_tool_result(await m.server.call_tool("drive_get_system_info", {"console": ["lake"]}))
    (row,) = to_lake["data"]["results"]
    assert row["console"] == "lake" and not row["success"] and "another identity" in row["error"], to_lake
    assert ("lake", "mac:02:00:00:00:00:0b") in checked, checked
    assert not [s for s in sent if s[0] == "lake"], sent

    every = normalize_call_tool_result(await m.server.call_tool("drive_get_system_info", {"console": "*"}))
    rows = {r["console"]: r for r in every["data"]["results"]}
    assert sorted(rows) == ["home", "lake"], every
    assert rows["home"]["success"] and not rows["lake"]["success"], every

    # Writes name exactly one console, and confirm only with the token from that console's preview.
    try:
        await m.server.call_tool("drive_set_file_service", {"service": "nfs", "enabled": True, "console": "*"})
    except ToolError as error:
        assert "console" in str(error), error
    else:
        raise AssertionError("a write ran on every console")
    preview = normalize_call_tool_result(
        await m.server.call_tool("drive_set_file_service", {"service": "nfs", "enabled": True, "console": "lake"})
    )
    assert preview.get("requires_confirmation") and preview["target"]["console"] == "lake", preview
    token = preview["preview_token"]
    elsewhere = normalize_call_tool_result(
        await m.server.call_tool(
            "drive_set_file_service",
            {"service": "nfs", "enabled": True, "confirm": True, "preview_token": token, "console": "home"},
        )
    )
    assert elsewhere["success"] is False and "preview_token" in elsewhere["error"], elsewhere
    untokened = normalize_call_tool_result(
        await m.server.call_tool(
            "drive_set_file_service", {"service": "nfs", "enabled": True, "confirm": True, "console": "lake"}
        )
    )
    assert untokened["success"] is False and "preview_token" in untokened["error"], untokened

    with targeted(Target(console="home")):
        home_gate = runtime.get_operation_gate()
    with targeted(Target(console="lake")):
        lake_gate = runtime.get_operation_gate()
    assert home_gate is not lake_gate

    # Shutdown closes every console's session.
    closed = []
    for cm in (home, lake):
        async def close(_name=cm.console_name):
            closed.append(_name)
        cm.close = close
    import unifi_mcp_shared.transport as transport

    async def serve(**_):
        return None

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
import unifi_drive_mcp.main as m
from unifi_drive_mcp import runtime
import unifi_drive_mcp.tools.system

assert runtime.console_registry is None and runtime.own_console_handle() is None
assert runtime.connection_manager.console_identity is None and runtime.connection_manager.console_name is None

async def main():
    tools = {t.name: t for t in await m.server.list_tools()}
    assert "console" not in tools["drive_get_system_info"].input_schema.get("properties", {})

asyncio.run(main())
print("single-console-probe-ok")
"""
)


def _run(tmp_path, probe: str, consoles: dict[str, str] | None):
    directory = tmp_path / "drive.d"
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
            "UNIFI_DRIVE_HOST": "192.0.2.11",
            "UNIFI_DRIVE_USERNAME": "home-user",
            "UNIFI_DRIVE_PASSWORD": "SENTINEL-home-password",
            "UNIFI_DRIVE_CONSOLES_DIR": str(directory),
        }
    )
    if consoles is not None:
        env.update({"UNIFI_DRIVE_CONSOLE_NAME": "home", "UNIFI_DRIVE_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0a"})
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


def test_a_console_file_with_settings_drive_does_not_use_refuses_startup(tmp_path):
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
import unifi_drive_mcp.main as m
from unifi_drive_mcp import runtime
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
