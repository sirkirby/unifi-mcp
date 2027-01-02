"""Event management for UniFi Protect.

Provides:
- ``EventBuffer`` -- ring buffer for recent NVR events received via websocket
- ``EventManager`` -- domain logic for querying, filtering, and streaming events

Events are read as the console's own JSON, over REST and from the websocket.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from uiprotect.data import EventType, SmartDetectObjectType

from unifi_core.event_history import EventBatch, EventHistoryPage, EventPosition, read_event_history
from unifi_core.exceptions import UniFiConnectionError, UniFiMalformedResponseError, UniFiNotFoundError
from unifi_core.protect.errors import nvr_status, safe_protect_error
from unifi_core.protect.event_types import library_type
from unifi_core.protect.managers.console_json import iso_time, section
from unifi_core.protect.models.detection_search import from_controller as detection_search_from_controller
from unifi_core.protect.models.events import smart_detection_from_controller
from unifi_core.request_budget import RequestBudgetSpent, charged_request_middleware
from unifi_core.request_paths import object_id
from unifi_core.source_page import SourcePage
from unifi_core.support_transport import no_retry_support_request

logger = logging.getLogger(__name__)

# Allowed label prefixes for the detection-search endpoint. Each label is a
# ``prefix:value`` token; the prefix selects which filter category the value
# applies to (e.g. ``vehicleType:truck``).
_VALID_DETECTION_LABEL_PREFIXES = frozenset(
    {
        "vehicleType",
        "color",
        "smartDetectType",
        "eventType",
        "groupType",
        "camera",
        "zone",
        "line",
        "loiterZone",
        "doorAccess",
    }
)

# Sort directions accepted by detection-search (lowercased on input, sent uppercased).
_VALID_DETECTION_ORDERS = frozenset({"asc", "desc"})

# The events endpoint answers a larger limit only when both ends of the range are sent.
_RANGELESS_LIMIT_MAX = 100
_EPOCH = datetime.fromtimestamp(0, tz=timezone.utc)

_SMART_DETECTION_EVENT_TYPES = [EventType.SMART_DETECT.value, EventType.SMART_DETECT_LINE.value]

# Inclusive bounds for the detection-search result limit.
_DETECTION_LIMIT_MIN = 1
_DETECTION_LIMIT_MAX = 1000

# Inclusive bounds for the detection-search minimum-confidence filter (percent).
_DETECTION_CONFIDENCE_MIN = 0
_DETECTION_CONFIDENCE_MAX = 100


def _position(raw: dict[str, Any]) -> EventPosition:
    return EventPosition(int(raw.get("start") or 0), str(raw.get("id") or ""))


def _meets_confidence(raw: dict[str, Any], min_confidence: int) -> bool:
    return (raw.get("score", 100) or 0) >= min_confidence


def _type_filter(known: type[EventType] | type[SmartDetectObjectType], name: str | None) -> list[str] | None:
    """The NVR's filter for one type; a name uiprotect does not know is passed on as it is."""
    if not name:
        return None
    member = library_type(known, name)
    return [member.value if member else name]


async def _raw_event(client: Any, event_id: str) -> dict[str, Any]:
    return await client.api_request_obj(f"events/{event_id}")


def _range_for_limit(
    start: datetime | None, end: datetime | None, limit: int
) -> tuple[datetime | None, datetime | None]:
    """Fill in the ends of the range the NVR insists on for this ``limit``.

    An end the caller left open stays open in effect: the range reaches back to
    the epoch and forward to now, so the answer is still the newest ``limit`` rows.
    """
    if limit <= _RANGELESS_LIMIT_MAX:
        return start, end
    return start or _EPOCH, end or datetime.now(timezone.utc)


def _page(
    rows: list[dict[str, Any]],
    *,
    raw_count: int | None,
    limit: int,
    start: datetime | None,
    end: datetime | None,
    post_filtered: bool = False,
) -> SourcePage:
    """A page whose unfiltered read ran short of ``limit`` is the NVR saying it ran out.

    ``raw_count`` is ``None`` when the rows the NVR returned were never seen.
    """
    submitted = (
        (int(start.timestamp() * 1000), int(end.timestamp() * 1000)) if start is not None and end is not None else None
    )
    return SourcePage(
        rows=rows,
        has_more=False if raw_count is not None and 0 < limit and raw_count < limit else None,
        cap=max(limit, 0),
        submitted_window_ms=submitted,
        post_filtered=post_filtered,
    )


