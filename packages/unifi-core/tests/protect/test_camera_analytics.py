"""What a camera detects right now, worked out from its newest detections."""

from __future__ import annotations

from typing import Any

import pytest
from unifi_core.protect.managers.camera_manager import RECENT_DETECTIONS, CameraManager

from .fixture_console import fixture_connection, load_fixture

CAMERA = "000000000000000000000002"  # the fixture camera that is detecting something


def detection(age: int, kind: str, *, open_: bool = False) -> dict[str, Any]:
    """A detection that started ``age`` minutes before the newest possible one."""
    start = 1767261600000 - age * 60_000
    return {
        "id": f"{age:024d}",
        "modelKey": "event",
        "type": "smartDetectZone",
        "camera": CAMERA,
        "start": start,
        "end": None if open_ else start + 5_000,
        "smartDetectTypes": [kind],
    }


async def currently_detected(events: list[dict[str, Any]]) -> dict[str, bool | None]:
    cm = await fixture_connection({**load_fixture("console.json"), "events": events})
    return (await CameraManager(cm).get_camera_analytics(CAMERA))["currently_detected"]


@pytest.mark.asyncio
async def test_an_event_left_open_before_a_newer_one_ended_is_not_current() -> None:
    now = await currently_detected(
        [detection(0, "vehicle", open_=True), detection(1, "person"), detection(2, "person", open_=True)]
    )
    assert now["vehicle"] is True
    assert now["person"] is False


@pytest.mark.asyncio
async def test_a_kind_older_than_the_newest_detections_is_unknown() -> None:
    newer = [detection(age, "vehicle") for age in range(RECENT_DETECTIONS)]
    now = await currently_detected([*newer, detection(RECENT_DETECTIONS, "person", open_=True)])
    assert now["vehicle"] is False
    assert now["person"] is None


@pytest.mark.asyncio
async def test_a_kind_is_ruled_out_when_every_detection_was_read() -> None:
    now = await currently_detected([detection(0, "person", open_=True)])
    assert now["person"] is True
    assert now["vehicle"] is False
