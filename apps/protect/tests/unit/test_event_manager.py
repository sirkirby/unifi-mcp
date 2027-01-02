"""Tests for EventManager domain logic."""

from __future__ import annotations

import traceback
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from uiprotect.exceptions import BadRequest, NotAuthorized, NvrError

from unifi_core.exceptions import UniFiAuthError, UniFiConnectionError, UniFiNotFoundError
from unifi_core.protect.managers.event_manager import EventManager

_NOT_FOUND = BadRequest("Request failed: /events/missing - Status: 404 - Reason: Entity 'event' not found")


def _make_event(**overrides) -> dict:
    """An event as the console's JSON holds it."""
    return {
        "id": "evt-001",
        "type": "motion",
        "camera": "cam-001",
        "start": 1773662400000,
        "end": None,
        "score": 85,
        "smartDetectTypes": [],
        "thumbnail": "thumb-001",
        "category": "motion",
        "isFavorite": False,
    } | overrides


def _make_connection_manager(events=(), event=None) -> MagicMock:
    """A connection whose console lists ``events`` and answers a read of one with ``event``."""
    cm = MagicMock()
    cm.client.api_request_list = AsyncMock(return_value=list(events))
    cm.client.api_request_obj = AsyncMock(return_value=event)
    cm.client.get_event_thumbnail = AsyncMock()
    cm.client.api_request = AsyncMock(return_value={"groups": []})
    cm.client.api_request_raw = AsyncMock(return_value=b"")
    return cm


# ---------------------------------------------------------------------------
# EventManager construction
# ---------------------------------------------------------------------------


class TestEventManagerInit:
    def test_default_config(self):
        cm = _make_connection_manager()
        mgr = EventManager(cm)
        assert mgr._min_confidence == 50
        assert mgr._buffer._buffer.maxlen == 100
        assert mgr._buffer._ttl == 300

    def test_custom_config(self):
        cm = _make_connection_manager()
        mgr = EventManager(
            cm, config={"buffer_size": 50, "buffer_ttl_seconds": 60, "smart_detection_min_confidence": 70}
        )
        assert mgr._min_confidence == 70
        assert mgr._buffer._buffer.maxlen == 50
        assert mgr._buffer._ttl == 60


# ---------------------------------------------------------------------------
# Live events
# ---------------------------------------------------------------------------


class TestEventManagerLiveEvents:
    def test_keeps_the_metadata_for_callers_who_ask_for_it(self):
        mgr = EventManager(_make_connection_manager())
        mgr._on_live_event(_make_event(metadata={"weather": "rain"}))
        (event,) = mgr.get_recent_from_buffer()
        assert event["id"] == "evt-001"
        assert event["metadata"] == {"weather": "rain"}

    def test_an_unreadable_event_is_skipped(self):
        mgr = EventManager(_make_connection_manager())
        mgr._on_live_event(_make_event(start="not a time"))
        assert mgr.buffer_size == 0


# ---------------------------------------------------------------------------
# Buffer access
# ---------------------------------------------------------------------------


class TestEventManagerBufferAccess:
    def test_get_recent_from_buffer(self):
        cm = _make_connection_manager()
        mgr = EventManager(cm)
        for i in range(5):
            mgr._on_live_event(_make_event(id=f"evt-{i}"))
        results = mgr.get_recent_from_buffer()
        assert len(results) == 5

    def test_get_recent_with_filters(self):
        cm = _make_connection_manager()
        mgr = EventManager(cm)
        # Add a motion event
        mgr._on_live_event(_make_event(id="evt-1"))
        # Add a smart detect event
        mgr._on_live_event(_make_event(id="evt-2", type="smartDetectZone", camera="cam-002"))

        results = mgr.get_recent_from_buffer(camera_id="cam-001")
        assert len(results) == 1
        assert results[0]["id"] == "evt-1"


# ---------------------------------------------------------------------------
# Websocket lifecycle
# ---------------------------------------------------------------------------


