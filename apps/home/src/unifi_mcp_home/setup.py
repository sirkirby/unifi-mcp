"""The guided setup: link this home, sign in to its consoles, choose what bots may do."""

from __future__ import annotations

import asyncio
import getpass
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_home import console as consoles
from unifi_mcp_home import relay_link
from unifi_mcp_home import settings as home
from unifi_mcp_home.console import Console, ConsoleProblem, SignInPaused, SignInRefused
from unifi_mcp_home.relay_link import CodeRefused, LinkProblem
from unifi_mcp_home.web import plain

# What each application is to a person, and whether setup suggests including it.
APPLICATIONS = {
    "network": ("Network (devices, Wi-Fi, clients)", True),
    "protect": ("Protect (cameras and sensors)", True),
    "access": ("Access (doors and who uses them)", True),
    "drive": ("Drive (files on a UniFi NAS)", False),
    "innerspace": ("InnerSpace (floor plans of your home)", False),
}
CHANGES = {
    "network": "rename devices, change Wi-Fi and firewall rules, and restart equipment",
    "protect": "change camera settings and alarms",
    "access": "add or remove PINs and cards, and change who may use which door",
    "drive": "change which computers can reach your files",
    "innerspace": "edit your floor plans",
}


# A console locks out someone who keeps guessing, so setup stops well before that.
TRIES = 3


class SetupStopped(Exception):
    """Setup cannot go on now. What was saved before is untouched."""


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


def _handle(console: Console, taken: set[str]) -> str:
    """A short name for a console: its own name where that works, and never one in use."""
    plain = re.sub(r"[^a-z0-9]+", "-", console.name.lower()).strip("-")[:28].strip("-")
    if not re.fullmatch(r"[a-z][a-z0-9-]*", plain) or plain in ("all", "any", "default", "none"):
        plain = "home"
    handle, number = plain, 2
    while handle in taken:
        handle, number = f"{plain}-{number}", number + 1
    return handle


def _login(prefix: str, item: SignedIn) -> dict[str, str]:
    return {
        f"{prefix}HOST": item.console.host,
        f"{prefix}PORT": str(item.console.port),
        f"{prefix}USERNAME": item.username,
        f"{prefix}PASSWORD": item.password,
        f"{prefix}SSL_FINGERPRINT": item.console.fingerprint,
        f"{prefix}CONSOLE_IDENTITY": item.console.identity,
    }


def _products(choices: list[Choice]) -> dict[str, dict]:
    products = {}
    for choice in choices:
        main, *others = choice.on
        prefix = home.PRODUCTS[choice.name].prefix
        products[choice.name] = {
            "changes": choice.changes,
            "doors": choice.doors,
            "login": {**_login(prefix, main), f"{prefix}CONSOLE_NAME": main.handle},
            "consoles": {other.handle: _login("UNIFI_", other) for other in others},
        }
    return products


