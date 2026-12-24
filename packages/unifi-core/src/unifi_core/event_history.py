"""Read an event log a page at a time, newest first, shared by every product.

The logs are far larger than one read, and they grow while a caller pages.
Paging by offset therefore repeats or skips rows. A page here continues from a
position, the start time and id of an event, which later events do not move.

Each product supplies only how to read one batch: the newest rows up to and
including a time.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, NamedTuple

from unifi_core.exceptions import UniFiMalformedResponseError

logger = logging.getLogger(__name__)

# Batches start small and double up to the largest, so an ordinary page is one
# cheap request. A filter that matches little stops after this many batches, or
# starts no more once this many seconds have passed.
_BATCH_MIN = 100
_BATCH_MAX = 1000
_BATCHES = 6
_SECONDS = 5.0
# Rows read beyond the limit, so leaving out the oldest group rarely costs a second read.
_SPARE = 25


class EventPosition(NamedTuple):
    """A place in an event history, which runs newest first by start time and then id.

    An empty id is the place just past every event that starts at ``start_ms``.
    """

    start_ms: int
    event_id: str


class EventHistoryPage(NamedTuple):
    """Rows of the event history, and where the next page continues.

    ``next_before`` is ``None`` only when the history holds nothing further. A
    page can be short, or empty, and still have one: the read stopped looking
    before the filter matched enough rows.
    """

    rows: list[dict[str, Any]]
    next_before: EventPosition | None


class EventBatch(NamedTuple):
    """The newest rows up to a time, and whether older ones were left behind."""

    rows: list[dict[str, Any]]
    has_more: bool


# Reads up to ``batch`` of the newest rows whose start time is at most ``until_ms``;
# ``None`` asks for the newest rows of all, whatever this host's clock says.
ReadBatch = Callable[[int | None, int], Awaitable[EventBatch]]


async def read_event_history(
    read: ReadBatch,
    *,
    position: Callable[[dict[str, Any]], EventPosition],
    limit: int,
    before: EventPosition | None,
    keep: Callable[[dict[str, Any]], bool] = lambda row: True,
    unbounded_max: int = _BATCH_MAX,
) -> EventHistoryPage:
    """Return the ``limit`` newest rows that ``keep`` accepts and that come after ``before``.

    ``unbounded_max`` is the largest batch the source answers without a time.
    """
    if limit <= 0:
        return EventHistoryPage([], None)
    until_ms: int | None = None
    if before is not None:
        # No id sorts below the empty one, so nothing at that start time is left.
        until_ms = before.start_ms if before.event_id else before.start_ms - 1
    batch = min(max(limit + _SPARE, _BATCH_MIN), _BATCH_MAX)
    matched: list[dict[str, Any]] = []
    started = time.monotonic()
    for _ in range(_BATCHES):
        size = min(batch, unbounded_max) if until_ms is None else batch
        rows, until_ms = await _read_whole_starts(read, position, until_ms, size)
        matched += [
            row
            for row in sorted(rows, key=position, reverse=True)
            if (before is None or position(row) < before) and keep(row)
        ]
        if until_ms is None or len(matched) >= limit or time.monotonic() - started > _SECONDS:
            break
        batch = min(batch * 2, _BATCH_MAX)

    if len(matched) > limit:
        matched = matched[:limit]
        return EventHistoryPage(matched, position(matched[-1]))
    return EventHistoryPage(matched, EventPosition(until_ms + 1, "") if until_ms is not None else None)


async def _read_whole_starts(
    read: ReadBatch,
    position: Callable[[dict[str, Any]], EventPosition],
    until_ms: int | None,
    batch: int,
) -> tuple[list[dict[str, Any]], int | None]:
    """Read about ``batch`` rows up to ``until_ms``, never part of a group sharing a start time.

    Events that share a start time come in no fixed order, so the group at the
    edge of a full read may be incomplete. It is left out, and the returned
    bound, where the next read continues, includes it. The bound is ``None``
    once nothing older is left.
    """
    while True:
        rows, has_more = await read(until_ms, batch)
        if not has_more or not rows:
            return rows, None
        starts = [position(row).start_ms for row in rows]
        edge = min(starts)
        if edge <= 0:
            # Without a time there is no telling where to continue, and guessing would skip events.
            raise UniFiMalformedResponseError("An event in the log has no time")
        whole = [row for row, start in zip(rows, starts) if start > edge]
        if whole:
            return whole, edge
        if batch >= _BATCH_MAX:
            logger.warning("[event-history] More than %s events share one start time; some are left out", len(rows))
            return rows, edge - 1
        until_ms, batch = edge, _BATCH_MAX
