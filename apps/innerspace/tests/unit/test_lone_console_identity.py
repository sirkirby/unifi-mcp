"""A lone console that setup named is confirmed before every login, like a console among several."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

_PROBE = """\
import socket, sys

def _no_network(event, args):
    if event == "socket.connect" and args[0].family in (socket.AF_INET, socket.AF_INET6):
        raise ConnectionRefusedError("the probe must not open a network connection")
if sys.platform != "win32":
    sys.addaudithook(_no_network)

from unifi_innerspace_mcp import runtime

assert runtime.get_console_registry() is None
identity = runtime.get_connection_manager().console_identity
print("identity", None if identity is None else identity.token)
"""


def _run(tmp_path, **console):
    probe = tmp_path / "probe.py"
    probe.write_text(_PROBE, encoding="utf-8")
    consoles = tmp_path / "consoles"
    consoles.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith("UNIFI_") and k != "CONFIG_PATH"}
    env.update(
        {
            "UNIFI_INNERSPACE_HOST": "192.0.2.11",
            "UNIFI_INNERSPACE_USERNAME": "home-user",
            "UNIFI_INNERSPACE_PASSWORD": "SENTINEL-home-password",
            "UNIFI_INNERSPACE_CONSOLES_DIR": str(consoles),
        }
    )
    env.update({f"UNIFI_INNERSPACE_CONSOLE_{key.upper()}": value for key, value in console.items()})
    return subprocess.run(
        [sys.executable, str(probe)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False
    )


def test_a_named_lone_console_confirms_its_recorded_identity(tmp_path):
    result = _run(tmp_path, name="home", identity="mac:02:00:00:00:00:0a")
    assert result.returncode == 0, result.stderr
    assert "identity mac:02:00:00:00:00:0a" in result.stdout
    assert "SENTINEL" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "console",
    [{}, {"name": "home"}, {"name": "home", "identity": "not-an-identity"}],
    ids=["unnamed", "no-identity", "invalid-identity"],
)
def test_a_lone_console_without_a_recorded_identity_checks_nothing(tmp_path, console):
    result = _run(tmp_path, **console)
    assert result.returncode == 0, result.stderr
    assert "identity None" in result.stdout