@dataclass
class Setup:
    terminal: Terminal
    config_dir: Path = home.CONFIG_DIR
    status: Callable[[], dict | None] = lambda: None
    look_at: Callable[[str], Awaitable[Console]] = consoles.look_at
    sign_in: Callable[[Console, str, str], Awaitable[list[str]]] = consoles.sign_in
    link: Callable[[str, str, str], Awaitable[dict[str, str]]] = relay_link.link
    pause: float = 2
    refusals: dict[str, int] = field(default_factory=dict)

    async def run(self) -> int:
        self.terminal.say("Let's connect your UniFi home to your bots.\n")
        try:
            data = self._saved()
            code = self._relay_choice(data)
            products = data.get("products")
            if products and not self.terminal.yes("\nSet up your consoles and logins again?", False):
                for name, options in products.items():
                    choice = self._what_bots_may_do(Choice(name, [], options["changes"], options["doors"]))
                    options.update(changes=choice.changes, doors=choice.doors)
            else:
                products = _products(await self._choose())
        except SetupStopped as stopped:
            self.terminal.say(f"{stopped}\nNothing was changed.")
            return 1
        # A code cuts off the device it replaces, so it is used only now that the rest is ready to save.
        relay = code if "location_name" in code else await self._use(code)
        saved = {"id": uuid.uuid4().hex, "relay": relay, "products": products}
        home.parse(saved)
        home.write_private(self.config_dir / home.HOME_FILE, saved)
        (self.config_dir / home.LINK_FILE).unlink(missing_ok=True)
        return await self._wait_until_connected(saved["id"])

    def _saved(self) -> dict:
        """The settings in use, when they are whole."""
        try:
            data = home.read_json(self.config_dir / home.HOME_FILE)
            home.parse(data)
            return data
        except home.SettingsError:
            return {}

    # -- 1. the relay ---------------------------------------------------------

    def _relay_choice(self, data: dict) -> dict[str, str]:
        """The link to keep, or the relay and code to use once everything else is answered."""
        ui = self.terminal
        try:
            unfinished = home.read_json(self.config_dir / home.LINK_FILE)
            if relay_link.is_attempt(unfinished):
                ui.say("Carrying on with the home code you gave before.")
            else:
                name = home.relay_from(unfinished).location_name
                ui.say(f'Carrying on: this device is linked to your relay as "{plain(name)}".')
            return unfinished
        except home.SettingsError:
            pass
        if data:
            name = data["relay"]["location_name"]
            refused = (self.status() or {}).get("state") == "refused"
            if not ui.yes(f'This device is linked to your relay as "{plain(name)}". Link it again?', refused):
                return data["relay"]
        ui.say("On your computer, run:  npx unifi-mcp-worker connect")
        ui.say("It shows a home code. Paste the whole line it gives you.\n")
        return self._ask_code()

    def _ask_code(self) -> dict[str, str]:
        while True:
            try:
                relay, code = relay_link.parse_home_code(self.terminal.ask("Home code"))
                relay = relay or relay_link.parse_relay(self.terminal.ask("Your relay's address"))
                return {"url": relay, "code": code, "token": relay_link.new_token()}
            except LinkProblem as problem:
                self.terminal.say(f"{problem}\n")

    async def _use(self, attempt: dict[str, str]) -> dict[str, str]:
        waiting = self.config_dir / home.LINK_FILE
        while True:
            # Saved first: if the answer is lost, or this stops, the same code and token work again.
            home.write_private(waiting, attempt)
            try:
                made = await self.link(attempt["url"], attempt["code"], attempt["token"])
                break
            except CodeRefused as problem:
                waiting.unlink(missing_ok=True)
                self.terminal.say(f"\n{problem}\n")
                attempt = self._ask_code()
            except LinkProblem as problem:
                self.terminal.say(f"\n{problem}\n")
                if not self.terminal.yes("Try the same code again? (No asks for another one)", True):
                    attempt = self._ask_code()
        home.write_private(waiting, made)
        self.terminal.say(f'\nLinked. Your relay knows this home as "{plain(made["location_name"])}".')
        return made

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
            while not (choices := self._choose_applications(signed_in)):
                ui.say("\nBots need at least one app to look at.")
                if not ui.yes("Choose from the list again? (No adds another console)", True):
                    break
            if choices:
                break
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
        while True:
            username = ui.ask("\nUsername", before[-1].username if before else "")
            password = ui.secret("Password")
            if not username or not password:
                ui.say("Both are needed.")
                continue
            if not (username + password).isprintable():
                ui.say("That has a character this container cannot save. Choose another one in UniFi.")
                continue
            try:
                applications = await self.sign_in(console, username, password)
            except SignInPaused as problem:
                raise SetupStopped(str(problem)) from None
            except SignInRefused as problem:
                ui.say(str(problem))
                # Counted for the console, so typing its address again does not start over.
                self.refusals[console.identity] = self.refusals.get(console.identity, 0) + 1
                if self.refusals[console.identity] >= TRIES:
                    raise SetupStopped(
                        "That was the third time. To keep the console from locking you out, check the login in "
                        "UniFi, wait 15 minutes, then run setup again."
                    ) from None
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
        ui.say(f"\n{title}: bots can look. They can also {CHANGES[choice.name]}, if you allow it.")
        choice.changes = ui.yes(f"Allow changes in {title}?", choice.changes)
        if choice.name == "access" and choice.changes:
            ui.say("Unlocking a door lets someone into your home. A bot can be tricked by text it reads,")
            ui.say("such as a visitor's name. Allow this only if you accept that.")
            choice.doors = ui.yes("Also allow locking and unlocking doors?", choice.doors)
        else:
            choice.doors = False
        if choice.name == "access":
            ui.say("Visitor passes need an Access API key, which setup does not ask for yet.")
        return choice

    # -- 4. the result --------------------------------------------------------

    async def _wait_until_connected(self, saved_id: str) -> int:
        ui = self.terminal
        ui.say("\nSaved. Starting...")
        status = None
        for tries in range(45):
            await asyncio.sleep(self.pause)
            status = self.status()
            if status is None and tries >= 2:
                break
            # Until it names this save, it is still about the settings before it.
            if status and status["settings"] == saved_id and status["state"] in ("connected", "refused", "error"):
                break
        if status is None:
            ui.say("The container is not running yet. Start it, then check with: docker exec unifi-mcp status")
            return 0
        if status["settings"] == saved_id and status["state"] == "connected":
            ui.say("Connected. Go back to your computer to add your bot.")
            return 0
        waiting = status["settings"] != saved_id
        ui.say(f"Not connected yet: {'still starting' if waiting else status['detail'] or status['state']}.")
        ui.say("Check again with: docker exec unifi-mcp status")
        return 1
