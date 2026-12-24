"""Event management for UniFi Protect.

Provides:
- ``EventBuffer`` -- ring buffer for recent NVR events received via websocket
- ``EventManager`` -- domain logic for querying, filtering, and streaming events
"""

from __future__ import annotations

import logging
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, NamedTuple

from uiprotect.data import Event, EventType, ModelType, SmartDetectObjectType, WSAction, WSSubscriptionMessage

from unifi_core.exceptions import UniFiConnectionError, UniFiMalformedResponseError, UniFiNotFoundError
from unifi_core.protect.errors import nvr_status, safe_protect_error
from unifi_core.protect.event_types import library_type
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

# One history page reads batches that start small and double up to the largest,
# so an ordinary page is one cheap request. A filter that matches little stops
# after this many batches, or starts no more once this many seconds have passed.
_HISTORY_BATCH_MIN = 100
_HISTORY_BATCH_MAX = 1000
_HISTORY_BATCHES = 6
_HISTORY_SECONDS = 5.0

_SMART_DETECTION_EVENT_TYPES = [EventType.SMART_DETECT.value, EventType.SMART_DETECT_LINE.value]

# Inclusive bounds for the detection-search result limit.
_DETECTION_LIMIT_MIN = 1
_DETECTION_LIMIT_MAX = 1000

# Inclusive bounds for the detection-search minimum-confidence filter (percent).
_DETECTION_CONFIDENCE_MIN = 0
_DETECTION_CONFIDENCE_MAX = 100


