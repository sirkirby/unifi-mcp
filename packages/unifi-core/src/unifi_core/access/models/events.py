"""Shared field models for Access events (read-only).

Two classes:
- ``Event`` — an access event row (door open, denial, etc.).
- ``ActivitySummary`` — aggregated histogram summary over a time window.

All fields are read-only; there are no event mutation tools. The
``timestamp``, ``period_start``, and ``period_end`` fields are coerced
to ISO 8601 strings via ``_stringify_dt``. The ``top_users`` and
``buckets`` fields are JSON pass-throughs (dict or list).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import Field

from unifi_core.core_model import CoreModel
from unifi_core.event_history import EventPosition

SYNTHETIC_EVENT_ID_PREFIX = "access-syslog-v1-"
_SYSTEM_LOG_IDENTITY_FIELDS = frozenset({"published", "log_key", "event_type"})
_LOCAL_EVENT_FIELDS = frozenset({"_buffered_at"})


class Event(CoreModel):
    """Canonical Access event model (read-only)."""

    id: Optional[str] = Field(
        default=None,
        description="Controller event ID, or a stable synthetic ID for system-log rows",
        json_schema_extra={"mutable": False},
    )
    type: Optional[str] = Field(
        default=None, description="Event type (door_open, access_denied, etc.)", json_schema_extra={"mutable": False}
    )
    timestamp: Optional[str] = Field(
        default=None, description="ISO 8601 timestamp when the event occurred", json_schema_extra={"mutable": False}
    )
    door_id: Optional[str] = Field(
        default=None, description="Door UUID associated with the event", json_schema_extra={"mutable": False}
    )
    user_id: Optional[str] = Field(
        default=None, description="User UUID associated with the event", json_schema_extra={"mutable": False}
    )
    credential_id: Optional[str] = Field(
        default=None, description="Credential UUID used in the event", json_schema_extra={"mutable": False}
    )
    message: Optional[str] = Field(
        default=None,
        description="Human-readable summary of the event, as the controller renders it",
        json_schema_extra={"mutable": False},
    )
    result: Optional[str] = Field(
        default=None, description="Event result (granted, denied, etc.)", json_schema_extra={"mutable": False}
    )


class ActivitySummary(CoreModel):
    """Canonical Access activity histogram summary model (read-only)."""

    period_start: Optional[str] = Field(
        default=None, description="ISO 8601 start of the summary period", json_schema_extra={"mutable": False}
    )
    period_end: Optional[str] = Field(
        default=None, description="ISO 8601 end of the summary period", json_schema_extra={"mutable": False}
    )
    total_events: Optional[int] = Field(
        default=None, description="Total event count in the period", json_schema_extra={"mutable": False}
    )
    granted_count: Optional[int] = Field(
        default=None, description="Count of granted access events", json_schema_extra={"mutable": False}
    )
    denied_count: Optional[int] = Field(
        default=None, description="Count of denied access events", json_schema_extra={"mutable": False}
    )
    top_users: Optional[Any] = Field(
        default=None, description="Top users by event count (JSON pass-through)", json_schema_extra={"mutable": False}
    )
    buckets: Optional[Any] = Field(
        default=None, description="Histogram buckets (JSON pass-through)", json_schema_extra={"mutable": False}
    )


MUTABLE_FIELDS: frozenset[str] = frozenset()
READ_ONLY_FIELDS: frozenset[str] = frozenset(Event.model_fields.keys()) | frozenset(ActivitySummary.model_fields.keys())


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _stringify_dt(value: Any) -> Optional[str]:
    """Coerce a datetime-ish value to ISO 8601 string for serialization."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    iso = getattr(value, "isoformat", None)
    if callable(iso):
        try:
            return iso()
        except Exception:
            return None
    return str(value)


