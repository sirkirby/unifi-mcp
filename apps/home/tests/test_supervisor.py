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
from unifi_core import sign_ins
from unifi_core.vault import Secret, VaultRefusedError, VaultUnavailableError
from unifi_mcp_home import settings as home
from unifi_mcp_home import supervisor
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


CABIN = {
    "UNIFI_HOST": "192.0.2.2",
    "UNIFI_USERNAME": "bot",
    "UNIFI_PASSWORD": "x",
    "UNIFI_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0b",
}
NAMED = {"UNIFI_NETWORK_CONSOLE_NAME": "home", "UNIFI_NETWORK_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0a"}


def login(name: str) -> dict[str, str]:
    prefix = f"UNIFI_{name.upper()}_"
    return {
        f"{prefix}HOST": "192.0.2.1",
        f"{prefix}USERNAME": "bot",
        f"{prefix}PASSWORD": f'SENTINEL-{name} "quoted" \' # = kept',
    }


def _free_ports(count: int) -> list[int]:
    """All held at once, so no two are the same."""
    servers = [socket.create_server(("127.0.0.1", 0)) for _ in range(count)]
    try:
        return [server.getsockname()[1] for server in servers]
    finally:
        for server in servers:
            server.close()


def _free_port() -> int:
    return _free_ports(1)[0]


def products_on_free_ports() -> dict[str, home.Product]:
    ports = _free_ports(len(home.PRODUCTS))
    return {
        name: replace(product, port=port) for (name, product), port in zip(home.PRODUCTS.items(), ports, strict=True)
    }


class Config:
    """The saved settings, changed the way setup changes them."""

    def __init__(self, folder) -> None:
        self.folder, self.file = folder, folder / "home.json"
        self.data = {
            "id": "first",
            "relay": {"url": "https://relay.example", "token": "SENTINEL-relay", "location_name": "Home"},
            "products": {
                "network": {"changes": False, "doors": False, "login": login("network"), "consoles": {}},
                "protect": {"changes": True, "doors": False, "login": login("protect"), "consoles": {}},
            },
        }
        self.save()

    def save(self) -> None:
        home.write_private(self.file, self.data)


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(home, "PRODUCTS", products_on_free_ports())
    folder = tmp_path / "config"
    folder.mkdir()
    return Config(folder)