class EventPosition(NamedTuple):
    """A place in the event history, which runs newest first by start time and then id.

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


def _position(raw: dict[str, Any]) -> EventPosition:
    return EventPosition(int(_get(raw, "start") or 0), str(_get(raw, "id") or ""))


def _meets_confidence(raw: dict[str, Any], min_confidence: int) -> bool:
    return (raw.get("score", 100) or 0) >= min_confidence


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


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _get_any(obj: Any, *keys: str, default: Any = None) -> Any:
    for key in keys:
        value = _get(obj, key)
        if value is not None:
            return value
    return default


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


def _enum_values(values: list[Any] | None) -> list[str]:
    return [t.value if hasattr(t, "value") else str(t) for t in (values or [])]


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
            if min_confidence is not None and event.get("score", 100) < min_confidence:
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
    - Websocket subscription via pyunifiprotect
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
        """Subscribe to the pyunifiprotect websocket for real-time events.

        The ``subscribe_websocket`` method on the API client returns an
        unsubscribe callable which we store for clean shutdown. A second call
        while subscribed keeps the existing subscription.
        """
        if self._ws_unsub is not None:
            return
        self._ws_unsub = self._cm.client.subscribe_websocket(self._on_ws_message)
        logger.info("[event-mgr] Websocket subscription started.")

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
    # Websocket callback & parsing
    # ------------------------------------------------------------------

    def _on_ws_message(self, msg: WSSubscriptionMessage) -> None:
        """Callback invoked for every websocket message from the NVR.

        Filters for Event model updates and adds them to the ring buffer.
        """
        try:
            event_dict = self._parse_ws_message(msg)
            if event_dict:
                self._buffer.add(event_dict)
                logger.debug(
                    "[event-mgr] Buffered event: type=%s camera=%s",
                    event_dict.get("type"),
                    event_dict.get("camera_id"),
                )
                # Phase 4B: fan out to subscribers
                for cb in list(self._subscribers):
                    try:
                        cb(event_dict)
                    except Exception:
                        logger.debug("[event-mgr] subscriber callback failed", exc_info=True)
                # NOTE: Push notifications to MCP clients are not yet
                # supported because ServerSession.send_resource_updated()
                # is only accessible from within a request context.  When
                # FastMCP adds a public broadcast API we can wire it here.
        except Exception:
            logger.debug("[event-mgr] Error processing websocket message", exc_info=True)

    def _parse_ws_message(self, msg: WSSubscriptionMessage) -> dict[str, Any] | None:
        """Parse a pyunifiprotect WSSubscriptionMessage into a plain dict.

        Only ``ADD`` and ``UPDATE`` actions for ``Event`` models are
        captured.  Returns ``None`` for messages we don't care about.
        """
        if msg.action not in (WSAction.ADD, WSAction.UPDATE):
            return None

        obj = msg.new_obj
        if obj is None:
            return None

        # Only process Event model objects
        model = getattr(obj, "model", None)
        if model != ModelType.EVENT:
            return None

        # obj is an Event instance at this point
        return self._event_to_dict(obj)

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

    def _detected_thumbnails(self, event: Event) -> list[Any]:
        """Return detected-thumbnail metadata without fetching image bytes."""
        thumbnails: list[Any] = []
        metadata = _get(event, "metadata")
        raw_thumbnails = _get_any(metadata, "detected_thumbnails", "detectedThumbnails")
        if isinstance(raw_thumbnails, list):
            thumbnails.extend(raw_thumbnails)

        get_detected_thumbnail = getattr(event, "get_detected_thumbnail", None)
        if callable(get_detected_thumbnail):
            try:
                best_thumbnail = get_detected_thumbnail()
            except Exception:
                best_thumbnail = None
            if best_thumbnail is not None and not any(best_thumbnail is thumb for thumb in thumbnails):
                thumbnails.append(best_thumbnail)
        return [thumb for thumb in thumbnails if thumb is not None]

    def _face_recognition_fields(self, event: Event) -> dict[str, Any]:
        """Extract recognized-face identity metadata from detected thumbnails."""
        thumbnails = self._detected_thumbnails(event)
        if not thumbnails:
            return {}

        smart_detect_types = set(_enum_values(_get(event, "smart_detect_types")))
        face_thumbnails = [thumb for thumb in thumbnails if _get(thumb, "type") == "face"]
        candidates = face_thumbnails or (thumbnails if "face" in smart_detect_types else [])
        if not candidates:
            return {}

        def _score(thumb: Any) -> tuple[int, int, int, int]:
            group = _get(thumb, "group")
            name = _get_any(group, "matched_name", "matchedName", "name") or _get_any(
                thumb, "matched_name", "matchedName", "name"
            )
            group_id = _get_any(group, "id", "group_id", "groupId") or _get_any(thumb, "group_id", "groupId")
            confidence = _coerce_int(
                _get_any(group, "confidence", "matched_group_confidence", "matchedGroupConfidence")
                or _get_any(thumb, "confidence", "matched_group_confidence", "matchedGroupConfidence")
            )
            clock_best_wall = _get_any(thumb, "clock_best_wall", "clockBestWall")
            return (
                1 if name else 0,
                1 if group_id else 0,
                1 if clock_best_wall else 0,
                confidence or 0,
            )

        thumbnail = max(candidates, key=_score)
        group = _get(thumbnail, "group")
        recognized_person_id = _stringify(
            _get_any(group, "id", "group_id", "groupId") or _get_any(thumbnail, "group_id", "groupId")
        )
        recognized_person_name = _get_any(group, "matched_name", "matchedName", "name") or _get_any(
            thumbnail, "matched_name", "matchedName", "name"
        )
        recognized_person_confidence = _coerce_int(
            _get_any(group, "confidence", "matched_group_confidence", "matchedGroupConfidence")
            or _get_any(thumbnail, "confidence", "matched_group_confidence", "matchedGroupConfidence")
        )
        detected_thumbnail_id = _stringify(
            _get_any(thumbnail, "thumbnail_id", "thumbnailId", "cropped_id", "croppedId", "id")
        )

        fields: dict[str, Any] = {}
        if recognized_person_id:
            fields["recognized_person_id"] = recognized_person_id
        if recognized_person_name:
            fields["recognized_person_name"] = str(recognized_person_name)
        if recognized_person_confidence is not None:
            fields["recognized_person_confidence"] = recognized_person_confidence
        if detected_thumbnail_id:
            fields["detected_thumbnail_id"] = detected_thumbnail_id
        return fields

    def _license_plate_recognition_fields(self, event: Event) -> dict[str, Any]:
        """Extract recognized license-plate identity metadata from detected thumbnails.

        Mirrors :meth:`_face_recognition_fields` but targets LPR detections. The
        Protect API delivers the recognized plate text on the ``vehicle`` (or
        occasionally ``licensePlate``) thumbnail inside ``event.metadata.detected_thumbnails``;
        when present, it appears as ``thumbnail.name`` and/or
        ``thumbnail.group.matched_name``. The plate's group UUID and the
        recognition confidence are on the same ``group`` sub-object.
        """
        thumbnails = self._detected_thumbnails(event)
        if not thumbnails:
            return {}

        smart_detect_types = set(_enum_values(_get_any(event, "smart_detect_types", "smartDetectTypes")))
        if "licensePlate" not in smart_detect_types:
            return {}

        def _plate_text(thumb: Any) -> str | None:
            group = _get(thumb, "group")
            return _get_any(group, "matched_name", "matchedName", "name") or _get_any(
                thumb, "matched_name", "matchedName", "name"
            )

        # On LPR events the carrying thumbnail.type is usually "vehicle", but
        # accept "licensePlate" defensively; either way it must have a plate
        # string to be considered a recognition payload.
        candidates = [
            thumb for thumb in thumbnails if _get(thumb, "type") in ("vehicle", "licensePlate") and _plate_text(thumb)
        ]
        if not candidates:
            return {}

        def _score(thumb: Any) -> tuple[int, int]:
            group = _get(thumb, "group")
            confidence = _coerce_int(
                _get_any(group, "confidence", "matched_group_confidence", "matchedGroupConfidence")
                or _get_any(thumb, "confidence", "matched_group_confidence", "matchedGroupConfidence")
            )
            group_id = _get_any(group, "id", "group_id", "groupId") or _get_any(thumb, "group_id", "groupId")
            return (1 if group_id else 0, confidence or 0)

        thumbnail = max(candidates, key=_score)
        group = _get(thumbnail, "group")
        plate_text = _plate_text(thumbnail)
        plate_group_id = _stringify(
            _get_any(group, "id", "group_id", "groupId") or _get_any(thumbnail, "group_id", "groupId")
        )
        plate_confidence = _coerce_int(
            _get_any(group, "confidence", "matched_group_confidence", "matchedGroupConfidence")
            or _get_any(thumbnail, "confidence", "matched_group_confidence", "matchedGroupConfidence")
        )

        fields: dict[str, Any] = {}
        if plate_text:
            fields["recognized_plate_text"] = str(plate_text)
        if plate_group_id:
            fields["recognized_plate_group_id"] = plate_group_id
        if plate_confidence is not None:
            fields["recognized_plate_confidence"] = plate_confidence
        return fields

    async def _lookup_event_recognition_fields(self, event: Event) -> dict[str, Any]:
        """Fetch the same face event from the list/search path when detail drops group metadata."""
        if "face" not in set(_enum_values(_get(event, "smart_detect_types"))):
            return {}

        kwargs: dict[str, Any] = {
            "limit": 100,
            "sorting": "desc",
            "types": [EventType.SMART_DETECT, EventType.SMART_DETECT_LINE],
            "smart_detect_types": [SmartDetectObjectType.FACE],
        }
        if event.start:
            kwargs["start"] = event.start - timedelta(seconds=5)
            end = event.end or event.start
            kwargs["end"] = end + timedelta(minutes=1)

        try:
            events: list[Event] = await self._cm.client.get_events(**kwargs)
        except Exception:
            logger.debug("[event-mgr] Unable to backfill recognition metadata for event %s", event.id, exc_info=True)
            return {}

        for candidate in events:
            if candidate.id == event.id:
                return self._face_recognition_fields(candidate)
        return {}

    async def _lookup_event_plate_recognition_fields(self, event: Event) -> dict[str, Any]:
        """Fetch the same LPR event from the list/search path when the detail
        endpoint drops the plate group metadata (it keeps the plate text and
        confidence but not the stable group id). Mirrors
        :meth:`_lookup_event_recognition_fields` for license plates."""
        if "licensePlate" not in set(_enum_values(_get(event, "smart_detect_types"))):
            return {}

        kwargs: dict[str, Any] = {
            "limit": 100,
            "sorting": "desc",
            "types": [EventType.SMART_DETECT, EventType.SMART_DETECT_LINE],
            "smart_detect_types": [SmartDetectObjectType.LICENSE_PLATE],
        }
        if event.start:
            kwargs["start"] = event.start - timedelta(seconds=5)
            end = event.end or event.start
            kwargs["end"] = end + timedelta(minutes=1)

        try:
            events: list[Event] = await self._cm.client.get_events(**kwargs)
        except Exception:
            logger.debug("[event-mgr] Unable to backfill plate metadata for event %s", event.id, exc_info=True)
            return {}

        for candidate in events:
            if candidate.id == event.id:
                return self._license_plate_recognition_fields(candidate)
        return {}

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
            group_id = _stringify(_get(group, "id"))
            name = _get_any(group, "matched_name", "matchedName", "name")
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

    def _event_to_dict(self, event: Event, compact: bool = False) -> dict[str, Any]:
        """Convert a uiprotect ``Event`` object to a serialisable dict.

        When *compact* is True, omits low-value fields (thumbnail_id,
        category, sub_category, is_favorite) to reduce token usage in
        LLM contexts (~40% smaller per event).
        """
        result: dict[str, Any] = {
            "id": event.id,
            "type": event.type.value if isinstance(event.type, EventType) else str(event.type),
            "camera_id": event.camera_id,
            "camera_name": self._resolve_camera_name(event.camera_id),
            "start": event.start.isoformat() if event.start else None,
            "end": event.end.isoformat() if event.end else None,
            "score": event.score,
            "smart_detect_types": _enum_values(event.smart_detect_types),
        }
        result.update(self._face_recognition_fields(event))
        result.update(self._license_plate_recognition_fields(event))
        if not compact:
            result["thumbnail_id"] = event.thumbnail_id
            result["category"] = event.category
            result["sub_category"] = event.sub_category
            result["is_favorite"] = event.is_favorite
        return result

    def _raw_event_to_dict(
        self,
        raw: dict[str, Any],
        *,
        compact: bool = False,
        metadata_fields: list[str] | None = None,
    ) -> dict[str, Any]:
        """Convert a RAW UniFi event dict (as returned by api_request_list) to the
        same response shape as _event_to_dict.

        Unlike _event_to_dict (which takes a parsed uiprotect.Event), this path
        preserves every field UniFi returned — including fields uiprotect strips
        during parsing (linesStatus, zonesStatus, weather, etc.). Opt in to that
        extra data via `metadata_fields`.
        """
        camera_id = _get(raw, "camera") or _get(raw, "camera_id")
        type_value = _get(raw, "type")
        # raw start/end are epoch milliseconds; normalize to ISO strings to match
        # the existing _event_to_dict response shape.
        start_ms = _get(raw, "start")
        end_ms = _get(raw, "end")
        start_iso = (
            datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).isoformat()
            if isinstance(start_ms, (int, float))
            else None
        )
        end_iso = (
            datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).isoformat()
            if isinstance(end_ms, (int, float))
            else None
        )
        sdt = _get(raw, "smartDetectTypes") or _get(raw, "smart_detect_types") or []
        if not isinstance(sdt, list):
            sdt = []

        result: dict[str, Any] = {
            "id": _get(raw, "id"),
            "type": type_value,
            "camera_id": camera_id,
            "camera_name": self._resolve_camera_name(camera_id),
            "start": start_iso,
            "end": end_iso,
            "score": _get(raw, "score"),
            "smart_detect_types": sdt,
        }
        # Face + license-plate convenience extractors (rely on _get/_get_any,
        # which read both parsed Event objects and raw camelCase dicts).
        result.update(self._face_recognition_fields(raw))
        result.update(self._license_plate_recognition_fields(raw))

        if not compact:
            result["thumbnail_id"] = _get(raw, "thumbnail") or _get(raw, "thumbnail_id")
            result["category"] = _get(raw, "category")
            result["sub_category"] = _get(raw, "subCategory") or _get(raw, "sub_category")
            result["is_favorite"] = _get(raw, "isFavorite") or _get(raw, "is_favorite")

        if metadata_fields:
            raw_md = _get(raw, "metadata") or {}
            if "*" in metadata_fields:
                if raw_md:
                    result["metadata"] = raw_md
            else:
                filtered = {k: raw_md[k] for k in metadata_fields if k in raw_md}
                if filtered:
                    result["metadata"] = filtered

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
        """Query events from the NVR via the REST API, with the facts evidence needs.

        When camera_id or metadata_fields is set, or a range is given without
        an event type, bypasses uiprotect's get_events() (which has no camera
        filter, drops several metadata fields, and pages through every event
        in a range sent without types) and calls UniFi's events endpoint
        directly. An event type uiprotect does not know takes the same path,
        since get_events() cannot filter by it. Otherwise delegates to the
        existing uiprotect path for full backwards compatibility.
        """
        # Zero requests no results and must not turn into an invalid or uncapped
        # remote query on either the SDK or raw metadata path.
        if limit == 0:
            return SourcePage(rows=[], cap=0)
        start, end = _range_for_limit(start, end, limit)
        # uiprotect answers a start without types by walking the whole range,
        # 100 events per request, and only then applying the limit. The NVR
        # itself honours start/end without types in one request.
        bounded = start is not None and end is not None
        known_type = library_type(EventType, event_type) if event_type else None
        nvr_must_filter = known_type is None and (bounded or event_type)
        use_raw_path = bool(camera_id or metadata_fields or nvr_must_filter)

        if use_raw_path:
            raw_events = await self._read_raw_events(
                start_ms=int(start.timestamp() * 1000) if start is not None else None,
                end_ms=int(end.timestamp() * 1000) if end is not None else None,
                limit=limit,
                camera_id=camera_id,
                types=[known_type.value if known_type else event_type] if event_type else None,
            )

            results: list[dict[str, Any]] = []
            for raw in raw_events:
                results.append(self._raw_event_to_dict(raw, compact=compact, metadata_fields=metadata_fields))
            await self._apply_known_face_names(results)
            return _page(results, raw_count=len(raw_events), limit=limit, start=start, end=end)

        # ----- existing uiprotect path (unchanged) -----
        kwargs: dict[str, Any] = {"limit": limit, "sorting": "desc"}
        if start:
            kwargs["start"] = start
        if end:
            kwargs["end"] = end

        if known_type:
            kwargs["types"] = [known_type]

        events: list[Event] = await self._cm.client.get_events(**kwargs)

        results = []
        for ev in events:
            if camera_id and ev.camera_id != camera_id:
                continue
            results.append(self._event_to_dict(ev, compact=compact))

        await self._apply_known_face_names(results)
        # uiprotect drops unknown, non-device and low-score events after the NVR
        # applied the limit, so how many rows the NVR returned is unknown.
        return _page(results, raw_count=None, limit=limit, start=start, end=end, post_filtered=True)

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
        known_type = library_type(EventType, event_type) if event_type else None
        return await self._history(
            limit=limit,
            before=before,
            min_confidence=0,
            camera_id=camera_id,
            types=[known_type.value if known_type else event_type] if event_type else None,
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
        known_type = library_type(SmartDetectObjectType, detection_type) if detection_type else None
        return await self._history(
            limit=limit,
            before=before,
            min_confidence=min_confidence if min_confidence is not None else self._min_confidence,
            camera_id=camera_id,
            types=_SMART_DETECTION_EVENT_TYPES,
            smart_detect_types=[known_type.value if known_type else detection_type] if detection_type else None,
        )

    async def _read_whole_starts(
        self, *, until_ms: int | None, batch: int, **filters: Any
    ) -> tuple[list[dict[str, Any]], int | None]:
        """Read about ``batch`` rows up to ``until_ms``, never part of a group sharing a start time.

        The NVR gives events that share a start time in no fixed order, so the
        group at the edge of a full read may be incomplete. It is left out, and
        the returned bound, where the next read continues, includes it. The
        bound is ``None`` once nothing older is left.
        """
        while True:
            raw_events = await self._read_raw_events(
                limit=batch, start_ms=0 if until_ms is not None else None, end_ms=until_ms, **filters
            )
            if len(raw_events) < batch:
                return raw_events, None
            edge = _position(raw_events[-1]).start_ms
            whole = [raw for raw in raw_events if _position(raw).start_ms > edge]
            if whole:
                return whole, edge
            if batch >= _HISTORY_BATCH_MAX:
                logger.warning("[event-mgr] More than %s events share one start time; some are left out", batch)
                return raw_events, edge - 1
            until_ms, batch = edge, _HISTORY_BATCH_MAX

    async def _history(
        self,
        *,
        limit: int,
        before: EventPosition | None,
        min_confidence: int,
        **filters: Any,
    ) -> EventHistoryPage:
        """Return the ``limit`` newest matching rows that come after ``before`` in the history.

        Each read continues from the start time the last one reached. The NVR's
        ``offset`` is not used: a late-recorded event shifts every offset behind
        it, and a deep offset is slow. The first read of all sends no bound, so
        it does not depend on this host's clock agreeing with the NVR's.
        """
        if limit <= 0:
            return EventHistoryPage([], None)
        until_ms: int | None = None
        if before is not None:
            # No id sorts below the empty one, so nothing at that start time is left.
            until_ms = before.start_ms if before.event_id else before.start_ms - 1
        batch = (
            _RANGELESS_LIMIT_MAX if until_ms is None else min(max(limit + 1, _HISTORY_BATCH_MIN), _HISTORY_BATCH_MAX)
        )
        matched: list[dict[str, Any]] = []
        started = time.monotonic()
        for _ in range(_HISTORY_BATCHES):
            raw_events, until_ms = await self._read_whole_starts(until_ms=until_ms, batch=batch, **filters)
            matched += [
                raw
                for raw in sorted(raw_events, key=_position, reverse=True)
                if (before is None or _position(raw) < before) and _meets_confidence(raw, min_confidence)
            ]
            if until_ms is None or len(matched) > limit or time.monotonic() - started > _HISTORY_SECONDS:
                break
            batch = min(max(limit + 1, batch * 2), _HISTORY_BATCH_MAX)

        next_before = None
        if len(matched) > limit:
            matched = matched[:limit]
            next_before = _position(matched[-1])
        elif until_ms is not None:
            next_before = EventPosition(until_ms + 1, "")
        rows = [self._raw_event_to_dict(raw) for raw in matched]
        await self._apply_known_face_names(rows)
        return EventHistoryPage(rows, next_before)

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

    async def _fetch_event(self, event_id: str) -> Event | dict[str, Any]:
        """Read one event: parsed, or in the shape of ``_event_to_dict`` when uiprotect cannot parse it.

        Protect records event types uiprotect does not know (``automationDeleted``
        for a deleted alarm rule). Parsing one raises ValueError, though the event exists.
        """

        async def read(client: Any, event_id: str) -> Event | dict[str, Any]:
            try:
                return await client.get_event(event_id)
            except ValueError as exc:
                logger.debug("[event-mgr] Reading event %s unparsed: %s", event_id, type(exc).__name__)
                return self._raw_event_to_dict(await _raw_event(client, event_id))

        return await self._read_event(event_id, read)

    async def get_event(
        self,
        event_id: str,
        metadata_fields: list[str] | None = None,
    ) -> dict[str, Any]:
        """Get a single event by ID.

        When ``metadata_fields`` is non-empty, bypasses uiprotect's Event
        parsing and calls UniFi's ``events/<id>`` endpoint directly to
        preserve the full metadata payload (filtered to caller-requested
        top-level keys).

        Raises ``UniFiNotFoundError`` if the event does not exist, and the
        error for the failure itself if the NVR could not be read.
        """
        if metadata_fields:
            raw = await self._read_event(event_id, _raw_event)
            result = self._raw_event_to_dict(raw, metadata_fields=metadata_fields)
            await self._apply_known_face_names([result])
            return result

        event = await self._fetch_event(event_id)
        if isinstance(event, dict):
            await self._apply_known_face_names([event])
            return event
        result = self._event_to_dict(event)
        if not result.get("recognized_person_id") and not result.get("recognized_person_name"):
            result.update(await self._lookup_event_recognition_fields(event))
        if not result.get("recognized_plate_group_id"):
            result.update(await self._lookup_event_plate_recognition_fields(event))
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

        thumbnail_id = _get(event, "thumbnail_id")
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

        When camera_id or metadata_fields is set, bypasses uiprotect's
        get_events() and calls UniFi's events endpoint directly (same raw-API
        path as list_events) so that metadata fields are preserved. So does a
        detection type uiprotect does not know, which get_events() cannot
        filter by.
        """
        start, end = _range_for_limit(start, end, limit)
        min_conf = min_confidence if min_confidence is not None else self._min_confidence
        known_type = library_type(SmartDetectObjectType, detection_type) if detection_type else None
        use_raw_path = bool(camera_id or metadata_fields or (detection_type and known_type is None))

        if use_raw_path:
            raw_events = await self._read_raw_events(
                start_ms=int(start.timestamp() * 1000) if start is not None else None,
                end_ms=int(end.timestamp() * 1000) if end is not None else None,
                limit=limit,
                camera_id=camera_id,
                types=_SMART_DETECTION_EVENT_TYPES,
                smart_detect_types=[known_type.value if known_type else detection_type] if detection_type else None,
            )

            results: list[dict[str, Any]] = []
            for raw in raw_events:
                if not _meets_confidence(raw, min_conf):
                    continue
                results.append(self._raw_event_to_dict(raw, compact=compact, metadata_fields=metadata_fields))
            await self._apply_known_face_names(results)
            return _page(
                results, raw_count=len(raw_events), limit=limit, start=start, end=end, post_filtered=min_conf > 0
            )

        # ----- existing uiprotect path (unchanged) -----
        kwargs: dict[str, Any] = {
            "limit": limit,
            "sorting": "desc",
            "types": [EventType.SMART_DETECT, EventType.SMART_DETECT_LINE],
        }
        if start:
            kwargs["start"] = start
        if end:
            kwargs["end"] = end

        # Filter by smart detect type if specified
        if known_type:
            kwargs["smart_detect_types"] = [known_type]

        events: list[Event] = await self._cm.client.get_events(**kwargs)

        uiprotect_results: list[dict[str, Any]] = []
        for ev in events:
            if camera_id and ev.camera_id != camera_id:
                continue
            if ev.score < min_conf:
                continue
            uiprotect_results.append(self._event_to_dict(ev, compact=compact))

        await self._apply_known_face_names(uiprotect_results)
        # uiprotect filters after the NVR's limit too, so the raw row count is unknown.
        return _page(uiprotect_results, raw_count=None, limit=limit, start=start, end=end, post_filtered=True)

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

        event_type = _get(event, "type")
        camera_id = _get(event, "camera_id")
        return {
            "event_id": event_id,
            "type": event_type.value if isinstance(event_type, EventType) else str(event_type),
            "camera_id": camera_id,
            "camera_name": self._resolve_camera_name(camera_id),
            "current_is_favorite": _get(event, "is_favorite") or False,
            "proposed_is_favorite": True,
        }

    async def apply_acknowledge_event(self, event_id: str) -> dict[str, Any]:
        """Apply the acknowledge (favorite) mutation to the NVR."""
        event = await self._fetch_event(event_id)

        # Protect uses is_favorite as the closest analog to "acknowledged".
        # Events are not SDK-updatable models, so use Protect's dedicated
        # favorite endpoint. It returns an empty success body, which requires
        # api_request_raw rather than the JSON-decoding api_request helper.
        if _get(event, "is_favorite") is not True:
            await self._cm.client.api_request_raw(f"favorite-events/{event_id}", method="post")

        return {
            "event_id": event_id,
            "acknowledged": True,
            "is_favorite": True,
        }
