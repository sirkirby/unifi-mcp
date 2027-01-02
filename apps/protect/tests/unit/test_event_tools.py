"""Tests for event tools."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_event_manager():
    """Patch event_manager in the tools module."""
    mgr = MagicMock()
    with patch("unifi_protect_mcp.tools.events.event_manager", mgr):
        yield mgr


# ---------------------------------------------------------------------------
# protect_list_events
# ---------------------------------------------------------------------------


class TestProtectListEvents:
    @pytest.mark.asyncio
    async def test_success(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_list_events

        mock_event_manager.list_events = AsyncMock(
            return_value=[
                {"id": "evt-1", "type": "motion", "camera_id": "cam-001"},
                {"id": "evt-2", "type": "ring", "camera_id": "cam-002"},
            ]
        )
        result = await protect_list_events()
        assert result["success"] is True
        assert result["data"]["count"] == 2
        assert len(result["data"]["events"]) == 2

    @pytest.mark.asyncio
    async def test_negative_limit_is_rejected_before_controller_io(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_list_events

        mock_event_manager.list_events = AsyncMock()
        result = await protect_list_events(limit=-1)

        assert result == {"success": False, "error": "Failed to list events: limit must be zero or greater"}
        mock_event_manager.list_events.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_with_filters(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_list_events

        mock_event_manager.list_events = AsyncMock(return_value=[])
        result = await protect_list_events(
            start="2026-03-16T00:00:00Z",
            end="2026-03-17T00:00:00Z",
            event_type="motion",
            camera_id="cam-001",
            limit=10,
        )
        assert result["success"] is True
        # Verify the manager was called with parsed datetime objects
        call_kwargs = mock_event_manager.list_events.call_args.kwargs
        assert call_kwargs["start"] is not None
        assert call_kwargs["end"] is not None
        assert call_kwargs["event_type"] == "motion"
        assert call_kwargs["camera_id"] == "cam-001"
        assert call_kwargs["limit"] == 10

    @pytest.mark.asyncio
    async def test_empty_results(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_list_events

        mock_event_manager.list_events = AsyncMock(return_value=[])
        result = await protect_list_events()
        assert result["success"] is True
        assert result["data"]["count"] == 0

    @pytest.mark.asyncio
    async def test_error(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_list_events

        mock_event_manager.list_events = AsyncMock(side_effect=RuntimeError("connection lost"))
        result = await protect_list_events()
        assert result["success"] is False
        assert "connection lost" in result["error"]

    @pytest.mark.asyncio
    async def test_invalid_datetime_falls_back_to_the_default_start(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_list_events

        mock_event_manager.list_events = AsyncMock(return_value=[])
        result = await protect_list_events(start="not-a-date")
        assert result["success"] is True
        call_kwargs = mock_event_manager.list_events.call_args.kwargs
        assert call_kwargs["end"] - call_kwargs["start"] == timedelta(hours=24)


# ---------------------------------------------------------------------------
# protect_get_event
# ---------------------------------------------------------------------------


class TestProtectGetEvent:
    @pytest.mark.asyncio
    async def test_success(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_get_event

        mock_event_manager.get_event = AsyncMock(
            return_value={
                "id": "evt-123",
                "type": "smartDetectZone",
                "score": 85,
                "recognized_person_id": "face-group-1",
                "recognized_person_name": "Assigned Person",
                "recognized_person_confidence": 94,
                "detected_thumbnail_id": "crop-1",
            }
        )
        result = await protect_get_event("evt-123")
        assert result["success"] is True
        assert result["data"]["id"] == "evt-123"
        assert result["data"]["recognized_person_name"] == "Assigned Person"

    @pytest.mark.asyncio
    async def test_not_found(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_get_event

        mock_event_manager.get_event = AsyncMock(side_effect=ValueError("Event not found: bad-id"))
        result = await protect_get_event("bad-id")
        assert result["success"] is False
        assert "Event not found" in result["error"]

    @pytest.mark.asyncio
    async def test_error(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_get_event

        mock_event_manager.get_event = AsyncMock(side_effect=RuntimeError("api error"))
        result = await protect_get_event("evt-123")
        assert result["success"] is False
        assert "api error" in result["error"]


# ---------------------------------------------------------------------------
# protect_get_event_thumbnail
# ---------------------------------------------------------------------------


class TestProtectGetEventThumbnail:
    @pytest.mark.asyncio
    async def test_success(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_get_event_thumbnail

        mock_event_manager.get_event_thumbnail = AsyncMock(
            return_value={
                "event_id": "evt-1",
                "thumbnail_available": True,
                "image_base64": "base64data",
                "content_type": "image/jpeg",
            }
        )
        result = await protect_get_event_thumbnail("evt-1")
        assert result["success"] is True
        assert result["data"]["thumbnail_available"] is True

    @pytest.mark.asyncio
    async def test_with_dimensions(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_get_event_thumbnail

        mock_event_manager.get_event_thumbnail = AsyncMock(
            return_value={"event_id": "evt-1", "thumbnail_available": True}
        )
        await protect_get_event_thumbnail("evt-1", width=320, height=240)
        mock_event_manager.get_event_thumbnail.assert_awaited_once_with("evt-1", width=320, height=240)

    @pytest.mark.asyncio
    async def test_not_found(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_get_event_thumbnail

        mock_event_manager.get_event_thumbnail = AsyncMock(side_effect=ValueError("Event not found"))
        result = await protect_get_event_thumbnail("bad-id")
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_error(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_get_event_thumbnail

        mock_event_manager.get_event_thumbnail = AsyncMock(side_effect=RuntimeError("fail"))
        result = await protect_get_event_thumbnail("evt-1")
        assert result["success"] is False


# ---------------------------------------------------------------------------
# protect_list_smart_detections
# ---------------------------------------------------------------------------


class TestProtectListSmartDetections:
    @pytest.mark.asyncio
    async def test_success(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_list_smart_detections

        mock_event_manager.list_smart_detections = AsyncMock(
            return_value=[
                {
                    "id": "sd-1",
                    "type": "smartDetectZone",
                    "score": 90,
                    "smart_detect_types": ["face"],
                    "recognized_person_id": "face-group-1",
                    "recognized_person_name": "Assigned Person",
                },
            ]
        )
        result = await protect_list_smart_detections()
        assert result["success"] is True
        assert result["data"]["count"] == 1
        assert result["data"]["detections"][0]["recognized_person_id"] == "face-group-1"

    @pytest.mark.asyncio
    async def test_with_filters(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_list_smart_detections

        mock_event_manager.list_smart_detections = AsyncMock(return_value=[])
        result = await protect_list_smart_detections(
            detection_type="person",
            camera_id="cam-001",
            min_confidence=80,
            limit=5,
        )
        assert result["success"] is True
        call_kwargs = mock_event_manager.list_smart_detections.call_args.kwargs
        assert call_kwargs["detection_type"] == "person"
        assert call_kwargs["camera_id"] == "cam-001"
        assert call_kwargs["min_confidence"] == 80
        assert call_kwargs["limit"] == 5

    @pytest.mark.asyncio
    async def test_error(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_list_smart_detections

        mock_event_manager.list_smart_detections = AsyncMock(side_effect=RuntimeError("fail"))
        result = await protect_list_smart_detections()
        assert result["success"] is False


# ---------------------------------------------------------------------------
# protect_recent_events
# ---------------------------------------------------------------------------


class TestProtectRecentEvents:
    @pytest.mark.asyncio
    async def test_success(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_recent_events

        mock_event_manager.get_recent_from_buffer.return_value = [
            {"id": "evt-1", "type": "motion", "recognized_person_name": "Assigned Person"},
            {"id": "evt-2", "type": "ring"},
        ]
        mock_event_manager.buffer_size = 10
        result = await protect_recent_events()
        assert result["success"] is True
        assert result["data"]["count"] == 2
        assert result["data"]["source"] == "websocket_buffer"
        assert result["data"]["buffer_size"] == 10
        assert result["data"]["events"][0]["recognized_person_name"] == "Assigned Person"

    @pytest.mark.asyncio
    async def test_with_filters(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_recent_events

        mock_event_manager.get_recent_from_buffer.return_value = []
        mock_event_manager.buffer_size = 0
        result = await protect_recent_events(event_type="motion", camera_id="cam-001", min_confidence=60, limit=5)
        assert result["success"] is True
        mock_event_manager.get_recent_from_buffer.assert_called_once_with(
            event_type="motion",
            camera_id="cam-001",
            min_confidence=60,
            limit=5,
        )

    @pytest.mark.asyncio
    async def test_empty_buffer(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_recent_events

        mock_event_manager.get_recent_from_buffer.return_value = []
        mock_event_manager.buffer_size = 0
        result = await protect_recent_events()
        assert result["success"] is True
        assert result["data"]["count"] == 0

    @pytest.mark.asyncio
    async def test_error(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_recent_events

        mock_event_manager.get_recent_from_buffer.side_effect = RuntimeError("buffer error")
        result = await protect_recent_events()
        assert result["success"] is False
        assert "buffer error" in result["error"]


# ---------------------------------------------------------------------------
# protect_subscribe_events
# ---------------------------------------------------------------------------


class TestProtectSubscribeEvents:
    @pytest.mark.asyncio
    async def test_returns_instructions(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_subscribe_events

        mock_event_manager.buffer_size = 5
        result = await protect_subscribe_events()
        assert result["success"] is True
        assert "protect://events/stream" in result["data"]["resource_uri"]
        assert "protect://events/stream/summary" in result["data"]["summary_uri"]
        assert "instructions" in result["data"]
        assert result["data"]["buffer_size"] == 5


# ---------------------------------------------------------------------------
# protect_acknowledge_event
# ---------------------------------------------------------------------------


class TestProtectAcknowledgeEvent:
    @pytest.mark.asyncio
    async def test_preview(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_acknowledge_event

        mock_event_manager.acknowledge_event = AsyncMock(
            return_value={
                "event_id": "evt-1",
                "type": "motion",
                "camera_id": "cam-001",
                "current_is_favorite": False,
                "proposed_is_favorite": True,
            }
        )
        result = await protect_acknowledge_event("evt-1", confirm=False)
        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["action"] == "acknowledge"
        assert result["preview"]["current"]["is_favorite"] is False
        assert result["preview"]["proposed"]["is_favorite"] is True

    @pytest.mark.asyncio
    async def test_confirm(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_acknowledge_event

        mock_event_manager.acknowledge_event = AsyncMock(
            return_value={
                "event_id": "evt-1",
                "type": "motion",
                "camera_id": "cam-001",
                "current_is_favorite": False,
                "proposed_is_favorite": True,
            }
        )
        mock_event_manager.apply_acknowledge_event = AsyncMock(
            return_value={"event_id": "evt-1", "acknowledged": True, "is_favorite": True}
        )
        result = await protect_acknowledge_event("evt-1", confirm=True)
        assert result["success"] is True
        assert result["data"]["acknowledged"] is True

    @pytest.mark.asyncio
    async def test_confirm_reports_persistence_failure(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_acknowledge_event

        mock_event_manager.acknowledge_event = AsyncMock(
            return_value={
                "event_id": "evt-1",
                "type": "motion",
                "camera_id": "cam-001",
                "current_is_favorite": False,
                "proposed_is_favorite": True,
            }
        )
        mock_event_manager.apply_acknowledge_event = AsyncMock(side_effect=RuntimeError("save rejected"))

        result = await protect_acknowledge_event("evt-1", confirm=True)

        assert result == {"success": False, "error": "Failed to acknowledge event: save rejected"}

    @pytest.mark.asyncio
    async def test_not_found(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_acknowledge_event

        mock_event_manager.acknowledge_event = AsyncMock(side_effect=ValueError("Event not found: bad-id"))
        result = await protect_acknowledge_event("bad-id", confirm=False)
        assert result["success"] is False
        assert "Event not found" in result["error"]

    @pytest.mark.asyncio
    async def test_error(self, mock_event_manager):
        from unifi_protect_mcp.tools.events import protect_acknowledge_event

        mock_event_manager.acknowledge_event = AsyncMock(side_effect=RuntimeError("api error"))
        result = await protect_acknowledge_event("evt-1", confirm=False)
        assert result["success"] is False
        assert "api error" in result["error"]


# ---------------------------------------------------------------------------
# _parse_datetime helper
# ---------------------------------------------------------------------------


class TestParseDatetime:
    @pytest.mark.parametrize("value", ["2026-03-16T12:00:00Z", "2026-03-16T12:00:00+05:00"])
    def test_valid_iso(self, value):
        from unifi_protect_mcp.tools.events import _parse_datetime

        dt = _parse_datetime(value)
        assert dt is not None
        assert dt.year == 2026
        assert dt.tzinfo is not None

    def test_naive_datetime_gets_utc(self):
        from unifi_protect_mcp.tools.events import _parse_datetime

        dt = _parse_datetime("2026-03-16T12:00:00")
        assert dt is not None
        assert dt.tzinfo is not None  # UTC added

    @pytest.mark.parametrize("value", [None, "", "not-a-date"])
    def test_invalid_returns_none(self, value):
        from unifi_protect_mcp.tools.events import _parse_datetime

        assert _parse_datetime(value) is None


# ---------------------------------------------------------------------------
# Documented range defaults (issue #930)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool_name", "manager_method"),
    [("protect_list_events", "list_events"), ("protect_list_smart_detections", "list_smart_detections")],
)
class TestDocumentedRangeDefaults:
    async def _call(self, mock_event_manager, tool_name, manager_method, **kwargs):
        from unifi_protect_mcp.tools import events

        setattr(mock_event_manager, manager_method, AsyncMock(return_value=[]))
        result = await getattr(events, tool_name)(**kwargs)
        assert result["success"] is True
        return getattr(mock_event_manager, manager_method).call_args.kwargs

    @pytest.mark.asyncio
    async def test_omitted_range_is_the_last_24_hours(self, mock_event_manager, tool_name, manager_method):
        before = datetime.now(timezone.utc)
        sent = await self._call(mock_event_manager, tool_name, manager_method)
        assert before <= sent["end"] <= datetime.now(timezone.utc)
        assert sent["end"] - sent["start"] == timedelta(hours=24)

    @pytest.mark.asyncio
    async def test_start_without_end_ends_now(self, mock_event_manager, tool_name, manager_method):
        before = datetime.now(timezone.utc)
        sent = await self._call(mock_event_manager, tool_name, manager_method, start="2026-03-16T00:00:00Z", limit=500)
        assert sent["start"] == datetime(2026, 3, 16, tzinfo=timezone.utc)
        assert before <= sent["end"] <= datetime.now(timezone.utc)
        assert sent["limit"] == 500

    @pytest.mark.asyncio
    async def test_end_without_start_starts_24_hours_earlier(self, mock_event_manager, tool_name, manager_method):
        sent = await self._call(mock_event_manager, tool_name, manager_method, end="2026-03-17T00:00:00Z")
        assert sent["start"] == datetime(2026, 3, 16, tzinfo=timezone.utc)
        assert sent["end"] == datetime(2026, 3, 17, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# An empty answer to a type filter
# ---------------------------------------------------------------------------


class TestTypeNote:
    """The NVR answers a type that does not exist with an empty list, which must not read as "nobody was there"."""

    @staticmethod
    async def _call(manager, tool: str, value: str, rows: list[dict]) -> dict:
        from unifi_protect_mcp.tools import events

        manager.list_events = AsyncMock(return_value=rows)
        manager.list_smart_detections = AsyncMock(return_value=rows)
        manager.get_recent_from_buffer = MagicMock(return_value=rows)
        manager.buffer_size = 0
        argument = "detection_type" if tool == "protect_list_smart_detections" else "event_type"
        result = await getattr(events, tool)(**{argument: value})
        assert result["success"] is True
        return result["data"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool", "value", "says"),
        [
            ("protect_list_events", "person", "smart detection type, not an event type"),
            ("protect_list_events", "sensorContact", "does not show that nothing happened"),
            ("protect_recent_events", "person", "smart detection type, not an event type"),
            ("protect_list_smart_detections", "motion", "event type, not a smart detection type"),
            ("protect_list_smart_detections", "drone", "does not show that nothing happened"),
        ],
    )
    async def test_an_empty_answer_names_the_filter(self, mock_event_manager, tool, value, says):
        assert says in (await self._call(mock_event_manager, tool, value, []))["note"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool", "value", "rows"),
        [
            ("protect_list_events", "motion", []),
            ("protect_list_smart_detections", "person", []),
            ("protect_list_events", "automationDeleted", [{"id": "evt-1", "type": "automationDeleted"}]),
        ],
    )
    async def test_a_known_type_or_a_match_needs_no_note(self, mock_event_manager, tool, value, rows):
        assert "note" not in await self._call(mock_event_manager, tool, value, rows)
