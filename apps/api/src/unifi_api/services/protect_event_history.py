"""Pages of the Protect event history, shared by the REST routes and GraphQL.

The history is far larger than one read, so a cursor names a position in it and
the event manager continues from there. ``services.pagination.paginate`` is for
lists a manager returns whole.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from unifi_core.protect.managers.event_manager import EventPosition

from unifi_api.services.pagination import Cursor, InvalidCursor

_EPOCH = datetime.fromtimestamp(0, tz=timezone.utc)


def decode_position(cursor: str | None) -> EventPosition | None:
    """Read a cursor. REST cursors issued before the two surfaces shared one format hold an ISO start time."""
    if not cursor:
        return None
    decoded = Cursor.decode(cursor)
    start = decoded.last_ts
    if isinstance(start, str):
        try:
            start = (datetime.fromisoformat(start) - _EPOCH) // timedelta(milliseconds=1)
        except (TypeError, ValueError):
            start = None
    if not isinstance(start, int) or start < 0:
        raise InvalidCursor("cursor does not name a position in the event history")
    return EventPosition(start, str(decoded.last_id))


async def read_page(read: Any, *, limit: int, cursor: str | None, **filters: Any) -> tuple[list[dict], str | None]:
    """Return one page from an event manager's history method, and the cursor for the next."""
    rows, following = await read(limit=limit, before=decode_position(cursor), **filters)
    return rows, Cursor(last_id=following.event_id, last_ts=following.start_ms).encode() if following else None