class Running:
    def __init__(self, config, tmp_path):
        self.seen = tmp_path / "seen"
        self.seen.mkdir()
        self.run_dir = tmp_path / "run"
        self.status_file = self.run_dir / "status.json"
        names = {product.module: product.name for product in home.PRODUCTS.values()}
        names["unifi_mcp_home.page"] = "page"
        self.supervisor = Supervisor(
            config.folder,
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
        assert given["UNIFI_NETWORK_PASSWORD"] == login("network")["UNIFI_NETWORK_PASSWORD"]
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
    config.file.unlink()
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "waiting")
        assert "in a browser" in running.status()["detail"]
        # Set up in a browser, a home has its consoles before it is linked. Nothing reaches out until then.
        relay = config.data.pop("relay")
        config.save()
        await running.until(lambda: "link your relay" in running.status()["detail"])
        assert running.status()["state"] == "waiting" and running.status()["location"] is None
        await running.environment("page")
        assert {path.name.partition("-")[0] for path in running.seen.iterdir()} == {"page"}
        config.data["relay"] = relay
        config.save()
        await running.until(lambda: running.status()["state"] == "connected")
        assert running.status()["products"] == {
            "network": {"limit": "look", "doors": False, "key": ""},
            "protect": {"limit": "disrupt", "doors": False, "key": ""},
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
    ("state", "words"), [("offline", "cannot be reached"), ("refused", "link it again"), ("connecting", "connecting")]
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


# -- secrets in a vault -------------------------------------------------------

NETWORK_ADDRESS, CABIN_ADDRESS = "op://SENTINEL-vault/network/password", "op://SENTINEL-vault/cabin/key"


class FakeVault:
    """Stands in for 1Password: what each address holds, or what goes wrong."""

    def __init__(self) -> None:
        self.holds = {NETWORK_ADDRESS: "SENTINEL-from-vault", CABIN_ADDRESS: "SENTINEL-cabin-key"}
        self.fails: list[Exception] = []
        self.reads: list[list[str]] = []
        self.tokens: list[str] = []

    def __call__(self, token):
        self.tokens.append(token)
        return self

    scheme = "op"

    async def read(self, references):
        self.reads.append(references)
        if self.fails:
            raise self.fails.pop(0) if len(self.fails) > 1 else self.fails[0]
        return {reference: Secret(self.holds[reference], reference) for reference in references}


@pytest.fixture
def vault(config, monkeypatch):
    """A home whose Network password, and a key of its second console, are in a vault."""
    fake = FakeVault()
    monkeypatch.setattr(home, "VAULTS", {"op": fake})
    monkeypatch.setattr(supervisor, "VAULT_FIRST_PAUSE", 0.1)
    network = config.data["products"]["network"]
    del network["login"]["UNIFI_NETWORK_PASSWORD"]
    network["login"] |= {"UNIFI_NETWORK_PASSWORD_REF": NETWORK_ADDRESS, **NAMED}
    network["consoles"]["cabin"] = {**CABIN, "UNIFI_API_KEY_REF": CABIN_ADDRESS}
    config.data["vaults"] = {"op": {"token": "ops_SENTINEL"}}
    config.save()
    return fake


async def test_the_server_gets_the_secret_and_nobody_the_token(vault, config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        network = await running.environment("network")
        given = {"UNIFI_SETTINGS_FILE": network["UNIFI_SETTINGS_FILE"]}
        assert apply_settings_file(given).state == "loaded"
        assert given["UNIFI_NETWORK_PASSWORD"] == "SENTINEL-from-vault"
        registry = load_console_registry(
            "network",
            host="192.0.2.1",
            port=None,
            site=None,
            environ={**given, "UNIFI_NETWORK_CONSOLES_DIR": network["UNIFI_NETWORK_CONSOLES_DIR"]},
            default_site="default",
        )
        assert registry[1][0].values["UNIFI_API_KEY"] == "SENTINEL-cabin-key"
        held = "".join(path.read_text() for path in running.run_dir.rglob("*") if path.is_file())
        assert "ops_SENTINEL" not in held and "op://" not in held
        everyone = [
            env for name in ("network", "protect", "relay", "page") for env in running.environments(name).values()
        ]
        assert len(everyone) == 4 and "SENTINEL-from-vault" not in str(everyone) and "ops_" not in str(everyone)
        assert running.status()["products"]["network"]["key"] == "an API key on some consoles"
    assert vault.tokens == ["ops_SENTINEL"]
    assert vault.reads == [[NETWORK_ADDRESS, CABIN_ADDRESS]]


async def test_a_server_that_is_started_again_does_not_read_the_vault_again(vault, config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        (first,) = running.environments("network")
        os.kill(first, 9)
        await running.until(lambda: len(running.environments("network")) == 2)
        await running.until(lambda: running.status()["state"] == "connected")
    assert len(vault.reads) == 1


async def test_a_vault_that_cannot_be_reached_is_tried_again(vault, config, tmp_path):
    vault.fails = [
        VaultUnavailableError("The vault did not answer."),
        VaultUnavailableError("The vault did not answer."),
    ]
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "error")
        assert running.status()["detail"] == "The vault did not answer."
        await running.until(lambda: len(vault.reads) == 2)
        assert not running.environments("network") and not running.environments("protect")
        vault.fails = []
        await running.until(lambda: running.status()["state"] == "connected")


async def test_the_pause_between_tries_grows(vault, config, tmp_path, monkeypatch):
    pauses = []

    async def at_once(self, seconds, *_):
        pauses.append(seconds)
        return len(pauses) == 9

    monkeypatch.setattr(supervisor, "VAULT_FIRST_PAUSE", 5)
    monkeypatch.setattr(Supervisor, "_changes_within", at_once)
    vault.fails = [VaultUnavailableError("The vault did not answer.")]
    running = Running(config, tmp_path)
    running.run_dir.mkdir()
    assert await running.supervisor._unlock(home.load(config.folder), ()) is None
    assert pauses == [5, 10, 20, 40, 80, 160, 300, 300, 300]
    assert 24 * 60 * 60 / pauses[-1] < 300, "a day of tries stays far below the thousand a small account has"


async def test_a_secret_the_vault_refuses_is_named_and_waits_for_a_change(vault, config, tmp_path):
    vault.fails = [VaultRefusedError("There is no such item.", reference=CABIN_ADDRESS)]
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "error")
        assert running.status()["detail"] == "the network API key of cabin: There is no such item."
        await asyncio.sleep(0.5)
        assert len(vault.reads) == 1 and not running.environments("network")
        vault.fails = []
        config.data["id"] = "second"
        config.save()
        await running.until(lambda: running.status()["state"] == "connected")
    assert len(vault.reads) == 2


async def test_a_secret_no_server_can_take_does_not_read_the_vault_over_and_over(vault, config, tmp_path):
    vault.holds[NETWORK_ADDRESS] = "SENTINEL\0"
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "error")
        assert "network login cannot be used" in running.status()["detail"]
        assert "SENTINEL" not in running.status()["detail"]
        await asyncio.sleep(0.5)
        assert len(vault.reads) == 1
        vault.holds[NETWORK_ADDRESS] = "fine"
        config.data["id"] = "second"
        config.save()
        await running.until(lambda: running.status()["state"] == "connected")


