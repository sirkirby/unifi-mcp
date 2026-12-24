"""Normalize and serialize MCP tool results at the transport boundary."""

from __future__ import annotations

import json
from typing import Any

from mcp.types import CallToolResult, ImageContent, TextContent

from unifi_mcp_shared.protocol import structured_content_supported
from unifi_mcp_shared.response_policy import MCPContentMode
from unifi_mcp_shared.result_images import attach_images, restore_images

_MAX_COMPACT_TEXT_CHARS = 2_000


def _is_json_text(block: Any) -> bool:
    if not isinstance(block, TextContent):
        return False
    try:
        json.loads(block.text)
    except json.JSONDecodeError:
        return False
    return True


_NO_DATA = object()


def _domain_data(content: Any, structured: Any) -> Any:
    """A result's data without its pictures: what is structured, or else its one text when that is JSON."""
    if structured is not None:
        return structured
    texts = [block for block in content if not isinstance(block, ImageContent)] if isinstance(content, list) else []
    if len(texts) != 1 or not isinstance(texts[0], TextContent):
        return _NO_DATA
    try:
        return json.loads(texts[0].text)
    except json.JSONDecodeError:
        return _NO_DATA


def normalize_call_tool_result(result: Any) -> Any:
    """Unwrap canonical MCP result envelopes to domain data, pictures included."""
    if isinstance(result, CallToolResult):
        content, structured = result.content, result.structured_content
    elif isinstance(result, tuple) and len(result) == 2:
        content, structured = result
    else:
        content, structured = result, None
    data = _domain_data(content, structured)
    if data is _NO_DATA:
        return content
    images = [block.data for block in content if isinstance(block, ImageContent)] if isinstance(content, list) else []
    return restore_images(data, images)


def _with_attached_images(result: Any) -> Any:
    """*result* with its pictures as image blocks, the only form a model can see."""
    if not isinstance(result, CallToolResult):
        return result
    data, pictures = attach_images(_domain_data(result.content, result.structured_content))
    if not pictures:
        return result
    # The SDK's text is the same JSON with the encoded pictures still in it, so it is written again.
    text = TextContent(type="text", text=json.dumps(data, ensure_ascii=False))
    images = [ImageContent(type="image", data=picture.data, mime_type=picture.content_type) for picture in pictures]
    # Whatever else a tool sent comes after them, so the numbers still name the right images.
    rest = [block for block in result.content if not _is_json_text(block)]
    structured = None if result.structured_content is None else data
    return result.model_copy(update={"content": [text, *images, *rest], "structured_content": structured})


def compact_content_text(structured: Any, *, tool_name: str) -> str:
    """Build a bounded compatibility summary for a structured tool result."""
    parts: list[str] = []
    if isinstance(structured, dict):
        if structured.get("success") is False:
            parts.append(f"{tool_name} failed: {structured.get('error') or 'unknown error'}")
        elif structured.get("requires_confirmation") is True:
            parts.append(f"{tool_name} requires confirmation.")
        else:
            parts.append(f"{tool_name} completed successfully.")
        message = structured.get("message")
        if isinstance(message, str) and message.strip():
            parts.append(message.strip())
        for key in ("count", "returned_count", "total_count"):
            value = structured.get(key)
            if isinstance(value, int):
                parts.append(f"{key}={value}.")
    else:
        parts.append(f"{tool_name} completed successfully.")
    parts.append("Full result is available in structuredContent.")
    return " ".join(parts)[:_MAX_COMPACT_TEXT_CHARS]


def _compact_content(content: list[Any], structured: Any, *, tool_name: str) -> list[Any]:
    summary = TextContent(
        type="text",
        text=compact_content_text(structured, tool_name=tool_name),
    )
    compacted: list[Any] = []
    summary_added = False

    for block in content:
        if _is_json_text(block):
            if not summary_added:
                compacted.append(summary)
                summary_added = True
            continue
        compacted.append(block)

    if not summary_added:
        compacted.insert(0, summary)
    return compacted


def serialize_call_tool_result(
    result: Any,
    *,
    mode: MCPContentMode,
    protocol_revision: str | None,
    tool_name: str,
    attach_pictures: bool = True,
) -> Any:
    """Attach pictures as images, then compact structured results according to MCP response policy."""
    if attach_pictures:
        result = _with_attached_images(result)
    should_compact = mode == "compact" or (mode == "adaptive" and structured_content_supported(protocol_revision))
    if not should_compact:
        return result

    if isinstance(result, CallToolResult):
        structured = result.structured_content
        if structured is None:
            return result
        return result.model_copy(update={"content": _compact_content(result.content, structured, tool_name=tool_name)})

    if isinstance(result, tuple) and len(result) == 2 and result[1] is not None:
        content, structured = result
        return CallToolResult(
            content=_compact_content(content, structured, tool_name=tool_name),
            structured_content=structured,
        )
    return result
