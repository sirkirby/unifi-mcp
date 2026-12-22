"""The supervisor against real child processes that record what they were given."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import socket
import sys
import time
from dataclasses import replace

import pytest
from unifi_mcp_home import settings as home
from unifi_mcp_home.supervisor import Supervisor, offers_tools, server_environment
from unifi_mcp_shared.console_settings import load_console_registry
from unifi_mcp_shared.settings_file import apply_settings_file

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


LOGIN = """UNIFI_{upper}_HOST=192.0.2.1
UNIFI_{upper}_USERNAME=bot
UNIFI_{upper}_PASSWORD='SENTINEL-{name} "quoted" # = kept'
"""


def _free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(home, "PRODUCTS", {k: replace(p, port=_free_port()) for k, p in home.PRODUCTS.items()})
    folder = tmp_path / "config"
    folder.mkdir()
    before = os.umask(0o077)
    relay = {"url": "https://relay.example", "token": "SENTINEL-relay", "location_name": "Home"}
    (folder / "relay.json").write_text(json.dumps(relay))
    (folder / "products.json").write_text(json.dumps({"network": {"changes": False}, "protect": {"changes": True}}))
    for name in ("network", "protect"):
        (folder / f"{name}.env").write_text(LOGIN.format(name=name, upper=name.upper()))
    yield folder
    os.umask(before)


class Running:
    def __init__(self, config, tmp_path):
        self.seen = tmp_path / "seen"
        self.seen.mkdir()
        self.run_dir = tmp_path / "run"
        self.status_file = self.run_dir / "status.json"
        names = {product.module: product.name for product in home.PRODUCTS.values()}
        self.supervisor = Supervisor(
            config,
            self.run_dir,
            lambda module: [sys.executable, "-c", CHILD, names.get(module, "relay"), str(self.seen)],
            ready=_listens,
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


async def _listens(product, _token) -> bool:
    try:
        _, writer = await asyncio.open_connection("127.0.0.1", product.port)
    except OSError:
        return False
    writer.close()
    return True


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
        given = {"UNIFI_SETTINGS_FILE": network["UNIFI_SETTINGS_FILE"]}
        assert apply_settings_file(given).state == "loaded"
        assert given["UNIFI_NETWORK_PASSWORD"] == 'SENTINEL-network "quoted" # = kept'
        assert os.stat(network["UNIFI_SETTINGS_FILE"]).st_mode & 0o077 == 0
    assert "SENTINEL" not in "".join(path.read_text() for path in running.run_dir.rglob("*") if path.is_file())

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
        assert running.status()["products"] == {
            "network": {"changes": False, "doors": False},
            "protect": {"changes": True, "doors": False},
        }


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


async def test_servers_read_the_checked_settings_and_not_the_live_files(config, tmp_path):
    async with Running(config, tmp_path) as running:
        environment = await running.environment("network")
        (config / "network.env").write_text("UNIFI_NETWORK_READ_ONLY=false\n")
        given = {"UNIFI_SETTINGS_FILE": environment["UNIFI_SETTINGS_FILE"]}
        apply_settings_file(given)
        assert "UNIFI_NETWORK_READ_ONLY" not in given and given["UNIFI_NETWORK_HOST"] == "192.0.2.1"
        assert str(config) not in environment["UNIFI_SETTINGS_FILE"] + environment["UNIFI_NETWORK_CONSOLES_DIR"]
        await running.until(lambda: running.status()["state"] == "error")
        assert "UNIFI_NETWORK_READ_ONLY" in running.status()["detail"]


@pytest.mark.parametrize("complete", [True, False])
async def test_a_real_server_is_ready_only_with_a_login_and_its_token(tmp_path, monkeypatch, complete):
    """Without an address the real server still listens, and offers only a tool that says so."""
    product = replace(home.PRODUCTS["network"], port=_free_port())
    values = {"UNIFI_NETWORK_USERNAME": "bot", "UNIFI_NETWORK_PASSWORD": "x"}
    if complete:
        values["UNIFI_NETWORK_HOST"] = "192.0.2.1"
    folder, token = tmp_path / "network", "t" * 40
    item = home.ProductSettings(product, False, False, values)
    item.write_to(folder)
    monkeypatch.setenv("HOME", str(tmp_path))
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        product.module,
        # The test is about the server's own answers: it never contacts a console.
        env={**server_environment(item, token, folder), "UNIFI_DEFER_CONTROLLER_INIT": "true"},
    )
    try:
        async with asyncio.timeout(40):
            while not await _listens(product, token):
                assert process.returncode is None
                await asyncio.sleep(0.2)
        assert await offers_tools(product, token) is complete
        assert await offers_tools(product, "w" * 40) is False
    finally:
        process.terminate()
        await process.wait()


async def test_changed_settings_replace_every_process(config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        old = [next(iter(running.environments(name))) for name in ("network", "protect")]
        (config / "products.json").write_text(json.dumps({"network": {"changes": True}}))
        await running.until(lambda: running.status().get("products", {}).keys() == {"network"})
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
@pytest.mark.parametrize("start", ["", "\ufeff"], ids=["plain", "byte-order-mark"])
def test_a_login_file_can_only_say_how_to_connect(config, line, start):
    login = config / "network.env"
    login.write_text(f"{start}{line}\n{login.read_text()}", encoding="utf-8")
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


@pytest.mark.parametrize(
    ("text", "mode", "words"),
    [
        ("", 0o600, "has no host or username or password"),
        ("UNIFI_NETWORK_HOST=192.0.2.1\nUNIFI_NETWORK_USERNAME=bot\n", 0o600, "has no password"),
        (LOGIN.format(name="network", upper="NETWORK"), 0o644, "can be opened by others"),
    ],
)
def test_a_login_file_that_would_not_work_is_refused(config, text, mode, words):
    (config / "network.env").write_text(text)
    (config / "network.env").chmod(mode)
    with pytest.raises(home.SettingsError, match=f"network.env {words}"):
        home.load(config)


@pytest.mark.parametrize(("name", "works"), [("network", True), ("access", True), ("protect", False)])
def test_an_api_key_is_enough_where_the_server_takes_one_alone(config, name, works):
    (config / "products.json").write_text(json.dumps({name: {"changes": False}}))
    (config / f"{name}.env").write_text(f"UNIFI_{name.upper()}_HOST=192.0.2.1\nUNIFI_{name.upper()}_API_KEY=k\n")
    if works:
        assert home.load(config).products[0].login[f"UNIFI_{name.upper()}_API_KEY"] == "k"
    else:
        with pytest.raises(home.SettingsError, match="has no username or password"):
            home.load(config)


CABIN = "UNIFI_HOST=192.0.2.2\nUNIFI_USERNAME=bot\nUNIFI_PASSWORD=x\nUNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\n"


def _second_console(config, text: str, named: bool = True) -> None:
    (config / "network.d").mkdir(mode=0o700)
    (config / "network.d" / "cabin.env").write_text(text)
    if named:
        with (config / "network.env").open("a") as file:
            file.write("UNIFI_NETWORK_CONSOLE_NAME=home\nUNIFI_NETWORK_CONSOLE_IDENTITY=mac:02:00:00:00:00:0a\n")


@pytest.mark.parametrize("name", ["network", "access"])
def test_the_extra_console_settings_match_the_servers(name):
    runtime = importlib.import_module(f"unifi_{name}_mcp.runtime")
    assert home.PRODUCTS[name].console_keys == runtime._CONSOLE_FILE_KEYS


@pytest.mark.parametrize("name", ["relay.json", "products.json", "network.env"])
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620])
def test_a_file_others_can_open_is_not_used(config, name, mode):
    (config / name).chmod(mode)
    with pytest.raises(home.SettingsError, match=f"{name} can be opened by others"):
        home.load(config)


def test_another_consoles_file_must_be_private_too(config):
    _second_console(config, CABIN)
    (config / "network.d" / "cabin.env").chmod(0o644)
    with pytest.raises(home.SettingsError, match="cabin.env can be opened by others"):
        home.load(config)


def test_a_link_to_a_file_elsewhere_is_not_used(config, tmp_path):
    (config / "relay.json").rename(tmp_path / "relay.json")
    (config / "relay.json").symlink_to(tmp_path / "relay.json")
    with pytest.raises(home.SettingsError, match="relay.json cannot be read"):
        home.load(config)


def test_a_second_console_is_passed_on_as_the_server_reads_it(config, tmp_path):
    _second_console(config, CABIN)
    network = home.load(config).products[0]
    network.write_to(tmp_path / "copy")
    _, consoles = load_console_registry(
        "network",
        host="192.0.2.1",
        port=None,
        site=None,
        environ={**network.login, "UNIFI_NETWORK_CONSOLES_DIR": str(tmp_path / "copy" / "consoles")},
        default_site="default",
    )
    assert [console.profile.console for console in consoles] == ["cabin"]
    assert consoles[0].values["UNIFI_PASSWORD"] == "x"


@pytest.mark.parametrize(
    ("text", "named", "words"),
    [
        (CABIN + "UNIFI_READ_ONLY=false\n", True, "UNIFI_READ_ONLY"),
        (CABIN.replace("UNIFI_", "UNIFI_NETWORK_"), True, "UNIFI_NETWORK_HOST"),
        (CABIN.replace("UNIFI_PASSWORD=x\n", ""), True, "cabin.env has no password"),
        (CABIN.replace("UNIFI_PASSWORD=x", "UNIFI_PASSWORD_COMMAND=true"), True, "UNIFI_PASSWORD_COMMAND"),
        (CABIN, False, "needs a name"),
    ],
)
def test_a_second_console_the_server_would_refuse_is_refused(config, text, named, words):
    _second_console(config, text, named)
    with pytest.raises(home.SettingsError, match=words):
        home.load(config)


@pytest.mark.parametrize(
    ("state", "code"),
    [("waiting", 0), ("connecting", 0), ("connected", 0), ("starting", 1), ("offline", 1), ("error", 1)],
)
def test_health_fails_when_bots_cannot_reach_the_servers(tmp_path, monkeypatch, state, code):
    from unifi_mcp_home import __main__ as cli

    monkeypatch.setattr(cli, "STATUS_FILE", tmp_path / "status.json")
    assert cli.main(["health"]) == 1

    def health(state: str, age: int = 0, restarts: int = 0) -> int:
        relay = {"relay": {"state": "running", "restarts": restarts}}
        status = {"state": state, "processes": relay, "updated": time.time() - age}
        (tmp_path / "status.json").write_text(json.dumps(status))
        return cli.main(["health"])

    assert health(state) == code
    assert health("connected", age=60) == 1
    assert health("connected", restarts=5) == 0
    assert health("connecting", restarts=5) == 1
