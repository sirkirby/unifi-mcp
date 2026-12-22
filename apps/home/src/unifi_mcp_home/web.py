"""Read a whole answer, however it arrives, up to a limit."""

from __future__ import annotations

import json

import aiohttp


async def read_object(answer: aiohttp.ClientResponse, limit: int) -> dict:
    """The JSON object in *answer*; empty when it is something else or larger than *limit*."""
    raw = bytearray()
    async for chunk in answer.content.iter_any():
        raw += chunk
        if len(raw) > limit:
            return {}
    try:
        body = json.loads(raw)
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
