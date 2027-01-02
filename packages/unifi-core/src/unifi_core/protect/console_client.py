"""uiprotect's client, with the console's own JSON of live events."""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Any, Callable

from uiprotect import ProtectApiClient
from uiprotect.data import WSPacket

logger = logging.getLogger(__name__)

_KEPT_EVENTS = 500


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
        known = self._events.get(event_id, {})
        event = known | changes | {"id": event_id}
        if known.get("metadata") and changes.get("metadata"):
            event["metadata"] = known["metadata"] | changes["metadata"]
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
