"""Run one private server per product, then the relay, and keep them running."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import shutil
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path

from unifi_core import sign_ins
from unifi_core.vault import Vault, VaultError, VaultUnavailableError, read_secrets
from unifi_mcp_relay.discovery import McpHttpClient
from unifi_mcp_shared.protocol import DEFAULT_MCP_PROTOCOL_REVISION

from unifi_mcp_home import login_state
from unifi_mcp_home import settings as home
from unifi_mcp_home.page import access
from unifi_mcp_home.settings import HomeSettings, NotSetUp, Product, ProductSettings, RelaySettings, SettingsError

logger = logging.getLogger("unifi-mcp-home")

# Memory only: the servers' copies of the logins never reach the disk.
RUN_DIR = home.MEMORY / "unifi-mcp-home"
STATUS_FILE = RUN_DIR / "status.json"
# Docker allows a container 10 seconds to stop; leave it time to finish after the last child.
STOP_GRACE = 5
# How the page's own process is told where things are. Nothing in them is secret.
PAGE_CONFIG, PAGE_STATUS, PAGE_PORT = "UNIFI_HOME_CONFIG_DIR", "UNIFI_HOME_STATUS_FILE", "UNIFI_HOME_PAGE_PORT"
STALE_AFTER = 30  # seconds without news before a status no longer counts
MAX_BACKOFF = 60
STEADY_AFTER = 60  # seconds a process must stay up before its next restart is quick again
# Between two reads of a vault that did not work, in seconds. Vaults count requests, some a thousand a day for a whole
# account, so this must stay far below that however long it goes on.
VAULT_FIRST_PAUSE, VAULT_LONGEST_PAUSE = 5, 300
# After something a person has to change in the vault. A change on the page is picked up at once.
VAULT_REFUSED_PAUSE = 900
# What a child gets from the container. Nothing else is passed on, so a
# setting given to ``docker run`` cannot quietly change what a server allows.
PASSED_ON = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "PYTHONPATH", "VIRTUAL_ENV")

CONNECTION = {
    "connecting": "connecting to your relay",
    "connected": "",
    "offline": "your relay cannot be reached; trying again",
    "refused": "your relay no longer accepts this home; link it again on the control page",
}

Command = Callable[[str], list[str]]
Ready = Callable[[Product, str], Awaitable[bool]]


def _module(name: str) -> list[str]:
    return [sys.executable, "-m", name]


def _base_environment() -> dict[str, str]:
    return {name: os.environ[name] for name in PASSED_ON if name in os.environ}


def read_status(path: Path | None = None) -> dict | None:
    """What the supervisor said last, unless that is too long ago to be true."""
    try:
        status = json.loads((path or STATUS_FILE).read_text())
    except (OSError, ValueError):
        return None
    return status if time.time() - status["updated"] < STALE_AFTER else None


def server_environment(item: ProductSettings, token: str, folder: Path, record: Path) -> dict[str, str]:
    """A server sees its own login and token: never another product's, and never the relay's."""
    limit = home.LEVELS[item.limit]
    read_only = "true" if limit == "read" else "false"
    return {
        **_base_environment(),
        "UNIFI_SETTINGS_FILE": str(folder / "login.env"),
        f"{item.product.prefix}CONSOLES_DIR": str(folder / "consoles"),
        # Both spellings, so neither can be set differently.
        "UNIFI_READ_ONLY": read_only,
        f"{item.product.prefix}READ_ONLY": read_only,
        "UNIFI_MAX_EFFECT": limit,
        # Its own choice: letting someone in is not an ordinary change.
        **({"UNIFI_POLICY_ACCESS_DOORS_UPDATE": str(item.doors).lower()} if item.product.name == "access" else {}),
        "UNIFI_MCP_HTTP_AUTH_TOKEN": token,
        "UNIFI_MCP_HTTP_ENABLED": "true",
        "UNIFI_MCP_HTTP_FORCE": "true",
        "UNIFI_MCP_HTTP_TRANSPORT": "streamable-http",
        "UNIFI_MCP_STDIO_ENABLED": "false",
        "UNIFI_MCP_HOST": "127.0.0.1",
        "UNIFI_MCP_PORT": str(item.product.port),
        # A console takes few sign-ins a minute, so all servers count them together.
        sign_ins.RECORD_VARIABLE: str(record),
        sign_ins.NAME_VARIABLE: item.product.name,
    }


def relay_environment(saved: HomeSettings, tokens: dict[str, str], status_file: Path) -> dict[str, str]:
    """The relay sees where to connect and each server's token, never a console login."""
    urls = {item.product.name: f"http://127.0.0.1:{item.product.port}" for item in saved.products}
    return {
        **_base_environment(),
        "UNIFI_RELAY_URL": saved.relay.url,
        "UNIFI_RELAY_TOKEN": saved.relay.token,
        "UNIFI_RELAY_LOCATION_NAME": saved.relay.location_name,
        "UNIFI_RELAY_STATUS_FILE": str(status_file),
        "UNIFI_RELAY_SERVERS": ",".join(urls.values()),
        "UNIFI_RELAY_SERVER_TOKENS": json.dumps({urls[name]: token for name, token in tokens.items()}),
    }


