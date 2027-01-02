"""The Access event cursor: what it accepts, refuses and issues."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from unifi_api.services.access_event_key import (
    InvalidAccessEventCursor,
    InvalidAccessEventTopic,
    _decode_access_event_cursor,
    _encode_access_event_cursor,
    read_access_events_page,
    validate_access_event_topic,
)
from unifi_api.services.pagination import Cursor
from unifi_core.access.models.events import event_position
from unifi_core.event_history import EventPosition

from tests.graphql.fixtures._helpers import event_history


def _manager(rows: list[dict]) -> SimpleNamespace:
    return SimpleNamespace(list_events=AsyncMock(return_value=rows), events_history=event_history(rows, event_position))


def _encode_cursor_payload(payload: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


@pytest.mark.parametrize(
    "legacy_timestamp",
    [1787054400, 1787054400000, "2026-08-18T12:00:00Z"],
    ids=["epoch-seconds", "epoch-millis", "iso"],
)
@pytest.mark.asyncio
async def test_legacy_cursor_normalizes_timestamp_when_identity_is_not_in_the_newest_events(legacy_timestamp) -> None:
    rows = [
        {"id": "newer", "timestamp": 1787054401},
        {"id": "older", "timestamp": 1787054399},
    ]
    legacy_cursor = Cursor(last_id="event-no-longer-listed", last_ts=legacy_timestamp).encode()

    page, next_cursor = await read_access_events_page(_manager(rows), limit=10, cursor=legacy_cursor)

    assert [row["id"] for row in page] == ["older"]
    assert next_cursor is None


@pytest.mark.asyncio
async def test_a_cursor_past_a_whole_moment_resumes_below_it() -> None:
    """The history can end a page between two times, where no event's identity names the place."""
    rows = [{"id": "newer", "timestamp": 1787054401}, {"id": "older", "timestamp": 1787054399}]
    cursor = _encode_access_event_cursor(EventPosition(1787054401000, ""), topic="unlocks")

    page, next_cursor = await read_access_events_page(_manager(rows), limit=10, cursor=cursor, topic="unlocks")

    assert [row["id"] for row in page] == ["older"]
    assert next_cursor is None


@pytest.mark.parametrize(
    ("last_id", "last_ts"),
    [
        ("event-id", "2026-08-18T12:00:00Z"),
        (42, 1787054400000),
        ("event-id", 1787054400.75),
        ("event-id", None),
    ],
    ids=["iso", "integer", "finite-float", "null"],
)
def test_legacy_cursor_accepts_exact_supported_contract(last_id, last_ts) -> None:
    encoded = _encode_cursor_payload({"last_id": last_id, "last_ts": last_ts})

    cursor, is_legacy = _decode_access_event_cursor(encoded)

    assert is_legacy is True
    assert cursor == Cursor(last_id=str(last_id), last_ts=last_ts)


def test_version_1_access_cursor_remains_valid_for_default_admin_topic() -> None:
    encoded = _encode_cursor_payload(
        {
            "resource": "access_events",
            "version": 1,
            "last_id": "event-id",
            "last_ts": 1787054400000,
        }
    )

    cursor, is_legacy = _decode_access_event_cursor(encoded)

    assert is_legacy is False
    assert cursor == Cursor(last_id="event-id", last_ts=1787054400000)


def test_version_2_access_cursor_is_bound_to_its_topic() -> None:
    encoded = _encode_cursor_payload(
        {
            "resource": "access_events",
            "version": 2,
            "topic": "unlocks",
            "last_id": "event-id",
            "last_ts": 1787054400000,
        }
    )

    cursor, is_legacy = _decode_access_event_cursor(encoded, topic="unlocks")

    assert is_legacy is False
    assert cursor == Cursor(last_id="event-id", last_ts=1787054400000)

    with pytest.raises(InvalidAccessEventCursor, match="not requested topic 'access_denial'"):
        _decode_access_event_cursor(encoded, topic="access_denial")


def test_unscoped_cursors_only_resume_the_default_admin_topic() -> None:
    version_1 = _encode_cursor_payload(
        {
            "resource": "access_events",
            "version": 1,
            "last_id": "event-id",
            "last_ts": 1787054400000,
        }
    )
    legacy = Cursor(last_id="event-id", last_ts=1787054400000).encode()

    with pytest.raises(InvalidAccessEventCursor, match="version 1 has no topic"):
        _decode_access_event_cursor(version_1, topic="unlocks")
    with pytest.raises(InvalidAccessEventCursor, match="Legacy Access event cursors have no topic"):
        _decode_access_event_cursor(legacy, topic="unlocks")


