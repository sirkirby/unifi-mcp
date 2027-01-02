"""Every Protect settings change sends the recorded requests, through uiprotect itself.

``fixtures/expected_writes.json`` holds what each change sends and answers: the
same fields uiprotect's own setters sent, which the console has accepted for
years. A change to how Core writes must leave them as they are.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest
from unifi_core.protect.managers.camera_manager import CameraManager
from unifi_core.protect.managers.chime_manager import ChimeManager
from unifi_core.protect.managers.light_manager import LightManager

from .fixture_console import fixture_connection, load_fixture

CAMERA, PTZ_CAMERA = "000000000000000000000002", "000000000000000000000005"
LIGHT, CHIME = "000000000000000000000006", "000000000000000000000019"

Write = Callable[[SimpleNamespace], Awaitable[Any]]


def camera(**settings: Any) -> Write:
    return lambda cm: CameraManager(cm).apply_camera_settings(CAMERA, settings)


def light(**settings: Any) -> Write:
    return lambda cm: LightManager(cm).apply_light_settings(LIGHT, settings)


def chime(**settings: Any) -> Write:
    return lambda cm: ChimeManager(cm).apply_chime_settings(CHIME, settings)


WRITES: dict[str, Write] = {
    "camera_ir_led": camera(ir_led_mode="on"),
    "camera_hdr": camera(hdr_mode="off"),
    "camera_mic": camera(mic_enabled=False),
    "camera_mic_volume": camera(mic_volume=10),
    "camera_status_light": camera(status_light_on=True),
    "camera_speaker_volume": camera(speaker_volume=10),
    "camera_name": camera(name="Renamed"),
    "camera_motion_detection": camera(motion_detection=False),
    "camera_recording_off": lambda cm: CameraManager(cm).apply_toggle_recording(CAMERA, False),
    "camera_rtsp_on": lambda cm: CameraManager(cm).apply_toggle_rtsp(CAMERA, True, "medium"),
    "camera_rtsp_off": lambda cm: CameraManager(cm).apply_toggle_rtsp(CAMERA, False, "high"),
    "camera_rtsp_already_on": lambda cm: CameraManager(cm).apply_toggle_rtsp(CAMERA, True, "high"),
    "camera_reboot": lambda cm: CameraManager(cm).apply_reboot_camera(CAMERA),
    "camera_preset": lambda cm: CameraManager(cm).ptz_goto_preset(PTZ_CAMERA, 1),
    "camera_move": lambda cm: CameraManager(cm).ptz_move(PTZ_CAMERA, pan=100, duration_ms=1),
    "camera_zoom": lambda cm: CameraManager(cm).ptz_zoom(PTZ_CAMERA, zoom_speed=100, duration_ms=1),
    "light_on": light(light_on=True),
    "light_brightness": light(led_level=2),
    "light_sensitivity": light(sensitivity=10),
    "light_duration": light(duration_seconds=90),
    "light_status_light": light(status_light=False),
    "light_name": light(name="Renamed"),
    "chime_volume": chime(volume=10),
    "chime_repeat_times": chime(repeat_times=3),
    "chime_name": chime(name="Renamed"),
    "chime_play": lambda cm: ChimeManager(cm).trigger_chime(CHIME, volume=10, repeat_times=2),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
async def test_write_sends_the_recorded_requests(write: str) -> None:
    cm = await fixture_connection(load_fixture("console.json"))
    answer = await WRITES[write](cm)
    assert {"requests": cm.console.writes, "answer": answer} == load_fixture("expected_writes.json")[write]