@dataclass
class Child:
    """One process that is started again, more slowly each time, when it stops."""

    name: str
    command: list[str]
    environment: dict[str, str] = field(repr=False)
    state: str = "starting"
    restarts: int = 0
    process: asyncio.subprocess.Process | None = None

    async def keep_running(self) -> None:
        delay = 1
        while True:
            started = time.monotonic()
            try:
                self.process = await asyncio.create_subprocess_exec(
                    *self.command, env=self.environment, stdin=asyncio.subprocess.DEVNULL
                )
                self.state = "running"
                code = await self.process.wait()
            except OSError as error:
                code = type(error).__name__
            self.process = None
            if time.monotonic() - started >= STEADY_AFTER:
                delay = 1
            self.state, self.restarts = "restarting", self.restarts + 1
            logger.warning("%s stopped (%s); starting it again in %ds", self.name, code, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, MAX_BACKOFF)

    async def stop(self, grace: float = STOP_GRACE) -> None:
        process, self.process = self.process, None
        if process is None or process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), grace)
        except TimeoutError:
            process.kill()
            await process.wait()


@dataclass
class Served:
    """A product's server that runs, and the settings it was started with, before and after the vault was read."""

    item: ProductSettings
    unlocked: ProductSettings = field(repr=False)
    # Made anew at each start, and known only to the server and the relay.
    token: str = field(repr=False)
    folder: Path
    child: Child
    task: asyncio.Task


async def offers_tools(product: Product, token: str) -> bool:
    """True once the server takes its token and lists its lookup tool.

    An open port is not enough: a server that cannot use its settings still
    answers, with nothing but a tool that says so.
    """
    client = McpHttpClient(f"http://127.0.0.1:{product.port}", auth_token=token)
    hello = {
        "protocolVersion": DEFAULT_MCP_PROTOCOL_REVISION,
        "capabilities": {},
        "clientInfo": {"name": "unifi-mcp-home", "version": "1"},
    }
    try:
        async with asyncio.timeout(5):
            await client.request("initialize", hello)
            await client.notify("notifications/initialized")
            listed = await client.request("tools/list")
    except Exception as error:
        logger.debug("%s is not ready: %s", product.name, type(error).__name__)
        return False
    finally:
        await client.close()
    return any(tool.get("name") == product.lookup_tool for tool in listed.get("tools", ()))


