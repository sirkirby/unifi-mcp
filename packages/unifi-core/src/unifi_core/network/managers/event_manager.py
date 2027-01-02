"""Event Manager for UniFi Network MCP server.

Manages event log and alarm operations using the v2 system-log API
(UniFi Network 10.x+). Falls back to legacy /stat/event for older controllers.
"""

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import aiohttp
from aiounifi.models.api import ApiRequest, ApiRequestV2
from aiounifi.models.message import MessageKey

from unifi_core.event_history import EventBatch, EventHistoryPage, EventPosition, content_id, read_event_history
from unifi_core.exceptions import (
    UniFiAuthError,
    UniFiConnectionError,
    UniFiMalformedResponseError,
    UniFiOperationError,
    UniFiPermissionError,
    UniFiRateLimitError,
    http_status,
)
from unifi_core.mac import mac_equal
from unifi_core.network.managers.connection_manager import ConnectionManager, response_status
from unifi_core.request_budget import RequestBudgetSpent, create_uncharged_task
from unifi_core.source_page import SourcePage
from unifi_core.support_bundle import ErrorCategory, classify_error

logger = logging.getLogger("unifi-network-mcp")

_monotonic = time.monotonic
# Statuses meaning "this controller has no such endpoint"; anything else is inconclusive.
_V2_UNSUPPORTED_STATUSES = frozenset({404, 405, 501})
_V2_PROBE_BACKOFF_BASE = 30.0
_V2_PROBE_BACKOFF_MAX = 300.0
_V2_PROBE_MAX_FAILURES = 32


_V2_ENVELOPE_KEYS = frozenset(
    {"data", "logs", "total_element_count", "totalElementCount", "total_page_count", "totalPageCount"}
)
_V2_CRITICAL_ROW_KEYS = frozenset({"category", "event", "severity", "message_raw", "title_raw"})
_LEGACY_EVENTS_CAP = 3000
_V2_PAGE_CAP = 100


@dataclass(frozen=True)
class _V2Page:
    rows: List[Any]
    total_elements: Optional[int]
    total_pages: Optional[int]


def _count(envelope: Dict[str, Any], *keys: str) -> Optional[int]:
    for key in keys:
        value = envelope.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return None


def _v2_page(response: Any, endpoint: str) -> _V2Page:
    """Read one v2 system-log envelope, or raise on any shape it cannot read.

    ``ApiRequestV2.decode`` wraps an object body as ``[body]`` and
    ``ConnectionManager.request`` returns that list, so the envelope arrives
    as the single element of a list (tests may pass the bare object). The
    critical endpoint also returns bare row lists, which carry no totals, so
    their counts stay unknown; other endpoints require an envelope whose rows
    are under ``data`` or ``logs``. Unknown envelopes and non-list collections
    are malformed, never empty.
    """
    envelope: Any = response
    if isinstance(response, list):
        if endpoint == "/system-log/critical":
            if not response:
                return _V2Page(rows=[], total_elements=0, total_pages=1)
            if not all(isinstance(item, dict) for item in response):
                raise UniFiMalformedResponseError(f"Unexpected response shape from {endpoint}")
            envelope_items = [bool(_V2_ENVELOPE_KEYS & item.keys()) for item in response]
            if any(envelope_items):
                if not all(envelope_items) or len(response) != 1:
                    raise UniFiMalformedResponseError(f"Unexpected response shape from {endpoint}")
                envelope = response[0]
            else:
                if any(not _V2_CRITICAL_ROW_KEYS & item.keys() for item in response):
                    raise UniFiMalformedResponseError(f"Unexpected response shape from {endpoint}")
                return _V2Page(rows=response, total_elements=None, total_pages=None)
        else:
            if len(response) != 1 or not isinstance(response[0], dict):
                raise UniFiMalformedResponseError(f"Unexpected response shape from {endpoint}")
            envelope = response[0]
    if not isinstance(envelope, dict) or not _V2_ENVELOPE_KEYS & envelope.keys():
        raise UniFiMalformedResponseError(f"Unexpected response shape from {endpoint}")
    key = "data" if "data" in envelope else "logs" if "logs" in envelope else None
    rows = envelope[key] if key is not None else []
    if not isinstance(rows, list):
        raise UniFiMalformedResponseError(f"Unexpected response shape from {endpoint}")
    if key is None and _count(envelope, "total_element_count", "totalElementCount") != 0:
        # Counts without a collection only describe an empty result when they say zero.
        raise UniFiMalformedResponseError(f"Unexpected response shape from {endpoint}")
    return _V2Page(
        rows=rows,
        total_elements=_count(envelope, "total_element_count", "totalElementCount"),
        total_pages=_count(envelope, "total_page_count", "totalPageCount"),
    )


def _v2_has_more(page: _V2Page, page_number: int, page_size: int) -> Optional[bool]:
    """Whether pages follow ``page_number``: from the page count when reported, else from a short page.

    ``None`` when nothing shows either, including rows on a page past the
    reported count, which contradict it.
    """
    if page.total_pages is not None:
        if page.rows and page_number >= page.total_pages:
            return None
        return page_number + 1 < page.total_pages
    return False if 0 < page_size and len(page.rows) < page_size else None


def _legacy_rows(response: Any, endpoint: str) -> List[Any]:
    """Return legacy ``data`` rows, or raise when the envelope carries none."""
    if isinstance(response, list):
        return response
    if isinstance(response, dict) and isinstance(response.get("data"), list):
        return response["data"]
    raise UniFiMalformedResponseError(f"Unexpected response shape from {endpoint}")


def _records_or_raise(page: SourcePage, endpoint: str) -> List[Dict[str, Any]]:
    """List callers get readable rows only; an unreadable row fails the read instead of vanishing."""
    if page.malformed:
        raise UniFiMalformedResponseError(f"Unreadable rows in response from {endpoint}")
    return page.records


