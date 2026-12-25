"""Sign in to consoles, and stop well before one locks the person out for guessing."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from unifi_mcp_home import settings as home
from unifi_mcp_home.console import Console, ConsoleProblem, SignInPaused, SignInRefused

LOGINS_FILE = "logins.json"
TRIES = 3
PAUSE = 15 * 60
# Longer than a sign-in takes, also at a console that does not answer.
LONGEST_LINE = 60
WAIT = "To keep the console from locking you out, check the login in UniFi and wait 15 minutes before the next try."


@dataclass
class Logins:
    """Signs in to one console at a time and counts refusals for each.

    A console adds up all refusals, so setup, run once or often, and the page share one line and one count:
    ``/config/logins.json``. Whoever signs in holds that file from the look at the count until the new count is in it.
    """

    sign_in: Callable[[Console, str, str], Awaitable[list[str]]]
    config_dir: Path
    now: Callable[[], float] = time.time

    def paused(self, console: Console) -> bool:
        return self._counted().get(console.identity, (0, 0))[0] >= TRIES

    def _counted(self) -> dict[str, tuple[int, float]]:
        """The refusals that still count."""
        try:
            saved = home.read_json(self.config_dir / LOGINS_FILE)
            counted = {identity: (int(count), float(since)) for identity, (count, since) in saved.items()}
        except (home.SettingsError, TypeError, ValueError):
            return {}
        # A clock that was set back must not make a pause longer.
        return {identity: one for identity, one in counted.items() if 0 <= self.now() - one[1] < PAUSE}

    @asynccontextmanager
    async def _alone(self) -> AsyncIterator[TextIO]:
        """Wait in line for the file, without keeping anything else in this process waiting."""
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
        with open(os.open(self.config_dir / LOGINS_FILE, flags, 0o600), "r+", encoding="utf-8") as file:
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

    async def __call__(self, console: Console, username: str, password: str) -> list[str]:
        """The applications on *console*, or SignInPaused once another password would only make it worse."""
        async with self._alone() as file:
            counted = self._counted()
            count = counted.pop(console.identity, (0, 0))[0]
            if count >= TRIES:
                raise SignInPaused(WAIT)
            try:
                applications = await self.sign_in(console, username, password)
            except (SignInRefused, SignInPaused) as problem:
                count = count + 1 if isinstance(problem, SignInRefused) else TRIES
                self._save(file, {**counted, console.identity: (count, self.now())})
                if count >= TRIES and isinstance(problem, SignInRefused):
                    raise SignInPaused(f"{problem} That was the third time. {WAIT}") from None
                raise
            self._save(file, counted)
            return applications

    def _save(self, file: TextIO, counted: dict[str, tuple[int, float]]) -> None:
        # In place, because the lock is on this very file. If it is cut short, nothing is counted.
        file.seek(0)
        file.truncate()
        json.dump(counted, file)
        file.flush()