@pytest.mark.asyncio
async def test_paging_mints_a_version_2_cursor_with_the_topic() -> None:
    rows = [
        {"id": "newer", "timestamp": 1787054401},
        {"id": "older", "timestamp": 1787054399},
    ]

    _, next_cursor = await read_access_events_page(_manager(rows), limit=1, cursor=None, topic="unlocks")

    payload = json.loads(base64.urlsafe_b64decode(next_cursor.encode()).decode())
    assert payload["version"] == 2
    assert payload["topic"] == "unlocks"


def test_topic_validation_uses_the_manager_vocabulary() -> None:
    assert validate_access_event_topic("unlocks") == "unlocks"
    with pytest.raises(InvalidAccessEventTopic, match="Unsupported Access event topic"):
        validate_access_event_topic("door_openings")


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"last_id": "event-id"}, "unknown legacy format"),
        ({"last_ts": 1787054400000}, "unknown legacy format"),
        ({"last_id": "event-id", "last_ts": 1787054400000, "extra": True}, "unknown legacy format"),
        ({"last_id": "", "last_ts": 1787054400000}, "last_id must be a stable identity"),
        ({"last_id": True, "last_ts": 1787054400000}, "last_id must be a string or integer"),
        ({"last_id": 1.5, "last_ts": 1787054400000}, "last_id must be a string or integer"),
        ({"last_id": None, "last_ts": 1787054400000}, "last_id must be a string or integer"),
        ({"last_id": ["event-id"], "last_ts": 1787054400000}, "last_id must be a string or integer"),
        ({"last_id": {"id": "event-id"}, "last_ts": 1787054400000}, "last_id must be a string or integer"),
        ({"last_id": "event-id", "last_ts": True}, "last_ts must be a string, integer, float, or null"),
        ({"last_id": "event-id", "last_ts": [1787054400000]}, "last_ts must be a string, integer, float, or null"),
        (
            {"last_id": "event-id", "last_ts": {"millis": 1787054400000}},
            "last_ts must be a string, integer, float, or null",
        ),
        ({"last_id": "event-id", "last_ts": float("nan")}, "last_ts must be finite"),
        ({"last_id": "event-id", "last_ts": float("inf")}, "last_ts must be finite"),
        ({"last_id": "event-id", "last_ts": float("-inf")}, "last_ts must be finite"),
        (
            {"resource": "network_events", "version": 1, "last_id": "event-id", "last_ts": 1787054400000},
            "unknown resource format",
        ),
        ({"version": 1, "last_id": "event-id", "last_ts": 1787054400000}, "unknown resource format"),
        (
            {"resource": "access_events", "version": 99, "last_id": "event-id", "last_ts": 1787054400000},
            "unsupported Access event cursor version",
        ),
    ],
)
def test_legacy_cursor_rejects_values_outside_supported_contract(payload, error) -> None:
    with pytest.raises(InvalidAccessEventCursor, match=error):
        _decode_access_event_cursor(_encode_cursor_payload(payload))


@pytest.mark.asyncio
@pytest.mark.parametrize("last_ts", [-5, 10**15, 10**30])
@pytest.mark.parametrize("versioned", [True, False])
async def test_a_time_no_event_can_have_is_refused(last_ts, versioned) -> None:
    payload = {"last_id": "evt", "last_ts": last_ts}
    if versioned:
        payload |= {"resource": "access_events", "version": 2, "topic": "admin"}

    with pytest.raises(InvalidAccessEventCursor, match="does not name a position"):
        await read_access_events_page(_manager([]), limit=5, cursor=_encode_cursor_payload(payload))


@pytest.mark.asyncio
async def test_an_old_cursor_without_a_time_is_found_among_as_many_events_as_requested() -> None:
    rows = [{"id": f"evt-{n:03}", "published": 1787054400000 - n} for n in range(200)]
    manager = _manager(rows)
    manager.list_events = AsyncMock(side_effect=lambda *, topic, limit: rows[:limit])
    cursor = _encode_cursor_payload({"last_id": "evt-150", "last_ts": 0})

    page, _ = await read_access_events_page(manager, limit=200, cursor=cursor)

    assert [row["id"] for row in page] == [f"evt-{n:03}" for n in range(151, 200)]
