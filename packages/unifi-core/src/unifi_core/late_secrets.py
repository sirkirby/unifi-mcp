"""Secrets that are set but not read yet.

A password kept in a vault or printed by a program can be read when the first connection needs it instead of when the
process starts. Until then a connection manager knows only that it is set, which is enough to count as configured.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping

from unifi_core.exceptions import UniFiConnectionError
from unifi_core.request_budget import create_uncharged_task

# A read can ask a person or count against a vault's daily limit. So one that brought nothing new, because it failed or
# because the console refused the same value again, is not repeated by every call, and each time later than the last.
PAUSES = (15.0, 60.0, 240.0, 900.0)

STILL_READING = (
    "still reading the login from where it is kept. If that asks for your approval, give it, then try again; "
    "the connection continues in the background."
)


class SecretNotReadError(UniFiConnectionError):
    """A secret could not be read, so nothing was sent to the console. The message is fixed text, safe to show."""

    never_arrived = True

    def __init__(self, reason: str, when: str = "") -> None:
        super().__init__(reason + when)
        self.reason = reason


async def _nothing() -> Mapping[str, str]:
    return {}


class LateSecrets:
    """The secrets of one connection that are read when it is made, by name (``password``, ``api_key``)."""

    def __init__(
        self,
        names: Iterable[str] = (),
        read: Callable[[], Awaitable[Mapping[str, str]]] = _nothing,
        *,
        asks: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """*read* returns a value for every one of *names*, or raises :class:`SecretNotReadError`.

        *asks* says that it can ask a person for something.
        """
        self._names = frozenset(names)
        self._values: dict[str, str] | None = None if self._names else {}
        self._refused: set[str] = set()
        self._read = read
        self._asks = asks
        self._clock = clock
        self._task: asyncio.Task[None] | None = None
        self._failure = ""
        self._in_vain = 0
        self._again_at = 0.0

    def __contains__(self, name: object) -> bool:
        """Whether *name* is one of these secrets, read or not."""
        return name in self._names

    def get(self, name: str, otherwise: str | None = None) -> str | None:
        """The value last read for *name*, or *otherwise*."""
        return (self._values or {}).get(name, otherwise)

    @property
    def reading(self) -> bool:
        return self._task is not None

    def waits_for_a_call(self, *names: str) -> bool:
        """Whether :meth:`settle` for *names* can ask a person, so that work nobody waits for should not call it."""
        return self._asks and (self._values is None or not self._refused.isdisjoint(names))

    def refused(self, *names: str) -> None:
        """The console refused the values of *names*, so they are read again before they are next sent."""
        if self._clock() - self._again_at > PAUSES[-1]:
            self._in_vain = 0  # They worked since then, or nobody tried: this is a new problem.
        self._refused |= self._names.intersection(names)

    async def settle(self, *names: str) -> None:
        """Call right before *names* are sent, to have a value for each, and a new one for any that was refused.

        The first call reads every secret, whatever it names: nothing is sent while one that is set cannot be read.
        Callers share one read, and it goes on when the caller that started it is cancelled: a person may be answering
        a question it asked.

        Raises:
            SecretNotReadError: Also for a while after a failure, without reading again.
        """
        if self._values is not None and self._refused.isdisjoint(names):
            return
        if self._task is None:
            if (wait := self._again_at - self._clock()) > 0:
                if self._failure:
                    raise SecretNotReadError(self._failure, _when_again(wait))
                return  # Read since it was refused, and still the same.
            self._task = create_uncharged_task(self._settle(), name="read-secrets")
        await asyncio.shield(self._task)
        if self._failure:
            raise SecretNotReadError(self._failure)

    async def _settle(self) -> None:
        try:
            values = dict(await self._read())
        except SecretNotReadError as error:
            self._failure = error.reason
            self._in_vain += 1
        else:
            self._failure = ""
            self._in_vain = self._in_vain + 1 if values == self._values else 0
            self._values = values
            self._refused.clear()
        finally:
            self._task = None
        self._again_at = self._clock() + (PAUSES[min(self._in_vain, len(PAUSES)) - 1] if self._in_vain else 0.0)


def _when_again(seconds: float) -> str:
    if seconds < 60:
        return ""
    return f" The next try is in {math.ceil(seconds / 60)} min; restart this server to try sooner."