# After every event there will be (the year 2100). A bound taken from this host's clock
# would hide the newest events, or all of them, when that clock is wrong.
_END_OF_LOG_MS = 4_102_444_800_000


def event_position(row: Dict[str, Any]) -> EventPosition:
    """Where a v2 (``timestamp``, ``id``) or legacy (``time``, ``_id``) row sits in the event log."""
    start = row.get("time") or row.get("timestamp")
    is_time = isinstance(start, (int, float)) and not isinstance(start, bool)
    return EventPosition(int(start) if is_time else 0, str(row.get("_id") or row.get("id") or content_id(row)))


async def read_system_log_batch(
    connection: ConnectionManager,
    until_ms: Optional[int],
    size: int,
    *,
    unwrap: Callable[[Any], _V2Page] = lambda response: _v2_page(response, "/system-log/all"),
    **filters: Any,
) -> EventBatch:
    """Ask the v2 system log for the events up to ``until_ms`` that match ``filters``, in one request."""
    until_ms = _END_OF_LOG_MS if until_ms is None else until_ms
    payload = {"timestampFrom": 0, "timestampTo": until_ms, **filters, "pageNumber": 0, "pageSize": size}
    page = unwrap(await connection.request(ApiRequestV2(method="post", path="/system-log/all", data=payload)))
    if page.total_elements is None and page.total_pages is None:
        # Without counts, a page as long as the shortest cap may have been cut there.
        return EventBatch(page.rows, has_more=len(page.rows) >= min(size, _V2_PAGE_CAP))
    return EventBatch(page.rows, page.total_elements, _v2_has_more(page, 0, size))


async def read_legacy_history(rows: List[Any], *, limit: int, before: Optional[EventPosition]) -> EventHistoryPage:
    """Page the one read a legacy endpoint gives, which has no end bound to continue from.

    When that read is full, older events may exist that it cannot reach. Every
    row is still served, and only asking for more after the last one fails.
    """

    async def read(until_ms: Optional[int], size: int) -> EventBatch:
        return EventBatch(rows, has_more=False)

    page = await read_event_history(read, position=event_position, limit=limit, before=before)
    if len(rows) < _LEGACY_EVENTS_CAP or page.next_before is not None or limit <= 0:
        return page
    if not page.rows:
        raise UniFiOperationError(
            f"This controller lists only its newest {_LEGACY_EVENTS_CAP} events and cannot continue past them"
        )
    return EventHistoryPage(page.rows, event_position(page.rows[-1]))


def _safe_status(error: BaseException) -> Optional[int]:
    try:
        category_status = classify_error(error)[1]
    except Exception:
        category_status = None
    if category_status is None:
        try:
            category_status = http_status(error)
        except Exception:
            category_status = None
    if isinstance(category_status, int) and not isinstance(category_status, bool) and 100 <= category_status <= 599:
        return category_status
    return None


_SAFE_ERROR_CLASSES = {
    ErrorCategory.AUTHENTICATION: UniFiAuthError,
    ErrorCategory.PERMISSION: UniFiPermissionError,
    ErrorCategory.RATE_LIMITED: UniFiRateLimitError,
    ErrorCategory.TIMEOUT: TimeoutError,
    ErrorCategory.CONNECTION: UniFiConnectionError,
}


def _describe_failure(error: BaseException) -> str:
    """Exception class and HTTP status only; controller text never leaves the manager."""
    status = _safe_status(error)
    return f"{type(error).__name__}, HTTP {status}" if status is not None else type(error).__name__


def safe_request_error(operation: str, error: BaseException, *, note: str = "") -> Exception:
    """Translate a controller failure into fixed operation and class text.

    The returned exception keeps the failure's category (authentication,
    permission, rate limit, timeout, connection) and HTTP status so callers can
    still classify it, but carries no controller text. Raise it ``from None``.
    """
    try:
        category = classify_error(error)[0]
    except Exception:
        category = ErrorCategory.UNKNOWN
    status = _safe_status(error)
    message = f"{operation} failed ({_describe_failure(error)}).{note}"
    if status is not None:
        # Keeps HTTP-status classification working on the fixed text.
        message += f" Controller call received {status}."
    translated = _SAFE_ERROR_CLASSES.get(category, UniFiOperationError)(message)
    translated.status = status  # type: ignore[attr-defined]
    return translated


def _positive_config_int(value: Any, env_var: str) -> int:
    """Parse a positive integer while naming the operator-facing setting."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(f"{env_var} must be a positive integer")
    try:
        parsed = int(value)
    except ValueError:
        raise ValueError(f"{env_var} must be a positive integer") from None
    if parsed <= 0:
        raise ValueError(f"{env_var} must be a positive integer")
    return parsed


class _ListenerStateError(ConnectionError):
    """An internal listener diagnostic constructed only from fixed messages."""


# ---------------------------------------------------------------------------
# EventBuffer
# ---------------------------------------------------------------------------


class EventBuffer:
    """Ring buffer for recent network events received via websocket.

    Same contract as protect/access EventBuffer. Events are stored as plain
    dicts with a ``_buffered_at`` timestamp for TTL-based lazy expiration.
    """

    def __init__(self, max_size: int = 100, ttl_seconds: int = 300) -> None:
        self._buffer: deque[dict[str, Any]] = deque(maxlen=max_size)
        self._ttl = ttl_seconds

    @property
    def capacity(self) -> int:
        return self._buffer.maxlen or 0

    def add(self, event: dict[str, Any]) -> None:
        """Add *event* to the buffer, stamping it with the current time."""
        event = {**event, "_buffered_at": time.time()}
        self._buffer.append(event)

    def get_recent(
        self,
        event_type: str | None = None,
        mac: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return most-recent-first events, filtered and TTL-aged."""
        cutoff = time.time() - self._ttl
        out: list[dict[str, Any]] = []
        for event in reversed(self._buffer):
            if limit is not None and len(out) >= limit:
                break
            if event.get("_buffered_at", 0) < cutoff:
                continue
            if event_type and event.get("key") != event_type:
                continue
            if mac and not mac_equal(event.get("mac"), mac):
                continue
            out.append(event)
        return out

    def clear(self) -> None:
        """Remove all events from the buffer."""
        self._buffer.clear()

    def __len__(self) -> int:
        return len(self._buffer)