class TestEventManagerWebsocketLifecycle:
    @pytest.mark.asyncio
    async def test_start_listening(self):
        cm = _make_connection_manager()
        mgr = EventManager(cm)
        await mgr.start_listening()
        cm.client.subscribe_event_json.assert_called_once_with(mgr._on_live_event)
        assert mgr._ws_unsub is not None

    @pytest.mark.asyncio
    async def test_stop_listening(self):
        cm = _make_connection_manager()
        unsub = MagicMock()
        cm.client.subscribe_event_json = MagicMock(return_value=unsub)
        mgr = EventManager(cm)
        await mgr.start_listening()
        await mgr.stop_listening()
        unsub.assert_called_once()
        assert mgr._ws_unsub is None

    @pytest.mark.asyncio
    async def test_stop_listening_when_not_started(self):
        cm = _make_connection_manager()
        mgr = EventManager(cm)
        # Should not raise
        await mgr.stop_listening()
        assert mgr._ws_unsub is None

    def test_set_server(self):
        cm = _make_connection_manager()
        mgr = EventManager(cm)
        mock_server = MagicMock()
        mgr.set_server(mock_server)
        assert mgr._server is mock_server


# ---------------------------------------------------------------------------
# REST API: list_events
# ---------------------------------------------------------------------------


class TestEventManagerListEvents:
    @pytest.mark.asyncio
    async def test_basic_list(self):
        events = [_make_event(id="evt-1"), _make_event(id="evt-2")]
        cm = _make_connection_manager(events=events)
        mgr = EventManager(cm)
        results = await mgr.list_events()
        assert len(results) == 2
        assert results[0]["id"] == "evt-1"
        cm.client.api_request_list.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_filters_are_the_consoles_own(self):
        cm = _make_connection_manager()
        await EventManager(cm).list_events(camera_id="cam-001", event_type="motion", limit=10)
        params = cm.client.api_request_list.call_args.kwargs["params"]
        assert (params["cameras"], params["types"], params["limit"]) == (["cam-001"], ["motion"], 10)

    @pytest.mark.asyncio
    async def test_time_range_is_one_request(self):
        cm = _make_connection_manager()
        start = datetime(2026, 3, 15, tzinfo=timezone.utc)
        end = datetime(2026, 3, 16, tzinfo=timezone.utc)
        await EventManager(cm).list_events(start=start, end=end, limit=150)
        cm.client.api_request_list.assert_awaited_once()
        params = cm.client.api_request_list.call_args.kwargs["params"]
        assert params["start"] == int(start.timestamp() * 1000)
        assert params["end"] == int(end.timestamp() * 1000)
        assert params["limit"] == 150
        assert "types" not in params

    @pytest.mark.asyncio
    async def test_empty_results(self):
        cm = _make_connection_manager(events=[])
        mgr = EventManager(cm)
        results = await mgr.list_events()
        assert results == []


# ---------------------------------------------------------------------------
# REST API: get_event
# ---------------------------------------------------------------------------


