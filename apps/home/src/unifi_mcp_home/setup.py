"""The guided setup: link this home, sign in to its consoles, choose what bots may do."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_home import console as consoles
from unifi_mcp_home import relay_link
from unifi_mcp_home import settings as home
from unifi_mcp_home.answers import TITLES, Answers, App, Place, keys_not_used, read, write
from unifi_mcp_home.api_keys import KeyQuestions
from unifi_mcp_home.console import (
    Console,
    ConsoleProblem,
    SignInPaused,
    SignInRefused,
)
from unifi_mcp_home.relay_link import CodeRefused, LinkProblem
from unifi_mcp_home.terminal import Terminal, two_lines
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


def _handle(console: Console, taken: set[str]) -> str:
    """A short name for a console: its own name where that works, and never one in use."""
    plain = re.sub(r"[^a-z0-9]+", "-", console.name.lower()).strip("-")[:28].strip("-")
    if not re.fullmatch(r"[a-z][a-z0-9-]*", plain) or plain in ("all", "any", "default", "none"):
        plain = "home"
    handle, number = plain, 2
    while handle in taken:
        handle, number = f"{plain}-{number}", number + 1
    return handle


def _what_they_get(app: App) -> str:
    key = home.key_words([place.has_key for place in app.chosen])
    where = " and ".join(place.handle or "your console" for place in app.chosen)
    return f"{app.title} on {where}: {home.allowed(app.name, changes=app.changes, doors=app.doors, key=key)}"


@dataclass(frozen=True)
class SignedIn:
    console: Console
    username: str
    handle: str


@dataclass
class Setup:
    terminal: Terminal
    config_dir: Path = home.CONFIG_DIR
    status: Callable[[], dict | None] = lambda: None
    look_at: Callable[[str], Awaitable[Console]] = consoles.look_at
    sign_in: Callable[[Console, str, str], Awaitable[list[str]]] = consoles.sign_in
    check_key: Callable[[Console, str, str, str], Awaitable[str]] = consoles.check_key
    link: Callable[[str, str, str], Awaitable[dict[str, str]]] = relay_link.link
    pause: float = 2
    refusals: dict[str, int] = field(default_factory=dict)
    signed_in: list[SignedIn] = field(default_factory=list)

    async def run(self) -> int:
        self.terminal.say("Let's connect your UniFi home to your bots.\n")
        try:
            data = self._saved()
            code = self._relay_choice(data)
            products = await self._what_and_how(data.get("products", {}))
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
        ui.say("It shows one line that holds your relay's address and a one-time home code.\n")
        return self._ask_code()

    def _ask_code(self) -> dict[str, str]:
        while True:
            try:
                relay, code = relay_link.parse_home_code(self.terminal.ask("Home code (paste the whole line)"))
                relay = relay or relay_link.parse_relay(self.terminal.ask("Your relay's address"))
                self.terminal.say(
                    f"Your relay is {relay.removeprefix('https://')}. The code is used after your last answer."
                )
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

    async def _what_and_how(self, products: dict[str, dict]) -> dict[str, dict]:
        """Which apps, on which consoles, and what bots may do there, once the person agrees with the whole."""
        ui, saved, answers = self.terminal, read(products), read(products)
        keys = KeyQuestions(ui, self.check_key)
        if not saved or ui.yes("\nSet up your consoles and logins again? (No keeps them)", False):
            answers = {name: App(name, used=suggested) for name, (_, suggested) in APPLICATIONS.items()}
            await self._sign_in_to_consoles(answers, saved)
        while True:
            if self.signed_in:
                await self._choose(answers, saved)
            chosen = [app for app in answers.values() if app.chosen]
            for app in chosen:
                self._what_bots_may_do(app)
                for place in app.chosen:
                    await keys.ask(app, place)
            ui.say("\nThis is what your bots will get:")
            for app in chosen:
                ui.say(f"  {_what_they_get(app)}")
            for name, handle in keys_not_used(saved, answers):
                ui.say(f"  Your saved {TITLES[name]} API key{f' for {handle}' if handle else ''} will be removed.")
            if ui.yes("Is that right? (No asks again)", True):
                return write(answers)

    async def _sign_in_to_consoles(self, answers: Answers, saved: Answers) -> None:
        ui = self.terminal
        if not self.signed_in:
            ui.say("\nNow your UniFi console: the gateway, recorder or NAS that runs your UniFi apps.")
            ui.say("Use a local account made just for this, not your own Ubiquiti account.")
            ui.say("In UniFi: Settings > Admins & Users > Create New, then Restrict to Local Access Only.")
            ui.say("If your bots will only look, give it the View Only role.")
        while True:
            await self._one_console(answers, saved)
            if not ui.yes("\nDo you have another console, such as a separate recorder or NAS?", False):
                return

    async def _choose(self, answers: Answers, saved: Answers) -> None:
        """Which apps bots see, and on which consoles."""
        ui = self.terminal
        while True:
            ui.say("\nWhat should your bots see?")
            for app in answers.values():
                if not app.places:
                    continue
                app.used = ui.yes(f"  {APPLICATIONS[app.name][0]}", app.used)
                if app.used and len(app.places) > 1:
                    for place in app.places:
                        place.used = ui.yes(f"    on {place.label}", place.used)
            if any(app.chosen for app in answers.values()):
                return
            ui.say("\nBots need at least one app to look at.")
            if not ui.yes("Choose from the list again? (No adds another console)", True):
                await self._sign_in_to_consoles(answers, saved)

    async def _one_console(self, answers: Answers, saved: Answers) -> None:
        """Sign in to one more console, and add it to every app it runs."""
        ui = self.terminal
        while True:
            try:
                console = await self.look_at(ui.ask("\nThe console's address, such as 192.168.1.1"))
            except ConsoleProblem as problem:
                ui.say(str(problem))
                continue
            if any(item.console.identity == console.identity for item in self.signed_in):
                ui.say("You already added that console.")
                return
            ui.say(f"\nFound {console.label}{f' ({console.model})' if console.name and console.model else ''}")
            ui.say(f"  Identity:     {console.identity.partition(':')[2]}")
            ui.say(f"  Certificate:  {two_lines(console.fingerprint)}")
            ui.say("From now on this container talks only to a console with this identity and certificate.")
            if not ui.yes("Is this your console?", True):
                continue
            if (signed := await self._sign_in(console)) is None:
                continue
            username, password, applications = signed
            handle = _handle(console, {item.handle for item in self.signed_in})
            self.signed_in.append(SignedIn(console, username, handle))
            login = {
                "HOST": console.host,
                "PORT": str(console.port),
                "USERNAME": username,
                "PASSWORD": password,
                "SSL_FINGERPRINT": console.fingerprint,
                "CONSOLE_IDENTITY": console.identity,
            }
            for name in applications:
                place = Place(handle, dict(login), label=console.label)
                # A key belongs to one console, whatever its address or name is now.
                for old in saved[name].places if name in saved else []:
                    if old.key and old.login.get("CONSOLE_IDENTITY") == console.identity:
                        place.key, place.key_port = old.key, old.key_port
                answers[name].places.append(place)
            return

    async def _sign_in(self, console: Console) -> tuple[str, str, list[str]] | None:
        ui = self.terminal
        while True:
            username = ui.ask("\nUsername", self.signed_in[-1].username if self.signed_in else "")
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
                ui.say("Signed in. It runs " + ", ".join(TITLES[name] for name in known) + ".")
                return username, password, known
            ui.say("Signed in, but the console did not say which apps it runs.")
            return username, password, [
                name for name, (what, _) in APPLICATIONS.items() if ui.yes(f"Does it run {what}?", False)
            ]  # fmt: skip

    # -- 3. what bots may do --------------------------------------------------

    def _what_bots_may_do(self, app: App) -> None:
        ui, title = self.terminal, app.title
        ui.say(f"\n{title}: bots can look. They can also {CHANGES[app.name]}, if you allow it.")
        app.changes = ui.yes(f"Allow changes in {title}?", app.changes)
        if app.name == "access" and app.changes:
            ui.say("Unlocking a door lets someone into your home. A bot can be tricked by text it reads,")
            ui.say("such as a visitor's name. Allow this only if you accept that.")
            app.doors = ui.yes("Also allow locking and unlocking doors?", app.doors)
        else:
            app.doors = False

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
