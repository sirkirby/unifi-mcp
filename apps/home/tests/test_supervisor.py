"""The supervisor against real child processes that record what they were given."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from dataclasses import replace

import pytest
from unifi_mcp_home import settings as home
from unifi_mcp_home.supervisor import Supervisor

CHILD = """
import json, os, pathlib, socket, sys, time
name, out = sys.argv[1], pathlib.Path(sys.argv[2])
if port := os.environ.get("UNIFI_MCP_PORT"):
    server = socket.create_server(("127.0.0.1", int(port)))
(out / f"{name}-{os.getpid()}.json").write_text(json.dumps(dict(os.environ)))
if status := os.environ.get("UNIFI_RELAY_STATUS_FILE"):
    pathlib.Path(status).write_text(json.dumps({"state": "connected", "pid": os.getpid()}))
time.sleep(60)
"""


def _free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(home, "PRODUCTS", {k: replace(p, port=_free_port()) for k, p in home.PRODUCTS.items()})
    folder = tmp_path / "config"
    folder.mkdir()
    relay = {"url": "https://relay.example", "token": "SENTINEL-relay", "location_name": "Home"}
    (folder / "relay.json").write_text(json.dumps(relay))
    (folder / "products.json").write_text(json.dumps({"network": {"changes": False}, "protect": {"changes": True}}))
    (folder / "network.env").write_text("UNIFI_NETWORK_HOST=192.0.2.1\nUNIFI_NETWORK_PASSWORD=SENTINEL-network\n")
    (folder / "protect.env").write_text("UNIFI_PROTECT_HOST=192.0.2.1\nUNIFI_PROTECT_PASSWORD=SENTINEL-protect\n")
    return folder


class Running:
    def __init__(self, config, tmp_path):
        self.seen = tmp_path / "seen"
        self.seen.mkdir()
        self.status_file = tmp_path / "run" / "status.json"
        names = {product.module: product.name for product in home.PRODUCTS.values()}
        self.supervisor = Supervisor(
            config,
            self.status_file,
            lambda module: [sys.executable, "-c", CHILD, names.get(module, "relay"), str(self.seen)],
            poll=0.05,
        )

    async def __aenter__(self):
        self.task = asyncio.create_task(self.supervisor.run())
        return self

    async def __aexit__(self, *_):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)

    def status(self) -> dict:
        try:
            return json.loads(self.status_file.read_text())
        except FileNotFoundError:
            return {"state": None}

    async def until(self, check, seconds: float = 15):
        async with asyncio.timeout(seconds):
            while not check():
                await asyncio.sleep(0.05)

    def environments(self, name: str) -> dict[int, dict]:
        return {
            int(path.stem.rpartition("-")[2]): json.loads(path.read_text()) for path in self.seen.glob(f"{name}-*.json")
        }

    async def environment(self, name: str) -> dict:
        await self.until(lambda: self.environments(name))
        return list(self.environments(name).values())[-1]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_each_process_gets_only_what_it_needs(config, tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_POLICY_NETWORK_DELETE", "true")
    monkeypatch.setenv("UNIFI_NETWORK_READ_ONLY", "false")
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        network, protect, relay = [await running.environment(name) for name in ("network", "protect", "relay")]

    for server, mode in ((network, "true"), (protect, "false")):
        assert server["UNIFI_READ_ONLY"] == mode
        assert server["UNIFI_MCP_HOST"] == "127.0.0.1"
        assert "SENTINEL" not in str(server), "a server is told where its login is, not the login or the relay token"
    assert network["UNIFI_NETWORK_READ_ONLY"] == "true" and protect["UNIFI_PROTECT_READ_ONLY"] == "false"
    assert "UNIFI_POLICY_NETWORK_DELETE" not in network
    tokens = json.loads(relay["UNIFI_RELAY_SERVER_TOKENS"])
    assert sorted(tokens.values()) == sorted(s["UNIFI_MCP_HTTP_AUTH_TOKEN"] for s in (network, protect))
    assert len(set(tokens.values())) == 2 and all(len(token) >= 32 for token in tokens.values())
    assert set(tokens) == set(relay["UNIFI_RELAY_SERVERS"].split(","))
    assert "SENTINEL-network" not in str(relay) and "UNIFI_SETTINGS_FILE" not in relay


async def test_it_waits_for_setup_then_starts_by_itself(config, tmp_path):
    products = (config / "products.json").read_text()
    (config / "products.json").unlink()
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "waiting")
        assert not list(running.seen.iterdir())
        (config / "products.json").write_text(products)
        await running.until(lambda: running.status()["state"] == "connected")
        assert running.status()["products"] == {"network": {"changes": False}, "protect": {"changes": True}}


async def test_the_relay_waits_for_every_server(config, tmp_path):
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
    home.PRODUCTS["protect"] = replace(home.PRODUCTS["protect"], module="never.answers", port=port)
    async with Running(config, tmp_path) as running:
        running.supervisor._command = lambda module: (
            [sys.executable, "-c", "import time; time.sleep(60)"]
            if module == "never.answers"
            else [sys.executable, "-c", CHILD, "relay" if "relay" in module else "network", str(running.seen)]
        )
        await running.until(lambda: running.status().get("detail") == "waiting for protect")
        await asyncio.sleep(0.5)
        assert running.status()["state"] == "starting" and not running.environments("relay")


async def test_a_server_that_stops_is_started_again_alone(config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        await running.environment("relay")
        (first,) = running.environments("network")
        os.kill(first, 9)
        await running.until(lambda: len(running.environments("network")) == 2)
        await running.until(lambda: running.status()["state"] == "connected")
        assert running.status()["processes"]["network"]["restarts"] == 1
        assert len(running.environments("protect")) == len(running.environments("relay")) == 1


@pytest.mark.parametrize(
    ("state", "words"), [("offline", "cannot be reached"), ("refused", "run setup again"), ("connecting", "connecting")]
)
async def test_it_says_when_the_relay_is_not_connected(config, tmp_path, state, words):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        (pid,) = running.environments("relay")
        running.status_file.with_name("relay.json").write_text(json.dumps({"state": state, "pid": pid}))
        await running.until(lambda: running.status()["state"] == state)
        assert words in running.status()["detail"]


async def test_a_relay_that_stopped_does_not_count_as_connected(config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        (pid,) = running.environments("relay")
        os.kill(pid, 9)
        await running.until(lambda: running.status()["state"] == "connecting")
        await running.until(lambda: running.status()["state"] == "connected")
        assert len(running.environments("relay")) == 2


async def test_changed_settings_replace_every_process(config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        old = [next(iter(running.environments(name))) for name in ("network", "protect")]
        (config / "products.json").write_text(json.dumps({"network": {"changes": True}}))
        await running.until(lambda: running.status().get("products") == {"network": {"changes": True}})
        await running.until(lambda: running.status()["state"] == "connected")
        assert not any(_alive(pid) for pid in old)
        assert len(running.environments("protect")) == 1
        fresh = [env for pid, env in running.environments("network").items() if pid != old[0]]
        assert [env["UNIFI_READ_ONLY"] for env in fresh] == ["false"]
        assert (
            fresh[0]["UNIFI_MCP_HTTP_AUTH_TOKEN"]
            != running.environments("network")[old[0]]["UNIFI_MCP_HTTP_AUTH_TOKEN"]
        )


async def test_stopping_leaves_nothing_running(config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        await running.environment("relay")
        pids = [pid for name in ("network", "protect", "relay") for pid in running.environments(name)]
    assert len(pids) == 3 and not any(_alive(pid) for pid in pids)


@pytest.mark.parametrize(
    "line",
    [
        "UNIFI_NETWORK_READ_ONLY=false",
        "UNIFI_READ_ONLY=false",
        "UNIFI_POLICY_NETWORK_DELETE=true",
        "UNIFI_TOOL_PERMISSION_MODE=bypass",
        "UNIFI_MCP_HOST=0.0.0.0",
        "UNIFI_NETWORK_PASSWORD_COMMAND=true",
        "UNIFI_PROTECT_PASSWORD=SENTINEL",
    ],
)
def test_a_login_file_can_only_say_how_to_connect(config, line):
    with (config / "network.env").open("a") as file:
        file.write(line + "\n")
    with pytest.raises(home.SettingsError, match=line.partition("=")[0]) as error:
        home.load(config)
    assert "SENTINEL" not in str(error.value)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("relay.json", '{"url": "http://relay.example", "token": "SENTINEL", "location_name": "Home"}'),
        ("relay.json", '{"url": "https://relay.example", "token": "", "location_name": "Home"}'),
        ("relay.json", "SENTINEL"),
        ("products.json", '{"network": {"changes": "yes"}}'),
        ("products.json", '{"SENTINEL": {"changes": false}}'),
        ("products.json", '["network"]'),
    ],
)
def test_unusable_settings_are_refused_without_showing_them(config, name, text):
    (config / name).write_text(text)
    with pytest.raises(home.SettingsError, match=name) as error:
        home.load(config)
    assert not isinstance(error.value, home.NotSetUp)
    assert "SENTINEL" not in str(error.value) and "SENTINEL" not in repr(error.value.__context__ or "")


def test_a_second_console_is_checked_too(config):
    (config / "network.d").mkdir()
    (config / "network.d" / "cabin.env").write_text("UNIFI_HOST=192.0.2.2\nUNIFI_READ_ONLY=false\n")
    with pytest.raises(home.SettingsError, match="cabin.env sets UNIFI_READ_ONLY"):
        home.load(config)
