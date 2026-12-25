"""The questions about API keys, which UniFi asks for on top of a login for a few things."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from unifi_mcp_home.answers import App, Place
from unifi_mcp_home.console import Console, ConsoleProblem, KeyRefused, PortNotTrusted
from unifi_mcp_home.terminal import Terminal, two_lines


@dataclass(frozen=True)
class Key:
    """What an optional API key adds for bots that look, for bots allowed more, and where to make one."""

    looks: str
    # What else it adds at each level that gets something from it.
    more: dict[str, str]
    where: str


KEYS = {
    "network": Key(
        "app names in traffic reports and the order of firewall rules",
        {
            "change": "adding and renaming firewall zones",
            "disrupt": "adding, renaming and deleting firewall zones",
        },
        "In UniFi Network, as an administrator: Settings > Control Plane > Integrations.",
    ),
    "protect": Key(
        "full-quality camera snapshots",
        {
            "change": "more viewer, light and chime settings",
            "disrupt": "more camera, sensor, viewer, light and chime settings, and alarms that start a webhook",
        },
        "In UniFi Protect, as an administrator: Settings > Control Plane > Integrations.",
    ),
    "access": Key(
        "visitors and live door events",
        {"disrupt": "making visitor passes"},
        "In UniFi Access, as an administrator: Settings > General > API Token.\n"
        "A key from the console's own Integrations page does not work for Access.",
    ),
}


def takes_key(app: App, place: Place) -> bool:
    """Whether a key can be added here. A login of only a key, or one that does not say which console it is for,
    was not made by this container: it is left as it is."""
    console = place.console
    return bool(app.name in KEYS and console and console.runs_unifi_os and place.login.get("PASSWORD"))


def looks_like_key(text: str) -> bool:
    """Anything else could not be sent as it is, or read back the same."""
    return re.fullmatch(r"[\x21\x23-\x26\x28-\x7e]+", text) is not None


def what_it_adds(app: App) -> str:
    about = KEYS[app.name]
    return about.looks + (f", and {about.more[app.limit]}" if app.limit in about.more else "")


def what_it_must_allow(app: App) -> list[str]:
    """An Access key has permissions of its own, and its server uses it in place of the login."""
    if app.name != "access":
        return []
    edits = app.limit in KEYS[app.name].more
    more = (", edit visitors" if edits else "") + (", unlock doors" if app.doors else "")
    said = [
        f"The key must be allowed to view doors, devices and visitors{more}.",
        "With a key, bots no longer use the login for those.",
    ]
    if edits:
        said.append("Only viewing is tried here. If a bot is refused a change, check what the key allows.")
    return said


@dataclass
class KeyQuestions:
    """Asks about one app on one console at a time, and changes nothing but that place's answers."""

    terminal: Terminal
    # Tries a key: the console, the app, the key and the certificate trusted on the port that takes it.
    check_key: Callable[[Console, str, str, str], Awaitable[str]]

    async def ask(self, app: App, place: Place) -> None:
        """Offer an API key for one app on one console. A kept key and a new one take the same path."""
        ui = self.terminal
        if not takes_key(app, place):
            return
        what = f"{app.title} API key" + (f" for {place.handle}" if len(app.chosen) > 1 else "")
        if place.key:
            place.use_key = ui.yes(f"Keep your {what}?", place.use_key)
        if place.has_key:
            self._say_what_it_must_allow(app)
            works = await self._works(app, place, place.key)
            # Only a clear no from the console sets a saved key aside.
            place.use_key = works is not False
            if works is None:
                ui.say("Your saved key stays in use.")
        if not place.has_key:
            await self._new_key(app, place, what)

    async def _new_key(self, app: App, place: Place, what: str) -> None:
        ui = self.terminal
        ui.say(f"An API key is optional. It adds {what_it_adds(app)}.")
        if not ui.yes(f"Add {'an' if app.name == 'access' else 'a'} {what}?", False):
            return
        ui.say(KEYS[app.name].where)
        self._say_what_it_must_allow(app)
        ui.say("A View Only login does not limit a key. Your answers here do.")
        while key := ui.secret(what).strip():
            if not looks_like_key(key):
                ui.say("That does not look like an API key. Paste only the key.")
            elif await self._works(app, place, key):
                place.key, place.use_key = key, True
                return
            ui.say("Try another one, or press Enter to go on without a key.")

    def _say_what_it_must_allow(self, app: App) -> None:
        for line in what_it_must_allow(app):
            self.terminal.say(line)

    async def _works(self, app: App, place: Place, key: str) -> bool | None:
        """Whether the console takes *key*, or None when it could not be tried."""
        ui, console = self.terminal, place.console
        while True:
            # Until another one is agreed to, only the console's own certificate is trusted there too.
            trusted = place.key_certificate or console.fingerprint
            try:
                place.key_certificate = await self.check_key(console, app.name, key, trusted)
            except KeyRefused as problem:
                ui.say(str(problem))
                return False
            except PortNotTrusted as port:
                if not self._trusts(console.access_port, port.certificate, place.key_certificate):
                    return None
                place.key_certificate = port.certificate
            except ConsoleProblem as problem:
                ui.say(str(problem))
                if not ui.yes("Try the same key again?", True):
                    return None
            else:
                ui.say("The key works.")
                return True

    def _trusts(self, number: int, certificate: str, before: str) -> bool:
        ui = self.terminal
        ui.say(f"\nAccess takes its keys on a port of its own, {number}, which shows this:")
        ui.say(f"  Certificate:  {two_lines(certificate)}")
        if before:
            ui.say("That is not the one it showed before. It is expected if you updated or replaced the console.")
            ui.say("If you did not, find out why first. Your key has not been sent.")
        else:
            ui.say("From now on this container sends your key only to a port with this certificate.")
        return ui.yes("Trust it?", not before)