async def test_a_vault_that_comes_back_with_the_same_logins_restarts_nothing(vault, config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        vault.fails = [VaultUnavailableError("The vault did not answer.")]
        config.data["id"] = "second"
        config.save()
        await running.until(lambda: "from before" in running.status()["detail"])
        await running.until(lambda: running.status()["state"] == "connected")
        before = running.environments("network").keys()
        vault.fails = []
        await running.until(lambda: "from before" not in running.status()["detail"])
        reads = len(vault.reads)
        await asyncio.sleep(0.5)
        assert running.environments("network").keys() == before and len(vault.reads) == reads


async def test_after_a_save_the_vault_is_read_anew_and_an_outage_does_not_stop_the_home(vault, config, tmp_path):
    async def password_after(name: str) -> str:
        config.data["id"] = name
        config.save()
        await running.until(lambda: running.status()["settings"] == name and running.status()["state"] == "connected")
        given = {"UNIFI_SETTINGS_FILE": (await running.environment("network"))["UNIFI_SETTINGS_FILE"]}
        apply_settings_file(given)
        return given["UNIFI_NETWORK_PASSWORD"]

    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        for path in running.seen.glob("network-*"):
            path.unlink()
        vault.holds[NETWORK_ADDRESS] = "changed"
        assert await password_after("second") == "changed"
        for path in running.seen.glob("network-*"):
            path.unlink()
        protect = running.environments("protect").keys()
        vault.fails = [VaultUnavailableError("The vault did not answer.")]
        config.data["id"] = "third"
        config.save()
        await running.until(
            lambda: running.status()["settings"] == "third" and running.status()["state"] == "connected"
        )
        assert not running.environments("network"), "it has these logins already"
        assert running.status()["detail"].endswith("so with the logins from before")

        # Once the vault is back, what changed in it during the outage reaches the servers without another save.
        for path in running.seen.glob("network-*"):
            path.unlink()
        vault.holds[NETWORK_ADDRESS], vault.fails = "changed again", []
        assert (await running.environment("network")) and running.status()["settings"] == "third"
        assert running.environments("protect").keys() == protect and len(protect) == 1, "nothing of its own changed"
        given = {"UNIFI_SETTINGS_FILE": (await running.environment("network"))["UNIFI_SETTINGS_FILE"]}
        apply_settings_file(given)
        assert given["UNIFI_NETWORK_PASSWORD"] == "changed again"
        await running.until(lambda: running.status()["state"] == "connected")
        assert "from before" not in running.status()["detail"]
        assert vault.tokens == ["ops_SENTINEL"], "one sign-in serves every save"

        # Another account may not hold the same, so what the one before it held is not used for it.
        vault.fails = [VaultUnavailableError("The vault did not answer.")]
        config.data |= {"id": "fourth", "vaults": {"op": {"token": "ops_other"}}}
        config.save()
        await running.until(lambda: running.status()["settings"] == "fourth" and running.status()["state"] == "error")
        assert vault.tokens == ["ops_SENTINEL", "ops_other"]


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"login": {"UNIFI_NETWORK_PASSWORD": "SENTINEL"}}, "its password twice"),
        (
            {"login": {"UNIFI_API_KEY": "SENTINEL", "UNIFI_NETWORK_API_KEY_REF": NETWORK_ADDRESS}},
            "its API key twice",
        ),
        ({"login": {"UNIFI_NETWORK_PASSWORD_REF": "SENTINEL"}}, "address for its password that is not one"),
        ({"login": {"UNIFI_NETWORK_PASSWORD_REF": "vault://SENTINEL"}}, "not signed in to"),
        ({"login": {"UNIFI_NETWORK_USERNAME_REF": NETWORK_ADDRESS}}, "not a connection setting"),
        ({"vaults": {}}, "not signed in to"),
        ({"vaults": {"SENTINEL": {"token": "x"}}}, "update the container"),
        ({"vaults": {"op": {"token": ""}}}, "cannot use"),
        ({"vaults": {"op": "SENTINEL"}}, "cannot use"),
        ({"vaults": ["SENTINEL"]}, "cannot use"),
    ],
)
def test_unusable_vault_settings_are_refused_without_showing_them(vault, config, change, words):
    config.data["products"]["network"]["login"] |= change.get("login", {})
    config.data |= {key: value for key, value in change.items() if key == "vaults"}
    config.save()
    with pytest.raises(home.SettingsError, match=words) as error:
        home.load(config.folder)
    assert "SENTINEL" not in str(error.value)


