"""The guided setup: link this home, sign in to its consoles, choose what bots may do."""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import re
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_home import console as consoles
from unifi_mcp_home import relay_link
from unifi_mcp_home import settings as home
from unifi_mcp_home.console import Console, ConsoleProblem, SignInRefused
from unifi_mcp_home.relay_link import LinkProblem

# What each application is to a person, and whether setup suggests including it.
APPLICATIONS = {
    "network": ("Network (devices, Wi-Fi, clients)", True),
    "protect": ("Protect (cameras and sensors)", True),
    "access": ("Access (doors and visitors)", True),
    "drive": ("Drive (files on a UniFi NAS)", False),
    "innerspace": ("InnerSpace (floor plans of your home)", False),
}
CHANGES = {
    "network": "rename devices, change Wi-Fi and firewall rules, and restart equipment",
    "protect": "change camera settings and alarms",
    "access": "create visitors, passes and PINs",
    "drive": "change which computers can reach your files",
    "innerspace": "edit your floor plans",
}


class Terminal:
    """Questions on a real terminal. Tests answer through the same four methods."""

    def say(self, text: str = "") -> None:
        print(text, flush=True)

    def ask(self, question: str, default: str = "") -> str:
        return input(f"{question}{f' [{default}]' if default else ''}: ").strip() or default

    def secret(self, question: str) -> str:
        return getpass.getpass(f"{question} (not shown): ")

    def yes(self, question: str, default: bool) -> bool:
        while True:
            answer = self.ask(f"{question} (y/n)", "y" if default else "n").lower()
            if answer in ("y", "yes", "n", "no"):
                return answer[0] == "y"
            self.say("Please answer y or n.")


@dataclass
class SignedIn:
    console: Console
    username: str
    password: str = field(repr=False)
    applications: list[str]
    handle: str


@dataclass
class Choice:
    """One application, the consoles it is used on (its main one first) and what bots may do."""

    name: str
    on: list[SignedIn]
    changes: bool = False
    doors: bool = False

    def options(self) -> dict[str, bool]:
        return {"changes": self.changes, **({"doors": self.doors} if self.name == "access" else {})}


def _handle(console: Console, taken: set[str]) -> str:
    """A short name for a console: its own name where that works, and never one in use."""
    plain = re.sub(r"[^a-z0-9]+", "-", console.name.lower()).strip("-")[:28].strip("-")
    if not re.fullmatch(r"[a-z][a-z0-9-]*", plain) or plain in ("all", "any", "default", "none"):
        plain = "home"
    handle, number = plain, 2
    while handle in taken:
        handle, number = f"{plain}-{number}", number + 1
    return handle


def _write(path: Path, text: str) -> None:
    """Replace a file in one step. Only this container's user can read it."""
    staged = path.with_name(path.name + ".new")
    staged.unlink(missing_ok=True)
    with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    staged.replace(path)


def _login_lines(prefix: str, item: SignedIn) -> str:
    values = {
        "HOST": item.console.host,
        "PORT": item.console.port,
        "USERNAME": item.username,
        "PASSWORD": item.password,
        "SSL_FINGERPRINT": item.console.fingerprint,
        "CONSOLE_IDENTITY": item.console.identity,
    }
    # The reader takes off one pair of quotes and interprets nothing else.
    return "".join(f'{prefix}{key}="{value}"\n' for key, value in values.items())


def save(config_dir: Path, choices: list[Choice]) -> None:
    """Save every login, then the choices. The servers wait until the last file is there."""
    (config_dir / "products.json").unlink(missing_ok=True)
    for product in home.PRODUCTS.values():
        (config_dir / f"{product.name}.env").unlink(missing_ok=True)
        shutil.rmtree(config_dir / f"{product.name}.d", ignore_errors=True)
    for choice in choices:
        main, *others = choice.on
        prefix = home.PRODUCTS[choice.name].prefix
        lines = _login_lines(prefix, main) + f'{prefix}CONSOLE_NAME="{main.handle}"\n'
        _write(config_dir / f"{choice.name}.env", lines)
        for other in others:
            folder = config_dir / f"{choice.name}.d"
            folder.mkdir(mode=0o700, exist_ok=True)
            _write(folder / f"{other.handle}.env", _login_lines("UNIFI_", other))
    _write(config_dir / "products.json", json.dumps({choice.name: choice.options() for choice in choices}, indent=2))


