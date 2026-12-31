"""One line per console for everything on this machine that signs in to it.

A UniFi OS console takes five sign-ins a minute, correct ones included, and
answers the rest with HTTP 429 until the minute is over. Measured on UniFi OS;
Ubiquiti does not document it, the answer does not say how long to wait, and
tries it refuses do not make the wait longer. Each server signs in on its own,
so a few servers that start together, twice within a minute, are already too
many.

So every sign-in takes a turn here first, and waits while there is none:

- A server process calls :func:`share_turns` once, and from then on shares one
  record of recent sign-ins with every other process of this user. It leaves
  one turn a minute for a person. Without that call nothing is counted, and
  only a console's own 429 is remembered, in this process.
- :func:`sign_in` sends one login. It raises :class:`SignInLimitReached`, and
  sends nothing, when there is no turn, and also when the console answers 429.
  Neither says anything about the credentials, so callers must not treat it as
  a refused login.
- :func:`when_free` runs an attempt that signs in: it waits for a turn first,
  however long the attempt itself may take, and tries again when the console
  turned out to be full.

Whoever runs several servers can name the record (``UNIFI_SIGN_INS_FILE``) and
each server (``UNIFI_SIGN_INS_NAME``). A named server also notes how its last
login went, for :func:`last_login`, so a person can be told about one that
waits or was refused.

The record holds a hash of each console's address, the times, those names and
one word for how a login went, nothing else.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import random
import sqlite3
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TypeVar

import aiohttp

from unifi_core.exceptions import UniFiRateLimitError
from unifi_core.support_bundle import ErrorCategory, classify_error

logger = logging.getLogger(__name__)

T = TypeVar("T")

PER_MINUTE = 5
# A little over the console's minute: a sign-in reaches it after it is counted here.
WINDOW_SECONDS = 62.0
# Turns a server leaves for a person who signs in, to the console itself or on a setup page.
KEPT_FREE = 1

# How long to wait for a turn, in seconds: while connecting in the background, where a console that turns out to be
# full costs a second window, and inside a call somebody is waiting for.
WHILE_CONNECTING = 130.0
DURING_A_CALL = 15.0

DEFAULT_RECORD = Path("~/.config/unifi-mcp/sign-ins.db")
RECORD_VARIABLE, NAME_VARIABLE = "UNIFI_SIGN_INS_FILE", "UNIFI_SIGN_INS_NAME"

# How a login went.
WORKED, WAITING, REFUSED, FAILED = "worked", "waiting", "refused", "failed"


class SignInLimitReached(UniFiRateLimitError):
    """The console takes no more sign-ins for now. Not a refused login; ``seconds`` is how long until it does."""

    status = 429

    def __init__(self, seconds: float) -> None:
        self.seconds = max(1, math.ceil(seconds))
        super().__init__(
            f"The console takes only {PER_MINUTE} sign-ins a minute and takes no more right now. "
            f"This is not about the username or password. It takes the next one in about {self.seconds} seconds."
        )


class SignIns:
    """The sign-ins of the last minute, per console. *path* shares them between processes."""

    def __init__(self, path: Path | None = None, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._counts = path is not None
        self._db = (path and self._open(path)) or self._open(None)

    @staticmethod
    def _open(path: Path | None) -> sqlite3.Connection | None:
        try:
            if path is not None:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Its own transactions, because each look and the change after it must be one step.
            db = sqlite3.connect(path or ":memory:", timeout=2, isolation_level=None, check_same_thread=False)
            db.execute("CREATE TABLE IF NOT EXISTS sign_ins (console TEXT NOT NULL, at REAL NOT NULL)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS logins"
                " (name TEXT NOT NULL, console TEXT NOT NULL, went TEXT NOT NULL, PRIMARY KEY (name, console))"
            )
            return db
        except (OSError, sqlite3.Error) as error:
            logger.debug("Sign-ins are counted in this process only: %s", type(error).__name__)
            return None

    def wait(self, console: str, *, take: bool, keep_free: int = KEPT_FREE) -> float:
        """Seconds until *console* takes a sign-in; ``0.0`` when it does now, and with *take* that turn is used."""

        def look(db: sqlite3.Connection) -> float:
            now = self._clock()
            # Also those from the future: a clock that was set back must not make a wait longer.
            db.execute("DELETE FROM sign_ins WHERE at <= ? OR at > ?", (now - WINDOW_SECONDS, now + 1))
            times = [at for (at,) in db.execute("SELECT at FROM sign_ins WHERE console = ? ORDER BY at", (console,))]
            allowed = PER_MINUTE - keep_free
            if len(times) >= allowed:
                return max(0.1, times[len(times) - allowed] + WINDOW_SECONDS - now)
            if take and self._counts:
                db.execute("INSERT INTO sign_ins VALUES (?, ?)", (console, now))
            return 0.0

        return self._change(look, 0.0)

    def give_back(self, console: str) -> None:
        """The last turn was not used after all."""
        last = "DELETE FROM sign_ins WHERE rowid = (SELECT max(rowid) FROM sign_ins WHERE console = ?)"
        if self._counts:
            self._change(lambda db: db.execute(last, (console,)), None)

    def full(self, console: str) -> None:
        """The console said so itself: somebody else used the turns, so none is left for a whole window."""

        def fill(db: sqlite3.Connection) -> None:
            db.executemany("INSERT INTO sign_ins VALUES (?, ?)", [(console, self._clock())] * PER_MINUTE)

        self._change(fill, None)

    def note(self, name: str, console: str, went: str) -> None:
        self._change(
            lambda db: db.execute("INSERT OR REPLACE INTO logins VALUES (?, ?, ?)", (name, console, went)), None
        )

    def noted(self, name: str, console: str) -> str | None:
        look = "SELECT went FROM logins WHERE name = ? AND console = ?"
        found = self._change(lambda db: db.execute(look, (name, console)).fetchone(), None)
        return found[0] if found else None

    def forget(self, name: str) -> None:
        self._change(lambda db: db.execute("DELETE FROM logins WHERE name = ?", (name,)), None)

    def _change(self, change: Callable[[sqlite3.Connection], T], otherwise: T) -> T:
        try:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                result = change(self._db)
                self._db.execute("COMMIT")
                return result
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        except sqlite3.Error as error:
            # Losing count must never keep anybody from signing in; the console still says when it is full.
            logger.debug("Sign-ins are counted in this process only: %s", type(error).__name__)
            self._db = self._open(None)
            return otherwise

    def close(self) -> None:
        with closing(self._db):
            pass


_sign_ins = SignIns()


def share_turns(path: Path | None = None) -> None:
    """Count this process's sign-ins together with those of every other process of this user."""
    global _sign_ins
    try:
        record = (path or Path(os.environ.get(RECORD_VARIABLE) or DEFAULT_RECORD)).expanduser()
    except RuntimeError:  # no home folder
        return
    previous, _sign_ins = _sign_ins, SignIns(record)
    previous.close()