class TestEventManagerGetEvent:
    @pytest.mark.asyncio
    async def test_success(self):
        cm = _make_connection_manager(event=_make_event(id="evt-123"))
        mgr = EventManager(cm)
        result = await mgr.get_event("evt-123")
        assert result["id"] == "evt-123"
        cm.client.api_request_obj.assert_awaited_once_with("events/evt-123")

    @pytest.mark.asyncio
    async def test_backfills_recognition_metadata_from_list_path(self):
        detail_event = _make_event(
            id="evt-123",
            type="smartDetectZone",
            smartDetectTypes=["face"],
            metadata={"detectedThumbnails": [{"type": "face", "croppedId": "detail-crop"}]},
        )
        list_event = _make_event(
            id="evt-123",
            type="smartDetectZone",
            smartDetectTypes=["face"],
            metadata={
                "detectedThumbnails": [
                    {
                        "type": "face",
                        "croppedId": "list-crop",
                        "group": {"id": "face-group-1", "matchedName": "Assigned Person", "confidence": 94},
                    }
                ]
            },
        )
        cm = _make_connection_manager(events=[list_event], event=detail_event)
        mgr = EventManager(cm)

        result = await mgr.get_event("evt-123")

        assert result["recognized_person_id"] == "face-group-1"
        assert result["recognized_person_name"] == "Assigned Person"
        assert result["recognized_person_confidence"] == 94
        assert result["detected_thumbnail_id"] == "list-crop"
        cm.client.api_request_list.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_backfills_plate_metadata_from_list_path(self):
        """get_event's detail endpoint drops the plate group id (keeps text +
        confidence); recover the stable group id from the list/search path,
        mirroring the face backfill."""
        detail_event = _make_event(
            id="evt-lpr-1",
            type="smartDetectZone",
            smartDetectTypes=["licensePlate", "vehicle"],
            # detail thumbnail carries the plate text + confidence but NO group.id
            metadata={"detectedThumbnails": [{"type": "vehicle", "name": "ABC123", "confidence": 90}]},
        )
        list_event = _make_event(
            id="evt-lpr-1",
            type="smartDetectZone",
            smartDetectTypes=["licensePlate", "vehicle"],
            metadata={
                "detectedThumbnails": [
                    {
                        "type": "vehicle",
                        "name": "ABC123",
                        "group": {"id": "plate-group-1", "matchedName": "ABC123", "confidence": 91},
                    }
                ]
            },
        )
        cm = _make_connection_manager(events=[list_event], event=detail_event)
        mgr = EventManager(cm)

        result = await mgr.get_event("evt-lpr-1")

        assert result["recognized_plate_text"] == "ABC123"
        assert result["recognized_plate_group_id"] == "plate-group-1"
        assert result["recognized_plate_confidence"] == 91
        cm.client.api_request_list.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_not_found(self):
        cm = _make_connection_manager()
        cm.client.api_request_obj = AsyncMock(side_effect=_NOT_FOUND)
        mgr = EventManager(cm)
        with pytest.raises(UniFiNotFoundError):
            await mgr.get_event("nonexistent")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("metadata_fields", [None, ["*"]])
    @pytest.mark.parametrize(
        ("failure", "expected"),
        [
            (TimeoutError(), TimeoutError),
            (NvrError("Request failed: /events/evt - Status: 503 - Reason: busy"), UniFiConnectionError),
            (NotAuthorized("Request failed: /events/evt - Status: 401 - Reason: no"), UniFiAuthError),
        ],
    )
    async def test_a_failed_read_is_not_reported_as_a_missing_event(self, failure, expected, metadata_fields):
        cm = _make_connection_manager()
        cm.client.api_request_obj = AsyncMock(side_effect=failure)
        with pytest.raises(expected) as raised:
            await EventManager(cm).get_event("evt", metadata_fields=metadata_fields)
        assert not isinstance(raised.value, UniFiNotFoundError)
        # Tool handlers log the traceback, which must not carry the NVR's own text.
        assert "Reason:" not in "".join(traceback.format_exception(raised.value))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("metadata_fields", [None, ["*"]])
    async def test_a_refused_sign_in_keeps_its_own_error(self, metadata_fields):
        refused = UniFiAuthError("Sign-in was refused. Check the username and password.")

        class RefusedConnection:
            @property
            def client(self):
                raise refused

        with pytest.raises(UniFiAuthError) as raised:
            await EventManager(RefusedConnection()).get_event("evt", metadata_fields=metadata_fields)
        assert raised.value is refused


class TestEventTypeTheLibraryDoesNotKnow:
    """Protect records types uiprotect has no name for, without a camera, score or thumbnail."""

    @pytest.fixture
    def cm(self):
        return _make_connection_manager(
            event={"id": "evt-1", "type": "automationDeleted", "start": 1766378819000, "isFavorite": False}
        )

    @pytest.mark.asyncio
    async def test_get_event_returns_it(self, cm):
        result = await EventManager(cm).get_event("evt-1")
        assert (result["id"], result["type"]) == ("evt-1", "automationDeleted")
        assert result["start"].startswith("2025-12-22T")
        cm.client.api_request_obj.assert_awaited_once_with("events/evt-1")

    @pytest.mark.asyncio
    async def test_thumbnail_says_there_is_none(self, cm):
        result = await EventManager(cm).get_event_thumbnail("evt-1")
        assert result["thumbnail_available"] is False
        cm.client.get_event_thumbnail.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_thumbnail_is_fetched_by_its_id(self, cm):
        cm.client.api_request_obj.return_value["thumbnail"] = "thumb-1"
        cm.client.get_event_thumbnail.return_value = b"jpeg"
        result = await EventManager(cm).get_event_thumbnail("evt-1")
        assert (result["thumbnail_id"], result["thumbnail_available"]) == ("thumb-1", True)

    @pytest.mark.asyncio
    async def test_acknowledge_previews_and_applies(self, cm):
        mgr = EventManager(cm)
        preview = await mgr.acknowledge_event("evt-1")
        assert (preview["type"], preview["current_is_favorite"]) == ("automationDeleted", False)
        cm.client.api_request_raw.assert_not_awaited()
        assert (await mgr.apply_acknowledge_event("evt-1"))["acknowledged"] is True
        cm.client.api_request_raw.assert_awaited_once_with("favorite-events/evt-1", method="post")

    @pytest.mark.asyncio
    async def test_still_not_found_when_protect_does_not_have_it(self, cm):
        cm.client.api_request_obj.side_effect = _NOT_FOUND
        with pytest.raises(UniFiNotFoundError):
            await EventManager(cm).get_event("evt-1")


