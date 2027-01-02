"""A picture is data inside our code and an image block to every MCP client."""

from __future__ import annotations

import json
from importlib import resources
from unittest.mock import AsyncMock

import pytest
from mcp.client import Client
from mcp.types import CallToolResult, ImageContent, Implementation, TextContent, ToolAnnotations
from unifi_mcp_shared.meta_tools import register_meta_tools
from unifi_mcp_shared.protocol import RELAY_CLIENT_NAME
from unifi_mcp_shared.response_serialization import normalize_call_tool_result, serialize_call_tool_result
from unifi_mcp_shared.result_images import attach_images, restore_images
from unifi_mcp_shared.server import UniFiMCPServer
from unifi_mcp_shared.tool_index import TOOL_REGISTRY, register_tool

CASES = json.loads(resources.files("unifi_mcp_shared").joinpath("result_image_cases.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_attaching_and_restoring_undo_each_other(case):
    attached, pictures = attach_images(case["result"])
    assert attached == case["attached"]
    assert [list(picture) for picture in pictures] == case["images"]
    assert restore_images(attached, [picture.data for picture in pictures]) == case["result"]


@pytest.mark.parametrize("number", [0, 3, -1, True, "1", None])
def test_a_record_that_names_no_attached_image_is_left_alone(number):
    record = {"data": {"attached_image": number, "content_type": "image/jpeg"}}
    assert restore_images(record, ["QUFB", "QkJC"]) == record


def _snapshot(camera_id: str) -> dict:
    return {
        "success": True,
        "data": {"image_base64": {"front": "QUFB", "back": "QkJC"}[camera_id], "content_type": "image/jpeg"},
    }


@pytest.fixture
def server(request):
    saved = dict(TOOL_REGISTRY)
    TOOL_REGISTRY.clear()
    server = UniFiMCPServer("pictures", version="1.0.0", mcp_content_mode=request.param)
    register_meta_tools(
        server=server,
        tool_decorator=server.tool,
        tool_index_handler=AsyncMock(return_value={}),
        start_async_tool=AsyncMock(return_value={"jobId": "job-1"}),
        get_job_status=AsyncMock(return_value={"status": "done"}),
        register_tool=register_tool,
    )

    async def snapshot(camera_id: str) -> dict:
        return _snapshot(camera_id)

    server.tool(name="unifi_snapshot", annotations=ToolAnnotations(readOnlyHint=True))(snapshot)
    register_tool(name="unifi_snapshot", description="", annotations={"readOnlyHint": True}, permission_action="read")
    yield server
    TOOL_REGISTRY.clear()
    TOOL_REGISTRY.update(saved)


FRONT, BACK = ({"tool": "unifi_snapshot", "arguments": {"camera_id": camera}} for camera in ("front", "back"))


@pytest.mark.parametrize("server", ["adaptive", "compat", "compact"], indirect=True)
@pytest.mark.parametrize(
    ("tool", "arguments", "images"),
    [
        ("unifi_snapshot", {"camera_id": "front"}, ["QUFB"]),
        ("unifi_read", FRONT, ["QUFB"]),
        ("unifi_read", {"calls": [BACK, FRONT]}, ["QkJC", "QUFB"]),
    ],
    ids=["direct", "through-read", "several-reads"],
)
async def test_a_client_gets_pictures_as_images_and_the_relay_gets_them_as_data(server, tool, arguments, images):
    async with Client(server) as client:
        result = await client.call_tool(tool, arguments)
    async with Client(server, client_info=Implementation(name=RELAY_CLIENT_NAME, version="1")) as relay:
        passed_on = await relay.call_tool(tool, arguments)

    # The relay's worker makes them images, so on the way there they are still data.
    assert [block.type for block in passed_on.content] == ["text"]
    assert normalize_call_tool_result(passed_on) == normalize_call_tool_result(result)
    assert [(block.data, block.mime_type) for block in result.content if block.type == "image"] == [
        (data, "image/jpeg") for data in images
    ]
    seen = [block.text for block in result.content if block.type == "text"] + [json.dumps(result.structured_content)]
    assert not any(data in text for data in images for text in seen)
    # The record says which image is its own, wherever this content mode puts it.
    assert max(text.count("attached_image") for text in seen) == len(images)
    # Whoever takes the answer apart again, as a dispatcher does, has the data back.
    assert json.dumps(normalize_call_tool_result(result)).count("image_base64") == len(images)


@pytest.mark.parametrize("structured", [True, False])
@pytest.mark.parametrize("mode", ["compat", "compact"])
def test_what_a_tool_sent_beside_its_picture_is_kept(mode, structured):
    data = _snapshot("front")
    own_image = ImageContent(type="image", data="RVhU", mime_type="image/png")
    note = [TextContent(type="text", text="The camera is dirty.")] if structured else []
    sent = CallToolResult(
        content=[*note, own_image, TextContent(type="text", text=json.dumps(data))],
        structured_content=data if structured else None,
    )

    result = serialize_call_tool_result(sent, mode=mode, protocol_revision=None, tool_name="t")

    # The numbered picture is the first image; the tool's own blocks follow in their order.
    assert [block.data for block in result.content if block.type == "image"] == ["QUFB", "RVhU"]
    assert result.content[2:] == [*note, own_image]
    assert normalize_call_tool_result(result) == data