def test_an_app_that_is_turned_off_keeps_its_vault_too(vault, config):
    config.data["off"] = {"network": config.data["products"].pop("network")}
    config.save()
    assert home.load(config.folder).references == {}
    config.data["vaults"] = {}
    config.save()
    with pytest.raises(home.SettingsError, match="not signed in to"):
        home.load(config.folder)


@pytest.mark.parametrize(("name", "works"), [("network", True), ("access", True), ("protect", False)])
def test_the_address_of_a_key_is_enough_where_a_key_is(vault, config, name, works):
    prefix = f"UNIFI_{name.upper()}_"
    config.data["products"] = {
        name: {
            "changes": False,
            "doors": False,
            "login": {f"{prefix}HOST": "192.0.2.1", f"{prefix}API_KEY_REF": CABIN_ADDRESS},
            "consoles": {},
        }
    }
    config.save()
    if works:
        home.check_products(home.usable(config.folder)["products"])
    else:
        with pytest.raises(home.SettingsError, match="has no username or password"):
            home.load(config.folder)


def test_the_token_does_not_show(vault, config):
    assert "SENTINEL" not in repr(home.load(config.folder))


async def test_a_save_that_cannot_be_used_stops_the_servers_and_says_why(config, tmp_path):
    async with Running(config, tmp_path) as running:
        environment = await running.environment("network")
        assert str(config.folder) not in environment["UNIFI_SETTINGS_FILE"] + environment["UNIFI_NETWORK_CONSOLES_DIR"]
        config.data["products"]["network"]["login"]["UNIFI_NETWORK_READ_ONLY"] = "false"
        config.save()
        # What the server was given does not follow the file, whenever it reads it again.
        given = {"UNIFI_SETTINGS_FILE": environment["UNIFI_SETTINGS_FILE"]}
        assert apply_settings_file(given).state == "loaded"
        assert "UNIFI_NETWORK_READ_ONLY" not in given and given["UNIFI_NETWORK_HOST"] == "192.0.2.1"
        await running.until(lambda: running.status()["state"] == "error")
        assert "UNIFI_NETWORK_READ_ONLY" in running.status()["detail"]
        assert not any(_alive(pid) for pid in running.environments("network"))


