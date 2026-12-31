"""Everything a signed-in person can do on the page, each as a named operation: typed JSON in, JSON out.

Nothing here knows how a request arrived. A password or key goes in and never comes out, in an answer, an error
or the log. A change names the settings it started from, and is saved only if those are still the ones in use.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import segno

from unifi_mcp_home import api_keys, connections, linking, relay_link
from unifi_mcp_home import apps as about
from unifi_mcp_home import console as consoles
from unifi_mcp_home import settings as home
from unifi_mcp_home.answers import (
    TITLES,
    Answers,
    App,
    Place,
    moved,
    place_on,
    put_console,
    read,
    removed,
    take_out,
    write,
)
from unifi_mcp_home.console import Console, ConsoleProblem, PortNotTrusted
from unifi_mcp_home.logins import WAIT, Logins
from unifi_mcp_home.page import devices
from unifi_mcp_home.page.sessions import Session
from unifi_mcp_home.relay_link import LinkProblem
from unifi_mcp_home.web import plain

if TYPE_CHECKING:
    from unifi_mcp_home.page.away import AwayLink

logger = logging.getLogger("unifi-mcp-home")
LONGEST_TEXT = 1000
# What the settings are called before there are any.
NOTHING_YET = ""
# How long a pairing code works, and between two tries to end the codes when the relay does not answer.
CODE_LASTS = 600
TRY_AGAIN = 5


class Problem(Exception):
    """Something the person can act on. Never holds a password or key."""


class Outdated(Problem):
    """The settings changed since the page read them, so it has to read them again."""


class BadRequest(Exception):
    """Not something the page sends."""


@dataclass(frozen=True)
class _Draft:
    """A console being added or signed in to again."""

    id: str
    console: Console
    username: str = ""
    password: str = field(default="", repr=False)
    # What may be chosen, once the login worked.
    applications: tuple[str, ...] = ()


def _operation(passive: bool = False, **takes: type) -> Callable:
    """Mark a method as an operation, with exactly the input it takes."""

    def mark(method: Callable) -> Callable:
        method.takes, method.passive = takes, passive
        return method

    return mark


@dataclass
class Operations:
    config_dir: Path = home.CONFIG_DIR
    status: Callable[[], dict | None] = lambda: None
    look_at: Callable[[str], Awaitable[Console]] = consoles.look_at
    sign_in: Callable[[Console, str, str], Awaitable[list[str]]] = consoles.sign_in
    check_key: Callable[[Console, str, str, str], Awaitable[str]] = consoles.check_key
    link: linking.Link = relay_link.link
    ask_relay: Callable[[dict, dict], Awaitable[dict]] = connections.ask
    away: AwayLink | None = None

    def __post_init__(self) -> None:
        self._logins = Logins(self.sign_in, self.config_dir)
        # Codes are made and ended one at a time, so that none is made while they are being ended.
        self._codes, self._ending, self._times_ended = asyncio.Lock(), set(), 0
        self._named = {
            name: method
            for name in dir(type(self))
            if hasattr(method := getattr(self, name), "takes") and not name.startswith("_")
        }

    def is_passive(self, name: str) -> bool:
        """Whether the page asks this by itself, so it does not count as the person still being there."""
        return name in self._named and self._named[name].passive

    async def call(self, session: Session, name: str, given: dict) -> dict:
        method = self._named.get(name)
        if method is None:
            raise BadRequest("There is no such operation.")
        if set(given) != set(method.takes) or not all(type(given[key]) is kind for key, kind in method.takes.items()):
            raise BadRequest(f"{name} takes {', '.join(method.takes) or 'nothing'}.")
        for text in given.values():
            if isinstance(text, str) and (len(text) > LONGEST_TEXT or not text.isprintable()):
                raise Problem("That is too long, or has a character this container cannot save.")
        try:
            return await method(session, **given)
        except home.SavedElsewhere as problem:
            raise Outdated(str(problem)) from None
        except (ConsoleProblem, LinkProblem, home.SettingsError) as problem:
            raise Problem(str(problem)) from None

    # -- reading --------------------------------------------------------------

    @_operation(passive=True)
    async def status_now(self, _session: Session) -> dict:
        """What the servers are doing, and which settings the file holds now."""
        status = self.status()
        try:
            saved = (await self._saved())["id"]
        except home.SettingsError:
            saved = None
        away = {"away": await asyncio.to_thread(self._away)}
        if status is None:
            return {"base": saved, "running": None, "state": "stopped", "detail": "the container is stopping", **away}
        running = status["settings"] or NOTHING_YET
        return {"base": saved, "running": running, "state": status["state"], "detail": status["detail"], **away}

    @_operation(passive=True)
    async def settings(self, _session: Session) -> dict:
        """Everything the page shows."""
        data = await self._saved()
        answers, relay = read(data), data.get("relay")
        return {
            "base": data["id"],
            "relay": {
                "location": plain(relay["location_name"]),
                "address": plain(relay["url"].removeprefix("https://")),
            }
            if relay
            else None,
            # A home code whose answer was lost, or a link that was made and not saved: it can be carried on with.
            "unfinished_link": await asyncio.to_thread(linking.unfinished, self.config_dir) is not None,
            "apps": [self._app(name, answers.get(name)) for name in TITLES],
            "consoles": [self._console(answers, console_id) for console_id in _console_ids(answers)],
        }

    def _app(self, name: str, app: App | None) -> dict:
        return {
            "name": name,
            "title": TITLES[name],
            "about": about.APPLICATIONS[name][0],
            "levels": about.levels(name),
            **_allowed(app or App(name)),
            **({} if app else {"limit": None}),
            "consoles": [plain(place.handle) for place in app.places] if app else [],
        }

    def _console(self, answers: Answers, console_id: str) -> dict:
        found = [(app, place) for app in answers.values() for place in app.places if place.console_id == console_id]
        login = found[0][1].login
        return {
            "id": console_id,
            "name": plain(found[0][1].handle) or "Your console",
            "address": _address(login.get("HOST", ""), login.get("PORT", "")),
            "username": plain(login.get("USERNAME", "")),
            "certificate": login.get("SSL_FINGERPRINT", ""),
            "apps": [{"name": app.name, "title": app.title, "key": self._key(app, place)} for app, place in found],
        }

    def _key(self, app: App, place: Place) -> dict | None:
        if not api_keys.takes_key(app, place):
            return None
        return {
            "saved": bool(place.key),
            "adds": api_keys.what_it_adds(app),
            "where": api_keys.KEYS[app.name].where,
            "must_allow": api_keys.what_it_must_allow(app),
        }

    # -- what bots may do -----------------------------------------------------

    @_operation(base=str, apps=dict)
    async def set_limits(self, _session: Session, base: str, apps: dict) -> dict:
        """The most bots may do in each app named, or ``off``."""
        for name, choice in apps.items():
            if (
                name not in TITLES
                or not isinstance(choice, dict)
                or set(choice) != {"limit", "doors"}
                or not isinstance(choice["doors"], bool)
                or choice["limit"] not in ("off", *about.levels(name))
                or (choice["doors"] and (name, choice["limit"]) != ("access", "disrupt"))
            ):
                raise BadRequest("That is not something an app can be set to.")

        def change(answers: Answers) -> None:
            for name, choice in apps.items():
                if (app := answers.get(name)) is None:
                    raise Problem(f"{TITLES[name]} is not on any of your consoles.")
                app.off = choice["limit"] == "off"
                if not app.off:
                    app.limit = choice["limit"]
                app.doors = choice["doors"]

        return await self._save(base, change)

    # -- consoles -------------------------------------------------------------

    @_operation(base=str, address=str)
    async def look_at_console(self, session: Session, base: str, address: str) -> dict:
        """Who answers at an address, for the person to confirm before any password is typed."""
        answers = await self._answers(base)
        console = await self.look_at(address)
        if self._logins.paused(console):
            raise Problem(WAIT)
        session.draft = _Draft(secrets.token_hex(8), console)
        before = place_on(answers, console)
        return {
            "draft": session.draft.id,
            "label": plain(console.label),
            "model": plain(console.model),
            "address": _address(console.host, str(console.port)),
            "identity": console.identity.partition(":")[2],
            "certificate": console.fingerprint,
            "known_as": plain(before.handle) or "Your console" if before else None,
            "new_certificate": bool(before and before.login.get("SSL_FINGERPRINT") != console.fingerprint),
        }

    @_operation(base=str, draft=str, username=str, password=str)
    async def sign_in_to_console(self, session: Session, base: str, draft: str, username: str, password: str) -> dict:
        """Try the login, and say which apps can be chosen on that console."""
        answers, found = await self._answers(base), _draft(session, draft)
        if not username or not password:
            raise Problem("Both the username and the password are needed.")
        runs = await self._logins(found.console, username, password)
        listed = [name for name in TITLES if name in runs]
        here = {
            app.name: place
            for app in answers.values()
            for place in app.places
            if place.is_on(found.console.identity, found.console.address)
        }
        # An app that is updating may be missing from the console's own list, so one in use can always be kept.
        offered = [name for name in TITLES if name in listed or name in here] if listed else list(TITLES)
        session.draft = _Draft(found.id, found.console, username, password, tuple(offered))
        return {
            "listed": bool(listed),
            "apps": [
                {
                    "name": name,
                    "title": TITLES[name],
                    "about": about.APPLICATIONS[name][0],
                    "use": name in here if here else bool(listed) and about.APPLICATIONS[name][1],
                    # What bots may do in an app holds on every console, so also on this one.
                    "new_here": name not in here,
                    **_allowed(answers.get(name) or App(name)),
                    "key": bool(name in here and here[name].key),
                    "loses_key": bool(name in here and here[name].key and moved(here[name], found.console)),
                }
                for name in offered
            ],
        }

    @_operation(base=str, draft=str, apps=list)
    async def save_console(self, session: Session, base: str, draft: str, apps: list) -> dict:
        """Use the console the person just signed in to, for the apps they chose."""
        found = _draft(session, draft)
        if not all(isinstance(name, str) and name in found.applications for name in apps):
            raise BadRequest("Those apps were not offered.")
        if not apps:
            raise Problem("Choose at least one app.")
        saved = await self._save(
            base, lambda answers: put_console(answers, found.console, found.username, found.password, apps)
        )
        session.draft = None
        return saved

    @_operation(base=str, console=str)
    async def remove_console(self, _session: Session, base: str, console: str) -> dict:
        def change(answers: Answers) -> None:
            if console not in _console_ids(answers):
                raise BadRequest("There is no such console.")
            take_out(answers, console)

        return await self._save(base, change)

    # -- API keys -------------------------------------------------------------

    @_operation(base=str, console=str, app=str, key=str, trust=str)
    async def save_key(self, _session: Session, base: str, console: str, app: str, key: str, trust: str) -> dict:
        """Try a key and save it. *trust* is the certificate the person agreed to for the port that takes it."""
        chosen, place = _key_place(await self._answers(base), console, app)
        key = key.strip()
        if not api_keys.looks_like_key(key):
            raise Problem("That does not look like an API key. Paste only the key.")
        try:
            certificate = await self.check_key(
                place.console, chosen.name, key, trust or place.key_certificate or place.console.fingerprint
            )
        except PortNotTrusted as port:
            return {
                "trust": port.certificate,
                "port": place.console.access_port,
                "first": not place.key_certificate,
            }

        def change(answers: Answers) -> None:
            place = _key_place(answers, console, app)[1]
            place.key, place.key_in_vault, place.key_certificate = key, False, certificate

        return await self._save(base, change)

    @_operation(base=str, console=str, app=str)
    async def remove_key(self, _session: Session, base: str, console: str, app: str) -> dict:
        def change(answers: Answers) -> None:
            place = _key_place(answers, console, app)[1]
            place.key = place.key_certificate = ""
            place.key_in_vault = False

        return await self._save(base, change)

    # -- the relay ------------------------------------------------------------

    @_operation(base=str, code=str)
    async def link_relay(self, _session: Session, base: str, code: str) -> dict:
        """Link this home with a home code, or, without one, carry on with the link that was not finished."""
        data = await self._current(base)
        if not data.get("products"):
            raise Problem("Add your console first.")
        if code.strip():
            relay, code = relay_link.parse_home_code(code)
            if relay is None:
                raise Problem("Paste the whole line. It starts with your relay's address, and the code comes after it.")
            given = {"url": relay, "code": code}
        elif (given := await asyncio.to_thread(linking.unfinished, self.config_dir)) is None:
            raise Problem("Paste the line with your home code.")
        apps = {group: data[group] for group in home.KEPT_WHEN_LINKED if group in data}

        def save() -> dict:
            # In a thread with a loop of its own: it waits for the lock and the disk, and the page goes on meanwhile.
            return asyncio.run(linking.link_and_save(self.config_dir, base, given, apps, self.link))

        saved = await asyncio.to_thread(save)
        logger.info("This home was linked to a relay on the control page")
        if self.away:
            self.away.look_again()
        return {"base": saved["id"], "removed": []}

    # -- saving ---------------------------------------------------------------

    async def _saved(self) -> dict:
        return await asyncio.to_thread(self._read)

    def _read(self) -> dict:
        """The settings, or an empty start before there are any. Ones that cannot be used are never taken for that."""
        try:
            return home.usable(self.config_dir)
        except home.NotSetUp:
            return {"id": NOTHING_YET}

    async def _current(self, base: str) -> dict:
        data = await self._saved()
        if data["id"] != base:
            raise Outdated("The settings were changed somewhere else in the meantime. Start again from those.")
        return data

    async def _answers(self, base: str) -> Answers:
        return read(await self._current(base))

    async def _save(self, base: str, change: Callable[[Answers], None]) -> dict:
        """Change the record and save what they make. The servers are started again from it a moment later."""

        def save() -> dict:
            with home.saving(self.config_dir, base or None):
                data = self._read()
                answers = read(data)
                before = write(answers)
                change(answers)
                groups = write(answers)
                if groups == before:
                    return {"base": base, "removed": []}
                if not groups["products"]:
                    raise Problem("Bots need at least one app to look at.")
                home.check_products(groups["products"])
                new = {**data, "id": uuid.uuid4().hex, **groups}
                home.parse(new)
                home.write_private(self.config_dir / home.HOME_FILE, new)
                return {"base": new["id"], "removed": removed(read(data), groups)}

        saved = await asyncio.to_thread(save)
        if saved["base"] != base:
            logger.info("The settings were changed on the control page")
        return saved

    # -- the bots that reach this home ----------------------------------------
    # The relay keeps these. Nothing here changes the settings, so none of them names what it started from.

    @_operation(passive=True)
    async def connections(self, _session: Session) -> dict:
        return connections.read_list(await self._ask_relay("list"))

    @_operation(name=str, level=str)
    async def add_connection(self, _session: Session, name: str, level: str) -> dict:
        """A code that signs in one bot, which then reaches only this home."""
        given, before = {"name": _bot_name(name), "level": _bot_level(level)}, self._times_ended
        async with self._codes:
            if before != self._times_ended:
                raise Problem("Someone's access to this page was ended just now. Try again.")
            made = connections.read_code(await self._ask_relay("add", **given))
        logger.info("A pairing code for a bot was made on the control page")
        return made

    @_operation(passive=True, id=str)
    async def connection_added(self, _session: Session, id: str) -> dict:
        return connections.read_outcome(await self._ask_relay("added", id=id))

    @_operation(id=str)
    async def stop_adding(self, _session: Session, id: str) -> dict:
        """End a code. A bot that signed in with it meanwhile stays."""
        return connections.read_outcome(await self._ask_relay("stop", id=id))

    @_operation(id=str, level=str)
    async def set_connection_level(self, _session: Session, id: str, level: str) -> dict:
        await self._ask_relay("level", id=id, level=_bot_level(level))
        logger.info("What a bot may do was changed on the control page")
        return {}

    @_operation(id=str, name=str)
    async def rename_connection(self, _session: Session, id: str, name: str) -> dict:
        await self._ask_relay("rename", id=id, name=_bot_name(name))
        return {}

    @_operation(id=str)
    async def end_connection(self, _session: Session, id: str) -> dict:
        await self._ask_relay("end", id=id)
        logger.info("A bot or access key was shut out on the control page")
        return {}

    def end_codes(self) -> None:
        """End every code nobody finished with. Someone was shut out of the page, and may have taken one along.

        It goes on until the relay has done it, or the codes have ended by themselves.
        """
        self._times_ended += 1
        task = asyncio.create_task(self._end_codes())
        self._ending.add(task)
        task.add_done_callback(self._ending.discard)

    async def _end_codes(self) -> None:
        loop = asyncio.get_running_loop()
        until = loop.time() + CODE_LASTS
        async with self._codes:
            while loop.time() < until:
                try:
                    await self._ask_relay("stop_all")
                    return
                except connections.TryLater:
                    await asyncio.sleep(TRY_AGAIN)
                except (Problem, LinkProblem, home.SettingsError):
                    # No relay, one that knows no codes from here, or one that ended them with this home's token.
                    return

    async def _ask_relay(self, what: str, **given: str) -> dict:
        relay = (await self._saved()).get("relay")
        if not relay:
            raise Problem("Link this home to your relay first.")
        return await self.ask_relay(relay, {"do": what, **given})

    # -- the page from away ---------------------------------------------------

    @_operation()
    async def turn_on_away(self, _session: Session) -> dict:
        """Let the page be opened through the relay, by the devices that are added next."""
        relay = (await self._saved()).get("relay")
        if not relay:
            raise Problem("Link this home to your relay first.")
        await asyncio.to_thread(devices.turn_on, self.config_dir, relay["url"])
        logger.info("Access to the control page through the relay was turned on")
        if self.away:
            self.away.take_back()
        return await self._away_changed()

    @_operation()
    async def turn_off_away(self, _session: Session) -> dict:
        await asyncio.to_thread(devices.turn_off, self.config_dir)
        self.end_codes()
        logger.info("Access to the control page through the relay was turned off")
        return await self._away_changed()

    @_operation()
    async def add_device(self, _session: Session) -> dict:
        """A link that adds one device, and the same as a picture for a phone's camera: rows of 0 and 1."""
        door = self.away and self.away.door
        if not door:
            raise Problem("This home is not connected to your relay for this yet. Try again in a moment.")
        url = f"{door.url}#add={door.new_code()}"
        rows = ["".join("1" if dark else "0" for dark in row) for row in segno.make(url, micro=False).matrix]
        return {"url": url, "picture": rows}

    @_operation(device=str)
    async def remove_device(self, _session: Session, device: str) -> dict:
        await asyncio.to_thread(devices.remove, self.config_dir, device)
        self.end_codes()
        logger.info("A device can no longer open the control page through the relay")
        return await self._away_changed()

    async def _away_changed(self) -> dict:
        if self.away:
            self.away.look_again()
        return {"away": await asyncio.to_thread(self._away)}

    def _away(self) -> dict | None:
        """Access from away, or None while it is off."""
        try:
            away = devices.load(self.config_dir)
        except home.SettingsError:
            return None
        if away is None or self.away is None:
            return None
        return {
            # One that was only just turned on is not off, whatever the connection says about it so far.
            "state": "connecting" if self.away.state == "off" else self.away.state,
            "detail": self.away.detail,
            "url": self.away.door.url if self.away.door else None,
            "devices": [{"id": one.id, "name": one.name, "added": one.added} for one in away.devices],
        }


