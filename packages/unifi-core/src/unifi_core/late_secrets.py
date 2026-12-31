"""Secrets that are set but not read yet.

A password kept in a vault or printed by a program can be read when the first connection needs it instead of when the
process starts. Until then a connection manager knows only that it is set, which is enough to count as configured.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping

from unifi_core.exceptions import UniFiConnectionError
from unifi_core.request_budget import create_uncharged_task

# A read can ask a person or count against a vault's daily limit, so a failed one is not repeated by every call.
PAUSE_SECONDS = 15.0

STILL_READING = (
    "still reading the login from where it is kept. If that asks for your approval, give it, then try again; "
    "the connection continues in the background."
)


class SecretNotReadError(UniFiConnectionError):
    """A secret could not be read, so nothing was sent to the console. The message is fixed text, safe to show."""

    never_arrived = True


async def _nothing() -> Mapping[str, str]:
    return {}


class LateSecrets:
    """The secrets of one connection that are read when it is made, by name (``password``, ``api_key``)."""

    def __init__(
        self,
        names: Iterable[str] = (),
        read: Callable[[], Awaitable[Mapping[str, str]]] = _nothing,
        *,
        pause: float = PAUSE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """*read* returns a value for every one of *names*, or raises :class:`SecretNotReadError`."""
        self._names = frozenset(names)
        self._values: dict[str, str] = {}
        self._settled = not self._names
        self._read = read
        self._pause = pause
        self._clock = clock
        self._task: asyncio.Task[None] | None = None
        self._failure = ""
        self._again_at = 0.0

    def __contains__(self, name: object) -> bool:
        """Whether *name* is one of these secrets, read or not."""
        return name in self._names

    def get(self, name: str, otherwise: str | None = None) -> str | None:
        """The value last read for *name*, or *otherwise*."""
        return self._values.get(name, otherwise)

    @property
    def reading(self) -> bool:
        return self._task is not None

    async def settle(self) -> None:
        """Read the secrets if that is still to be done.

        Callers share one read, and it goes on when the caller that started it is cancelled: a person may be answering
        a question it asked.

        Raises:
            SecretNotReadError: Also for a short while after a failure, without reading again.
        """
        if self._settled:
            return
        if self._task is None:
            if self._clock() < self._again_at:
                raise SecretNotReadError(self._failure)
            self._task = create_uncharged_task(self._settle(), name="read-secrets")
        await asyncio.shield(self._task)
        if not self._settled:
            raise SecretNotReadError(self._failure)

    async def _settle(self) -> None:
        try:
            self._values = dict(await self._read())
            self._settled = True
        except SecretNotReadError as error:
            self._failure = str(error)
            self._again_at = self._clock() + self._pause
        finally:
            self._task = None

    def read_again(self) -> None:
        """Have the next connection read again: the console refused the login, so a secret may have changed."""
        self._settled = not self._names
