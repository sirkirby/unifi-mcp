"""The guided setup: link this home, sign in to its consoles, choose what bots may do."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_home import console as consoles
from unifi_mcp_home import linking, relay_link
from unifi_mcp_home import settings as home
from unifi_mcp_home.answers import (
    TITLES,
    Answers,
    App,
    add_console,
    consoles_in,
    read,
    removed,
    start,
    write,
)
from unifi_mcp_home.api_keys import KeyQuestions
from unifi_mcp_home.apps import APPLICATIONS, CHANGES, DISRUPTS, levels
from unifi_mcp_home.console import (
    Console,
    ConsoleProblem,
    SignInRefused,
)
from unifi_mcp_home.logins import WAIT, Logins
from unifi_mcp_home.page import access
from unifi_mcp_home.relay_link import CodeRefused, LinkProblem
from unifi_mcp_home.terminal import Terminal, two_lines
from unifi_mcp_home.web import plain


class SetupStopped(Exception):
    """Setup cannot go on now. What was saved before is untouched."""


def _described(name: str) -> str:
    return f"{TITLES[name]} ({APPLICATIONS[name][0]})"


def _what_they_get(app: App) -> str:
    key = home.key_words([place.has_key for place in app.chosen])
    where = " and ".join(place.handle or "your console" for place in app.chosen)
    return f"{app.title} on {where}: {home.allowed(app.name, limit=app.limit, doors=app.doors, key=key)}"


class _SomeoneCame(Exception):
    """Someone chose the page's password while setup was asking."""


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
    username: str = ""
    _own_password: dict[str, str] | None = field(default=None, repr=False)
    # A code to forget once everything is saved, and not before: whoever stops halfway changed nothing.
    _given_up: dict[str, str] | None = field(default=None, repr=False)
    logins: Logins = field(init=False)

    def __post_init__(self) -> None:
        self.logins = Logins(self.sign_in, self.config_dir)

    async def run(self) -> int:
        self.terminal.say("Let's connect your UniFi home to your bots.\n")
        try:
            data = self._saved()
            self._nobody_else_came_first(data)
            code = self._relay_choice(data)
            apps = await self._what_and_how(data)
            saved_id = await self._link_and_save(code, data, apps)
        except (SetupStopped, home.SavedElsewhere, home.Busy, home.CannotSave) as stopped:
            self.terminal.say(f"{stopped}\nThe settings on this device were not changed.")
            return 1
        return await self._wait_until_connected(saved_id)

    async def _link_and_save(self, link: dict[str, str], data: dict, apps: dict[str, dict]) -> str:
        """Use the home code, if there is one, and save everything in one step. The new settings' id."""

        def check() -> None:
            if self._strange_password(data) is not None:
                raise _SomeoneCame

        while True:
            try:
                saved = await linking.link_and_save(self.config_dir, data.get("id"), link, apps, self.link, check)
            except _SomeoneCame:
                self._nobody_else_came_first(data)
                continue
            except LinkProblem as problem:
                link = self._after(problem, link)
                continue
            if not linking.is_made(link):
                name = plain(saved["relay"]["location_name"])
                self.terminal.say(f'\nLinked. Your relay knows this home as "{name}".')
            if self._given_up:
                # Everything is saved by now. Left there, it is only offered once more.
                with contextlib.suppress(home.Busy, home.CannotSave):
                    linking.forget(self.config_dir, self._given_up)
            return saved["id"]

    def _saved(self) -> dict:
        """The settings in use, when they are whole."""
        try:
            return home.usable(self.config_dir)
        except home.SettingsError:
            return {}

    def _strange_password(self, data: dict) -> dict[str, str] | None:
        """The page's password, while this person did not say it is theirs. Until a home is linked, anyone on the
        network could have chosen it, and would keep it."""
        try:
            password = None if data.get("relay") else access.load(self.config_dir).password
        except home.SettingsError:
            return None
        return None if password == self._own_password else password

    def _nobody_else_came_first(self, data: dict) -> None:
        if (password := self._strange_password(data)) is None:
            return
        if not data and (self.config_dir / home.HOME_FILE).exists():
            self.terminal.say("The settings saved on this device cannot be used, so setup starts from the beginning.")
        self.terminal.say("Someone chose the password of this home's page already.")
        if not self.terminal.yes("Was that you?", False):
            raise SetupStopped(access.SOMEONE_ELSE)
        self._own_password = password

    # -- 1. the relay ---------------------------------------------------------

    def _relay_choice(self, data: dict) -> dict[str, str]:
        """The link to keep, or the relay and code to use once everything else is answered."""
        ui = self.terminal
        linked = data.get("relay")
        if unfinished := linking.unfinished(self.config_dir):
            if linking.is_made(unfinished):
                ui.say(f'Carrying on: this device is linked to your relay as "{plain(unfinished["location_name"])}".')
                return unfinished
            if not linked:
                ui.say("Carrying on with the home code you gave before.")
                return unfinished
            ui.say("Another home code was given before, and its answer was lost. If your relay used it, the link this")
            ui.say("device has now no longer works.")
            if ui.yes("Carry on with that code? (No forgets it when you save)", True):
                ui.say("Carrying on with the home code you gave before.")
                return unfinished
            self._given_up = unfinished
        if linked:
            name = linked["location_name"]
            refused = (self.status() or {}).get("state") == "refused"
            if not ui.yes(
                f'This device is linked to {linked["url"].removeprefix("https://")} as "{plain(name)}". Link it again?',
                refused,
            ):
                return linked
        ui.say("On your computer, run:  npx unifi-mcp-worker connect")
        ui.say("It shows one line that holds your relay's address and a one-time home code.\n")
        if (code := self._ask_code()) is not None:
            return code
        if not linked:
            raise SetupStopped("Setup needs a home code.")
        ui.say("Then the link stays as it is.")
        return linked

    def _ask_code(self) -> dict[str, str] | None:
        """A relay and code to use later, or nothing if the person goes back."""
        while given := self.terminal.ask("Home code (paste the whole line, or Enter to go back)"):
            try:
                relay, code = relay_link.parse_home_code(given)
                relay = relay or relay_link.parse_relay(self.terminal.ask("Your relay's address"))
                self.terminal.say(
                    f"Your relay is {relay.removeprefix('https://')}. The code is used after your last answer."
                )
                return {"url": relay, "code": code}
            except LinkProblem as problem:
                self.terminal.say(f"{problem}\n")
        return None

    def _after(self, problem: LinkProblem, attempt: dict[str, str]) -> dict[str, str]:
        """What to try once a code did not work."""
        self.terminal.say(f"\n{problem}\n")
        refused = isinstance(problem, CodeRefused)
        kept = (linking.unfinished(self.config_dir) or {}).get("code") == attempt["code"]
        if not refused and self.terminal.yes("Try the same code again? (No asks for another one)", True):
            return attempt
        if (new := self._ask_code()) is not None:
            return new
        # One that was sent and not refused is kept: it may have been used, with only the answer lost.
        raise SetupStopped(
            "Run setup again to carry on with the same code." if kept else "Setup needs a home code that works."
        )

    # -- 2. the consoles ------------------------------------------------------

    async def _what_and_how(self, data: dict) -> dict[str, dict]:
        """Which apps, on which consoles, and what bots may do there, once the person agrees with the whole."""
        ui, saved, answers = self.terminal, read(data), read(data)
        keys, anew = KeyQuestions(ui, self.check_key), False
        if not saved or ui.yes("\nSet up your consoles and logins again? (No keeps them)", False):
            new = start(saved, {name: suggested for name, (_, suggested) in APPLICATIONS.items()})
            await self._sign_in_to_consoles(new, saved)
            if anew := bool(consoles_in(new)):
                answers = new
            elif not saved:
                raise SetupStopped("Setup needs a console.")
            else:
                ui.say("Then your consoles stay as they are.")
        while True:
            if anew:
                await self._choose(answers, saved)
            for app in answers.values():
                if app.off and not anew:
                    app.used = ui.yes(f"\n{app.title} is turned off. Let bots see it again?", app.used)
            chosen = [app for app in answers.values() if app.chosen]
            for app in chosen:
                self._what_bots_may_do(app)
                for place in app.chosen:
                    await keys.ask(app, place)
            apps = write(answers)
            try:
                home.check_products(apps["products"])
            except home.SettingsError as problem:
                raise SetupStopped(f"These settings cannot be used: {problem}") from None
            ui.say("\nThis is what your bots will get:")
            for app in chosen:
                ui.say(f"  {_what_they_get(app)}")
            for name in apps["off"]:
                ui.say(f"  {TITLES[name]}: stays off, with what is saved for it")
            for gone in removed(saved, apps):
                ui.say(f"  {gone} will be removed.")
            if ui.yes("Is that right? (No asks again)", True):
                return apps

    async def _sign_in_to_consoles(self, answers: Answers, saved: Answers) -> None:
        ui = self.terminal
        if not consoles_in(answers):
            ui.say("\nNow your UniFi console: the gateway, recorder or NAS that runs your UniFi apps.")
            ui.say("Use a local account made just for this, not your own Ubiquiti account.")
            ui.say("In UniFi: Settings > Admins & Users > Create New, then Restrict to Local Access Only.")
            ui.say("If your bots will only look, give it the View Only role.")
        while await self._one_console(answers, saved):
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
                app.used = ui.yes(f"  {_described(app.name)}", app.used)
                if app.used and len(app.places) > 1:
                    for place in app.places:
                        place.used = ui.yes(f"    on {place.label}", place.used)
            if any(app.chosen for app in answers.values()):
                return
            ui.say("\nBots need at least one app to look at.")
            if not ui.yes("Choose from the list again? (No adds another console)", True):
                await self._sign_in_to_consoles(answers, saved)

    async def _one_console(self, answers: Answers, saved: Answers) -> bool:
        """Sign in to one more console, and add it to every app it runs. False if the person goes back."""
        ui = self.terminal
        back = "for no other one" if consoles_in(answers) else "to keep the ones you have" if saved else "to stop"
        while address := ui.ask(f"\nThe console's address, such as 192.168.1.1 (Enter {back})"):
            try:
                console = await self.look_at(address)
            except ConsoleProblem as problem:
                ui.say(str(problem))
                continue
            if console.identity in consoles_in(answers):
                ui.say("You already added that console.")
                continue
            if self.logins.paused(console):
                ui.say(WAIT)
                continue
            ui.say(f"\nFound {console.label}{f' ({console.model})' if console.name and console.model else ''}")
            ui.say(f"  Identity:     {console.identity.partition(':')[2]}")
            ui.say(f"  Certificate:  {two_lines(console.fingerprint)}")
            ui.say("From now on this container talks only to a console with this identity and certificate.")
            if not ui.yes("Is this your console?", True):
                continue
            if (signed := await self._sign_in(console)) is not None:
                add_console(answers, saved, console, *signed)
                return True
        return False

    async def _sign_in(self, console: Console) -> tuple[str, str, list[str]] | None:
        """A login that works and the apps on the console, or nothing to go back to its address."""
        ui = self.terminal
        while True:
            username = ui.ask("\nUsername", self.username)
            password = ui.secret("Password")
            if not username or not password:
                ui.say("Both are needed.")
                return None
            if not (username + password).isprintable():
                ui.say("That has a character this container cannot save. Choose another one in UniFi.")
                continue
            try:
                applications = await self.logins(console, username, password)
            except SignInRefused as problem:
                ui.say(str(problem))
                continue
            except ConsoleProblem as problem:
                ui.say(str(problem))
                return None
            self.username = username
            known = [name for name in TITLES if name in applications]
            if known:
                ui.say("Signed in. It runs " + ", ".join(TITLES[name] for name in known) + ".")
                return username, password, known
            ui.say("Signed in, but the console did not say which apps it runs.")
            known = [name for name in TITLES if ui.yes(f"Does it run {_described(name)}?", False)]
            if not known:
                ui.say("Then there is nothing on it for your bots to see.")
                return None
            return username, password, known

    # -- 3. what bots may do --------------------------------------------------

    def _what_bots_may_do(self, app: App) -> None:
        ui, title = self.terminal, app.title
        ui.say(f"\n{title}: bots can")
        words = {
            "look": "Only look",
            "change": f"Look and make ordinary changes: {CHANGES.get(app.name)}",
            "disrupt": f"Do everything, including what can disrupt or delete: {DISRUPTS[app.name]}",
        }
        offered = {level: words[level] for level in levels(app.name)}
        app.limit = ui.choose(f"What may bots do in {title}?", offered, app.limit if app.limit in offered else "look")
        if app.name == "access" and app.limit == "disrupt":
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
            ui.say("To change these settings later, open https://<this device's address>:8443 in a browser.")
            return 0
        waiting = status["settings"] != saved_id
        ui.say(f"Not connected yet: {'still starting' if waiting else status['detail'] or status['state']}.")
        ui.say("Check again with: docker exec unifi-mcp status")
        return 1