def _first(raw: dict[str, Any], *keys: str) -> Any:
    """The first of ``keys`` the console filled in; Protect versions name the same fact differently."""
    return next((raw[key] for key in keys if raw.get(key) is not None), None)


def _stringify(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _coerce_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# EventBuffer
# ---------------------------------------------------------------------------


class EventBuffer:
    """Ring buffer for recent NVR events.

    Events are stored as plain dicts with a ``_buffered_at`` timestamp for
    TTL-based lazy expiration.  The buffer is capped at *max_size* entries;
    once full the oldest entry is silently dropped.

    Thread-safety note: ``deque(maxlen=N)`` is thread-safe for single-producer
    appends on CPython, which matches our use-case (one websocket callback).
    """

    def __init__(self, max_size: int = 100, ttl_seconds: int = 300) -> None:
        self._buffer: deque[dict[str, Any]] = deque(maxlen=max_size)
        self._ttl = ttl_seconds

    def add(self, event: dict[str, Any]) -> None:
        """Add *event* to the buffer, stamping it with the current time."""
        event["_buffered_at"] = time.time()
        self._buffer.append(event)

    def get_recent(
        self,
        event_type: str | None = None,
        camera_id: str | None = None,
        min_confidence: int | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return recent events matching the supplied filters.

        Events older than the configured TTL are silently skipped (lazy
        expiration).  Results are returned newest-first.
        """
        cutoff = time.time() - self._ttl
        results: list[dict[str, Any]] = []
        for event in reversed(self._buffer):
            if limit is not None and len(results) >= limit:
                break
            if event.get("_buffered_at", 0) < cutoff:
                continue
            if event_type and event.get("type") != event_type:
                continue
            if camera_id and event.get("camera_id") != camera_id:
                continue
            if min_confidence is not None and not _meets_confidence(event, min_confidence):
                continue
            results.append(event)
        return results

    def clear(self) -> None:
        """Remove all events from the buffer."""
        self._buffer.clear()

    def __len__(self) -> int:
        return len(self._buffer)


# ---------------------------------------------------------------------------
# EventManager
# ---------------------------------------------------------------------------


class EventManager:
    """Domain logic for UniFi Protect events.

    Responsibilities:
    - Websocket subscription
    - Event parsing and buffering
    - REST-based event queries (list, get, smart detections, thumbnails)
    - Acknowledge mutations
    """

    def __init__(self, connection_manager: Any, config: dict[str, Any] | None = None) -> None:
        cfg = config or {}
        self._cm = connection_manager
        self._buffer = EventBuffer(
            max_size=int(cfg.get("buffer_size", 100)),
            ttl_seconds=int(cfg.get("buffer_ttl_seconds", 300)),
        )
        self._min_confidence = int(cfg.get("smart_detection_min_confidence", 50))
        self._ws_unsub: Callable[[], None] | None = None
        self._ws_client: Any | None = None
        self._follows_connection = False
        self._server: Any | None = None  # FastMCP server reference for future notifications
        self._subscribers: list[Callable[[dict], None]] = []

    # ------------------------------------------------------------------
    # Server / notification wiring
    # ------------------------------------------------------------------

    def set_server(self, server: Any) -> None:
        """Store a reference to the FastMCP server.

        This enables future resource-update notifications once FastMCP
        exposes a public API for sending notifications from background
        callbacks.  Currently the session is only accessible during
        request handling, so push notifications are not yet supported.
        """
        self._server = server

    # ------------------------------------------------------------------
    # Websocket lifecycle
    # ------------------------------------------------------------------

    async def start_listening(self) -> None:
        """Subscribe to the console's websocket for real-time events.

        A second call while subscribed keeps the existing subscription. When the
        connection is made anew with another client, the subscription moves to it.
        """
        client = self._cm.client
        if self._ws_unsub is not None:
            if client is self._ws_client:
                return
            await self.stop_listening()
        self._ws_unsub = client.subscribe_event_json(self._on_live_event)
        self._ws_client = client
        if not self._follows_connection:
            self._follows_connection = True
            self._cm.add_connect_hook(self._follow_connection)
        logger.info("[event-mgr] Websocket subscription started.")

    async def _follow_connection(self) -> None:
        if self._ws_unsub is not None:
            await self.start_listening()

    async def stop_listening(self) -> None:
        """Unsubscribe from the websocket."""
        if self._ws_unsub is not None:
            try:
                self._ws_unsub()
            except Exception:
                logger.debug("[event-mgr] Error unsubscribing websocket", exc_info=True)
            self._ws_unsub = None
            logger.info("[event-mgr] Websocket subscription stopped.")

    # ------------------------------------------------------------------
    # Live events and projection
    # ------------------------------------------------------------------

    def _on_live_event(self, raw: dict[str, Any]) -> None:
        """Keep a live event in the ring buffer and hand it to the subscribers."""
        try:
            event = self._event_to_dict(raw, metadata_fields=["*"])
        except Exception:
            logger.debug("[event-mgr] Error processing a live event", exc_info=True)
            return
        self._buffer.add(event)
        logger.debug("[event-mgr] Buffered event: type=%s camera=%s", event["type"], event["camera_id"])
        for cb in list(self._subscribers):
            try:
                cb(event)
            except Exception:
                logger.debug("[event-mgr] subscriber callback failed", exc_info=True)

    def _resolve_camera_name(self, camera_id: str | None) -> str | None:
        """Resolve a camera ID to its display name from bootstrap data."""
        if not camera_id:
            return None
        try:
            cameras = self._cm.client.bootstrap.cameras
            camera = cameras.get(camera_id)
            return camera.name if camera else None
        except Exception:
            return None

    @staticmethod
    def _detected_thumbnails(raw: dict[str, Any]) -> list[dict[str, Any]]:
        """Return detected-thumbnail metadata without fetching image bytes."""
        thumbnails = section(raw, "metadata").get("detectedThumbnails")
        return [thumb for thumb in thumbnails if thumb] if isinstance(thumbnails, list) else []

    @staticmethod
    def _recognized(thumbnail: dict[str, Any]) -> tuple[str | None, str | None, int | None]:
        """The group id, name and confidence of what a detected thumbnail shows."""
        group = section(thumbnail, "group")
        return (
            _stringify(_first(group, "id", "groupId") or thumbnail.get("groupId")),
            _stringify(_first(group, "matchedName", "name") or _first(thumbnail, "matchedName", "name")),
            _coerce_int(
                _first(group, "confidence", "matchedGroupConfidence")
                or _first(thumbnail, "confidence", "matchedGroupConfidence")
            ),
        )

    def _face_recognition_fields(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Extract recognized-face identity metadata from detected thumbnails."""
        thumbnails = self._detected_thumbnails(raw)
        faces = [thumb for thumb in thumbnails if thumb.get("type") == "face"]
        if not faces and "face" in (raw.get("smartDetectTypes") or []):
            faces = thumbnails
        if not faces:
            return {}

        def _score(thumb: dict[str, Any]) -> tuple[bool, bool, bool, int]:
            group_id, name, confidence = self._recognized(thumb)
            return bool(name), bool(group_id), bool(thumb.get("clockBestWall")), confidence or 0

        thumbnail = max(faces, key=_score)
        group_id, name, confidence = self._recognized(thumbnail)
        fields = {
            "recognized_person_id": group_id or None,
            "recognized_person_name": name or None,
            "recognized_person_confidence": confidence,
            "detected_thumbnail_id": _stringify(_first(thumbnail, "thumbnailId", "croppedId", "id")) or None,
        }
        return {key: value for key, value in fields.items() if value is not None}

    def _license_plate_recognition_fields(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Extract recognized license-plate identity metadata from detected thumbnails.

        Protect delivers the plate text on the ``vehicle`` (or occasionally
        ``licensePlate``) thumbnail, as its name or its group's matched name.
        """
        if "licensePlate" not in (raw.get("smartDetectTypes") or []):
            return {}
        plates = [
            recognized
            for thumb in self._detected_thumbnails(raw)
            if thumb.get("type") in ("vehicle", "licensePlate") and (recognized := self._recognized(thumb))[1]
        ]
        if not plates:
            return {}
        group_id, text, confidence = max(plates, key=lambda plate: (bool(plate[0]), plate[2] or 0))
        fields = {
            "recognized_plate_text": text,
            "recognized_plate_group_id": group_id or None,
            "recognized_plate_confidence": confidence,
        }
        return {key: value for key, value in fields.items() if value is not None}

    async def _listed_recognition_fields(self, raw: dict[str, Any], known: dict[str, Any]) -> dict[str, Any]:
        """Recognition fields missing from ``known``, from the event's row in the list.

        The console's answer for a single event can leave out the group a face
        or plate was matched to; its list of events has it.
        """
        kinds = raw.get("smartDetectTypes") or []
        extractors = []
        if "face" in kinds and not (known.get("recognized_person_id") or known.get("recognized_person_name")):
            extractors.append(self._face_recognition_fields)
        if "licensePlate" in kinds and not known.get("recognized_plate_group_id"):
            extractors.append(self._license_plate_recognition_fields)
        start_ms = raw.get("start")
        if not extractors or start_ms is None:
            return {}
        try:
            rows = await self._read_raw_events(
                limit=_RANGELESS_LIMIT_MAX,
                start_ms=start_ms - 5_000,
                end_ms=(raw.get("end") or start_ms) + 60_000,
                camera_id=raw.get("camera"),
                types=_SMART_DETECTION_EVENT_TYPES,
            )
        except Exception:
            logger.debug("[event-mgr] Unable to backfill recognition metadata for an event", exc_info=True)
            return {}
        row = next((row for row in rows if row.get("id") == raw.get("id")), None)
        return {key: value for extract in extractors for key, value in extract(row).items()} if row else {}

    async def _known_face_names_by_id(self) -> dict[str, str]:
        """Map Known Face group IDs to assigned names using the recognition directory."""
        try:
            data = await self._cm.client.api_request(
                "recognition/face/groups",
                method="get",
                params={"hasName": True, "page": 1, "pageSize": 1000000},
            )
        except Exception:
            logger.debug("[event-mgr] Unable to load Known Face names for event enrichment", exc_info=True)
            return {}

        groups = data.get("groups") if isinstance(data, dict) else None
        if not isinstance(groups, list):
            return {}

        names: dict[str, str] = {}
        for group in groups:
            group_id = _stringify(group.get("id"))
            name = _first(group, "matchedName", "name")
            if group_id and name:
                names[group_id] = str(name)
        return names

    async def _apply_known_face_names(self, events: list[dict[str, Any]]) -> None:
        """Fill recognized_person_name from Known Faces when events only expose group IDs."""
        missing_name_ids = {
            event["recognized_person_id"]
            for event in events
            if event.get("recognized_person_id") and not event.get("recognized_person_name")
        }
        if not missing_name_ids:
            return

        names = await self._known_face_names_by_id()
        if not names:
            return

        for event in events:
            group_id = event.get("recognized_person_id")
            if group_id in missing_name_ids and names.get(group_id):
                event["recognized_person_name"] = names[group_id]

    def _event_to_dict(
        self,
        raw: dict[str, Any],
        *,
        compact: bool = False,
        metadata_fields: list[str] | None = None,
    ) -> dict[str, Any]:
        """Convert the console's event JSON to our response shape.

        When *compact* is True, omits low-value fields (thumbnail_id,
        category, sub_category, is_favorite) to reduce token usage in
        LLM contexts (~40% smaller per event). ``metadata_fields`` opts in to
        the event's metadata: top-level keys, or ``*`` for all of it.
        """
        camera_id = raw.get("camera")
        kinds = raw.get("smartDetectTypes")
        result: dict[str, Any] = {
            "id": raw.get("id"),
            "type": raw.get("type"),
            "camera_id": camera_id,
            "camera_name": self._resolve_camera_name(camera_id),
            "start": iso_time(raw.get("start")),
            "end": iso_time(raw.get("end")),
            "score": raw.get("score"),
            "smart_detect_types": kinds if isinstance(kinds, list) else [],
        }
        result.update(self._face_recognition_fields(raw))
        result.update(self._license_plate_recognition_fields(raw))

        if not compact:
            # Live events call the thumbnail ``thumbnailId``.
            result["thumbnail_id"] = _first(raw, "thumbnail", "thumbnailId")
            result["category"] = raw.get("category")
            result["sub_category"] = raw.get("subCategory")
            result["is_favorite"] = raw.get("isFavorite")

        metadata = section(raw, "metadata")
        if metadata_fields and "*" not in metadata_fields:
            metadata = {key: metadata[key] for key in metadata_fields if key in metadata}
        if metadata_fields and metadata:
            result["metadata"] = metadata
        return result

    # ------------------------------------------------------------------
    # Buffer access
    # ------------------------------------------------------------------

    def get_recent_from_buffer(
        self,
        event_type: str | None = None,
        camera_id: str | None = None,
        min_confidence: int | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return recent events from the websocket ring buffer."""
        return self._buffer.get_recent(
            event_type=event_type,
            camera_id=camera_id,
            min_confidence=min_confidence,
            limit=limit,
        )

    @property
    def buffer_size(self) -> int:
        """Current number of events in the buffer."""
        return len(self._buffer)

    @property
    def smart_detection_min_confidence(self) -> int:
        """Confidence threshold smart-detection listings apply when the caller gives none."""
        return self._min_confidence

    def add_subscriber(self, cb: Callable[[dict], None]) -> Callable[[], None]:
        """Register *cb* to receive every buffered event. Returns unsub."""
        self._subscribers.append(cb)

        def _unsub() -> None:
            try:
                self._subscribers.remove(cb)
            except ValueError:
                pass

        return _unsub

    # ------------------------------------------------------------------
    # REST API queries
    # ------------------------------------------------------------------

    async def list_events(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
        event_type: str | None = None,
        camera_id: str | None = None,
        limit: int = 30,
        compact: bool = False,
        metadata_fields: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Query events from the NVR via the REST API (see :meth:`list_events_page`)."""
        page = await self.list_events_page(
            start=start,
            end=end,
            event_type=event_type,
            camera_id=camera_id,
            limit=limit,
            compact=compact,
            metadata_fields=metadata_fields,
        )
        return page.rows

    async def list_events_page(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
        event_type: str | None = None,
        camera_id: str | None = None,
        limit: int = 30,
        compact: bool = False,
        metadata_fields: list[str] | None = None,
    ) -> SourcePage:
        """Query events from the NVR in one request, newest first, with the facts evidence needs."""
        # Zero requests no results and must not turn into an invalid or uncapped
        # remote query.
        if limit == 0:
            return SourcePage(rows=[], cap=0)
        start, end = _range_for_limit(start, end, limit)
        raw_events = await self._read_raw_events(
            start_ms=int(start.timestamp() * 1000) if start is not None else None,
            end_ms=int(end.timestamp() * 1000) if end is not None else None,
            limit=limit,
            camera_id=camera_id,
            types=_type_filter(EventType, event_type),
        )
        results = [self._event_to_dict(raw, compact=compact, metadata_fields=metadata_fields) for raw in raw_events]
        await self._apply_known_face_names(results)
        return _page(results, raw_count=len(raw_events), limit=limit, start=start, end=end)

    async def _read_raw_events(
        self,
        *,
        limit: int,
        start_ms: int | None = None,
        end_ms: int | None = None,
        camera_id: str | None = None,
        types: list[str] | None = None,
        smart_detect_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Read raw event rows from the NVR in one request, newest first."""
        params: dict[str, Any] = {
            "orderDirection": "DESC",
            "limit": limit,
            "withoutDescriptions": "true",
        }
        if start_ms is not None:
            params["start"] = start_ms
        if end_ms is not None:
            params["end"] = end_ms
        if types:
            params["types"] = types
        if camera_id:
            params["cameras"] = [camera_id]
        if smart_detect_types:
            params["smartDetectTypes"] = smart_detect_types
        return await self._cm.client.api_request_list("events", params=params)

    async def events_history(
        self,
        *,
        limit: int,
        before: EventPosition | None = None,
        event_type: str | None = None,
        camera_id: str | None = None,
    ) -> EventHistoryPage:
        """Read the event history a page at a time, newest first (see :meth:`_history`)."""
        return await self._history(
            limit=limit,
            before=before,
            min_confidence=0,
            camera_id=camera_id,
            types=_type_filter(EventType, event_type),
        )

    async def smart_detections_history(
        self,
        *,
        limit: int,
        before: EventPosition | None = None,
        camera_id: str | None = None,
        detection_type: str | None = None,
        min_confidence: int | None = None,
    ) -> EventHistoryPage:
        """Read the smart detection history a page at a time, newest first (see :meth:`_history`)."""
        return await self._history(
            limit=limit,
            before=before,
            min_confidence=min_confidence if min_confidence is not None else self._min_confidence,
            camera_id=camera_id,
            types=_SMART_DETECTION_EVENT_TYPES,
            smart_detect_types=_type_filter(SmartDetectObjectType, detection_type),
        )

    async def _history(
        self,
        *,
        limit: int,
        before: EventPosition | None,
        min_confidence: int,
        **filters: Any,
    ) -> EventHistoryPage:
        """Page the raw events by time. The NVR's own ``offset`` repeats rows and is slow far back."""

        async def read(until_ms: int | None, size: int) -> EventBatch:
            start_ms = 0 if until_ms is not None else None
            return EventBatch(await self._read_raw_events(limit=size, start_ms=start_ms, end_ms=until_ms, **filters))

        page = await read_event_history(
            read,
            position=_position,
            limit=limit,
            before=before,
            keep=lambda raw: _meets_confidence(raw, min_confidence),
            unbounded_max=_RANGELESS_LIMIT_MAX,
        )
        rows = [self._event_to_dict(raw) for raw in page.rows]
        await self._apply_known_face_names(rows)
        return EventHistoryPage(rows, page.next_before)

    async def list_events_raw_page(
        self,
        *,
        start: datetime,
        end: datetime,
        limit: int,
        offset: int = 0,
        camera_id: str | None = None,
    ) -> SourcePage:
        """One bounded read of raw NVR event rows, for incident evidence.

        One GET to the private ``events`` endpoint with explicit bounds, limit
        and offset, newest first. Every attempt uiprotect makes for it (status
        retries, the retry after a re-login) passes the request-local charge. Unlike :meth:`list_events_page`
        it never uses the SDK's ``get_events``, which pages through every event
        after ``start`` when no type filter is given and drops event types it
        does not know. Rows are returned exactly as the NVR sent them, with no
        camera-name or Known Face enrichment. Failures are raised with fixed
        text that keeps the error class and HTTP status.
        """
        start_ms = int(start.timestamp() * 1000)
        end_ms = int(end.timestamp() * 1000)
        offset = max(offset, 0)
        if limit <= 0:
            return SourcePage(rows=[], offset=offset, cap=0, submitted_window_ms=(start_ms, end_ms))
        params: dict[str, Any] = {
            "orderDirection": "DESC",
            "limit": limit,
            "offset": offset,
            "withoutDescriptions": "true",
            "start": start_ms,
            "end": end_ms,
        }
        if camera_id:
            params["cameras"] = [camera_id]
        try:
            client = self._cm.client
        except UniFiConnectionError:
            # Join the manager's shared connect attempt, within its bound and this
            # read's deadline. The attempt runs in its own task, so its login and
            # bootstrap are never charged to this read; a connection still missing
            # raises the manager's classified, fixed-text error.
            await self._cm.ensure_connected()
            client = self._cm.client
        try:
            # Request-local: each attempt (uiprotect's status and reconnect retries
            # included) is charged to a bounded read, and aiohttp's own idempotent
            # retry is suppressed, so no attempt goes uncounted.
            rows = await client.api_request(
                "events",
                method="get",
                params=params,
                middlewares=(charged_request_middleware, no_retry_support_request),
            )
        except RequestBudgetSpent:
            raise
        except Exception as exc:
            logger.error("[event-mgr] Raw events read failed: %s", type(exc).__name__)
            raise safe_protect_error("Protect events read", exc) from None
        if not isinstance(rows, list):
            raise UniFiMalformedResponseError("Unexpected response shape from events")
        return SourcePage(
            rows=rows,
            # A page shorter than the limit sent is the NVR saying it ran out.
            has_more=False if len(rows) < limit else None,
            offset=offset,
            cap=limit,
            submitted_window_ms=(start_ms, end_ms),
        )

    async def _read_event(self, event_id: str, read: Callable[[Any, str], Awaitable[Any]]) -> Any:
        """Run one read of a single event, and say what went wrong when it fails.

        Not found only when the NVR said so; an NVR that could not answer is a
        different failure. A client that cannot connect raises the connection
        manager's own error. NVR text never leaves here.
        """
        event_id = object_id(event_id, "event")
        client = self._cm.client
        try:
            return await read(client, event_id)
        except Exception as exc:
            if nvr_status(exc) == 404:
                raise UniFiNotFoundError("event", event_id) from None
            logger.error("[event-mgr] Event read failed: %s", type(exc).__name__)
            raise safe_protect_error("Protect event read", exc) from None

    async def _fetch_event(self, event_id: str) -> dict[str, Any]:
        return await self._read_event(event_id, _raw_event)

    async def get_event(
        self,
        event_id: str,
        metadata_fields: list[str] | None = None,
    ) -> dict[str, Any]:
        """Get a single event by ID.

        Raises ``UniFiNotFoundError`` if the event does not exist, and the
        error for the failure itself if the NVR could not be read.
        """
        raw = await self._fetch_event(event_id)
        result = self._event_to_dict(raw, metadata_fields=metadata_fields)
        result.update(await self._listed_recognition_fields(raw, result))
        await self._apply_known_face_names([result])
        return result

    async def get_event_thumbnail(
        self,
        event_id: str,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        """Get the thumbnail for an event.

        Returns a dict with ``thumbnail_id`` and optionally ``image_base64``
        (JPEG bytes encoded as base64).
        """
        # First retrieve the event to get its thumbnail_id
        event = await self._fetch_event(event_id)

        thumbnail_id = event.get("thumbnail")
        if not thumbnail_id:
            return {
                "event_id": event_id,
                "thumbnail_available": False,
                "message": "Event has no thumbnail (may still be in progress).",
            }

        try:
            thumb_bytes = await self._cm.client.get_event_thumbnail(
                thumbnail_id,
                width=width,
                height=height,
            )
        except Exception as exc:
            logger.debug("[event-mgr] Failed to fetch thumbnail for %s: %s", event_id, exc)
            return {
                "event_id": event_id,
                "thumbnail_id": thumbnail_id,
                "thumbnail_available": False,
                "message": "Thumbnail not yet available (event may still be in progress).",
            }

        if thumb_bytes is None:
            return {
                "event_id": event_id,
                "thumbnail_id": thumbnail_id,
                "thumbnail_available": False,
                "message": "Thumbnail not yet available (event may still be in progress).",
            }

        import base64

        return {
            "event_id": event_id,
            "thumbnail_id": thumbnail_id,
            "thumbnail_available": True,
            "image_base64": base64.b64encode(thumb_bytes).decode(),
            "content_type": "image/jpeg",
        }

    async def list_smart_detections(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
        camera_id: str | None = None,
        detection_type: str | None = None,
        min_confidence: int | None = None,
        limit: int = 30,
        compact: bool = False,
        metadata_fields: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """List smart detection events with optional filtering (see :meth:`list_smart_detections_page`)."""
        page = await self.list_smart_detections_page(
            start=start,
            end=end,
            camera_id=camera_id,
            detection_type=detection_type,
            min_confidence=min_confidence,
            limit=limit,
            compact=compact,
            metadata_fields=metadata_fields,
        )
        return page.rows

    async def list_smart_detections_page(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
        camera_id: str | None = None,
        detection_type: str | None = None,
        min_confidence: int | None = None,
        limit: int = 30,
        compact: bool = False,
        metadata_fields: list[str] | None = None,
    ) -> SourcePage:
        """List smart detection events with optional filtering, with the facts evidence needs.

        Confidence filtering runs after the NVR applies ``limit``; the page
        reports whether the unfiltered read reached the end.

        Queries for ``smartDetectZone`` and ``smartDetectLine`` event types,
        then filters by detection type and confidence score.
        """
        if limit == 0:
            return SourcePage(rows=[], cap=0)
        start, end = _range_for_limit(start, end, limit)
        min_conf = min_confidence if min_confidence is not None else self._min_confidence
        raw_events = await self._read_raw_events(
            start_ms=int(start.timestamp() * 1000) if start is not None else None,
            end_ms=int(end.timestamp() * 1000) if end is not None else None,
            limit=limit,
            camera_id=camera_id,
            types=_SMART_DETECTION_EVENT_TYPES,
            smart_detect_types=_type_filter(SmartDetectObjectType, detection_type),
        )
        results = [
            self._event_to_dict(raw, compact=compact, metadata_fields=metadata_fields)
            for raw in raw_events
            if _meets_confidence(raw, min_conf)
        ]
        await self._apply_known_face_names(results)
        return _page(results, raw_count=len(raw_events), limit=limit, start=start, end=end, post_filtered=min_conf > 0)

    def _build_detection_search_params(
        self,
        *,
        labels: list[str],
        limit: int,
        order: str,
        exclude_motion: bool,
        min_confidence: int | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[tuple[str, str]]:
        """Validate inputs and build the detection-search query params.

        Returns a list of ``(key, value)`` tuples with stringified values so the
        ``labels`` key is repeated once per label by the underlying HTTP client
        (the controller applies the labels conjunctively).
        """
        normalized_labels = [label.strip() for label in labels if label and label.strip()]
        if not normalized_labels:
            raise ValueError("At least one label is required.")
        for label in normalized_labels:
            prefix = label.split(":", 1)[0] if ":" in label else ""
            if prefix not in _VALID_DETECTION_LABEL_PREFIXES:
                raise ValueError(
                    "labels holds a label that is not 'prefix:value' with prefix "
                    f"in {sorted(_VALID_DETECTION_LABEL_PREFIXES)}."
                )

        if not (_DETECTION_LIMIT_MIN <= limit <= _DETECTION_LIMIT_MAX):
            raise ValueError(f"limit must be between {_DETECTION_LIMIT_MIN} and {_DETECTION_LIMIT_MAX}, got {limit}.")

        normalized_order = order.strip().lower()
        if normalized_order not in _VALID_DETECTION_ORDERS:
            raise ValueError(f"order is not a supported order. Valid orders: {sorted(_VALID_DETECTION_ORDERS)}.")

        if min_confidence is not None and not (
            _DETECTION_CONFIDENCE_MIN <= min_confidence <= _DETECTION_CONFIDENCE_MAX
        ):
            raise ValueError(
                f"min_confidence must be between {_DETECTION_CONFIDENCE_MIN} and "
                f"{_DETECTION_CONFIDENCE_MAX}, got {min_confidence}."
            )

        params: list[tuple[str, str]] = [("excludeMotion", "true" if exclude_motion else "false")]
        params.extend(("labels", label) for label in normalized_labels)
        params.append(("limit", str(limit)))
        params.append(("orderDirection", normalized_order.upper()))
        if min_confidence is not None:
            params.append(("minConfidence", str(min_confidence)))
        # The controller's detection-search endpoint expects epoch-millisecond bounds.
        if start is not None:
            params.append(("start", str(int(start.timestamp() * 1000))))
        if end is not None:
            params.append(("end", str(int(end.timestamp() * 1000))))
        return params

    async def search_detections(
        self,
        *,
        labels: list[str],
        limit: int,
        order: str,
        exclude_motion: bool,
        min_confidence: int | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> dict[str, Any]:
        """Search detections via the controller's detection-search endpoint.

        The ``labels`` query key is repeated once per label so the controller
        applies them conjunctively. Returns a ``{"detections": [...], "count": n}``
        envelope of :class:`SmartDetection` items parsed from the
        ``{"events": [...]}`` response shape.

        Optional ``min_confidence`` (0-100) maps to the ``minConfidence`` query
        param; ``start``/``end`` map to the ``start``/``end`` epoch-millisecond
        bounds. All three are omitted from the request when ``None``.
        """
        params = self._build_detection_search_params(
            labels=labels,
            limit=limit,
            order=order,
            exclude_motion=exclude_motion,
            min_confidence=min_confidence,
            start=start,
            end=end,
        )
        data = await self._cm.client.api_request("detection-search", method="get", params=params)
        if not isinstance(data, dict):
            data = {}
        events = data.get("events") or []
        detections = [smart_detection_from_controller(event) for event in events]
        return {"detections": detections, "count": len(detections)}

    async def get_detection_search_labels(self) -> dict[str, Any]:
        """Return the detection-search filter vocabulary from the controller.

        Wraps the ``detection-search/labels`` endpoint, which lists the legal
        filter values (colors, vehicle types, smart-detect types, ...) the
        "Find Anything" panel offers. The raw response is normalised through
        :func:`detection_search_from_controller` into snake_case group lists.
        """
        raw = await self._cm.client.api_request("detection-search/labels", method="get")
        return detection_search_from_controller(raw).model_dump(exclude_none=True)

    async def acknowledge_event(self, event_id: str) -> dict[str, Any]:
        """Mark an event as acknowledged/favorite on the NVR.

        Uses the ``is_favorite`` field as an acknowledgement mechanism since
        the Protect API does not have a dedicated acknowledge endpoint.

        Returns a preview dict for the confirmation pattern.
        """
        event = await self._fetch_event(event_id)

        camera_id = event.get("camera")
        return {
            "event_id": event_id,
            "type": event.get("type"),
            "camera_id": camera_id,
            "camera_name": self._resolve_camera_name(camera_id),
            "current_is_favorite": event.get("isFavorite") or False,
            "proposed_is_favorite": True,
        }

    async def apply_acknowledge_event(self, event_id: str) -> dict[str, Any]:
        """Apply the acknowledge (favorite) mutation to the NVR."""
        event = await self._fetch_event(event_id)

        # Protect uses is_favorite as the closest analog to "acknowledged".
        # Events are not SDK-updatable models, so use Protect's dedicated
        # favorite endpoint. It returns an empty success body, which requires
        # api_request_raw rather than the JSON-decoding api_request helper.
        if event.get("isFavorite") is not True:
            await self._cm.client.api_request_raw(f"favorite-events/{event_id}", method="post")

        return {
            "event_id": event_id,
            "acknowledged": True,
            "is_favorite": True,
        }