async def test_the_status_names_the_save_it_is_about(config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        assert running.status()["settings"] == "first"
        config.data["id"] = "second"
        config.data["products"]["network"]["changes"] = True
        config.save()
        seen = []
        await running.until(lambda: seen.append(running.status()) or seen[-1]["settings"] == "second")
        assert seen[-1]["state"] != "connected", "the servers from before the save do not count"
        await running.until(lambda: running.status()["state"] == "connected")


@pytest.mark.parametrize("complete", [True, False])
async def test_a_real_server_is_ready_only_with_a_login_and_its_token(tmp_path, monkeypatch, complete):
    """Without an address the real server still listens, and offers only a tool that says so."""
    product = replace(home.PRODUCTS["network"], port=_free_port())
    values = {"UNIFI_NETWORK_HOST": "192.0.2.1", "UNIFI_NETWORK_USERNAME": "bot", "UNIFI_NETWORK_PASSWORD": "x"}
    folder, token = tmp_path / "network", "t" * 40
    item = home.ProductSettings(product, "change", False, values)
    item.write_to(folder)
    if not complete:
        lines = (folder / "login.env").read_text().splitlines()
        (folder / "login.env").write_text("\n".join(line for line in lines if "HOST" not in line))
    monkeypatch.setenv("HOME", str(tmp_path))
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        product.module,
        # The test is about the server's own answers: it never contacts a console.
        env={
            **server_environment(item, token, folder, tmp_path / "sign-ins.db"),
            "UNIFI_DEFER_CONTROLLER_INIT": "true",
        },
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
        config.data["products"] = {"network": {**config.data["products"]["network"], "changes": True}}
        config.save()
        await running.until(lambda: running.status().get("products", {}).keys() == {"network"})
        await running.until(lambda: running.status()["state"] == "connected")
        assert not any(_alive(pid) for pid in old)
        assert len(running.environments("protect")) == 1
        fresh = [env for pid, env in running.environments("network").items() if pid != old[0]]
        assert [env["UNIFI_READ_ONLY"] for env in fresh] == ["false"]
        assert [env["UNIFI_MAX_EFFECT"] for env in fresh] == ["disrupt"]
        assert (
            fresh[0]["UNIFI_MCP_HTTP_AUTH_TOKEN"]
            != running.environments("network")[old[0]]["UNIFI_MCP_HTTP_AUTH_TOKEN"]
        )


async def test_a_save_restarts_only_the_servers_it_changed(config, tmp_path):
    """Every start signs in to each console again, and a console takes only a few sign-ins a minute."""
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        before = {name: running.environments(name).keys() for name in ("network", "protect", "relay")}
        config.data["products"]["network"]["changes"] = True
        config.data["id"] = "second"
        config.save()
        await running.until(lambda: running.status()["settings"] == "second")
        await running.until(lambda: running.status()["state"] == "connected")
        assert len(running.environments("network")) == len(running.environments("relay")) == 2
        assert running.environments("protect").keys() == before["protect"]
        assert all(_alive(pid) for pid in before["protect"])
        assert not any(_alive(pid) for name in ("network", "relay") for pid in before[name])


async def test_a_save_that_changes_no_server_restarts_nothing(config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        await running.environment("relay")
        before = {path.name for path in running.seen.iterdir()}
        config.data["id"] = "second"
        config.save()
        await running.until(lambda: running.status()["settings"] == "second")
        await running.until(lambda: running.status()["state"] == "connected")
        await asyncio.sleep(0.3)
        assert {path.name for path in running.seen.iterdir()} == before


async def test_a_new_name_for_the_home_restarts_only_the_relay(config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        await running.environment("relay")
        config.data["relay"]["location_name"], config.data["id"] = "Cabin", "second"
        config.save()
        await running.until(lambda: len(running.environments("relay")) == 2)
        assert len(running.environments("network")) == len(running.environments("protect")) == 1


async def test_a_relay_this_home_left_is_cut_off_before_the_vault_is_read(vault, config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        await running.environment("relay")
        (old,) = running.environments("relay")
        vault.fails = [VaultRefusedError("The vault refused that.")]
        config.data["relay"] |= {"url": "https://other.example", "token": "SENTINEL-other"}
        config.data["id"] = "second"
        config.save()
        await running.until(lambda: running.status()["state"] == "error")
        assert not _alive(old) and len(running.environments("relay")) == 1


async def test_what_a_server_may_no_longer_do_ends_before_a_slow_vault_is_read(vault, config, tmp_path, monkeypatch):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        (network,), (protect,) = running.environments("network"), running.environments("protect")
        vault.fails = [VaultRefusedError("The vault refused that.")]
        config.data["products"]["protect"]["changes"] = False
        config.data["id"] = "second"
        config.save()
        await running.until(lambda: running.status()["state"] == "error")
        assert not _alive(protect) and _alive(network)
        # The one that goes on is still shown, with what is wrong with its login.
        monkeypatch.setenv(sign_ins.NAME_VARIABLE, "network")
        sign_ins._note(sign_ins._named("192.0.2.1", 443), sign_ins.REFUSED)
        await running.until(lambda: running.status()["logins"])
        assert running.status()["state"] == "error" and running.status()["processes"].keys() == {"network"}
        sign_ins._note(sign_ins._named("192.0.2.1", 443), sign_ins.WORKED)
        monkeypatch.delenv(sign_ins.NAME_VARIABLE)
        vault.fails = []
        config.data["id"] = "third"
        config.save()
        await running.until(lambda: running.status()["state"] == "connected")
        assert running.environments("network").keys() == {network}


def test_another_console_is_found_as_the_server_spells_it(tmp_path):
    values = {**login("network"), **NAMED}
    others = {"cabin": {**CABIN, "UNIFI_HOST": "[2001:0db8::1]"}, "shed": {**CABIN, "UNIFI_HOST": "Shed.Example."}}
    item = home.ProductSettings(home.PRODUCTS["network"], "look", False, values, others)
    assert [host for _, host, _, _ in item.reached] == ["192.0.2.1", "2001:db8::1", "shed.example"]


async def test_the_status_tells_which_login_waits_or_was_refused(config, tmp_path, monkeypatch):
    config.data["products"]["network"]["login"] |= {"UNIFI_NETWORK_API_KEY": "key", **NAMED}
    config.save()

    def server(name, went):
        monkeypatch.setenv(sign_ins.NAME_VARIABLE, name)
        sign_ins._note(sign_ins._named("192.0.2.1", 443), went)
        monkeypatch.delenv(sign_ins.NAME_VARIABLE)

    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        network = await running.environment("network")
        assert network[sign_ins.RECORD_VARIABLE] == str(config.folder / "sign-ins.db")
        assert network[sign_ins.NAME_VARIABLE] == "network"
        assert running.status()["logins"] == []
        sign_ins._sign_ins.full(sign_ins._named("192.0.2.1", 443))
        server("network", sign_ins.WAITING)
        server("protect", sign_ins.REFUSED)
        await running.until(lambda: len(running.status()["logins"]) == 2)
        waits, refused = running.status()["logins"]
        assert waits.startswith("Network on home: waiting to log in.") and " seconds more." in waits
        assert waits.endswith("Until then it can do only what its API key allows.")
        assert refused == "Protect: the console refused the login. Check the username and password."
        # Once the console takes sign-ins again nothing is in the way, also for a server that logs in only when used.
        sign_ins._sign_ins._change(lambda db: db.execute("DELETE FROM sign_ins"), None)
        await running.until(lambda: running.status()["logins"] == [refused])

        # What was wrong may be put right in UniFi, so the next save starts that server again, and no other.
        config.data["id"] = "second"
        config.save()
        await running.until(lambda: len(running.environments("protect")) == 2)
        await running.until(lambda: running.status()["state"] == "connected" and not running.status()["logins"])
        assert len(running.environments("network")) == 1


async def test_stopping_leaves_nothing_running(config, tmp_path):
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        await running.environment("relay")
        pids = [pid for name in ("network", "protect", "relay") for pid in running.environments(name)]
    assert len(pids) == 3 and not any(_alive(pid) for pid in pids)


@pytest.mark.parametrize(
    "key",
    [
        "UNIFI_NETWORK_READ_ONLY",
        "UNIFI_READ_ONLY",
        "UNIFI_POLICY_NETWORK_DELETE",
        "UNIFI_TOOL_PERMISSION_MODE",
        "UNIFI_MCP_HOST",
        "UNIFI_NETWORK_PASSWORD_COMMAND",
        "UNIFI_PROTECT_PASSWORD",
        "PATH",
        "HOST",
    ],
)
@pytest.mark.parametrize("where", ["login", "console"])
def test_a_login_can_only_say_how_to_connect(config, key, where):
    network = config.data["products"]["network"]
    network["consoles"]["cabin"] = dict(CABIN)
    (network["login"] if where == "login" else network["consoles"]["cabin"])[key] = "SENTINEL"
    config.save()
    with pytest.raises(home.SettingsError, match=key) as error:
        home.load(config.folder)
    assert "SENTINEL" not in str(error.value)


def _change(*path, to, also=None):
    def change(data):
        *parents, last = path
        for part in parents:
            data = data[part]
        data[last] = to
        data.update(also or {})

    return change


@pytest.mark.parametrize(
    "change",
    [
        _change("relay", "url", to="http://relay.example"),
        _change("relay", "token", to=""),
        _change("relay", to="SENTINEL"),
        _change("id", to=5),
        _change("products", to={}),
        _change("products", to=["network"]),
        _change("products", "SENTINEL", to={}),
        _change("products", "network", to="SENTINEL"),
        _change("products", "network", "changes", to="yes"),
        _change("products", "network", "doors", to=None),
        _change("products", "network", "limit", to="SENTINEL"),
        _change("products", "network", "limit", to=["look"]),
        _change("products", "network", "limit", to="change", also={"changes": True}),
        _change("products", "network", "limit", to="disrupt"),
        _change("products", "network", "login", to=["SENTINEL"]),
        _change("products", "network", "login", "UNIFI_NETWORK_PASSWORD", to="SENTINEL\nUNIFI_READ_ONLY=false"),
        _change("products", "network", "login", "UNIFI_NETWORK_HOST", to=""),
        _change("products", "network", "consoles", to={"../x": {}}),
    ],
)
def test_unusable_settings_are_refused_without_showing_them(config, change):
    change(config.data)
    config.save()
    with pytest.raises(home.SettingsError) as error:
        home.load(config.folder)
    assert not isinstance(error.value, home.NotSetUp) and "SENTINEL" not in str(error.value)


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620])
def test_a_file_others_can_open_is_not_used(config, mode):
    config.file.chmod(mode)
    with pytest.raises(home.SettingsError, match="home.json can be opened by others"):
        home.load(config.folder)


def test_a_link_to_a_file_elsewhere_is_not_used(config, tmp_path):
    config.file.rename(tmp_path / "home.json")
    config.file.symlink_to(tmp_path / "home.json")
    with pytest.raises(home.SettingsError, match="home.json cannot be read"):
        home.load(config.folder)


def test_two_saves_at_once_leave_one_whole_file(config):
    from concurrent.futures import ThreadPoolExecutor

    saves = [{**config.data, "id": str(number) * 50_000} for number in range(8)]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda data: home.write_private(config.file, data), saves * 4))
    assert home.read_json(config.file) in saves
    assert [path.name for path in config.folder.iterdir()] == ["home.json"]


