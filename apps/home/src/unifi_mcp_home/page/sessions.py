"""Who is signed in. Each way in has its own, so a session from one is nothing to the other."""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field

IDLE = 30 * 60
LONGEST = 12 * 60 * 60
MOST_SESSIONS = 20


class NotSignedIn(Exception):
    """There is no session, or it has ended."""


@dataclass
class Session:
    # What it was started with, such as one password. When that is no longer good, it ends.
    under: str
    started: float
    used: float
    # What this person is in the middle of, such as a console they are adding. Never leaves the container.
    draft: object = field(default=None, repr=False)


class Sessions:
    def __init__(self, still_good: Callable[[str], bool], now: Callable[[], float] = time.monotonic) -> None:
        self._still_good, self._now = still_good, now
        # By a hash of the token, so what is in memory cannot be used to sign in.
        self._open: dict[str, Session] = {}

    def __len__(self) -> int:
        return len(self._open)

    def start(self, under: str) -> str:
        """A new session's token."""
        now, token = self._now(), secrets.token_urlsafe(32)
        self._open = {key: session for key, session in self._open.items() if not self._ended(session)}
        while len(self._open) >= MOST_SESSIONS:
            del self._open[min(self._open, key=lambda key: self._open[key].used)]
        self._open[_key(token)] = Session(under, now, now)
        return token

    def get(self, token: str, active: bool = True) -> Session:
        """The session *token* belongs to. A look the page takes by itself is not *active* use."""
        key = _key(token)
        session = self._open.get(key)
        if session is None:
            raise NotSignedIn
        if self._ended(session) or not self._still_good(session.under):
            del self._open[key]
            raise NotSignedIn
        if active:
            session.used = self._now()
        return session

    def end(self, token: str) -> None:
        self._open.pop(_key(token), None)

    def _ended(self, session: Session) -> bool:
        now = self._now()
        return now - session.used >= IDLE or now - session.started >= LONGEST


def _key(token: str) -> str:
    # Every real one is plain letters. Half a character, which JSON can hold, cannot be hashed.
    return hashlib.sha256(token.encode(errors="replace")).hexdigest()