def event_identity(raw: Any) -> Optional[str]:
    """Return the stable public identity for an Access event.

    Native controller IDs are preserved. Access system-log rows currently
    carry an empty ``id``, so those rows receive a versioned SHA-256 content
    identity over their complete canonical payload. Request-topic context is
    deliberately absent: the same controller event may appear in more than
    one topic and must retain one identity across those views.

    The local ``_buffered_at`` arrival timestamp is excluded because it is not
    controller data and changes each time a websocket event is buffered.
    """
    native_id = _get(raw, "id")
    if native_id is not None and str(native_id).strip():
        return str(native_id)

    if not isinstance(raw, dict) or not (_SYSTEM_LOG_IDENTITY_FIELDS & raw.keys()):
        return None

    canonical = {key: value for key, value in raw.items() if key not in _LOCAL_EVENT_FIELDS and key != "id"}
    try:
        payload = json.dumps(
            canonical,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        return None
    return f"{SYNTHETIC_EVENT_ID_PREFIX}{hashlib.sha256(payload).hexdigest()}"


# Epoch seconds and epoch milliseconds both appear: system-log rows use millis
# (``published``) while legacy/websocket rows carry seconds. Left unconverted, a
# seconds row keys ~1000x lower than a millis row for the same instant, so in a
# mixed list every legacy row sinks to the bottom and can be stranded past the
# cursor window. Anything below this bound cannot plausibly be millis (it would
# be 1973), so it is seconds.
_MILLIS_LOWER_BOUND = 100_000_000_000


def _to_millis(value: int | float) -> int:
    if 0 < value < _MILLIS_LOWER_BOUND:
        return int(value * 1000)
    return int(value)


def event_millis(value: Any) -> int:
    """Coerce an event time to sortable epoch milliseconds.

    Access event times arrive in three shapes: ``published`` as epoch millis on
    system-log rows, an ISO 8601 string once normalised, and a bare number on
    legacy/websocket rows. A plain ``int()`` raises ``ValueError`` on the ISO
    form, which is enough to take a whole events query down.
    """
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return _to_millis(value)
    text = str(value).strip()
    if not text:
        return 0
    try:
        return _to_millis(int(text))
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        # A naive string would otherwise be read in the host's local zone,
        # which misorders it against the "+00:00" rows by the UTC offset and
        # makes the key differ between workers in different timezones - so a
        # cursor minted by one would window wrongly on another.
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _whole_row_digest(raw: dict[str, Any]) -> str:
    """Digest a complete row, for the shapes ``event_identity`` declines.

    It returns ``None`` for a row that is neither identified nor recognisably a
    system-log record. Such a row still has to sort deterministically against
    its neighbours, and only its full content can distinguish it.
    """
    canonical = {key: value for key, value in raw.items() if key not in _LOCAL_EVENT_FIELDS and key != "id"}
    try:
        payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        # Controller rows are JSON, so this is defensive. ``default=str`` keeps
        # a value that is merely unserialisable (a datetime, a Decimal) from
        # collapsing the whole row onto a shared key.
        payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def event_position(raw: Any) -> EventPosition:
    """Where an event sits in the log: its time in epoch milliseconds, then its identity.

    System-log rows are why the identity is not simply ``id``: the controller
    leaves it empty on those, so without a content identity every row of a page
    would share one position and the next page would come back short.
    """
    published = _get(raw, "published")
    start_ms = event_millis(published) if published is not None else 0
    if not start_ms:
        start_ms = event_millis(_get(raw, "timestamp") or _get(raw, "time"))
    identity = event_identity(raw)
    if not identity:
        if not isinstance(raw, dict):
            raise ValueError("Access event row lacks a stable identity")
        identity = _whole_row_digest(raw)
    return EventPosition(start_ms, str(identity))


def with_event_identity(raw: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of *raw* with its stable public event ID attached."""
    identity = event_identity(raw)
    if identity is None or raw.get("id") == identity:
        return raw.copy()
    return {**raw, "id": identity}


def _epoch_millis_to_iso(value: Any) -> Optional[str]:
    """Render an epoch-millisecond integer as a UTC ISO 8601 string."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _metadata_entry_id(raw: Any, *keys: str, expected_type: Optional[str] = None) -> Optional[str]:
    """Pull an id out of the system log's ``metadata`` sub-objects.

    Each entry looks like ``{"id": ..., "type": ..., "display_name": ...}``.
    The first key resolving to an entry with an id wins.

    ``expected_type`` guards against mis-attribution, which the entries invite:
    ``actor`` is whatever caused the event, and for an ``access.dps.status.update``
    record that is the door hub rather than a person. Reading its id ungated
    reports a device as the user who opened the door. The same applies to
    readers, which carry a device id that is not the id of any door.
    """
    metadata = _get(raw, "metadata")
    if not isinstance(metadata, dict):
        return None
    for key in keys:
        entry = metadata.get(key)
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        if expected_type is not None and entry.get("type") != expected_type:
            continue
        return str(entry["id"])
    return None


def event_from_controller(raw: Any) -> Event:
    """Build an Event from a manager dict or object.

    Handles both event shapes this project sees. The websocket/legacy records
    carry ``type``/``timestamp``/``door_id``/``user_id`` directly. The
    ``insights/system_log/search`` records - what ``list_events`` actually
    returns - use ``event_type``, ``published`` in epoch milliseconds, and
    nest the actor and door inside ``metadata``. Reading only the first set
    left every system-log row serializing to nothing but an id and a result.

    ``credential_id`` is deliberately read only from a top-level field. The
    live system-log rows carry credential context under ``authentication``
    and ``nfc_id`` rather than ``credential``, and which of those is the
    canonical credential identity is not yet established, so this serializer
    makes no claim rather than a plausible-looking wrong one.
    """
    return Event(
        id=event_identity(raw),
        type=_get(raw, "type") or _get(raw, "event_type") or _get(raw, "log_key"),
        timestamp=(
            _stringify_dt(_get(raw, "timestamp") or _get(raw, "time")) or _epoch_millis_to_iso(_get(raw, "published"))
        ),
        door_id=_get(raw, "door_id") or _metadata_entry_id(raw, "door", expected_type="door"),
        user_id=_get(raw, "user_id") or _metadata_entry_id(raw, "actor", "user", expected_type="user"),
        credential_id=_get(raw, "credential_id"),
        message=_get(raw, "message"),
        result=_get(raw, "result"),
    )


def activity_summary_from_controller(raw: Any) -> ActivitySummary:
    """Build an ActivitySummary from a manager dict or object."""
    if not isinstance(raw, dict):
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump()
        else:
            raw = {}
    return ActivitySummary(
        period_start=_stringify_dt(raw.get("period_start") or raw.get("since")),
        period_end=_stringify_dt(raw.get("period_end") or raw.get("until")),
        total_events=raw.get("total_events") or raw.get("total"),
        granted_count=raw.get("granted_count"),
        denied_count=raw.get("denied_count"),
        top_users=raw.get("top_users"),
        buckets=raw.get("buckets") or raw.get("histogram"),
    )