def _bot_name(name: str) -> str:
    # As much as the page shows of it.
    if not name.strip() or len(name.strip()) > 60:
        raise Problem("Give it a name of at most 60 characters.")
    return name.strip()


def _bot_level(level: str) -> str:
    if level not in home.LEVELS:
        raise BadRequest("That is not something a bot can be allowed.")
    return level


def _allowed(app: App) -> dict:
    """What bots may do in an app, and the words the page has for each level."""
    return {
        "limit": "off" if app.off else app.limit,
        "doors": app.doors,
        "changes": about.CHANGES.get(app.name, ""),
        "disrupts": about.DISRUPTS[app.name],
    }


def _address(host: str, port: str) -> str:
    host = f"[{host}]" if ":" in host else host
    return plain(host if port in ("", "443") else f"{host}:{port}")


def _console_ids(answers: Answers) -> list[str]:
    return list(dict.fromkeys(place.console_id for app in answers.values() for place in app.places))


def _draft(session: Session, draft: str) -> _Draft:
    if not isinstance(session.draft, _Draft) or session.draft.id != draft:
        raise Problem("Look at the console again first.")
    return session.draft


def _key_place(answers: Answers, console_id: str, name: str) -> tuple[App, Place]:
    app = answers.get(name)
    place = next((place for place in app.places if place.console_id == console_id), None) if app else None
    if place is None or not api_keys.takes_key(app, place):
        raise BadRequest("No key can be saved there.")
    return app, place
