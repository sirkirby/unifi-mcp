"""Pages and cursors of the Access event log, shared by the REST route and GraphQL.

The order of events, their time and then their identity, is ``unifi_core``'s
``event_position``. This module owns the opaque cursor around it, which is bound
to one topic and still reads the formats issued by earlier versions.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from unifi_core.access.managers.event_manager import SYSTEM_LOG_TOPICS
from unifi_core.access.models.events import event_millis, event_position
from unifi_core.event_history import EventPosition

from unifi_api.services.event_history import cursor_position
from unifi_api.services.pagination import Cursor, InvalidCursor

__all__ = [
    "InvalidAccessEventCursor",
    "InvalidAccessEventTopic",
    "read_access_events_page",
    "validate_access_event_topic",
]

_CURSOR_RESOURCE = "access_events"
_CURSOR_VERSION = 2
_UNTOPICED_CURSOR_VERSION = 1
_DEFAULT_TOPIC = "admin"
# At least this many of the newest events are searched for the one a pre-versioned cursor names.
_LEGACY_LOOKUP = 100


class InvalidAccessEventCursor(ValueError):
    """An Access-event cursor cannot be decoded or safely migrated."""


class InvalidAccessEventTopic(ValueError):
    """An Access-event topic is outside the controller's supported vocabulary."""


def validate_access_event_topic(topic: str) -> str:
    """Validate an API topic against the Access manager's canonical vocabulary."""
    if topic not in SYSTEM_LOG_TOPICS:
        raise InvalidAccessEventTopic(
            f"Unsupported Access event topic {topic!r}. Choose one of: {', '.join(SYSTEM_LOG_TOPICS)}."
        )
    return topic


def _decode_cursor_payload(encoded: str) -> dict[str, Any]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(encoded.encode()).decode())
    except Exception as exc:
        raise InvalidAccessEventCursor(f"invalid Access event cursor: {exc}") from exc
    if not isinstance(payload, dict):
        raise InvalidAccessEventCursor("invalid Access event cursor: expected an object payload")
    return payload


def _validated_identity(payload: dict[str, Any], *, allow_empty: bool = False) -> str:
    if "last_id" not in payload:
        raise InvalidAccessEventCursor("invalid Access event cursor: last_id is required")
    if isinstance(payload["last_id"], bool) or not isinstance(payload["last_id"], (str, int)):
        raise InvalidAccessEventCursor("invalid Access event cursor: last_id must be a string or integer")
    identity = str(payload["last_id"])
    if not identity and not allow_empty:
        raise InvalidAccessEventCursor("invalid Access event cursor: last_id must be a stable identity")
    return identity


def _decode_access_event_cursor(encoded: str, *, topic: str = _DEFAULT_TOPIC) -> tuple[Cursor, bool]:
    """Return ``(cursor, is_legacy)`` after validating its resource format."""
    validate_access_event_topic(topic)
    payload = _decode_cursor_payload(encoded)
    marker_keys = {"resource", "version"} & payload.keys()
    if marker_keys:
        if payload.get("resource") != _CURSOR_RESOURCE:
            raise InvalidAccessEventCursor("invalid Access event cursor: unknown resource format")
        version = payload.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise InvalidAccessEventCursor(f"unsupported Access event cursor version: {version!r}")

        if version == _UNTOPICED_CURSOR_VERSION:
            if set(payload) != {"resource", "version", "last_id", "last_ts"}:
                raise InvalidAccessEventCursor("invalid Access event cursor: unknown versioned format")
            if topic != _DEFAULT_TOPIC:
                raise InvalidAccessEventCursor(
                    "Access event cursor version 1 has no topic and can only resume the default 'admin' topic"
                )
        elif version == _CURSOR_VERSION:
            if set(payload) != {"resource", "version", "topic", "last_id", "last_ts"}:
                raise InvalidAccessEventCursor("invalid Access event cursor: unknown versioned format")
            cursor_topic = payload.get("topic")
            if not isinstance(cursor_topic, str) or cursor_topic not in SYSTEM_LOG_TOPICS:
                raise InvalidAccessEventCursor("invalid Access event cursor: unsupported topic")
            if cursor_topic != topic:
                raise InvalidAccessEventCursor(
                    f"Access event cursor is for topic {cursor_topic!r}, not requested topic {topic!r}"
                )
        else:
            raise InvalidAccessEventCursor(f"unsupported Access event cursor version: {version!r}")

        # An empty identity is a real position: just past every event at that time.
        identity = _validated_identity(payload, allow_empty=version == _CURSOR_VERSION)
        last_ts = payload.get("last_ts")
        if isinstance(last_ts, bool) or not isinstance(last_ts, int):
            raise InvalidAccessEventCursor(
                f"invalid Access event cursor: version {version} requires epoch milliseconds"
            )
        return Cursor(last_id=identity, last_ts=last_ts), False

    if topic != _DEFAULT_TOPIC:
        raise InvalidAccessEventCursor(
            "Legacy Access event cursors have no topic and can only resume the default 'admin' topic"
        )
    if set(payload) != {"last_id", "last_ts"}:
        raise InvalidAccessEventCursor("invalid Access event cursor: unknown legacy format")
    try:
        cursor = Cursor.decode(encoded)
    except InvalidCursor as exc:
        raise InvalidAccessEventCursor(f"invalid Access event cursor: {exc}") from exc
    identity = _validated_identity(payload)
    return Cursor(last_id=identity, last_ts=cursor.last_ts), True


def _position(start_ms: Any, event_id: Any) -> EventPosition:
    try:
        return cursor_position(start_ms, event_id)
    except InvalidCursor as exc:
        raise InvalidAccessEventCursor(f"invalid Access event cursor: {exc}") from exc


async def _migrate_legacy_cursor(cursor: Cursor, mgr: Any, topic: str, limit: int) -> EventPosition:
    """Recover the position from the event the cursor names, then fall back to its timestamp."""
    newest = await mgr.list_events(topic=topic, limit=max(limit, _LEGACY_LOOKUP))
    matching = {position for position in map(event_position, newest) if position.event_id == cursor.last_id}
    if len(matching) == 1:
        return matching.pop()
    if len(matching) > 1:
        raise InvalidAccessEventCursor(
            "cannot resume legacy Access event cursor: stable identity matches multiple event positions"
        )

    timestamp = event_millis(cursor.last_ts)
    if not timestamp:
        raise InvalidAccessEventCursor(
            "cannot resume legacy Access event cursor: event identity is absent and timestamp is unrecoverable"
        )
    return _position(timestamp, cursor.last_id)


def _encode_access_event_cursor(position: EventPosition, *, topic: str) -> str:
    payload = json.dumps(
        {
            "resource": _CURSOR_RESOURCE,
            "version": _CURSOR_VERSION,
            "topic": topic,
            "last_id": position.event_id,
            "last_ts": position.start_ms,
        }
    ).encode()
    return base64.urlsafe_b64encode(payload).decode()


async def read_access_events_page(
    mgr: Any, *, limit: int, cursor: str | None, topic: str = _DEFAULT_TOPIC
) -> tuple[list[dict], str | None]:
    """Return one page of a topic, and the cursor for the next."""
    validate_access_event_topic(topic)
    before = None
    if cursor:
        decoded, is_legacy = _decode_access_event_cursor(cursor, topic=topic)
        if is_legacy:
            before = await _migrate_legacy_cursor(decoded, mgr, topic, limit)
        else:
            before = _position(decoded.last_ts, decoded.last_id)
    rows, following = await mgr.events_history(limit=limit, before=before, topic=topic)
    return rows, _encode_access_event_cursor(following, topic=topic) if following else None
