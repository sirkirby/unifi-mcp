"""What a page can ask of its home, and what it is told, however the two are connected.

``server.py`` brings requests from the home network. A path is there only for the way in that offers it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from unifi_mcp_home.page import access
from unifi_mcp_home.page.door import Door, Refused, Wait
from unifi_mcp_home.page.operations import BadRequest, Later, Operations, Outdated, Problem
from unifi_mcp_home.page.sessions import NotSignedIn, Sessions

logger = logging.getLogger("unifi-mcp-home")

QUIET = 60
CALL = "/call/"

Answer = tuple[int, dict]


@dataclass(frozen=True)
class Ask:
    """One request: who asks, what they sent, and whether they are surely on the home network."""

    token: str = field(repr=False)
    # Read only when it is wanted, so nobody can send much before they are known.
    given: Callable[[], Awaitable[dict]] = field(repr=False)
    nearby: bool = False

    async def texts(self, *names: str) -> list[str]:
        given = await self.given()
        if set(given) != set(names) or not all(isinstance(text, str) and len(text) <= 1000 for text in given.values()):
            raise BadRequest(f"This takes {' and '.join(names)}.")
        return [given[name] for name in names]


class Sparingly:
    """Says each thing in the log once a minute at most, for what anyone can cause."""

    def __init__(self) -> None:
        self._more: dict[str, int] = {}

    def warn(self, what: str) -> None:
        if what in self._more:
            self._more[what] += 1
            return
        logger.warning("%s", what)
        self._more[what] = 0
        asyncio.get_running_loop().call_later(QUIET, self._sum_up, what)

    def _sum_up(self, what: str) -> None:
        if more := self._more.pop(what):
            logger.warning("%s: %s more times since then", what, more)


def as_given(raw: str | bytes) -> dict:
    """What was sent along, from JSON."""
    try:
        given = json.loads(raw)
        # JSON can hold halves of characters, which are no text and cannot be hashed or saved.
        json.dumps(given, ensure_ascii=False).encode()
    except (ValueError, RecursionError):
        given = None
    if not isinstance(given, dict):
        raise BadRequest("That is not a JSON object.")
    return given


def problem(status: int, kind: str, message: str, **more: object) -> Answer:
    return status, {"error": kind, "message": message, **more}


class Asks:
    """What someone who is signed in can ask. Each way in adds how to get there."""

    def __init__(self, sessions: Sessions, operations: Operations) -> None:
        self.log = Sparingly()
        self._sessions, self._operations = sessions, operations
        self._paths: dict[str, Callable[[Ask], Awaitable[dict]]] = {"/sign-out": self._sign_out}

    async def answer(self, path: str, ask: Ask) -> Answer:
        """A status and what to say. Nothing that was sent is in an answer or the log."""
        try:
            if path.startswith(CALL):
                return 200, await self._call(path.removeprefix(CALL), ask)
            if path not in self._paths:
                return problem(404, "bad_request", "There is nothing here.")
            return 200, await self._paths[path](ask)
        except NotSignedIn:
            return problem(401, "signed_out", "You were signed out. Sign in again.")
        except Wait as error:
            return problem(429, "wait", str(error), seconds=error.seconds)
        except Refused as error:
            return problem(403, "refused", str(error))
        except BadRequest as error:
            return problem(400, "bad_request", str(error))
        except Outdated as error:
            return problem(409, "outdated", str(error))
        except Later as error:
            return problem(422, "later", str(error), seconds=error.seconds)
        except Problem as error:
            return problem(422, "problem", str(error))
        except access.home.SettingsError as error:
            return problem(503, "busy", str(error))
        except (TimeoutError, ConnectionError):
            return problem(408, "bad_request", "The request did not arrive.")
        except Exception as error:
            # Its text could hold what was typed.
            self.log.warn(f"The control page failed on a request ({type(error).__name__})")
            return problem(500, "failed", "Something went wrong. Nothing was saved. Reload the page.")

    async def _call(self, name: str, ask: Ask) -> dict:
        session = self._sessions.get(ask.token, active=not self._operations.is_passive(name))
        return await self._operations.call(session, name, await ask.given())

    async def _sign_out(self, ask: Ask) -> dict:
        self._sessions.end(ask.token)
        return {}

    async def _let_in(self, entering: Awaitable[str], how: str) -> dict:
        try:
            token = await entering
        except Refused:
            self.log.warn(f"Someone was refused at the control page ({how})")
            raise
        logger.info("Someone signed in to the control page (%s)", how)
        return {"session": token}


class AtHome(Asks):
    """From the home network, with the password or a one-time code from the terminal."""

    def __init__(self, door: Door, operations: Operations) -> None:
        super().__init__(door.sessions, operations)
        self._door = door
        self._paths |= {
            "/way-in": self._way_in,
            "/first-password": self._first_password,
            "/sign-in": self._with_password,
            "/sign-in-with-code": self._with_code,
            "/password": self._change_password,
        }

    async def _way_in(self, _ask: Ask) -> dict:
        return {"way": await asyncio.to_thread(self._door.way_in)}

    async def _first_password(self, ask: Ask) -> dict:
        [password] = await ask.texts("password")
        return await self._let_in(self._door.first_password(password, ask.nearby), "first password")

    async def _with_password(self, ask: Ask) -> dict:
        return await self._let_in(self._door.with_password(*await ask.texts("password")), "password")

    async def _with_code(self, ask: Ask) -> dict:
        return await self._let_in(self._door.with_code(*await ask.texts("code")), "one-time code")

    async def _change_password(self, ask: Ask) -> dict:
        self._sessions.get(ask.token)
        await self._door.change_password(ask.token, *await ask.texts("current", "new"))
        self._operations.end_codes()
        logger.info("The control page's password was changed")
        return {}
