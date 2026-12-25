"""Sign in to consoles, and stop well before one locks the person out for guessing."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from unifi_mcp_home.console import Console, SignInPaused, SignInRefused

TRIES = 3
PAUSE = 15 * 60
WAIT = "To keep the console from locking you out, check the login in UniFi and wait 15 minutes before the next try."


@dataclass
class Logins:
    """Counts refusals for each console, so typing its address again does not start over."""

    sign_in: Callable[[Console, str, str], Awaitable[list[str]]]
    now: Callable[[], float] = time.monotonic
    _refused: dict[str, tuple[int, float]] = field(default_factory=dict)
    _one_at_a_time: asyncio.Lock = field(default_factory=asyncio.Lock)

    def paused(self, console: Console) -> bool:
        count, since = self._refused.get(console.identity, (0, 0.0))
        if count and self.now() - since >= PAUSE:
            del self._refused[console.identity]
            return False
        return count >= TRIES

    async def __call__(self, console: Console, username: str, password: str) -> list[str]:
        """The applications on *console*, or SignInPaused once another password would only make it worse."""
        async with self._one_at_a_time:
            if self.paused(console):
                raise SignInPaused(WAIT)
            try:
                applications = await self.sign_in(console, username, password)
            except SignInRefused as problem:
                count = self._refused.get(console.identity, (0, 0.0))[0] + 1
                self._refused[console.identity] = (count, self.now())
                if count >= TRIES:
                    raise SignInPaused(f"{problem} That was the third time. {WAIT}") from None
                raise
            except SignInPaused:
                self._refused[console.identity] = (TRIES, self.now())
                raise
            self._refused.pop(console.identity, None)
            return applications
