"""Tool-layer tests for Access event identity."""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from unifi_core.access.models.events import SYNTHETIC_EVENT_ID_PREFIX, event_identity

os.environ.setdefault("UNIFI_ACCESS_HOST", "127.0.0.1")
os.environ.setdefault("UNIFI_ACCESS_USERNAME", "test")
os.environ.setdefault("UNIFI_ACCESS_PASSWORD", "test")


@pytest.mark.asyncio
async def test_list_events_projects_a_stable_system_log_id() -> None:
    raw = {
        "id": "",
        "published": 1773766800123,
        "event_type": "access.admin.update",
        "metadata": {"user": {"id": "user-1"}},
    }

    with patch("unifi_access_mcp.tools.events.event_manager") as manager:
        manager.list_events = AsyncMock(return_value=[raw])
        from unifi_access_mcp.tools.events import access_list_events

        result = await access_list_events()

    event_id = result["data"]["events"][0]["id"]
    assert result["success"] is True
    assert event_id == event_identity(raw)
    assert event_id.startswith(SYNTHETIC_EVENT_ID_PREFIX)


@pytest.mark.asyncio
async def test_list_events_rejects_negative_limit_before_controller_io() -> None:
    with patch("unifi_access_mcp.tools.events.event_manager") as manager:
        manager.list_events = AsyncMock()
        from unifi_access_mcp.tools.events import access_list_events

        result = await access_list_events(limit=-1)

    assert result == {"success": False, "error": "Failed to list events: limit must be zero or greater"}
    manager.list_events.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_event_round_trips_the_synthetic_id() -> None:
    raw = {
        "id": "",
        "published": 1773766800123,
        "event_type": "access.admin.update",
        "metadata": {"user": {"id": "user-1"}},
    }
    event_id = event_identity(raw)

    with patch("unifi_access_mcp.tools.events.event_manager") as manager:
        manager.get_event = AsyncMock(return_value=raw)
        from unifi_access_mcp.tools.events import access_get_event

        result = await access_get_event(event_id)

    assert result["success"] is True
    assert result["data"]["id"] == event_id
    manager.get_event.assert_awaited_once_with(event_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["access_recent_events", "access_subscribe_events"])
async def test_event_stream_tools_say_an_api_key_is_missing_instead_of_reporting_no_events(tool: str) -> None:
    from unifi_access_mcp.tools import events

    with (
        patch.object(events, "event_manager") as manager,
        patch.object(events, "connection_manager") as connection,
    ):
        manager.get_recent_from_buffer.return_value = []
        manager.buffer_size = 0
        connection.has_api_client = False
        missing = await getattr(events, tool)()

        connection.has_api_client = True
        quiet = await getattr(events, tool)()

        # Events received before the key stopped working are still returned, until they expire.
        connection.has_api_client = False
        manager.get_recent_from_buffer.return_value = [{"id": "ev-1"}]
        manager.buffer_size = 1
        buffered = await getattr(events, tool)()

    assert missing["success"] is False
    assert "UNIFI_ACCESS_API_KEY" in missing["error"] and "access_list_events" in missing["error"]
    assert quiet["success"] is True and buffered["success"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["access_recent_events", "access_subscribe_events"])
async def test_expired_events_do_not_hide_a_missing_api_key(tool: str) -> None:
    from unifi_access_mcp.tools import events
    from unifi_core.access.managers.event_manager import EventManager

    connection = MagicMock(has_api_client=False)
    manager = EventManager(connection)
    manager._buffer.add({"id": "ev-old", "type": "access.door.unlock"})

    with patch.object(events, "event_manager", manager), patch.object(events, "connection_manager", connection):
        # A filter that matches nothing is an answer, not an unavailable stream.
        assert (await events.access_recent_events(event_type="access.logs.add"))["success"] is True
        manager._buffer._buffer[0]["_buffered_at"] = 0
        assert manager.buffer_size == 1
        result = await getattr(events, tool)()

    assert result["success"] is False and "UNIFI_ACCESS_API_KEY" in result["error"]