class Supervisor:
    def __init__(
        self,
        config_dir: Path = home.CONFIG_DIR,
        run_dir: Path = RUN_DIR,
        command: Command = _module,
        ready: Ready = offers_tools,
        poll: float = 2,
        page_port: int = access.PORT,
    ) -> None:
        self._config_dir = config_dir
        self._run_dir = run_dir
        self._status_file = run_dir / STATUS_FILE.name
        self._relay_file = run_dir / "relay.json"
        self._command = command
        self._ready = ready
        self._poll = poll
        self._said = ""
        self._vaults: dict[tuple[str, str], Vault] = {}
        # The secrets of the last read that worked, for when a vault is out of reach at the next start.
        self._secrets: dict[str, str] = {}
        self._page_port = page_port
        # What runs now. A save restarts only the servers it changed: each start signs in to its consoles again.
        self._servers: dict[str, Served] = {}
        self._relay: tuple[Child, asyncio.Task] | None = None
        self._linked: RelaySettings | None = None
        # What the control page says about itself, for the status.
        self._page: Callable[[], dict | None] = lambda: None

    def _say(self, state: str, detail: str = "", relay: Child | None = None, saved: HomeSettings | None = None) -> None:
        """Publish the state for ``status`` and the health check, and log it when it changes.

        With every server there is, also those that go on while something else is wrong.
        """
        children = [one.child for one in self._servers.values()]
        if relay := relay or (self._relay and self._relay[0]):
            children.append(relay)
        status = {
            "state": state,
            "detail": detail,
            "location": saved.relay.location_name if saved and saved.relay else None,
            "products": {
                item.product.name: {"limit": item.limit, "doors": item.doors, "key": item.key}
                for item in saved.products
            }
            if saved
            else {},
            "processes": {child.name: {"state": child.state, "restarts": child.restarts} for child in children},
            "logins": login_state.to_tell(one.item for one in self._servers.values()),
            "page": self._page(),
            # Which save this is about, so the page does not mistake an earlier one for its own.
            "settings": saved.id if saved else None,
            "updated": int(time.time()),
        }
        staged = self._status_file.with_suffix(".new")
        staged.write_text(json.dumps(status))
        staged.replace(self._status_file)
        if (said := f"{state}: {detail}") != self._said:
            self._said = said
            logger.info("%s", said)

    def _connection(self, relay: Child) -> str:
        """The connection's state from the relay running now, never from one before it."""
        try:
            report = json.loads(self._relay_file.read_text())
        except (OSError, ValueError):
            return "connecting"
        current = relay.process is not None and report.get("pid") == relay.process.pid
        return report["state"] if current or report["state"] == "refused" else "connecting"

    async def run(self) -> None:
        """Wait for settings, run what they say, and start over when it changes."""
        shutil.rmtree(self._run_dir, ignore_errors=True)
        self._run_dir.mkdir(mode=0o700, parents=True)
        login_state.share_turns(self._config_dir)
        # The page goes on while the servers start again, so the person who saved stays signed in.
        # A group waits for both to clean up when it is stopped; gather would leave with the first.
        async with asyncio.TaskGroup() as group:
            group.create_task(self._run_servers())
            group.create_task(self._run_page())

    async def _run_page(self) -> None:
        """Keep the control page running, whatever happens to the servers. It is how a home is set up."""
        child, task, runs = None, None, None
        try:
            while True:
                try:
                    page = access.prepare(self._config_dir)
                    wanted, self._page = page.listens_as, lambda: None
                except (SettingsError, OSError) as error:
                    page, wanted = None, None
                    said = {"state": "error", "detail": str(error)}
                    self._page = lambda: said
                if wanted != runs:
                    if child is not None:
                        await self._end(child, task)
                        child = task = None
                    if page is not None:
                        child = Child("page", self._command("unifi_mcp_home.page"), self._page_environment())
                        task = asyncio.create_task(child.keep_running())
                    runs = wanted
                if child is not None:
                    running, url = child, page.url
                    self._page = lambda: {"state": running.state, "restarts": running.restarts, "url": url}
                await asyncio.sleep(self._poll)
        finally:
            if child is not None:
                await self._end(child, task)

    def _page_environment(self) -> dict[str, str]:
        """It reads the settings file itself, like the page. No login or token is handed to it."""
        return {
            **_base_environment(),
            PAGE_CONFIG: str(self._config_dir),
            PAGE_STATUS: str(self._status_file),
            PAGE_PORT: str(self._page_port),
        }

    @staticmethod
    async def _end(child: Child, task: asyncio.Task) -> None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await child.stop()

    async def _run_servers(self) -> None:
        try:
            await self._follow_settings()
        finally:
            await self._stop_servers()

    async def _follow_settings(self) -> None:
        while True:
            seen = home.fingerprint(self._config_dir)
            try:
                saved = home.load(self._config_dir)
            except NotSetUp:
                await self._stop_servers()
                self._say("waiting", f"open {access.ANYWHERE} in a browser to set it up")
                await asyncio.sleep(self._poll)
                continue
            except SettingsError as error:
                await self._stop_servers()
                self._say("error", str(error))
                await asyncio.sleep(self._poll)
                continue
            if saved.relay is None:
                await self._stop_servers()
                self._say("waiting", f"open {access.ANYWHERE} in a browser and link your relay", saved=saved)
                await asyncio.sleep(self._poll)
                continue
            await self._run_until_changed(saved, seen)

    async def _unlock(self, saved: HomeSettings, seen: tuple) -> tuple[dict[str, str], bool] | None:
        """Every secret that is in a vault, by its address, or None once the settings changed.

        Also whether they are from an earlier read, because the vault was out of reach.

        Read here, once for all servers: none of them gets what signs in to the vault, and one that is started again
        does not read it again.
        """
        wanted = saved.references
        if not wanted:
            return {}, False
        # The same vaults as before, where it can be: 1Password's library keeps every one until this process ends.
        if self._vaults.keys() != set(saved.vaults.items()):
            self._vaults = {signed_in: home.VAULTS[signed_in[0]](signed_in[1]) for signed_in in saved.vaults.items()}
            self._secrets = {}
        pause = VAULT_FIRST_PAUSE
        self._say("starting", "reading your logins from the vault", saved=saved)
        while True:
            try:
                self._secrets = await self._read(wanted)
                return self._secrets, False
            except VaultError as error:
                later = isinstance(error, VaultUnavailableError)
                if later and wanted.keys() <= self._secrets.keys():
                    logger.warning("The vault cannot be read (%s); using the logins from before", error)
                    return self._secrets, True
                which = wanted.get(error.reference)
                problem = f"{which}: {error}" if which else str(error)
            if await self._changes_within(pause if later else VAULT_REFUSED_PAUSE, saved, seen, problem):
                return None
            pause = min(pause * 2, VAULT_LONGEST_PAUSE)

    async def _read(self, wanted: dict[str, str]) -> dict[str, str]:
        return {address: one.value for address, one in (await read_secrets(wanted, self._vaults.values())).items()}

    async def _catch_up(self, wanted: dict[str, str]) -> bool:
        """Read the vault once it is back, for servers that run with secrets from before. Whether any is different."""
        pause = VAULT_FIRST_PAUSE
        while True:
            await asyncio.sleep(pause)
            try:
                now = await self._read(wanted)
            except VaultError as error:
                later = isinstance(error, VaultUnavailableError)
                logger.warning("The vault still cannot be read: %s", error)
                pause = min(pause * 2, VAULT_LONGEST_PAUSE) if later else VAULT_REFUSED_PAUSE
                continue
            changed, self._secrets = now != self._secrets, now
            return changed

    async def _changes_within(self, seconds: float, saved: HomeSettings, seen: tuple, problem: str) -> bool:
        """Say what is wrong for that long, or until the settings change."""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if home.fingerprint(self._config_dir) != seen:
                return True
            self._say("error", problem, saved=saved)
            await asyncio.sleep(self._poll)
        return False

    async def _stop_servers(self, but: Collection[str] = ()) -> None:
        """Stop every server except those, and the relay with any of them: it offers only what answers."""
        going = [name for name in self._servers if name not in but]
        if going or not but:
            await self._stop_relay()
        stopped = [self._servers.pop(name) for name in going]
        await asyncio.gather(*(self._end(one.child, one.task) for one in stopped))
        for one in stopped:
            shutil.rmtree(one.folder, ignore_errors=True)

    async def _stop_relay(self) -> None:
        relay, self._relay = self._relay, None
        if relay is not None:
            await self._end(*relay)

    def _start_server(self, item: ProductSettings, unlocked: ProductSettings) -> None:
        name = item.product.name
        folder = Path(tempfile.mkdtemp(dir=self._run_dir))
        try:
            unlocked.write_to(folder / name)
        except SettingsError:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        sign_ins.forget_logins(name)
        record = self._config_dir / login_state.RECORD
        token = secrets.token_urlsafe(32)
        environment = server_environment(item, token, folder / name, record)
        child = Child(name, self._command(item.product.module), environment)
        self._servers[name] = Served(item, unlocked, token, folder, child, asyncio.create_task(child.keep_running()))

    async def _run_until_changed(self, saved: HomeSettings, seen: tuple) -> None:
        # Before the vault is read, which can take long: what a server may no longer do ends now, and so does a relay
        # this home is no longer linked to.
        items = {item.product.name: item for item in saved.products}
        if self._linked != saved.relay:
            await self._stop_relay()
        self._linked = saved.relay
        await self._stop_servers(
            but=[
                name
                for name, one in self._servers.items()
                # One whose login did not work is started again: what was wrong may be put right in UniFi.
                if one.item == items.get(name) and not login_state.went_wrong(one.item)
            ]
        )
        unlocked = await self._unlock(saved, seen)
        if unlocked is None:
            return
        secrets_read, from_before = unlocked
        wanted = {name: item.with_secrets(secrets_read) for name, item in items.items()}
        await self._stop_servers(but=[name for name, one in self._servers.items() if one.unlocked == wanted[name]])
        try:
            for name, item in items.items():
                if name not in self._servers:
                    self._start_server(item, wanted[name])
        except SettingsError as error:
            await self._stop_servers()
            # As long as for a vault: a secret no server can take is tried again only by reading it again.
            await self._changes_within(VAULT_REFUSED_PAUSE, saved, seen, str(error))
            return
        tokens = {name: self._servers[name].token for name in items}
        environment = relay_environment(saved, tokens, self._relay_file)
        if self._relay and self._relay[0].environment != environment:
            await self._stop_relay()
        if self._relay:
            relay = self._relay[0]
        else:
            self._say("starting", "starting your servers", saved=saved)
            relay = Child("relay", self._command("unifi_mcp_relay"), environment, state="waiting")
            self._relay_file.unlink(missing_ok=True)
        children = {name: self._servers[name].child for name in items}
        catching_up = asyncio.create_task(self._catch_up(saved.references)) if from_before else None
        up: dict[str, int] = {}
        try:
            while home.fingerprint(self._config_dir) == seen:
                for name, child in children.items():
                    # Asked again after every restart; a process that stops is not up.
                    pid = child.process.pid if child.process else None
                    if pid != up.get(name) or pid is None:
                        up.pop(name, None)
                        if pid is not None and await self._ready(items[name].product, tokens[name]):
                            up[name] = pid
                waiting = [name for name in items if name not in up]
                if not waiting and self._relay is None:
                    # The relay offers a home only once every chosen server answers.
                    relay.state = "starting"
                    self._relay = relay, asyncio.create_task(relay.keep_running())
                state, detail = "starting", f"waiting for {', '.join(waiting)}"
                if not waiting:
                    state = self._connection(relay)
                    detail = CONNECTION[state]
                if catching_up and catching_up.done():
                    if catching_up.result():
                        logger.info("The vault has other logins now; starting again what uses them")
                        return
                    catching_up = None
                if catching_up:
                    detail += "; the vault cannot be read, so with the logins from before"
                self._say(state, detail, relay, saved)
                await asyncio.sleep(self._poll)
            logger.info("Settings changed")
        finally:
            if catching_up:
                catching_up.cancel()
                await asyncio.gather(catching_up, return_exceptions=True)
