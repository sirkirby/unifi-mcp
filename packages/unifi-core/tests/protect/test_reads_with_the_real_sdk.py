"""Every Protect read returns the recorded answer when uiprotect itself parses the console's JSON.

``fixtures/expected_reads.json`` holds the answers. A change to how Core reads a
device, or to what uiprotect still parses, must leave them as they are.

CI also runs this file on a uiprotect release above Core's cap. Reads that still
depend on members removed there are in ``NEEDS_CAPPED_SDK``; one that no longer
does fails until it is taken off the list.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from importlib.metadata import version
from types import SimpleNamespace
from typing import Any

import pytest
from unifi_core.protect.managers import system_manager
from unifi_core.protect.managers.camera_manager import CameraManager
from unifi_core.protect.managers.chime_manager import ChimeManager
from unifi_core.protect.managers.event_manager import EventManager
from unifi_core.protect.managers.light_manager import LightManager
from unifi_core.protect.managers.liveview_manager import LiveviewManager
from unifi_core.protect.managers.recording_manager import RecordingManager
from unifi_core.protect.managers.sensor_manager import SensorManager
from unifi_core.protect.managers.system_manager import SystemManager

from .fixture_console import event_message, fixture_connection, load_fixture

START, END = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 3, tzinfo=UTC)
NOT_RECORDING_CAMERA = "000000000000000000000005"
ONGOING_EVENT, PLATE_EVENT = "000000000000000000000318", "000000000000000000000317"


async def _each_camera(cm: Any, read: Callable[[str], Awaitable[Any]]) -> list[Any]:
    return [await read(camera_id) for camera_id in cm.client.bootstrap.cameras]


# One value for every camera setting; previews answer with the current ones.
CAMERA_SETTINGS = {
    "ir_led_mode": "on",
    "mic_enabled": False,
    "mic_volume": 10,
    "status_light_on": True,
    "speaker_volume": 10,
    "name": "Renamed",
    "motion_detection": False,
}


async def camera_previews(cm: SimpleNamespace) -> list[Any]:
    """The current and proposed state each camera preview shows."""
    manager, answers = CameraManager(cm), []
    for camera_id, camera in cm.client.bootstrap.cameras.items():
        hdr = {"hdr_mode": "off"} if camera.feature_flags.has_hdr else {}
        answers += [
            await manager.update_camera_settings(camera_id, CAMERA_SETTINGS | hdr),
            await manager.toggle_recording(camera_id, False),
            await manager.toggle_rtsp(camera_id, True, "medium"),
            await manager.reboot_camera(camera_id),
        ]
    return answers


async def device_previews(cm: SimpleNamespace) -> list[Any]:
    """The current and proposed state the light, chime and liveview previews show."""
    light = {
        "light_on": False,
        "led_level": 1,
        "sensitivity": 10,
        "duration_seconds": 30,
        "status_light": False,
        "name": "Renamed",
    }
    chime = {"volume": 10, "repeat_times": 3, "name": "Renamed"}
    bootstrap = cm.client.bootstrap
    return [
        *[await LightManager(cm).update_light(light_id, light) for light_id in bootstrap.lights],
        *[await ChimeManager(cm).update_chime(chime_id, chime) for chime_id in bootstrap.chimes],
        *[await LiveviewManager(cm).delete_liveview(liveview_id) for liveview_id in bootstrap.liveviews],
    ]


READS: dict[str, Callable[[SimpleNamespace], Awaitable[Any]]] = {
    "list_cameras": lambda cm: CameraManager(cm).list_cameras(),
    "get_camera": lambda cm: _each_camera(cm, CameraManager(cm).get_camera),
    "get_camera_streams": lambda cm: _each_camera(cm, CameraManager(cm).get_camera_streams),
    "get_camera_analytics": lambda cm: _each_camera(cm, CameraManager(cm).get_camera_analytics),
    "camera_previews": camera_previews,
    "get_recording_status": lambda cm: RecordingManager(cm).get_recording_status(),
    "get_recording_status_of_one_camera": lambda cm: RecordingManager(cm).get_recording_status(
        camera_id=NOT_RECORDING_CAMERA
    ),
    "list_recordings": lambda cm: _each_camera(
        cm, lambda camera_id: RecordingManager(cm).list_recordings(camera_id, START, END)
    ),
    "list_lights": lambda cm: LightManager(cm).list_lights(),
    "list_sensors": lambda cm: SensorManager(cm).list_sensors(),
    "list_chimes": lambda cm: ChimeManager(cm).list_chimes(),
    "list_liveviews": lambda cm: LiveviewManager(cm).list_liveviews(),
    "device_previews": device_previews,
    "list_viewers": lambda cm: SystemManager(cm).list_viewers(),
    "get_system_info": lambda cm: SystemManager(cm).get_system_info(),
    "get_health": lambda cm: SystemManager(cm).get_health(),
    "get_firmware_status": lambda cm: SystemManager(cm).get_firmware_status(),
    "list_events": lambda cm: EventManager(cm, {}).list_events(start=START, end=END, limit=20),
    "list_recent_events": lambda cm: EventManager(cm, {}).list_events(limit=20),
    "list_events_of_one_type": lambda cm: EventManager(cm, {}).list_events(
        start=START, end=END, event_type="motion", limit=20
    ),
    "list_smart_detections": lambda cm: EventManager(cm, {}).list_smart_detections(start=START, end=END, limit=20),
    "get_event": lambda cm: EventManager(cm, {}).get_event(PLATE_EVENT),
    "get_event_still_going_on": lambda cm: EventManager(cm, {}).get_event(ONGOING_EVENT),
}


async def live_events(cm: SimpleNamespace) -> list[dict[str, Any]]:
    """What a subscriber receives for each fixture event announced on the websocket."""
    manager, received = EventManager(cm, {}), []
    manager.add_subscriber(received.append)
    for event in load_fixture("console.json")["events"]:
        manager._on_ws_message(event_message(cm.client, event))
    return [{key: value for key, value in event.items() if key != "_buffered_at"} for event in received]


READS["live_events"] = live_events

CAPPED_SDK_MAJOR = 16
NEEDS_CAPPED_SDK = {
    "list_recent_events",
    "list_events_of_one_type",
    "list_smart_detections",
    "get_event",
    "get_event_still_going_on",
    "live_events",
}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Uptime counts from the console's start, one hour before this moment."""
    console_start = load_fixture("console.json")["bootstrap"]["nvr"]["upSince"] / 1000
    monkeypatch.setattr(system_manager, "time", SimpleNamespace(time=lambda: console_start + 3600))


