"""Sign in to consoles, and stop well before one locks the person out for guessing."""

from __future__ import annotations

import asyncio
import errno
import fcntl
import json
import math
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from unifi_core import sign_ins

from unifi_mcp_home import settings as home
from unifi_mcp_home.console import Console, ConsoleFull, ConsoleProblem, SignInPaused, SignInRefused

LOGINS_FILE = "logins.json"
TRIES = 3
PAUSE = 15 * 60
# Longer than a sign-in takes, also at a console that does not answer.
LONGEST_LINE = 60


@dataclass
class Logins:
    """Signs in to one console at a time and counts refusals for each.

    A console adds up all refusals, so every try shares one line and one count, also after a restart:
    ``/config/logins.json``. Whoever signs in holds that file from the look at the count until the new count is in it.
    A try counts as refused from before it is sent until the console says otherwise, so one that is stopped halfway,
    or a full disk, cannot hide it.
    """

    sign_in: Callable[[Console, str, str], Awaitable[list[str]]]
    config_dir: Path
    now: Callable[[], float] = time.time

    def paused(self, console: Console) -> str:
        """Why nobody can sign in to *console* now and until when, or an empty string."""
        count, since = self._counted().get(console.identity, (0, 0.0))
        if count < TRIES:
            return ""
        minutes = max(1, math.ceil((since + PAUSE - self.now()) / 60))
        return (
            "The last sign-ins to this console did not work, so none is sent to it for now. "
            "More could lock the account. "
            f"Check the username and password in UniFi, and try again in {minutes} minute{'s' * (minutes > 1)}."
        )

    def _counted(self) -> dict[str, tuple[int, float]]:
        """The refusals that still count."""
        try:
            saved = home.read_json(self.config_dir / LOGINS_FILE)
            counted = {identity: (int(count), float(since)) for identity, (count, since) in saved.items()}
        except (home.SettingsError, TypeError, ValueError, OverflowError):
            return {}
        # A clock that was set back must not make a pause longer.
        return {identity: one for identity, one in counted.items() if 0 <= self.now() - one[1] < PAUSE}

    @asynccontextmanager
    async def _alone(self) -> AsyncIterator[int]:
        """Wait in line for the file, without keeping anything else in this process waiting."""
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
        try:
            file = os.open(self.config_dir / LOGINS_FILE, flags, 0o600)
        except OSError as error:
            raise _uncounted(error) from None
        try:
            until = time.monotonic() + LONGEST_LINE
            while True:
                try:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= until:
                        raise ConsoleProblem(
                            "Someone else is signing in to a console. Try again in a moment."
                        ) from None
                    await asyncio.sleep(0.05)
            yield file
        finally:
            os.close(file)

    async def __call__(self, console: Console, username: str, password: str) -> list[str]:
        """The applications on *console*, or SignInPaused once another password would only make it worse."""
        async with self._alone() as file:
            if why := self.paused(console):
                raise SignInPaused(why)
            before = self._counted()
            count = before.get(console.identity, (0, 0))[0]
            try:
                self._save(file, {**before, console.identity: (count + 1, self.now())})
            except OSError as error:
                raise _uncounted(error) from None
            try:
                # A person may use the turn that the servers leave free.
                applications = await sign_ins.sign_in(
                    console.host,
                    console.port,
                    lambda: self.sign_in(console, username, password),
                    is_limit=lambda error: isinstance(error, ConsoleFull),
                    keep_free=0,
                )
            except sign_ins.SignInLimitReached as limit:
                self._correct(file, before)
                raise ConsoleFull(limit.seconds) from None
            except SignInRefused as problem:
                if count + 1 >= TRIES:
                    raise SignInPaused(f"{problem} {self.paused(console)}") from None
                raise
            except ConsoleProblem:
                self._correct(file, before)
                raise
            self._correct(file, {identity: one for identity, one in before.items() if identity != console.identity})
            return applications

    def _save(self, file: int, counted: dict[str, tuple[int, float]]) -> None:
        # In place, because the lock is on this very file, and at once, so nothing is left to fail when it is closed.
        data = json.dumps(counted).encode()
        if os.pwrite(file, data, 0) != len(data):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        os.ftruncate(file, len(data))

    def _correct(self, file: int, counted: dict[str, tuple[int, float]]) -> None:
        """What the console said, after all. If that cannot be saved the try stays counted, which is safe."""
        with suppress(OSError):
            self._save(file, counted)


def _uncounted(error: OSError) -> ConsoleProblem:
    return ConsoleProblem(f"Sign-ins cannot be counted on this device, so none was tried: {error.strerror}.")
