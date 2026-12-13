"""The Network event resources, the URIs unifi_subscribe_events hands out."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def event_manager():
    manager = MagicMock()
    manager.is_listening = True
    manager.attached = True
    manager.last_error = None
    manager.buffer_size = 2
    manager.buffer_capacity = 500
    manager.get_recent_from_buffer.return_value = [
        {"_id": "ev-2", "key": "EVT_WU_Connected"},
        {"_id": "ev-1", "key": "EVT_WU_Connected"},
    ]
    with patch("unifi_network_mcp.resources.events.get_event_manager", return_value=manager):
        yield manager


@pytest.mark.asyncio
async def test_the_stream_is_the_buffer_shaped_as_recent_events_shapes_it(event_manager):
    import unifi_network_mcp.resources.events  # noqa: F401
    from unifi_network_mcp.runtime import server

    (content,) = await server.read_resource("network://events/stream")

    assert content.mime_type == "application/json"
    assert json.loads(content.content) == [
        {"id": "ev-2", "key": "EVT_WU_Connected"},
        {"id": "ev-1", "key": "EVT_WU_Connected"},
    ]


@pytest.mark.asyncio
async def test_the_summary_counts_by_event_key_and_reports_the_listener(event_manager):
    import unifi_network_mcp.resources.events  # noqa: F401
    from unifi_network_mcp.runtime import server

    (content,) = await server.read_resource("network://events/stream/summary")

    summary = json.loads(content.content)
    assert summary["total_events"] == 2
    assert summary["by_key"] == {"EVT_WU_Connected": 2}
    assert (summary["listening"], summary["attached"], summary["buffer_capacity"]) == (True, True, 500)


@pytest.mark.asyncio
async def test_a_failing_buffer_answers_with_its_error_class_only(event_manager):
    import unifi_network_mcp.resources.events  # noqa: F401
    from unifi_network_mcp.runtime import server

    event_manager.get_recent_from_buffer.side_effect = RuntimeError("secret detail")
    (content,) = await server.read_resource("network://events/stream")

    assert json.loads(content.content) == {"error": "Failed to read the event buffer: RuntimeError"}


@pytest.mark.asyncio
async def test_the_subscribe_tool_points_at_resources_this_server_serves():
    import unifi_network_mcp.resources.events  # noqa: F401
    from unifi_network_mcp.runtime import server

    served = {str(resource.uri) for resource in await server.list_resources()}
    assert {"network://events/stream", "network://events/stream/summary"} <= served
