"""Exercise the real runtime import without accessing operator credentials or a controller."""

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("extra_console", [False, True])
@pytest.mark.parametrize("mode", ["lazy", "eager", "meta_only"])
@pytest.mark.parametrize("source", ["env", "yaml"])
@pytest.mark.parametrize("deferred,expected", [("true", "0"), ("false", "1")])
def test_runtime_discovery_only_reads_password_when_eager(tmp_path, deferred, expected, mode, source, extra_console):
    counter = tmp_path / "calls"
    helper = tmp_path / "provider.py"
    helper.write_text(
        "from pathlib import Path\n"
        f"p = Path({str(counter)!r})\n"
        "p.write_text(p.read_text() + 'x' if p.exists() else 'x')\n"
        "print('fake-${literal}-password')\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("UNIFI_") and k != "CONFIG_PATH"}
    env.update(
        UNIFI_NETWORK_HOST="192.0.2.1",
        UNIFI_NETWORK_USERNAME="test",
        UNIFI_NETWORK_PASSWORD_COMMAND=f"{sys.executable} {helper}",
        UNIFI_DEFER_CONTROLLER_INIT=deferred,
        UNIFI_TOOL_REGISTRATION_MODE=mode,
    )
    if extra_console:
        consoles = tmp_path / "network.d"
        consoles.mkdir()
        (consoles / "extra.env").write_text(
            "UNIFI_HOST=192.0.2.2\nUNIFI_USERNAME=test\n"
            f"UNIFI_PASSWORD_COMMAND={sys.executable} {helper}\n"
            "UNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:02\n"
        )
        env.update(
            UNIFI_NETWORK_CONSOLE_NAME="home",
            UNIFI_NETWORK_CONSOLE_IDENTITY="mac:02:00:00:00:00:01",
            UNIFI_NETWORK_CONSOLES_DIR=str(consoles),
        )
        expected = str(int(expected) * 2)
    if source == "yaml":
        env.pop("UNIFI_DEFER_CONTROLLER_INIT")
        from importlib.resources import files

        text = files("unifi_network_mcp.config").joinpath("config.yaml").read_text()
        text = text.replace("${oc.env:UNIFI_DEFER_CONTROLLER_INIT,false}", deferred)
        config_path = tmp_path / "config.yaml"
        config_path.write_text(text)
        env["CONFIG_PATH"] = str(config_path)
    probe = """
import socket

def forbidden(*args, **kwargs):
    raise AssertionError("No controller connection permitted during discovery")
socket.socket.connect = forbidden
socket.socket.connect_ex = forbidden
import asyncio
from unifi_network_mcp.main import server
from unifi_network_mcp.runtime import config, get_connection_manager, get_server
assert get_server() is not None
assert isinstance(asyncio.run(server.list_tools()), list)
connection = get_connection_manager()
if EXTRA:
    from unifi_network_mcp.runtime import for_console
    connection = for_console("extra", "connection_manager")
from pathlib import Path
counter = Path(COUNTER)
assert (len(counter.read_text()) if counter.exists() else 0) == EXPECTED
if DEFERRED:
    assert connection.password == ""
    assert connection._password_provider() == "fake-${literal}-password"
    assert counter.read_text() == "x"
else:
    assert connection.password == "fake-${literal}-password"
    assert connection._password_provider is None
"""
    probe = (
        probe.replace("COUNTER", repr(str(counter)))
        .replace("EXPECTED", expected)
        .replace("EXTRA", repr(extra_console))
        .replace("DEFERRED", repr(deferred == "true"))
    )
    result = subprocess.run([sys.executable, "-c", probe], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
