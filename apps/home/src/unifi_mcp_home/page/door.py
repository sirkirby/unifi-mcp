"""Who gets in at home: whoever chooses the first password, then the password, with a wait for those who guess, or a
one-time code from the terminal."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_home.page import access
from unifi_mcp_home.page.sessions import NotSignedIn, Sessions

FREE_TRIES = 5
LONGEST_WAIT = 60
SET_UP_ALREADY = (
    "This home is set up already. To choose the page's password, run this on the home device: "
    "docker exec -it unifi-mcp page"
)


class Refused(Exception):
    """The sign-in was not accepted. The message says what to do."""


class Wait(Refused):
    """Too many wrong passwords, so the next one is not looked at yet."""

    def __init__(self, seconds: int) -> None:
        super().__init__(
            f"Too many wrong passwords. Wait {seconds} seconds, or get a one-time code on the home device with: "
            "docker exec -it unifi-mcp page"
        )
        self.seconds = seconds


@dataclass
class Door:
    config_dir: Path
    now: Callable[[], float] = time.monotonic
    sessions: Sessions = field(init=False, repr=False)
    _wrong: int = 0
    _wrong_since: float = 0
    _one_guess: asyncio.Lock = field(default_factory=asyncio.Lock)

    def __post_init__(self) -> None:
        self.sessions = Sessions(self._is_password_still, self.now)

    def _is_password_still(self, salt: str) -> bool:
        try:
            password = access.load(self.config_dir).password
        except access.home.SettingsError:
            return False
        return password is not None and password["salt"] == salt

    def way_in(self) -> str:
        """What the page shows someone who is not signed in: that they can give the ``password``, choose the ``first``
        one, or have to choose it in the ``terminal``, because this home holds something already."""
        if access.load(self.config_dir).password is not None:
            return "password"
        return "terminal" if access.holds_something(self.config_dir) else "first"

    async def first_password(self, password: str, at_home: bool) -> str:
        """A new session's token, for whoever chooses the page's first password."""
        # Everything that can be refused is, before the slow part, so nobody can keep this device busy with it.
        way = self.way_in()
        if way == "password":
            raise Refused("Someone chose a password already. Reload the page and sign in with it.")
        if way == "terminal":
            raise Refused(SET_UP_ALREADY)
        if not at_home:
            raise Refused("The first password can only be chosen from your home network.")
        if problem := access.password_problem(password):
            raise Refused(problem)
        async with self._one_guess:
            page = await asyncio.to_thread(access.first_password, self.config_dir, password)
        if page is None:
            raise Refused(SET_UP_ALREADY)
        return self.sessions.start(page.password["salt"])

    async def with_password(self, password: str) -> str:
        """A new session's token."""
        page = await self._checked(password)
        return self.sessions.start(page.password["salt"])

    async def with_code(self, code: str) -> str:
        """A new session's token. A code cannot be guessed, so this never waits and nobody can block it."""
        page = await asyncio.to_thread(access.use_code, self.config_dir, code)
        if page is None:
            raise Refused(
                "That code does not work. Each one works once, for 10 minutes. If you have not used it yourself, "
                "someone else may have: get a new one and set a new password."
            )
        return self.sessions.start(page.password["salt"])

    async def change_password(self, token: str, current: str, new: str) -> None:
        """Set a new password. Every other session ends, and this one goes on."""
        session = self.sessions.get(token)
        page = await self._checked(current)
        if problem := access.password_problem(new):
            raise Refused(problem)
        try:
            changed = await asyncio.to_thread(access.set_password, self.config_dir, new, page)
        except access.home.SavedElsewhere:
            # Whoever set another one meant to end every session, this one too.
            raise NotSignedIn from None
        if session.under == page.password["salt"]:
            session.under = changed.password["salt"]

    def _wait(self) -> int:
        """Seconds before another password is looked at."""
        if self._wrong < FREE_TRIES:
            return 0
        wait = min(LONGEST_WAIT, 5 * 2 ** min(self._wrong - FREE_TRIES, 10))
        return max(0, round(self._wrong_since + wait - self.now()))

    async def _checked(self, password: str) -> access.PageSettings:
        """The page's settings, once *password* is right."""
        # One at a time, because each takes a moment and memory. Whoever stands in line behind the last free
        # try is told to wait without a look, so a crowd costs no more than that.
        async with self._one_guess:
            if seconds := self._wait():
                raise Wait(seconds)
            page = access.load(self.config_dir)
            if page.password is None:
                raise Refused("No password has been chosen yet. Reload the page.")
            if await asyncio.to_thread(page.is_password, password):
                self._wrong = 0
                return page
            self._wrong, self._wrong_since = self._wrong + 1, self.now()
        raise Refused("That is not the password.")
