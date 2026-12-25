"""Sign in to consoles, and stop well before one locks the person out for guessing."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_home import settings as home
from unifi_mcp_home.console import Console, SignInPaused, SignInRefused

LOGINS_FILE = "logins.json"
TRIES = 3
PAUSE = 15 * 60
WAIT = "To keep the console from locking you out, check the login in UniFi and wait 15 minutes before the next try."


@dataclass
class Logins:
    """Counts refusals for each console. The console adds up all of them, so setup, run once or often, and the
    page count in one file: ``/config/logins.json``, which exists only while there is something to remember."""

    sign_in: Callable[[Console, str, str], Awaitable[list[str]]]
    config_dir: Path
    now: Callable[[], float] = time.time
    _one_at_a_time: asyncio.Lock = field(default_factory=asyncio.Lock)

    def paused(self, console: Console) -> bool:
        return self._read().get(console.identity, (0, 0))[0] >= TRIES

    def _read(self) -> dict[str, tuple[int, float]]:
        """The refusals that still count."""
        try:
            saved = home.read_json(self.config_dir / LOGINS_FILE)
            counted = {identity: (int(count), float(since)) for identity, (count, since) in saved.items()}
        except (home.SettingsError, TypeError, ValueError):
            return {}
        # A clock that was set back must not make a pause longer.
        return {identity: one for identity, one in counted.items() if 0 <= self.now() - one[1] < PAUSE}

    def _count(self, console: Console, change: Callable[[int], int]) -> int:
        with home.locked(self.config_dir):
            counted = self._read()
            count = change(counted.pop(console.identity, (0, 0))[0])
            if count > 0:
                counted[console.identity] = (count, self.now())
            if counted:
                home.write_private(self.config_dir / LOGINS_FILE, counted)
            else:
                (self.config_dir / LOGINS_FILE).unlink(missing_ok=True)
        return count

    async def __call__(self, console: Console, username: str, password: str) -> list[str]:
        """The applications on *console*, or SignInPaused once another password would only make it worse."""
        async with self._one_at_a_time:
            # Counted before it is tried, so two at once cannot both take the last try.
            count = await asyncio.to_thread(self._count, console, lambda count: count + 1)
            if count > TRIES:
                await asyncio.to_thread(self._count, console, lambda _: TRIES)
                raise SignInPaused(WAIT)
            try:
                applications = await self.sign_in(console, username, password)
            except SignInRefused as problem:
                if count == TRIES:
                    raise SignInPaused(f"{problem} That was the third time. {WAIT}") from None
                raise
            except SignInPaused:
                await asyncio.to_thread(self._count, console, lambda _: TRIES)
                raise
            except BaseException:
                # The console did not say no.
                self._count(console, lambda count: count - 1)
                raise
            await asyncio.to_thread(self._count, console, lambda _: 0)
            return applications
