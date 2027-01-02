"""uiprotect's client, with the console's own JSON of live events."""

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections import OrderedDict
from typing import Any, Callable

import aiohttp
from uiprotect import ProtectApiClient
from uiprotect.data import WSPacket

from unifi_core.login_cookies import LoginCookieJar

logger = logging.getLogger(__name__)

_KEPT_EVENTS = 500

# The login a request left with, so a 401 can tell an ended session from one a newer login replaced.
_sent_generation: contextvars.ContextVar[int | None] = contextvars.ContextVar("protect_login_generation", default=None)


def _merged(known: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """``known`` with the changes applied; an object keeps the fields the change does not mention.

    Lists are replaced, and so are objects keyed by zone or line number: a zone
    that is no longer sent is no longer active.
    """
    merged = known | changes
    for key, change in changes.items():
        before = known.get(key)
        if isinstance(change, dict) and isinstance(before, dict) and not any(name.isdigit() for name in before):
            merged[key] = _merged(before, change)
    return merged


class LiveEvents:
    """Puts the console's websocket frames about events together.

    The console announces an event once and then sends only what changed.
    """

    def __init__(self) -> None:
        self._events: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def take(self, frame: bytes) -> dict[str, Any] | None:
        """The whole event after this frame; None when the frame is not about an event we know the type of."""
        packet = WSPacket(frame)
        action = packet.action_frame.data
        if action.get("modelKey") != "event":
            return None
        event_id = action["id"]
        if action.get("action") == "remove":
            self._events.pop(event_id, None)
            return None
        changes = packet.data_frame.data
        if not changes:
            return None
        event = _merged(self._events.get(event_id, {}), changes) | {"id": event_id}
        if not event.get("type"):
            return None  # it began before we listened
        self._events[event_id] = event
        self._events.move_to_end(event_id)
        if len(self._events) > _KEPT_EVENTS:
            self._events.popitem(last=False)
        return event


class ConsoleClient(ProtectApiClient):
    """A uiprotect client that also passes on live events as the console sends them.

    uiprotect's own subscription delivers models that lose fields from release
    to release, and leaves out event types it does not know.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._live_events = LiveEvents()
        self._on_event: Callable[[dict[str, Any]], None] | None = None
        self._login_generation = 0
        self._reauth_lock = asyncio.Lock()

    async def get_session(self) -> aiohttp.ClientSession:
        """Keep the login cookie until the next login replaces it, also on a 401."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(cookie_jar=LoginCookieJar())
        return self._session

    async def authenticate(self) -> None:
        """Log in, and count the login so an older request's 401 does not undo it."""
        did_login = not self._auth_lock.locked()
        await super().authenticate()
        if did_login:
            self._login_generation += 1

    async def _reauthenticate(self) -> None:
        sent_generation = _sent_generation.get()
        if sent_generation is not None and sent_generation != self._login_generation:
            return  # A newer login is already in place; a 401 for the older session leaves it alone.
        async with self._reauth_lock:
            if sent_generation is not None and sent_generation != self._login_generation:
                return
            await super()._reauthenticate()

    async def _auth_websocket(self, force: bool) -> dict[str, str] | None:
        headers = await super()._auth_websocket(force)
        # The live events keep one task for days: a 401 is about the login of this attempt, not of the first one.
        _sent_generation.set(self._login_generation)
        return headers

    async def _paced_request(self, *args: Any, **kwargs: Any) -> Any:
        # The generation the request is sent with is what a 401 for it refers to.
        _sent_generation.set(self._login_generation)
        return await super()._paced_request(*args, **kwargs)

    async def _update_last_token_cookie(self, response: aiohttp.ClientResponse) -> None:
        token = response.cookies.get(self._cookiename)
        if token is not None and not token.value:
            return  # A console empties the cookie with a 401; that answer must not replace a newer login.
        await super()._update_last_token_cookie(response)

    def subscribe_event_json(self, on_event: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Call ``on_event`` with every new state of an event until the returned function is called."""
        self._on_event = on_event
        unsubscribe = self.subscribe_websocket(lambda _message: None)

        def stop() -> None:
            self._on_event = None
            unsubscribe()

        return stop

    def _process_ws_message(self, msg: Any) -> None:
        if self._on_event is not None:
            try:
                event = self._live_events.take(msg.data)
                if event is not None:
                    self._on_event(event)
            except Exception:
                logger.debug("[protect-client] Error reading a live event", exc_info=True)
        super()._process_ws_message(msg)
