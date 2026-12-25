"""Who gets in at home: whoever chooses the first password, then the password, with a wait for those who guess, or a
one-time code from the terminal."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_home.page import access

IDLE = 30 * 60
LONGEST = 12 * 60 * 60
MOST_SESSIONS = 20
FREE_TRIES = 5
LONGEST_WAIT = 60


class NotSignedIn(Exception):
    """There is no session, or it has ended."""


class Refused(Exception):
    """The sign-in was not accepted. The message says what to do."""


class NeedsCode(Refused):
    """This home is set up, so its first password takes the code from the container's log."""

    def __init__(self) -> None:
        super().__init__("That is not the code. Use the newest one in the container's log.")


class Wait(Refused):
    """Too many wrong passwords, so the next one is not looked at yet."""

    def __init__(self, seconds: int) -> None:
        super().__init__(
            f"Too many wrong passwords. Wait {seconds} seconds, or get a one-time code on the home device with: "
            "docker exec -it unifi-mcp page"
        )
        self.seconds = seconds


@dataclass
class Session:
    # Which password it was started under. Another one ends it.
    under: str
    started: float
    used: float
    # What this person is in the middle of, such as a console they are adding. Never leaves the container.
    draft: object = field(default=None, repr=False)


@dataclass
class Door:
    config_dir: Path
    now: Callable[[], float] = time.monotonic
    _sessions: dict[str, Session] = field(default_factory=dict, repr=False)
    _wrong: int = 0
    _wrong_since: float = 0
    _one_guess: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Shown in the container's log when someone needs it. Another start makes another one.
    setup_code: str = field(default_factory=lambda: secrets.token_hex(16), repr=False)

    def way_in(self) -> str:
        """What the sign-in screen has to ask for: ``password``, the ``first`` one, or that with the ``code`` that
        shows this is the device's owner."""
        if access.load(self.config_dir).password is not None:
            return "password"
        return "code" if access.holds_something(self.config_dir) else "first"

    async def first_password(self, password: str, code: str, at_home: bool) -> str:
        """A new session's token, for whoever chooses the page's first password."""
        # Everything that can be refused is, before the slow part, so nobody can keep this device busy with it.
        way = self.way_in()
        if way == "password":
            raise Refused("Someone chose a password already. Reload the page and sign in with it.")
        proven = hmac.compare_digest(code.strip().lower().encode(), self.setup_code.encode())
        if way == "code" and not proven:
            raise NeedsCode
        if way == "first" and not at_home:
            raise Refused("The first password can only be chosen from your home network.")
        if problem := access.password_problem(password):
            raise Refused(problem)
        async with self._one_guess:
            page = await asyncio.to_thread(access.first_password, self.config_dir, password, proven)
        if page is None:
            # It was set up in the meantime.
            raise NeedsCode
        return self._start(page)

    async def with_password(self, password: str) -> str:
        """A new session's token."""
        page = await self._checked(password)
        return self._start(page)

    async def with_code(self, code: str) -> str:
        """A new session's token. A code cannot be guessed, so this never waits and nobody can block it."""
        page = await asyncio.to_thread(access.use_code, self.config_dir, code)
        if page is None:
            raise Refused(
                "That code does not work. Each one works once, for 10 minutes. If you have not used it yourself, "
                "someone else may have: get a new one and set a new password."
            )
        return self._start(page)

    async def change_password(self, token: str, current: str, new: str) -> None:
        """Set a new password. Every other session ends, and this one goes on."""
        session = self.session(token)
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

    def session(self, token: str, active: bool = True) -> Session:
        """The session *token* belongs to. A look the page takes by itself is not *active* use."""
        key, now = _key(token), self.now()
        session = self._sessions.get(key)
        if session is None:
            raise NotSignedIn
        try:
            password = access.load(self.config_dir).password
        except access.home.SettingsError:
            password = None
        if password is None or session.under != password["salt"] or self._ended(session):
            del self._sessions[key]
            raise NotSignedIn
        if active:
            session.used = now
        return session

    def _ended(self, session: Session) -> bool:
        now = self.now()
        return now - session.used >= IDLE or now - session.started >= LONGEST

    def sign_out(self, token: str) -> None:
        self._sessions.pop(_key(token), None)

    def _start(self, page: access.PageSettings) -> str:
        now, token = self.now(), secrets.token_urlsafe(32)
        for key in [key for key, session in self._sessions.items() if self._ended(session)]:
            del self._sessions[key]
        while len(self._sessions) >= MOST_SESSIONS:
            del self._sessions[min(self._sessions, key=lambda key: self._sessions[key].used)]
        self._sessions[_key(token)] = Session(page.password["salt"], now, now)
        return token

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


def _key(token: str) -> str:
    """Only this is kept, so what is in memory cannot be used to sign in."""
    return hashlib.sha256(token.encode()).hexdigest()
