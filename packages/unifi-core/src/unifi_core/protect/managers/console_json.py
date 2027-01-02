"""Read and change Protect devices in the console's own JSON.

uiprotect removes members of its private-API models from release to release, and
its public-API models need an API key and hold fewer fields. Core therefore
reads device state from the console's answer, sends settings the same way, and
uses uiprotect for login, the websocket, media and the public API.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def adopted(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Leave out devices this console sees but has not adopted."""
    return [row for row in rows or [] if row.get("isAdopted", True)]


async def read_devices(client: Any, collection: str) -> list[dict[str, Any]]:
    """Return the adopted devices of one collection, such as ``cameras``."""
    rows = await client.api_request(collection, method="get")
    if not isinstance(rows, list):
        raise RuntimeError(f"Unexpected response reading {collection}")
    return adopted(rows)


async def read_device(client: Any, collection: str, device_id: str) -> dict[str, Any]:
    """Return one device of a collection."""
    row = await client.api_request(f"{collection}/{device_id}", method="get")
    if not isinstance(row, dict):
        raise RuntimeError(f"Unexpected response reading {collection}/{device_id}")
    return row


async def change_device(client: Any, collection: str, device_id: str, changes: dict[str, Any]) -> None:
    """Change the given fields of one device; the console keeps every field left out, nested ones too.

    The answer is not read, so an empty one does not turn a change that worked into an error.
    """
    await client.api_request_raw(f"{collection}/{device_id}", method="patch", json=changes)


async def change_public_device(client: Any, collection: str, device_id: str, changes: dict[str, Any]) -> None:
    """Change fields only the public API takes, which needs an API key. The answer is not read either."""
    await client.api_request_raw(f"/v1/{collection}/{device_id}", method="patch", json=changes, public_api=True)


def section(row: dict[str, Any], key: str) -> dict[str, Any]:
    """A nested object of ``row``, empty when the console leaves it out or sends null."""
    return row.get(key) or {}


def iso_time(milliseconds: float | None) -> str | None:
    """The console's epoch milliseconds as ISO 8601 in UTC."""
    if milliseconds is None:
        return None
    return datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc).isoformat()


def device_summary(row: dict[str, Any]) -> dict[str, Any]:
    """The fields every Protect device reports."""
    return {
        "id": row["id"],
        "name": row.get("name"),
        "type": row.get("type"),
        "model": row.get("marketName") or row.get("type"),
        "state": row.get("state"),
        "is_connected": row.get("isConnected"),
        "firmware_version": row.get("firmwareVersion"),
        "last_seen": iso_time(row.get("lastSeen")),
    }


def video_range(camera: dict[str, Any]) -> dict[str, str | None] | None:
    """The time a camera's recordings and timelapse span, or None when it reports no video stats."""
    video = section(section(camera, "stats"), "video")
    if not video:
        return None
    return {
        "recording_start": iso_time(video.get("recordingStart")),
        "recording_end": iso_time(video.get("recordingEnd")),
        "timelapse_start": iso_time(video.get("timelapseStart")),
        "timelapse_end": iso_time(video.get("timelapseEnd")),
    }