@dataclass
class Setup:
    terminal: Terminal
    config_dir: Path = home.CONFIG_DIR
    status: Callable[[], dict | None] = lambda: None
    look_at: Callable[[str], Awaitable[Console]] = consoles.look_at
    sign_in: Callable[[Console, str, str], Awaitable[list[str]]] = consoles.sign_in
    link: Callable[[str, str], Awaitable[dict[str, str]]] = relay_link.link
    pause: float = 2

    async def run(self) -> int:
        say = self.terminal.say
        say("Let's connect your UniFi home to your bots.\n")
        await self._link()
        saved = self._saved_products()
        if saved and not self.terminal.yes("\nSet up your consoles and logins again?", False):
            for name, options in saved.items():
                choice = Choice(name, [], options["changes"], options.get("doors", False))
                options.update(self._what_bots_may_do(choice).options())
            _write(self.config_dir / "products.json", json.dumps(saved, indent=2))
        else:
            choices = await self._choose()
            save(self.config_dir, choices)
        return await self._wait_until_connected()

    # -- 1. the relay ---------------------------------------------------------

    async def _link(self) -> None:
        ui, path = self.terminal, self.config_dir / "relay.json"
        try:
            linked = json.loads(path.read_text(encoding="utf-8"))["location_name"]
        except (OSError, ValueError, KeyError, TypeError):
            linked = None
        if linked and not ui.yes(f'This device is linked to your relay as "{linked}". Link it again?', False):
            return
        ui.say("On your computer, run:  npx unifi-mcp-worker connect")
        ui.say("It shows a home code. Paste the whole line it gives you.\n")
        while True:
            try:
                relay, code = relay_link.parse_home_code(ui.ask("Home code"))
                relay = relay or relay_link.parse_relay(ui.ask("Your relay's address"))
                saved = await self.link(relay, code)
            except LinkProblem as problem:
                ui.say(f"{problem}\n")
                continue
            _write(path, json.dumps(saved))
            ui.say(f'Linked. Your relay knows this home as "{saved["location_name"]}".')
            return

    def _saved_products(self) -> dict[str, dict]:
        try:
            home.load(self.config_dir)
            return json.loads((self.config_dir / "products.json").read_text(encoding="utf-8"))
        except home.SettingsError:
            return {}

    # -- 2. the consoles ------------------------------------------------------

    async def _choose(self) -> list[Choice]:
        ui = self.terminal
        ui.say("\nNow your UniFi console: the gateway, recorder or NAS that runs your UniFi apps.")
        ui.say("Use a local account made just for this, not your own Ubiquiti account.")
        ui.say("In UniFi: Settings > Admins & Users > Create New, then Restrict to Local Access Only.")
        ui.say("If your bots will only look, give it the View Only role.")
        signed_in: list[SignedIn] = []
        while True:
            signed_in.append(await self._one_console({item.handle for item in signed_in}, signed_in))
            if ui.yes("\nDo you have another console, such as a separate recorder or NAS?", False):
                continue
            if choices := self._choose_applications(signed_in):
                break
            ui.say("Bots need at least one app to look at. Let's add another console.")
        for choice in choices:
            self._what_bots_may_do(choice)
        return choices

    async def _one_console(self, taken: set[str], before: list[SignedIn]) -> SignedIn:
        ui = self.terminal
        while True:
            try:
                console = await self.look_at(ui.ask("\nThe console's address, such as 192.168.1.1"))
            except ConsoleProblem as problem:
                ui.say(str(problem))
                continue
            if any(item.console.identity == console.identity for item in before):
                ui.say("You already added that console.")
                continue
            ui.say(f"\nFound {console.label}{f' ({console.model})' if console.name and console.model else ''}")
            ui.say(f"  Identity:     {console.identity.partition(':')[2]}")
            ui.say(f"  Certificate:  {console.fingerprint[:32]}\n                {console.fingerprint[32:]}")
            ui.say("From now on this container talks only to a console with this identity and certificate.")
            if not ui.yes("Is this your console?", True):
                continue
            if (signed := await self._sign_in(console, before)) is not None:
                username, password, applications = signed
                return SignedIn(console, username, password, applications, _handle(console, taken))

    async def _sign_in(self, console: Console, before: list[SignedIn]) -> tuple[str, str, list[str]] | None:
        ui = self.terminal
        # A few tries, then back to the address: a console locks out someone who keeps guessing.
        for _ in range(3):
            username = ui.ask("\nUsername", before[-1].username if before else "")
            password = ui.secret("Password")
            if not username or not password:
                ui.say("Both are needed.")
                continue
            if "\n" in password or not password.isprintable():
                ui.say("That password has a character this container cannot save. Choose another one in UniFi.")
                continue
            try:
                applications = await self.sign_in(console, username, password)
            except SignInRefused as problem:
                ui.say(str(problem))
                continue
            except ConsoleProblem as problem:
                ui.say(str(problem))
                return None
            known = [name for name in APPLICATIONS if name in applications]
            if known:
                ui.say(
                    "Signed in. It runs " + ", ".join(APPLICATIONS[name][0].partition(" (")[0] for name in known) + "."
                )
                return username, password, known
            ui.say("Signed in, but the console did not say which apps it runs.")
            return username, password, [
                name for name, (what, _) in APPLICATIONS.items() if ui.yes(f"Does it run {what}?", False)
            ]  # fmt: skip
        ui.say("Let's check the address again.")
        return None

    def _choose_applications(self, signed_in: list[SignedIn]) -> list[Choice]:
        ui, choices = self.terminal, []
        ui.say("\nWhat should your bots see?")
        for name, (what, suggested) in APPLICATIONS.items():
            on = [item for item in signed_in if name in item.applications]
            if not on or not ui.yes(f"  {what}", suggested):
                continue
            if len(on) > 1:
                on = [item for item in on if ui.yes(f"    on {item.console.label}", True)]
            if on:
                choices.append(Choice(name, on))
        return choices

    # -- 3. what bots may do --------------------------------------------------

    def _what_bots_may_do(self, choice: Choice) -> Choice:
        ui = self.terminal
        title = APPLICATIONS[choice.name][0].partition(" (")[0]
        ui.say(f"\n{title}: bots can look at everything. They can also {CHANGES[choice.name]}, if you allow it.")
        choice.changes = ui.yes(f"Allow changes in {title}?", choice.changes)
        if choice.name == "access" and choice.changes:
            ui.say("Unlocking a door lets someone into your home. A bot can be tricked by text it reads,")
            ui.say("such as a visitor's name. Allow this only if you accept that.")
            choice.doors = ui.yes("Also allow locking and unlocking doors?", choice.doors)
        else:
            choice.doors = False
        return choice

    # -- 4. the result --------------------------------------------------------

    async def _wait_until_connected(self) -> int:
        ui = self.terminal
        ui.say("\nSaved. Starting...")
        status = None
        for tries in range(45):
            await asyncio.sleep(self.pause)
            status = self.status()
            if status is None and tries >= 2:
                break
            # An earlier look may still show the settings from before this save.
            if status and tries >= 2 and status["state"] in ("connected", "refused", "error"):
                break
        if status is None:
            ui.say("The container is not running yet. Start it, then check with: docker exec unifi-mcp status")
            return 0
        if status["state"] == "connected":
            ui.say("Connected. Go back to your computer to add your bot.")
            return 0
        ui.say(f"Not connected yet: {status['detail'] or status['state']}.")
        ui.say("Check again with: docker exec unifi-mcp status")
        return 1
