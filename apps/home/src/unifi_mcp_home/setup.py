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
from unifi_mcp_home.console import (
    Console,
    ConsoleProblem,
    KeyRefused,
    PortNotTrusted,
    SignInPaused,
    SignInRefused,
)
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


@dataclass(frozen=True)
class Key:
    """What an optional API key adds for bots that look, for bots that change things, and where to make one."""

    looks: str
    changes: str
    where: str


KEYS = {
    "network": Key(
        "app names in traffic reports and the order of firewall rules",
        "changing firewall zones",
        "In UniFi Network, as an administrator: Settings > Control Plane > Integrations.",
    ),
    "protect": Key(
        "full-quality camera snapshots",
        "more sensor, viewer, light and chime settings, and alarms that start a webhook",
        "In UniFi Protect, as an administrator: Settings > Control Plane > Integrations.",
    ),
    "access": Key(
        "visitors and live door events",
        "making visitor passes",
        "In UniFi Access, as an administrator: Settings > General > API Token.\n"
        "A key from the console's own Integrations page does not work for Access.",
    ),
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


def _logins(name: str, options: dict) -> list[tuple[str, str, dict[str, str]]]:
    """Each console an app is used on, its main one first: its name, the start of its settings, and the settings."""
    prefix = home.PRODUCTS[name].prefix
    main = options["login"]
    others = [(handle, "UNIFI_", login) for handle, login in options.get("consoles", {}).items()]
    return [(main.get(f"{prefix}CONSOLE_NAME", "your console"), prefix, main), *others]


# What an API key adds to a console's settings.
KEY_SETTINGS = ("API_KEY", "API_SSL_FINGERPRINT")


def _keys_in(products: dict[str, dict]) -> dict[tuple[str, str], dict[str, str]]:
    """The API keys in *products*, by app and by the identity of their console."""
    return {
        (name, login.get(f"{prefix}CONSOLE_IDENTITY", "")): {
            part: login[prefix + part] for part in KEY_SETTINGS if prefix + part in login
        }
        for name, options in products.items()
        for _, prefix, login in _logins(name, options)
        if f"{prefix}API_KEY" in login
    }


def _products(chosen: dict[str, list[SignedIn]], before: dict[str, dict]) -> dict[str, dict]:
    """The settings for *chosen*, with the answers given *before*. API keys are asked about after this."""
    products = {}
    for name, (main, *others) in chosen.items():
        prefix, answers = home.PRODUCTS[name].prefix, before.get(name, {})
        products[name] = {
            "changes": answers.get("changes", False),
            "doors": answers.get("doors", False),
            "login": {**_login(prefix, main), f"{prefix}CONSOLE_NAME": main.handle},
            "consoles": {other.handle: _login("UNIFI_", other) for other in others},
        }
    return products


def _consoles_of(products: dict[str, dict]) -> set[tuple[str, str]]:
    return {
        (name, login.get(f"{prefix}CONSOLE_IDENTITY", ""))
        for name, options in products.items()
        for _, prefix, login in _logins(name, options)
    }


def _two_lines(fingerprint: str) -> str:
    return f"{fingerprint[:32]}\n                {fingerprint[32:]}"


def _title(name: str) -> str:
    return APPLICATIONS[name][0].partition(" (")[0]


def _what_they_get(name: str, options: dict) -> str:
    logins = _logins(name, options)
    key = home.key_words([f"{prefix}API_KEY" in login for _, prefix, login in logins])
    may = home.allowed(name, changes=options["changes"], doors=options["doors"], key=key)
    return f"{_title(name)} on {' and '.join(handle for handle, *_ in logins)}: {may}"


def _console(handle: str, prefix: str, login: dict[str, str]) -> Console | None:
    """The console a saved login belongs to, when it says which one that is."""
    host, port, fingerprint, identity = (
        login.get(prefix + part) for part in ("HOST", "PORT", "SSL_FINGERPRINT", "CONSOLE_IDENTITY")
    )
    if not host or not fingerprint or not identity or not (port or "443").isdecimal():
        return None
    return Console(host, int(port or 443), fingerprint, identity, handle, "")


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
    # The API keys saved before or given now, by app and console identity, and which of them the last answer left out.
    # Kept for the whole run, so answering again never costs a key.
    keys: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict, repr=False)
    left_out: set[tuple[str, str]] = field(default_factory=set)
    # Certificates agreed to in this run for the port where Access takes keys, by console identity.
    agreed: dict[str, str] = field(default_factory=dict)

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

    async def _what_and_how(self, saved: dict[str, dict]) -> dict[str, dict]:
        """Which apps, on which consoles, and what bots may do there, once the person agrees with the whole."""
        ui, signed_in = self.terminal, []
        if not saved or ui.yes("\nSet up your consoles and logins again? (No keeps them)", False):
            await self._sign_in_to_consoles(signed_in)
        products, self.keys = {} if signed_in else saved, _keys_in(saved)
        while True:
            if signed_in:
                products = _products(await self._choose(signed_in, products), products)
            for name, options in products.items():
                self._what_bots_may_do(name, options)
                await self._api_keys(name, options, again=bool(signed_in))
            for name in sorted({name for name, _ in self.keys.keys() - _consoles_of(products)}):
                ui.say(
                    f"\nA saved {_title(name)} API key is left out: you did not choose {_title(name)} on its console."
                )
            ui.say("\nThis is what your bots will get:")
            for name, options in products.items():
                ui.say(f"  {_what_they_get(name, options)}")
            if ui.yes("Is that right? (No asks again)", True):
                return products

    async def _sign_in_to_consoles(self, signed_in: list[SignedIn]) -> None:
        ui = self.terminal
        if not signed_in:
            ui.say("\nNow your UniFi console: the gateway, recorder or NAS that runs your UniFi apps.")
            ui.say("Use a local account made just for this, not your own Ubiquiti account.")
            ui.say("In UniFi: Settings > Admins & Users > Create New, then Restrict to Local Access Only.")
            ui.say("If your bots will only look, give it the View Only role.")
        while True:
            signed_in.append(await self._one_console({item.handle for item in signed_in}, signed_in))
            if not ui.yes("\nDo you have another console, such as a separate recorder or NAS?", False):
                return

    async def _choose(self, signed_in: list[SignedIn], before: dict[str, dict]) -> dict[str, list[SignedIn]]:
        ui = self.terminal
        while not (chosen := self._choose_applications(signed_in, before)):
            ui.say("\nBots need at least one app to look at.")
            if not ui.yes("Choose from the list again? (No adds another console)", True):
                await self._sign_in_to_consoles(signed_in)
        return chosen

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
            ui.say(f"  Certificate:  {_two_lines(console.fingerprint)}")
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

    def _choose_applications(self, signed_in: list[SignedIn], before: dict[str, dict]) -> dict[str, list[SignedIn]]:
        ui, chosen = self.terminal, {}
        ui.say("\nWhat should your bots see?")
        for name, (what, suggested) in APPLICATIONS.items():
            on = [item for item in signed_in if name in item.applications]
            if not on or not ui.yes(f"  {what}", name in before if before else suggested):
                continue
            if len(on) > 1:
                used = (
                    _consoles_of({name: before[name]}) if name in before else {(name, i.console.identity) for i in on}
                )
                on = [i for i in on if ui.yes(f"    on {i.console.label}", (name, i.console.identity) in used)]
            if on:
                chosen[name] = on
        return chosen

    # -- 3. what bots may do --------------------------------------------------

    def _what_bots_may_do(self, name: str, options: dict) -> None:
        ui = self.terminal
        ui.say(f"\n{_title(name)}: bots can look. They can also {CHANGES[name]}, if you allow it.")
        options["changes"] = ui.yes(f"Allow changes in {_title(name)}?", options["changes"])
        doors = False
        if name == "access" and options["changes"]:
            ui.say("Unlocking a door lets someone into your home. A bot can be tricked by text it reads,")
            ui.say("such as a visitor's name. Allow this only if you accept that.")
            doors = ui.yes("Also allow locking and unlocking doors?", options["doors"])
        options["doors"] = doors

    async def _api_keys(self, name: str, options: dict, *, again: bool) -> None:
        """Offer an API key for each console the app is used on. A kept one is tried *again* if its login was."""
        if name not in KEYS:
            return
        logins = _logins(name, options)
        for handle, prefix, login in logins:
            console = _console(handle, prefix, login)
            if console is None or not console.runs_unifi_os:
                continue
            what, own = (
                f"{_title(name)} API key" + (f" for {handle}" if len(logins) > 1 else ""),
                (name, console.identity),
            )
            for part in KEY_SETTINGS:
                login.pop(prefix + part, None)
            key, known = {}, self.keys.get(own)
            if known and self.terminal.yes(f"Keep your {what}?", own not in self.left_out):
                key = await self._try_until_settled(name, console, known["API_KEY"], known) if again else known
            key = key or await self._new_key(name, options, what, console, known or {})
            self.left_out.discard(own)
            if key:
                self.keys[own] = key
                login.update({prefix + part: value for part, value in key.items()})
                if options["doors"]:
                    self.terminal.say(
                        "Setup cannot try unlocking without opening a door. If a bot is refused, let the key"
                    )
                    self.terminal.say("unlock doors in Access: with a key, the login is no longer used for that.")
            else:
                self.left_out.add(own)
                if known:
                    self.terminal.say(f"Your saved {what} is left out.")

    async def _new_key(self, name: str, options: dict, what: str, console: Console, known: dict[str, str]) -> dict:
        """A key the person types, once it works, or nothing."""
        ui, about = self.terminal, KEYS[name]
        adds = f"It adds {about.looks}" + (f", and {about.changes}" if options["changes"] else "")
        ui.say(f"An API key is optional. {adds}.")
        if not ui.yes(f"Add {'an' if name == 'access' else 'a'} {what}?", False):
            return {}
        ui.say(about.where)
        if name == "access":
            more = (", edit visitors" if options["changes"] else "") + (", unlock doors" if options["doors"] else "")
            ui.say(f"Allow it to view doors, devices and visitors{more}. Bots use it in place of the login for those.")
        ui.say("A View Only login does not limit a key. Your answers here do.")
        while key := ui.secret(what).strip():
            # Anything else could not be sent as it is, or read back the same.
            if not re.fullmatch(r"[\x21\x23-\x26\x28-\x7e]+", key):
                ui.say("That does not look like an API key. Paste only the key.")
            elif works := await self._try_until_settled(name, console, key, known):
                return works
            ui.say("Try another one, or press Enter to go on without a key.")
        return {}

    async def _try_until_settled(self, name: str, console: Console, key: str, known: dict[str, str]) -> dict[str, str]:
        """The settings for *key* if it works, or nothing. *known* is what was saved for this console before."""
        ui, trusted = self.terminal, self.agreed.get(console.identity) or known.get("API_SSL_FINGERPRINT", "")
        while True:
            try:
                certificate = await self.check_key(console, name, key, trusted)
            except KeyRefused as problem:
                ui.say(str(problem))
                return {}
            except PortNotTrusted as port:
                ui.say(f"\nAccess takes its keys on a port of its own, {consoles.ACCESS_API_PORT}, which shows this:")
                ui.say(f"  Certificate:  {_two_lines(port.certificate)}")
                if trusted:
                    ui.say(
                        "That is not the one it showed before. It is expected if you updated or replaced the console."
                    )
                    ui.say("If you did not, find out why first. Your key has not been sent.")
                else:
                    ui.say("From now on this container sends your key only to a port with this certificate.")
                if not ui.yes("Trust it?", not trusted):
                    return self._as_it_was(key, known)
                trusted = self.agreed[console.identity] = port.certificate
            except ConsoleProblem as problem:
                ui.say(str(problem))
                if ui.yes("Try the same key again?", True):
                    continue
                return self._as_it_was(key, known)
            else:
                ui.say("The key works.")
                return {"API_KEY": key, **({"API_SSL_FINGERPRINT": certificate} if certificate else {})}

    def _as_it_was(self, key: str, known: dict[str, str]) -> dict[str, str]:
        """A saved key stays, bound to the certificate it was saved with. One just typed was never shown to work."""
        if key != known.get("API_KEY"):
            return {}
        self.terminal.say("Your saved key stays as it was.")
        return known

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