def _named(host: str, port: int) -> str:
    return hashlib.sha256(f"{str(host).strip().lower()}:{port}".encode()).hexdigest()


def seconds_until_free(host: str, port: int, *, keep_free: int = KEPT_FREE) -> float:
    """How long until the console takes a sign-in; ``0.0`` when it does now. Uses no turn."""
    return _sign_ins.wait(_named(host, port), take=False, keep_free=keep_free)


def _note(console: str, went: str) -> None:
    if name := os.environ.get(NAME_VARIABLE):
        _sign_ins.note(name, console, went)


def last_login(name: str, host: str, port: int) -> str | None:
    """How the last login of the server called *name* to the console went, or ``None`` before its first."""
    return _sign_ins.noted(name, _named(host, port))


def forget_logins(name: str) -> None:
    """Forget how the logins of the server called *name* went, because it starts anew."""
    _sign_ins.forget(name)


def limit_text(host: str, port: int) -> str | None:
    """Why no server can sign in to the console right now and for how long, or ``None`` when one can."""
    seconds = seconds_until_free(host, port)
    return str(SignInLimitReached(seconds)) if seconds else None


def never_arrived(error: BaseException | None) -> bool:
    """Whether there was no connection to send the login over, also when a library raised its own error for that."""
    no_connection = (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError, ConnectionRefusedError)
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, no_connection) or getattr(error, "never_arrived", False):
            return True
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return False


async def sign_in(
    host: str,
    port: int,
    login: Callable[[], Awaitable[T]],
    *,
    is_limit: Callable[[Exception], bool],
    keep_free: int = KEPT_FREE,
) -> T:
    """Send one login, in turn. *is_limit* tells the console's "too many" from every other failure."""
    console = _named(host, port)
    if seconds := _sign_ins.wait(console, take=True, keep_free=keep_free):
        _note(console, WAITING)
        raise SignInLimitReached(seconds)
    try:
        result = await login()
    except Exception as error:
        if never_arrived(error):
            # Otherwise a console that is switched off would soon be called full.
            _sign_ins.give_back(console)
        if not is_limit(error):
            refused = classify_error(error)[0] in (ErrorCategory.AUTHENTICATION, ErrorCategory.PERMISSION)
            _note(console, REFUSED if refused else FAILED)
            raise
        _sign_ins.full(console)
        _note(console, WAITING)
    else:
        _note(console, WORKED)
        return result
    raise SignInLimitReached(WINDOW_SECONDS)


_longest_wait: ContextVar[float] = ContextVar("longest_wait_for_a_sign_in", default=math.inf)


@contextmanager
def waiting_at_most(seconds: float) -> Iterator[None]:
    """Within this, no connection waits longer for its turn: for a request that somebody is waiting for."""
    token = _longest_wait.set(seconds)
    try:
        yield
    finally:
        _longest_wait.reset(token)


async def when_free(
    host: str,
    port: int,
    attempt: Callable[[], Awaitable[T]],
    *,
    patience: float,
    keep_free: int = KEPT_FREE,
) -> T:
    """Run *attempt*, which signs in with :func:`sign_in`, once the console takes a sign-in.

    Raises :class:`SignInLimitReached` as soon as that would take longer than *patience* seconds, or than
    :func:`waiting_at_most` allows.
    """
    until = time.monotonic() + min(patience, _longest_wait.get())
    while True:
        seconds = seconds_until_free(host, port, keep_free=keep_free)
        if not seconds:
            try:
                return await attempt()
            except SignInLimitReached as limit:
                # Somebody else was first, or the console is full after all.
                seconds = limit.seconds
        else:
            _note(_named(host, port), WAITING)
        if time.monotonic() + seconds > until:
            raise SignInLimitReached(seconds)
        logger.info("The console takes no more sign-ins right now; signing in again in %.0f seconds.", seconds)
        # Not all at once: others wait for the same moment.
        await asyncio.sleep(seconds + random.uniform(0, 0.3))