# ---------------------------------------------------------------------------
# REST API: get_event_thumbnail
# ---------------------------------------------------------------------------


class TestEventManagerGetEventThumbnail:
    @pytest.mark.asyncio
    async def test_success(self):
        cm = _make_connection_manager(event=_make_event(id="evt-1", thumbnail="thumb-abc"))
        cm.client.get_event_thumbnail = AsyncMock(return_value=b"\xff\xd8JPEG")
        mgr = EventManager(cm)
        result = await mgr.get_event_thumbnail("evt-1")
        assert result["thumbnail_available"] is True
        assert result["content_type"] == "image/jpeg"
        assert "image_base64" in result

    @pytest.mark.asyncio
    async def test_no_thumbnail_id(self):
        cm = _make_connection_manager(event=_make_event(id="evt-1", thumbnail=None))
        mgr = EventManager(cm)
        result = await mgr.get_event_thumbnail("evt-1")
        assert result["thumbnail_available"] is False

    @pytest.mark.asyncio
    async def test_thumbnail_returns_none(self):
        cm = _make_connection_manager(event=_make_event(id="evt-1", thumbnail="thumb-abc"))
        cm.client.get_event_thumbnail = AsyncMock(return_value=None)
        mgr = EventManager(cm)
        result = await mgr.get_event_thumbnail("evt-1")
        assert result["thumbnail_available"] is False

    @pytest.mark.asyncio
    async def test_event_not_found(self):
        cm = _make_connection_manager()
        cm.client.api_request_obj = AsyncMock(side_effect=_NOT_FOUND)
        mgr = EventManager(cm)
        with pytest.raises(UniFiNotFoundError):
            await mgr.get_event_thumbnail("bad-id")

    @pytest.mark.asyncio
    async def test_with_dimensions(self):
        cm = _make_connection_manager(event=_make_event(id="evt-1", thumbnail="thumb-abc"))
        cm.client.get_event_thumbnail = AsyncMock(return_value=b"\xff\xd8JPEG")
        mgr = EventManager(cm)
        await mgr.get_event_thumbnail("evt-1", width=320, height=240)
        cm.client.get_event_thumbnail.assert_awaited_once_with("thumb-abc", width=320, height=240)


# ---------------------------------------------------------------------------
# REST API: list_smart_detections
# ---------------------------------------------------------------------------


class TestEventManagerListSmartDetections:
    @pytest.mark.asyncio
    async def test_basic_list(self):
        events = [
            _make_event(id="sd-1", type="smartDetectZone", score=90),
            _make_event(id="sd-2", type="smartDetectZone", score=60),
        ]
        cm = _make_connection_manager(events=events)
        mgr = EventManager(cm)
        results = await mgr.list_smart_detections()
        assert len(results) == 2

    @pytest.mark.asyncio
    async def test_filters_below_min_confidence(self):
        events = [
            _make_event(id="sd-1", score=90),
            _make_event(id="sd-2", score=30),
            _make_event(id="sd-3", score=60),
        ]
        cm = _make_connection_manager(events=events)
        mgr = EventManager(cm, config={"smart_detection_min_confidence": 50})
        results = await mgr.list_smart_detections()
        assert len(results) == 2
        assert all(r["score"] >= 50 for r in results)

    @pytest.mark.asyncio
    async def test_custom_min_confidence(self):
        events = [
            _make_event(id="sd-1", score=90),
            _make_event(id="sd-2", score=70),
        ]
        cm = _make_connection_manager(events=events)
        mgr = EventManager(cm)
        results = await mgr.list_smart_detections(min_confidence=80)
        assert len(results) == 1
        assert results[0]["score"] == 90

    @pytest.mark.asyncio
    async def test_known_face_name_join(self):
        events = [
            _make_event(
                id="sd-1",
                type="smartDetectZone",
                score=90,
                smartDetectTypes=["face"],
                metadata={
                    "detectedThumbnails": [
                        {
                            "type": "face",
                            "croppedId": "crop-1",
                            "group": {"id": "face-group-1", "confidence": 88},
                        }
                    ]
                },
            )
        ]
        cm = _make_connection_manager(events=events)
        cm.client.api_request = AsyncMock(
            return_value={
                "groups": [
                    {
                        "id": "face-group-1",
                        "name": "Assigned Person",
                        "matchedName": "Assigned Person",
                    }
                ]
            }
        )
        mgr = EventManager(cm)

        results = await mgr.list_smart_detections(detection_type="face", min_confidence=0)

        assert results[0]["recognized_person_id"] == "face-group-1"
        assert results[0]["recognized_person_name"] == "Assigned Person"
        cm.client.api_request.assert_awaited_once()