@pytest.mark.asyncio
@pytest.mark.parametrize("read", READS)
async def test_read_returns_the_recorded_answer(read: str, request: pytest.FixtureRequest) -> None:
    if int(version("uiprotect").split(".")[0]) > CAPPED_SDK_MAJOR and read in NEEDS_CAPPED_SDK:
        request.node.add_marker(pytest.mark.xfail(strict=True, reason="reads members removed above the cap"))
    answer = await READS[read](await fixture_connection(load_fixture("console.json")))
    assert answer == load_fixture("expected_reads.json")[read]


COLLECTIONS = ["cameras", "lights", "sensors", "chimes", "liveviews", "viewers"]


@pytest.mark.asyncio
@pytest.mark.parametrize("collection", COLLECTIONS)
async def test_a_console_without_any_of_a_kind_answers_an_empty_list(collection: str) -> None:
    document = load_fixture("console.json")
    document["bootstrap"][collection] = []
    assert await READS[f"list_{collection}"](await fixture_connection(document)) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("collection", COLLECTIONS)
async def test_every_device_of_a_kind_is_listed(collection: str) -> None:
    document = load_fixture("console.json")
    row = document["bootstrap"][collection][0]
    expected = [(f"fixture-{number}", f"Name {number}") for number in range(3)]
    document["bootstrap"][collection] = [row | {"id": item_id, "name": name} for item_id, name in expected]
    answer = await READS[f"list_{collection}"](await fixture_connection(document))
    assert [(item["id"], item["name"]) for item in answer] == expected