@pytest.mark.parametrize("processes", [{}, {"network": {"state": "running", "restarts": 0}}])
def test_the_status_command_works_before_anything_has_started(tmp_path, monkeypatch, capsys, processes):
    from unifi_mcp_home import __main__ as cli

    monkeypatch.setattr(supervisor, "STATUS_FILE", tmp_path / "status.json")
    status = {
        "state": "error",
        "detail": "x",
        "location": "Home\x1b[2J",
        "products": {"network": {"limit": "look", "doors": False, "key": "an API key"}},
        "processes": processes,
        "updated": time.time(),
    }
    (tmp_path / "status.json").write_text(json.dumps(status))
    assert cli.main(["status"]) == 0
    shown = capsys.readouterr().out
    assert ("running" if processes else "not started") in shown and "\x1b" not in shown
    assert "can only look, with an API key" in shown


def test_a_save_that_fails_leaves_the_one_before_it(config, monkeypatch):
    before = config.file.read_bytes()

    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(home.os, "fsync", full)
    config.data["id"] = "second"
    with pytest.raises(home.CannotSave, match="No space left"):
        config.save()
    assert config.file.read_bytes() == before
    assert [path.name for path in config.folder.iterdir()] == ["home.json"]


def test_a_file_nested_too_deep_is_one_that_cannot_be_read(config):
    config.file.write_text("[" * 200_000)
    with pytest.raises(home.SettingsError, match="cannot be read"):
        home.load(config.folder)