# Default categories for the system-log v2 API
_DEFAULT_CATEGORIES = [
    "CLIENT_DEVICES",
    "INTERNET_AND_WAN",
    "POWER",
    "SECURITY",
    "UNIFI_DEVICES",
    "SOFTWARE_UPDATES",
    "UNIFI_ETHERNET_PORTS",
    "VPN",
]

# Default severities
_DEFAULT_SEVERITIES = ["LOW", "MEDIUM", "HIGH", "VERY_HIGH"]

# What ``get_events`` sends on the v2 path when the caller names no categories
# or severities; evidence records them as the filters actually applied.
DEFAULT_EVENT_CATEGORIES: tuple[str, ...] = tuple(_DEFAULT_CATEGORIES)
DEFAULT_EVENT_SEVERITIES: tuple[str, ...] = tuple(_DEFAULT_SEVERITIES)


class EventManager:
    """Manages event log operations on the UniFi Controller.

    REST query surface (existing) plus websocket buffer + per-subscriber
    fan-out (new in Phase 4B). Mirrors the protect/access EventManager
    contract: ``start_listening`` opens the websocket and registers an
    ``_on_ws_event`` handler with ``aiounifi.Controller.messages`` (the
    upstream MessageHandler subscribe pattern), events are normalized into
    a stable network-event dict shape, written to a TTL ring buffer, and
    fanned out to every callback registered via ``add_subscriber``.
    """

    def __init__(
        self,
        connection_manager: ConnectionManager,
        config: dict | None = None,
    ) -> None:
        cfg = config or {}
        self._connection = connection_manager
        self._cm = connection_manager  # alias mirroring protect/access naming
        self._use_v2: bool | None = None  # Auto-detect on first call
        # Why the v2 probe failed, when it did. Newer controllers have removed the
        # legacy paths this falls back to, so a failed probe resurfaces later as a
        # bare 404 from an endpoint the caller never asked for.
        self._v2_probe_error: str | None = None
        # A transient probe failure leaves ``_use_v2`` unset and schedules the next
        # probe; only success (True) or a definitive "no such endpoint" (False) is cached.
        self._v2_probe_failures = 0
        self._v2_next_probe_at = 0.0
        self._v2_probe_lock = asyncio.Lock()
        self._buffer = EventBuffer(
            max_size=_positive_config_int(cfg.get("buffer_size", 100), "UNIFI_NETWORK_EVENT_BUFFER_SIZE"),
            ttl_seconds=_positive_config_int(cfg.get("buffer_ttl_seconds", 300), "UNIFI_NETWORK_EVENT_BUFFER_TTL"),
        )
        self._subscribers: list[Callable[[dict], None]] = []
        self._ws_unsub: Callable[[], None] | None = None
        self._subscribed_controller: Any = None
        self._ws_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._closed = False
        self._last_error: str | None = None
        self._attach_failures = 0
        self._clock = time.monotonic  # injectable for tests; the loop's clock is untouched
        # The socket currently being attached: aiounifi's connectivity object
        # (it stamps ws_message_received on every frame) and the stamp it held
        # when this attempt began. None outside an attempt (backoff, stopped).
        self._ws_connectivity: Any = None
        self._ws_frame_baseline: Any = None

    # ------------------------------------------------------------------
    # Websocket lifecycle
    # ------------------------------------------------------------------

    # Reconnect backoff bounds, in seconds, and how long a socket must stay
    # attached before the backoff resets (a peer that accepts then closes at
    # once must not be polled every second).
    _BACKOFF_INITIAL = 1.0
    _BACKOFF_MAX = 60.0
    _STABLE_SECONDS = 5.0

    @property
    def is_listening(self) -> bool:
        """True while the background websocket task is alive."""
        return self._ws_task is not None and not self._ws_task.done()

    @property
    def attached(self) -> bool:
        """True only while a frame has been received on the socket now open.

        A running task is not an open socket: a controller that holds the
        handshake, rejects it, or accepts and closes at once keeps the task
        alive and the buffer empty. aiounifi exposes no open/close callback,
        but it stamps ``ws_message_received`` on every frame, and the
        controller sends sync frames continuously, so a stamp that changed
        since the current attempt began is the confirmation (a stamp left by
        an earlier socket does not count). Cleared the moment
        ``start_websocket`` returns or raises, for the whole backoff.
        """
        if not self.is_listening or self._ws_connectivity is None:
            return False
        return getattr(self._ws_connectivity, "ws_message_received", None) != self._ws_frame_baseline

    @property
    def last_error(self) -> str | None:
        """Class (and HTTP status) of the last attach failure, or ``None``."""
        return self._last_error

    async def start_listening(self) -> None:
        """Subscribe to event/alert messages and run the websocket in the background.

        aiounifi exposes events through ``Controller.messages`` (a
        ``MessageHandler``); ``messages.subscribe(callback, message_filter)``
        returns an unsubscribe callable. ``Controller.start_websocket()`` is
        the blocking receive loop with no reconnect of its own, so it runs in
        a task that reconnects with backoff, re-subscribes when a reconnect
        replaces the Controller object, and re-logs-in when the handshake is
        rejected (aiounifi reuses the cookie captured at login). Idempotent.
        """
        if self.is_listening:
            return
        if self._closed:
            # Stopped by its owner (shutdown, or the API dropping the manager
            # on credential rotation); a late caller must not revive it.
            logger.debug("[network-event-mgr] start_listening ignored on a stopped manager")
            return
        self._stopping = False
        self._subscribe(self._cm.controller)
        # Uncharged: a websocket started while a bounded read runs must never draw on its budget.
        self._ws_task = create_uncharged_task(self._run_websocket(), name="network-event-websocket")
        self._ws_task.add_done_callback(self._on_task_done)
        logger.info("[network-event-mgr] websocket listener started")

    async def stop_listening(self) -> None:
        """Stop the background websocket task and drop the subscription.

        The subscription is released in ``finally``: a cancellation aimed at
        the stopping caller (a second interrupt at shutdown) still propagates,
        but never leaves the controller holding our callback.
        """
        self._stopping = True
        self._closed = True
        task, self._ws_task = self._ws_task, None
        try:
            if task is not None and not task.done():
                current = asyncio.current_task()
                cancelling_before = current.cancelling() if current is not None else 0
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    # Re-raise when the cancellation was aimed at the caller,
                    # not at the task we just cancelled.
                    if current is not None and current.cancelling() > cancelling_before:
                        raise
                except Exception as exc:
                    logger.error("[network-event-mgr] websocket loop ended with %s", type(exc).__name__)
        finally:
            self._unsubscribe()
            self._socket_closed()
            self._last_error = None
            if task is not None:
                logger.info("[network-event-mgr] websocket listener stopped")

    def _socket_closed(self) -> None:
        """Forget the current attempt: nothing is attached until the next frame."""
        self._ws_connectivity = None
        self._ws_frame_baseline = None

    @staticmethod
    def _on_task_done(task: "asyncio.Task[None]") -> None:
        """Nothing in the loop should escape; if something does, say so now."""
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("[network-event-mgr] websocket task died: %s", type(exc).__name__)

    def _subscribe(self, controller: Any) -> None:
        """Bind the message subscription to *controller*, releasing any previous one."""
        if controller is None or controller is self._subscribed_controller:
            return
        self._unsubscribe()
        self._ws_unsub = controller.messages.subscribe(
            self._on_ws_event,
            (MessageKey.EVENT, MessageKey.ALERT),
        )
        self._subscribed_controller = controller

    def _unsubscribe(self) -> None:
        if self._ws_unsub is not None:
            try:
                self._ws_unsub()
            except Exception as exc:
                logger.debug("[network-event-mgr] error unsubscribing: %s", type(exc).__name__)
        self._ws_unsub = None
        self._subscribed_controller = None

    @staticmethod
    def _is_rejected_handshake(exc: BaseException) -> bool:
        return isinstance(exc, aiohttp.WSServerHandshakeError) and exc.status in (401, 403)

    @staticmethod
    def _describe(exc: BaseException) -> str:
        """Class name and handshake status; exception messages can contain private data."""
        if isinstance(exc, aiohttp.WSServerHandshakeError):
            return f"{type(exc).__name__} (HTTP {exc.status})"
        if isinstance(exc, _ListenerStateError):
            return f"ConnectionError ({exc})"
        return type(exc).__name__

    async def _run_websocket(self) -> None:
        """Keep the websocket attached until stopped.

        The loop never spins against the controller: while the connection
        manager's reconnect circuit is open it only sleeps, and every failure
        backs off (doubling to ``_BACKOFF_MAX``) until an attach succeeds. A
        rejected handshake (401/403) triggers a rate-limited re-login, since
        aiounifi reuses the cookie captured at login.
        """
        backoff = self._BACKOFF_INITIAL
        while not self._stopping:
            needs_reauth = False
            try:
                # The circuit half-opens on a timer; ``reconnect_blocked``
                # stays latched until a login succeeds, so it must not gate
                # the retry or an expired cool-down would never be tried.
                if self._cm.reconnect_cooldown_active:
                    raise _ListenerStateError("reconnect circuit open")
                # ``is True`` keeps test doubles, whose attributes are mocks, inert.
                if self._cm.login_waits_for_a_call is True:
                    raise _ListenerStateError("the login is read with the next tool call")
                if not await self._cm.ensure_session_connected():
                    raise _ListenerStateError("controller not connected")
                controller = self._cm.controller
                if controller is None:
                    raise _ListenerStateError("controller not available")
                self._subscribe(controller)
                self._last_error = None
                attached_at = self._clock()
                self._ws_connectivity = getattr(controller, "connectivity", None)
                self._ws_frame_baseline = getattr(self._ws_connectivity, "ws_message_received", None)
                try:
                    await controller.start_websocket()
                finally:
                    stable = self.attached and self._clock() - attached_at >= self._STABLE_SECONDS
                    if stable:
                        backoff = self._BACKOFF_INITIAL
                        self._attach_failures = 0
                    # Returned or raised: the socket is closed either way, and
                    # nothing is attached until the next attempt's first frame.
                    self._socket_closed()
                # Closed by the peer without an error. Only a socket that
                # stayed up counts as a success; an accept-then-close is a
                # failed attach and backs off like one.
                if not stable:
                    raise _ListenerStateError("closed by the controller before it was stable")
                backoff = self._BACKOFF_INITIAL
                self._attach_failures = 0
                logger.info("[network-event-mgr] websocket closed by the controller; reconnecting")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = self._describe(exc)
                self._attach_failures += 1
                needs_reauth = self._is_rejected_handshake(exc)
                if backoff >= self._BACKOFF_MAX and self._attach_failures == self._failures_at_max_backoff():
                    logger.error(
                        "[network-event-mgr] websocket has not attached after %d attempts (%s); "
                        "unifi_recent_events will stay empty until it does",
                        self._attach_failures,
                        self._last_error,
                    )
                else:
                    logger.warning(
                        "[network-event-mgr] websocket attach failed (%s); retrying in %.0fs",
                        self._last_error,
                        backoff,
                    )
            if self._stopping:
                break
            if needs_reauth:
                await self._reauthenticate_quietly()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self._BACKOFF_MAX)

    def _failures_at_max_backoff(self) -> int:
        """The attempt count at which backoff first reaches its cap (escalate once)."""
        steps, value = 0, self._BACKOFF_INITIAL
        while value < self._BACKOFF_MAX:
            value *= 2
            steps += 1
        return steps + 1

    async def _reauthenticate_quietly(self) -> None:
        """Rate-limit re-login after rejection; failures must not end the loop."""
        try:
            ok = await self._cm.reauthenticate()
        except Exception as exc:
            logger.warning("[network-event-mgr] re-authentication failed: %s", type(exc).__name__)
            return
        if not ok:
            logger.warning("[network-event-mgr] re-authentication failed; the reconnect circuit may be open")

    # ------------------------------------------------------------------
    # Event ingestion + fan-out
    # ------------------------------------------------------------------

    def _on_ws_event(self, event_obj: Any) -> None:
        """Normalize, buffer, and fan out a websocket event.

        Accepts either an aiounifi ``Message`` (with ``.data``), a raw dict,
        or anything exposing a ``.raw`` attribute. Subscribers receive the
        buffered dict (with ``_buffered_at`` stamped).
        """
        try:
            event = self._normalize_event(event_obj)
            if event is None:
                return
            self._buffer.add(event)
            stored = next(iter(self._buffer.get_recent(limit=1)), event)
            for cb in list(self._subscribers):
                try:
                    cb(stored)
                except Exception:
                    logger.debug(
                        "[network-event-mgr] subscriber callback failed",
                        exc_info=True,
                    )
        except Exception:
            logger.debug("[network-event-mgr] error processing ws event", exc_info=True)

    def _normalize_event(self, event_obj: Any) -> dict | None:
        """Convert an aiounifi Message / dict / Event into the stable shape."""
        if isinstance(event_obj, dict):
            raw = event_obj
        else:
            # aiounifi.Message exposes the event payload via `.data`
            raw = getattr(event_obj, "data", None)
            if raw is None:
                raw = getattr(event_obj, "raw", None)
        if not isinstance(raw, dict):
            return None
        return {
            "id": raw.get("_id") or raw.get("id"),
            "key": raw.get("key"),
            "msg": raw.get("msg"),
            "severity": raw.get("severity"),
            "time": raw.get("time"),
            "mac": raw.get("user") or raw.get("ap") or raw.get("sw") or raw.get("gw"),
            "ip": raw.get("ip"),
        }

    # ------------------------------------------------------------------
    # Subscriber management
    # ------------------------------------------------------------------

    def add_subscriber(self, cb: Callable[[dict], None]) -> Callable[[], None]:
        """Register *cb* to receive every event after it is buffered.

        Returns an unsubscribe callable.
        """
        self._subscribers.append(cb)

        def _unsub() -> None:
            try:
                self._subscribers.remove(cb)
            except ValueError:
                pass

        return _unsub

    # ------------------------------------------------------------------
    # Buffer access
    # ------------------------------------------------------------------

    def get_recent_from_buffer(
        self,
        event_type: str | None = None,
        mac: str | None = None,
        limit: int | None = None,
    ) -> list[dict]:
        return self._buffer.get_recent(event_type=event_type, mac=mac, limit=limit)

    @property
    def buffer_size(self) -> int:
        """Current occupancy of the ring buffer (not its capacity)."""
        return len(self._buffer)

    @property
    def buffer_capacity(self) -> int:
        return self._buffer.capacity

    @staticmethod
    def _is_v2_unsupported(error: Exception) -> bool:
        """True only when the controller answered that the v2 endpoint does not exist.

        aiounifi's ResponseError exposes no status attribute; ``response_status``
        reads it from the message. Auth, rate-limit, timeout and transport errors
        say nothing about support and are never treated as unsupported.
        """
        return response_status(error) in _V2_UNSUPPORTED_STATUSES

    async def _detect_api_version(self) -> bool | None:
        """Probe for the v2 system-log API.

        Returns True (v2), False (definitively unsupported), or None when the
        probe failed for a reason that does not establish support either way.
        """
        try:
            now_ms = int(time.time() * 1000)
            one_hour_ago_ms = now_ms - (3600 * 1000)

            api_request = ApiRequestV2(
                method="post",
                path="/system-log/count",
                data={
                    "timestampFrom": one_hour_ago_ms,
                    "timestampTo": now_ms,
                    "severities": _DEFAULT_SEVERITIES,
                    "categories": _DEFAULT_CATEGORIES,
                    "type": "GENERAL",
                },
            )
            await self._connection.request(api_request)
            logger.info("[events] Using v2 system-log API")
            self._v2_probe_error = None
            self._v2_probe_failures = 0
            return True
        except (asyncio.CancelledError, RequestBudgetSpent):
            # A refused probe says nothing about the controller's API version.
            raise
        except Exception as probe_error:
            # Log why, not just that: a legacy fallback that modern controllers
            # answer with 404 would otherwise hide the real cause.
            if self._is_v2_unsupported(probe_error):
                # Established: this controller has no v2 API, so there is no failed
                # probe to blame for a later legacy error.
                self._v2_probe_error = None
                logger.warning(
                    "[events] v2 system-log endpoint not available (%s), using legacy /stat/event API",
                    _describe_failure(probe_error),
                )
                return False
            # Class and status only: the probe's message can carry controller text.
            self._v2_probe_error = _describe_failure(probe_error)
            # Saturate the counter so the exponent stays small however long the outage lasts.
            self._v2_probe_failures = min(self._v2_probe_failures + 1, _V2_PROBE_MAX_FAILURES)
            delay = min(_V2_PROBE_BACKOFF_BASE * 2 ** (self._v2_probe_failures - 1), _V2_PROBE_BACKOFF_MAX)
            self._v2_next_probe_at = _monotonic() + delay
            logger.warning(
                "[events] v2 system-log probe failed (%s); using legacy /stat/event API for now, retrying in %ds",
                type(probe_error).__name__,
                delay,
            )
            return None

    def _legacy_failure(self, endpoint: str, error: Exception) -> Exception:
        """A fixed-text legacy failure, naming the failed v2 probe when it caused the fallback."""
        note = ""
        if self._v2_probe_error:
            note = (
                " This controller was put on the legacy events API because the v2 system-log probe "
                f"failed ({self._v2_probe_error}). On current UniFi Network versions the legacy endpoint "
                "no longer exists, so the underlying problem is the failed v2 probe, not the missing legacy path."
            )
        return safe_request_error(endpoint, error, note=note)

    async def _ensure_api_version(self) -> bool:
        """Return True to use v2, False for legacy; probes on first use and after a transient failure."""
        if self._use_v2 is not None:
            return self._use_v2
        if _monotonic() < self._v2_next_probe_at:
            return False
        async with self._v2_probe_lock:
            # Concurrent callers share one probe: recheck once the lock is ours.
            if self._use_v2 is not None:
                return self._use_v2
            if _monotonic() < self._v2_next_probe_at:
                return False
            self._use_v2 = await self._detect_api_version()
            return bool(self._use_v2)

    async def get_events(
        self,
        within: int = 24,
        limit: int = 100,
        start: int = 0,
        event_type: Optional[str] = None,
        categories: Optional[List[str]] = None,
        severities: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Get events from the controller.

        Uses the v2 system-log API on modern controllers (10.x+),
        falls back to legacy /stat/event for older versions. Raises
        ``UniFiMalformedResponseError`` when any returned row is unreadable,
        rather than silently dropping it.

        Args:
            within: Hours to look back (default 24).
            limit: Maximum number of events to return (default 100).
            start: Offset for pagination (default 0).
            event_type: Optional filter for specific event type.
            categories: Optional list of categories to filter (v2 only).
            severities: Optional list of severities to filter (v2 only).

        Returns:
            List of event objects.
        """
        page = await self.get_events_page(within, limit, start, event_type, categories, severities)
        return _records_or_raise(page, "/system-log/all" if page.api_path == "v2" else "/stat/event")

    async def get_events_page(
        self,
        within: int = 24,
        limit: int = 100,
        start: int = 0,
        event_type: Optional[str] = None,
        categories: Optional[List[str]] = None,
        severities: Optional[List[str]] = None,
    ) -> SourcePage:
        """Read events with the totals, continuation and bounds evidence needs.

        Unreadable rows stay in ``rows`` for evidence to count. Failures are
        raised as fixed-text errors carrying no controller text.
        """
        use_v2 = await self._ensure_api_version()

        if use_v2:
            return await self._get_events_v2(within, limit, start, event_type, categories, severities)
        return await self._get_events_legacy(within, limit, start, event_type)

    async def events_history(self, *, limit: int, before: Optional[EventPosition] = None) -> EventHistoryPage:
        """Read the event log a page at a time, newest first, as far back as the controller keeps it.

        The legacy API has no end bound to continue from, so there the history
        is what one read holds: the newest events of the last 24 hours.
        """
        use_v2 = await self._ensure_api_version()

        async def read(until_ms: Optional[int], size: int) -> EventBatch:
            return await read_system_log_batch(
                self._connection,
                until_ms,
                size,
                severities=_DEFAULT_SEVERITIES,
                categories=_DEFAULT_CATEGORIES,
                type="GENERAL",
                searchText="",
            )

        try:
            if not use_v2:
                legacy = await self._get_events_legacy(24, _LEGACY_EVENTS_CAP, 0, None)
                rows = _records_or_raise(legacy, "/stat/event")
                return await read_legacy_history(rows, limit=limit, before=before)
            return await read_event_history(read, position=event_position, limit=limit, before=before)
        except UniFiMalformedResponseError:
            logger.error("Error reading the event history: malformed response")
            raise
        except Exception as e:
            logger.error("Error reading the event history: %s", _describe_failure(e))
            # A legacy failure is already fixed text that explains the fallback.
            raise (safe_request_error("/system-log/all", e) if use_v2 else e) from None

    async def _get_events_v2(
        self,
        within: int,
        limit: int,
        start: int,
        event_type: Optional[str],
        categories: Optional[List[str]],
        severities: Optional[List[str]],
    ) -> SourcePage:
        """Get events using the v2 system-log API."""
        offset = max(start, 0)
        if limit <= 0:
            return SourcePage(rows=[], offset=offset, cap=0, api_path="v2")

        try:
            now_ms = int(time.time() * 1000)
            from_ms = now_ms - (within * 3600 * 1000)
            page_size = min(limit, _V2_PAGE_CAP)
            page_number = offset // page_size
            page_offset = offset % page_size

            requested_categories = categories or _DEFAULT_CATEGORIES
            payload: Dict[str, Any] = {
                "timestampFrom": from_ms,
                "timestampTo": now_ms,
                "severities": severities or _DEFAULT_SEVERITIES,
                "categories": requested_categories,
                "pageNumber": page_number,
                "pageSize": page_size,
                "searchText": "",
            }
            # ``type`` selects a log view, not a record type. The GENERAL view
            # holds every category except AUDIT (admin activity), whose records
            # exist only outside it, so asking for AUDIT under GENERAL returns
            # nothing. Verified on Network 10.6: without ``type`` the default
            # categories return the same records, and AUDIT is included.
            if "AUDIT" not in requested_categories:
                payload["type"] = "GENERAL"

            if event_type:
                # ``keys`` is the controller's exact event-key filter. ``searchText``
                # searches rendered message text and silently returns the wrong result
                # for values such as CLIENT_DISCONNECTED_WIRELESS_2.
                payload["keys"] = [event_type]

            rows: List[Any] = []
            total_elements: Optional[int] = None
            more: Optional[bool] = None
            while len(rows) < limit + page_offset:
                payload["pageNumber"] = page_number
                api_request = ApiRequestV2(
                    method="post",
                    path="/system-log/all",
                    data=payload.copy(),
                )
                response = await self._connection.request(api_request)
                page = _v2_page(response, "/system-log/all")
                if total_elements is None:
                    total_elements = page.total_elements
                more = _v2_has_more(page, page_number, page_size)
                rows.extend(page.rows)
                page_number += 1
                # Read on only while the log shows more and still answers with rows.
                if not page.rows or more is False or (more is None and page.total_pages is not None):
                    break

            returned = rows[page_offset : page_offset + limit]
            cut = len(rows) > page_offset + limit
            return SourcePage(
                rows=returned,
                has_more=True if cut else more,
                total_reported=total_elements,
                offset=offset,
                cap=limit,
                api_path="v2",
                submitted_window_ms=(from_ms, now_ms),
            )
        except UniFiMalformedResponseError:
            logger.error("Error getting events (v2): malformed response")
            raise
        except Exception as e:
            logger.error("Error getting events (v2): %s", _describe_failure(e))
            raise safe_request_error("/system-log/all", e) from None

    async def _get_events_legacy(
        self,
        within: int,
        limit: int,
        start: int,
        event_type: Optional[str],
    ) -> SourcePage:
        """Get events using the legacy /stat/event API."""
        try:
            sent_limit = min(max(limit, 0), _LEGACY_EVENTS_CAP)
            payload: Dict[str, Any] = {
                "within": within,
                "_limit": sent_limit,
                "_start": start,
            }
            if event_type:
                payload["type"] = event_type

            api_request = ApiRequest(method="post", path="/stat/event", data=payload)
            response = await self._connection.request(api_request)
            rows = _legacy_rows(response, "/stat/event")
            return SourcePage(
                rows=rows,
                # A page shorter than the limit actually sent is the controller saying it ran out.
                has_more=False if 0 < sent_limit and len(rows) < sent_limit else None,
                offset=max(start, 0),
                cap=sent_limit,
                api_path="legacy",
            )
        except UniFiMalformedResponseError:
            logger.error("Error getting events (legacy): malformed response")
            raise
        except Exception as e:
            logger.error("Error getting events (legacy): %s", _describe_failure(e))
            raise self._legacy_failure("/stat/event", e) from None

    async def read_events_page(
        self,
        *,
        within: int,
        limit: int,
        offset: int = 0,
        window_ms: tuple[int, int] | None = None,
    ) -> SourcePage:
        """Exactly one request for one page of the event log, for bounded evidence.

        Unlike :meth:`get_events_page`, which loops over pages and slices them,
        this sends one request and returns every row it answered with, so the
        rows a caller counts are the rows fetched. On the v2 path ``offset``
        must be a multiple of ``limit`` (at most 100), because the controller
        pages by number. Choosing the API version may first send the probe,
        which is a request of its own.

        ``window_ms`` gives the v2 path absolute ``timestampFrom``/``timestampTo``
        bounds instead of a ``within``-hour lookback from now; the page records
        exactly what was sent. The legacy path only takes a lookback, so it
        always uses ``within``.
        """
        offset = max(offset, 0)
        if limit <= 0:
            return SourcePage(rows=[], offset=offset, cap=0)
        use_v2 = await self._ensure_api_version()
        endpoint = "/system-log/all" if use_v2 else "/stat/event"
        if use_v2 and (limit > _V2_PAGE_CAP or offset % limit):
            raise ValueError("v2 event pages need a limit of at most 100 and an offset that is a multiple of it")
        try:
            if use_v2:
                if window_ms is not None:
                    from_ms, to_ms = window_ms
                else:
                    to_ms = int(time.time() * 1000)
                    from_ms = to_ms - (within * 3600 * 1000)
                payload: Dict[str, Any] = {
                    "timestampFrom": from_ms,
                    "timestampTo": to_ms,
                    "severities": _DEFAULT_SEVERITIES,
                    "categories": _DEFAULT_CATEGORIES,
                    "type": "GENERAL",
                    "pageNumber": offset // limit,
                    "pageSize": limit,
                    "searchText": "",
                }
                response = await self._connection.request(ApiRequestV2(method="post", path=endpoint, data=payload))
                page = _v2_page(response, endpoint)
                return SourcePage(
                    rows=page.rows,
                    has_more=_v2_has_more(page, offset // limit, limit),
                    total_reported=page.total_elements,
                    offset=offset,
                    cap=limit,
                    api_path="v2",
                    submitted_window_ms=(from_ms, to_ms),
                )
            sent_limit = min(limit, _LEGACY_EVENTS_CAP)
            payload = {"within": within, "_limit": sent_limit, "_start": offset}
            response = await self._connection.request(ApiRequest(method="post", path=endpoint, data=payload))
            rows = _legacy_rows(response, endpoint)
            return SourcePage(
                rows=rows,
                has_more=False if len(rows) < sent_limit else None,
                offset=offset,
                cap=sent_limit,
                api_path="legacy",
            )
        except RequestBudgetSpent:
            raise
        except UniFiMalformedResponseError:
            logger.error("Error reading an event page: malformed response")
            raise
        except Exception as e:
            logger.error("Error reading an event page: %s", _describe_failure(e))
            if use_v2:
                raise safe_request_error(endpoint, e) from None
            raise self._legacy_failure(endpoint, e) from None

    async def get_alarms(
        self,
        archived: bool = False,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Get active alarms/alerts from the controller.

        Uses v2 system-log/critical on modern controllers,
        falls back to legacy /stat/alarm for older versions. Raises
        ``UniFiMalformedResponseError`` when any returned row is unreadable.
        """
        page = await self.get_alarms_page(archived, limit)
        return _records_or_raise(page, "/system-log/critical" if page.api_path == "v2" else "/stat/alarm")

    async def get_alarms_page(self, archived: bool = False, limit: int = 100) -> SourcePage:
        """Read alarms with the totals, continuation and bounds evidence needs."""
        use_v2 = await self._ensure_api_version()

        if use_v2:
            return await self._get_alarms_v2(archived, limit)
        return await self._get_alarms_legacy(archived, limit)

    async def _get_alarms_v2(self, archived: bool, limit: int) -> SourcePage:
        """Get alarms using the v2 system-log/critical API (one page)."""
        try:
            now_ms = int(time.time() * 1000)
            # Look back 30 days for alarms
            from_ms = now_ms - (30 * 24 * 3600 * 1000)
            page_size = min(max(limit, 0), _V2_PAGE_CAP)

            payload: Dict[str, Any] = {
                "timestampFrom": from_ms,
                "timestampTo": now_ms,
                "severities": ["HIGH", "VERY_HIGH"],
                "categories": _DEFAULT_CATEGORIES,
                "type": "GENERAL",
                "pageNumber": 0,
                "pageSize": page_size,
                "searchText": "",
            }

            api_request = ApiRequestV2(
                method="post",
                path="/system-log/critical",
                data=payload,
            )
            response = await self._connection.request(api_request)

            page = _v2_page(response, "/system-log/critical")
            returned = page.rows[: max(limit, 0)]
            cut = len(page.rows) > len(returned)
            return SourcePage(
                rows=returned,
                has_more=True if cut else _v2_has_more(page, 0, page_size),
                total_reported=page.total_elements,
                offset=0,
                cap=page_size,
                api_path="v2",
                submitted_window_ms=(from_ms, now_ms),
            )
        except UniFiMalformedResponseError:
            logger.error("Error getting alarms (v2): malformed response")
            raise
        except Exception as e:
            logger.error("Error getting alarms (v2): %s", _describe_failure(e))
            raise safe_request_error("/system-log/critical", e) from None

    async def _get_alarms_legacy(self, archived: bool, limit: int) -> SourcePage:
        """Get alarms using the legacy /stat/alarm API, which returns every alarm."""
        try:
            path = "/stat/alarm"
            if archived:
                path = "/stat/alarm?archived=true"

            api_request = ApiRequest(method="get", path=path)
            response = await self._connection.request(api_request)

            rows = _legacy_rows(response, "/stat/alarm")
            cap = max(limit, 0)
            return SourcePage(
                rows=rows[:cap],
                has_more=len(rows) > cap,
                total_reported=len(rows),
                offset=0,
                cap=cap,
                api_path="legacy",
            )
        except UniFiMalformedResponseError:
            logger.error("Error getting alarms (legacy): malformed response")
            raise
        except Exception as e:
            logger.error("Error getting alarms (legacy): %s", _describe_failure(e))
            raise self._legacy_failure("/stat/alarm", e) from None

    def get_event_type_prefixes(self) -> List[Dict[str, str]]:
        """Get legacy event type prefixes for backward compatibility."""
        return [
            {"prefix": "EVT_SW_", "description": "Switch events"},
            {"prefix": "EVT_AP_", "description": "Access Point events"},
            {"prefix": "EVT_GW_", "description": "Gateway events"},
            {"prefix": "EVT_LAN_", "description": "LAN events"},
            {"prefix": "EVT_WU_", "description": "WLAN User events (connect/disconnect)"},
            {"prefix": "EVT_WG_", "description": "WLAN Guest events"},
            {"prefix": "EVT_IPS_", "description": "IPS/IDS security events"},
            {"prefix": "EVT_AD_", "description": "Admin events"},
            {"prefix": "EVT_DPI_", "description": "Deep Packet Inspection events"},
        ]

    async def get_event_types(self) -> List[Dict[str, Any]]:
        """Get recently observed exact event keys for filtering.

        Modern controllers expose exact enum keys rather than the legacy
        ``EVT_*`` prefix catalog, so discover usable values from recent events.
        """
        events = await self.get_events(within=168, limit=1000)
        counts: Dict[str, int] = {}
        for event in events:
            key = event.get("key") or event.get("event")
            if isinstance(key, str) and key:
                counts[key] = counts.get(key, 0) + 1

        return [
            {
                "key": key,
                # Retain the old field for consumers of the existing response
                # shape; its value is now an exact key, not a prefix.
                "prefix": key,
                "description": "Exact event key observed in the 1,000 most recent events within the last 7 days",
                "observed_count": counts[key],
            }
            for key in sorted(counts)
        ]

    def get_event_categories(self) -> List[Dict[str, str]]:
        """Get available event categories for v2 API filtering."""
        return [
            {"category": "CLIENT_DEVICES", "description": "Client device connect/disconnect events"},
            {"category": "INTERNET_AND_WAN", "description": "Internet outage, failover, and performance"},
            {"category": "POWER", "description": "PoE, power supply, and UPS events"},
            {"category": "SECURITY", "description": "Firewall, IPS, honeypot events"},
            {"category": "UNIFI_DEVICES", "description": "Device adoption, discovery, reconnection"},
            {"category": "SOFTWARE_UPDATES", "description": "Firmware update events"},
            {"category": "UNIFI_ETHERNET_PORTS", "description": "Port events (STP, storms, errors)"},
            {"category": "VPN", "description": "VPN client and site-to-site events"},
            {
                "category": "AUDIT",
                "description": "Admin activity: configuration changes and admin logins (not in the default set)",
            },
        ]

    async def archive_alarm(self, alarm_id: str) -> bool:
        """Archive an alarm (mark as resolved)."""
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/evtmgr",
                data={"cmd": "archive-alarm", "_id": alarm_id},
            )
            await self._connection.request(api_request)
            logger.info("Archived alarm %s", alarm_id)
            return True
        except Exception as e:
            logger.error("Error archiving alarm %s: %s", alarm_id, e)
            raise

    async def archive_all_alarms(self) -> bool:
        """Archive all active alarms."""
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/evtmgr",
                data={"cmd": "archive-all-alarms"},
            )
            await self._connection.request(api_request)
            logger.info("Archived all alarms")
            return True
        except Exception as e:
            logger.error("Error archiving all alarms: %s", e)
            raise