# ---------------------------------------------------------------------------
# REST API: acknowledge_event
# ---------------------------------------------------------------------------


class TestEventManagerAcknowledgeEvent:
    @pytest.mark.asyncio
    async def test_preview(self):
        cm = _make_connection_manager(event=_make_event(id="evt-1", isFavorite=False))
        mgr = EventManager(cm)
        result = await mgr.acknowledge_event("evt-1")
        assert result["event_id"] == "evt-1"
        assert result["current_is_favorite"] is False
        assert result["proposed_is_favorite"] is True

    @pytest.mark.asyncio
    async def test_preview_not_found(self):
        cm = _make_connection_manager()
        cm.client.api_request_obj = AsyncMock(side_effect=_NOT_FOUND)
        mgr = EventManager(cm)
        with pytest.raises(UniFiNotFoundError):
            await mgr.acknowledge_event("bad-id")

    @pytest.mark.asyncio
    async def test_apply(self):
        cm = _make_connection_manager(event=_make_event(id="evt-1", isFavorite=False))
        mgr = EventManager(cm)
        result = await mgr.apply_acknowledge_event("evt-1")
        assert result["acknowledged"] is True
        assert result["is_favorite"] is True
        cm.client.api_request_raw.assert_awaited_once_with("favorite-events/evt-1", method="post")

    @pytest.mark.asyncio
    async def test_apply_is_a_noop_when_already_acknowledged(self):
        cm = _make_connection_manager(event=_make_event(id="evt-1", isFavorite=True))
        mgr = EventManager(cm)

        result = await mgr.apply_acknowledge_event("evt-1")

        assert result["acknowledged"] is True
        cm.client.api_request_raw.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_apply_not_found(self):
        cm = _make_connection_manager()
        cm.client.api_request_obj = AsyncMock(side_effect=_NOT_FOUND)
        mgr = EventManager(cm)
        with pytest.raises(UniFiNotFoundError):
            await mgr.apply_acknowledge_event("bad-id")


# ---------------------------------------------------------------------------
# _event_to_dict
# ---------------------------------------------------------------------------


class TestEventToDict:
    def test_named_face_from_detected_thumbnail(self):
        group = {"id": "face-group-1", "name": "Lobby Person", "matchedName": "Assigned Person", "confidence": 94}
        event = _make_event(
            type="smartDetectZone",
            smartDetectTypes=["face"],
            metadata={
                "detectedThumbnails": [
                    {"type": "face", "croppedId": "crop-2", "confidence": 99},
                    {"type": "face", "croppedId": "crop-1", "confidence": 88, "group": group},
                ]
            },
        )

        d = EventManager(_make_connection_manager())._event_to_dict(event)

        assert d["recognized_person_id"] == "face-group-1"
        assert d["recognized_person_name"] == "Assigned Person"
        assert d["recognized_person_confidence"] == 94
        assert d["detected_thumbnail_id"] == "crop-1"

    def test_face_recognition_uses_group_id_without_name(self):
        cm = _make_connection_manager()
        mgr = EventManager(cm)
        metadata = {
            "detectedThumbnails": [
                {
                    "type": "face",
                    "croppedId": "crop-2",
                    "group": {"id": "face-group-2", "confidence": 81},
                }
            ]
        }
        event = _make_event(
            type="smartDetectZone",
            smartDetectTypes=["face"],
            metadata=metadata,
        )

        d = mgr._event_to_dict(event)

        assert d["recognized_person_id"] == "face-group-2"
        assert d["recognized_person_confidence"] == 81
        assert "recognized_person_name" not in d
        assert d["detected_thumbnail_id"] == "crop-2"

    def test_non_face_recognition_group_is_not_reported_as_person(self):
        cm = _make_connection_manager()
        mgr = EventManager(cm)
        metadata = {
            "detectedThumbnails": [
                {
                    "type": "licensePlate",
                    "croppedId": "plate-crop",
                    "group": {"id": "plate-group", "matchedName": "ABC123", "confidence": 99},
                }
            ]
        }
        event = _make_event(
            type="smartDetectZone",
            smartDetectTypes=["licensePlate"],
            metadata=metadata,
        )

        d = mgr._event_to_dict(event)

        assert "recognized_person_id" not in d
        assert "recognized_person_name" not in d