@pytest.mark.parametrize(("name", "works"), [("network", True), ("access", True), ("protect", False)])
def test_an_api_key_is_enough_where_the_server_takes_one_alone(config, name, works):
    keyed = {f"UNIFI_{name.upper()}_HOST": "192.0.2.1", f"UNIFI_{name.upper()}_API_KEY": "k"}
    config.data["products"] = {name: {"changes": False, "doors": False, "login": keyed}}
    config.save()
    if works:
        assert home.load(config.folder).products[0].login == keyed
    else:
        with pytest.raises(home.SettingsError, match="has no username or password"):
            home.load(config.folder)


@pytest.mark.parametrize("name", ["network", "access"])
def test_the_extra_console_settings_match_the_servers(name):
    runtime = importlib.import_module(f"unifi_{name}_mcp.runtime")
    assert home.PRODUCTS[name].console_keys == runtime._CONSOLE_FILE_KEYS


def test_a_second_console_is_passed_on_as_the_server_reads_it(config, tmp_path):
    network = config.data["products"]["network"]
    network["consoles"]["cabin"] = CABIN
    network["login"] |= NAMED
    config.save()
    item = home.load(config.folder).products[0]
    item.write_to(tmp_path / "copy")
    _, consoles = load_console_registry(
        "network",
        host="192.0.2.1",
        port=None,
        site=None,
        environ={**item.login, "UNIFI_NETWORK_CONSOLES_DIR": str(tmp_path / "copy" / "consoles")},
        default_site="default",
    )
    assert {console.profile.console: dict(console.values) for console in consoles} == {"cabin": CABIN}


@pytest.mark.parametrize(
    ("cabin", "named", "words"),
    [
        ({"UNIFI_CONSOLE_IDENTITY": "nonsense"}, True, "invalid"),
        ({"UNIFI_CONSOLE_NAME": "x"}, True, "UNIFI_CONSOLE_NAME"),
        ({}, False, "needs a name"),
    ],
)
async def test_consoles_the_server_would_refuse_are_refused_before_it_starts(config, tmp_path, cabin, named, words):
    network = config.data["products"]["network"]
    network["consoles"]["cabin"] = {**CABIN, **cabin}
    network["login"] |= NAMED if named else {}
    config.save()
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "error")
        assert words in running.status()["detail"]
        assert not [path for path in running.seen.iterdir() if not path.name.startswith("page-")]


@pytest.mark.parametrize(
    ("state", "code"),
    [("waiting", 0), ("connecting", 0), ("connected", 0), ("starting", 1), ("offline", 1), ("error", 1)],
)
def test_health_fails_when_bots_cannot_reach_the_servers(tmp_path, monkeypatch, state, code):
    from unifi_mcp_home import __main__ as cli

    monkeypatch.setattr(supervisor, "STATUS_FILE", tmp_path / "status.json")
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
