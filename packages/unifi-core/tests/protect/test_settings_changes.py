"""Rules around settings changes: what is refused, what is reported and what stays as it was."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.managers.camera_manager import CameraManager
from unifi_core.protect.managers.chime_manager import ChimeManager
from unifi_core.protect.managers.light_manager import LightManager

from .fixture_console import fixture_connection, load_fixture

CAMERA, PTZ_CAMERA = "000000000000000000000002", "000000000000000000000005"
LIGHT, CHIME = "000000000000000000000006", "000000000000000000000019"


@pytest_asyncio.fixture
async def cm() -> SimpleNamespace:
    return await fixture_connection(load_fixture("console.json"))


def row(cm: SimpleNamespace, collection: str, device_id: str) -> dict[str, Any]:
    """The console's own record of a device, to change before a test or look at after one."""
    return next(row for row in cm.console.bootstrap[collection] if row["id"] == device_id)


@pytest.mark.asyncio
@pytest.mark.parametrize(("value", "sent"), [(False, "off"), (True, "auto"), ("superHdr", "on")])
async def test_hdr_names_become_the_public_apis(cm, value, sent):
    result = await CameraManager(cm).apply_camera_settings(CAMERA, {"hdr_mode": value})
    assert not result.get("errors")
    assert [write["body"] for write in cm.console.writes] == [{"hdrType": sent}]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["light_on", "is_light_on"])
async def test_light_power_aliases(cm, key):
    await LightManager(cm).apply_light_settings(LIGHT, {key: True})
    assert [write["body"] for write in cm.console.writes] == [{"isLightForceEnabled": True}]


@pytest.mark.asyncio
@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize(
    ("device", "settings"),
    [
        ("camera", {"hdr_mode": "auto", "mic_volume": 0}),
        ("camera", {"mic_volume": 50, "hdr_mode": "invalid"}),
        ("camera", {"mic_volume": 50, "speaker_volume": 101}),
        ("camera", {"name": "new", "ir_led_mode": "invalid"}),
        ("light", {"light_on": True, "led_level": 7}),
        ("light", {"light_on": True, "sensitivity": -1}),
        ("light", {"light_on": True, "duration_seconds": 14}),
        ("light", {"light_on": True, "is_light_on": False}),
        ("chime", {"name": "new", "volume": 101}),
        ("chime", {"name": "new", "repeat_times": 7}),
    ],
)
async def test_an_invalid_value_changes_nothing(cm, preview, device, settings):
    cameras, lights, chimes = CameraManager(cm), LightManager(cm), ChimeManager(cm)
    call, device_id = {
        "camera": (cameras.update_camera_settings if preview else cameras.apply_camera_settings, CAMERA),
        "light": (lights.update_light if preview else lights.apply_light_settings, LIGHT),
        "chime": (chimes.update_chime if preview else chimes.apply_chime_settings, CHIME),
    }[device]
    with pytest.raises(ValueError):
        await call(device_id, settings)
    assert cm.console.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("check", ["require_public_api_key", "validate_public_id_portability"])
async def test_a_failed_public_api_check_changes_nothing(cm, check):
    problem = ValueError("not available")
    setattr(cm, check, AsyncMock(side_effect=problem) if check.startswith("validate") else _raise(problem))
    with pytest.raises(ValueError, match="not available"):
        await CameraManager(cm).apply_camera_settings(CAMERA, {"name": "new", "mic_volume": 51})
    with pytest.raises(ValueError, match="not available"):
        await LightManager(cm).apply_light_settings(LIGHT, {"name": "new", "led_level": 4})
    assert cm.console.writes == []


def _raise(problem: Exception) -> Any:
    def refuse(_action: str) -> None:
        raise problem

    return refuse


@pytest.mark.asyncio
async def test_general_chime_settings_need_no_api_key(cm):
    cm.require_public_api_key = _raise(AssertionError("no key needed"))
    result = await ChimeManager(cm).apply_chime_settings(CHIME, {"volume": 50, "repeat_times": 3})
    assert result["applied"] == ["volume=50", "repeat_times=3"]
    rings = row(cm, "chimes", CHIME)["ringSettings"]
    assert [(ring["volume"], ring["repeatTimes"]) for ring in rings] == [(55, 2), (50, 3)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("manager", "method", "device_id", "settings", "refused", "applied", "failed"),
    [
        (CameraManager, "apply_camera_settings", CAMERA, {"mic_volume": 51, "hdr_mode": "auto"}, "hdrType", 1, "hdr"),
        (LightManager, "apply_light_settings", LIGHT, {"light_on": True, "name": "new"}, "name", 1, "name"),
        (ChimeManager, "apply_chime_settings", CHIME, {"volume": 50, "name": "new"}, "volume", 1, "volume"),
    ],
)
async def test_a_refused_change_is_reported_beside_the_applied_ones(
    cm, manager, method, device_id, settings, refused, applied, failed
):
    cm.console.refused_field = refused
    result = await getattr(manager(cm), method)(device_id, settings)
    assert len(result["applied"]) == applied
    [error] = result["errors"]
    assert error.startswith(failed)
    assert "refused by the fixture" in error


@pytest.mark.asyncio
async def test_a_change_answered_with_nothing_still_counts(cm):
    cm.console.answers_changes = False
    camera = await CameraManager(cm).apply_camera_settings(CAMERA, {"name": "new", "mic_volume": 51})
    light = await LightManager(cm).apply_light_settings(LIGHT, {"name": "new", "light_on": True})
    chime = await ChimeManager(cm).apply_chime_settings(CHIME, {"name": "new"})
    assert [result.get("errors") for result in (camera, light, chime)] == [None, None, None]
    assert (await CameraManager(cm).apply_reboot_camera(CAMERA))["status"] == "reboot_initiated"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setting", "feature", "value"),
    [
        ("hdr_mode", "hasHdr", "auto"),
        ("mic_volume", "hasMic", 51),
        ("ir_led_mode", "hasLedIr", "on"),
        ("status_light_on", "hasLedStatus", True),
        ("speaker_volume", "hasSpeaker", 10),
    ],
)
async def test_a_setting_the_camera_lacks_is_refused_before_any_change(cm, setting, feature, value):
    row(cm, "cameras", CAMERA)["featureFlags"][feature] = False
    manager = CameraManager(cm)
    for call in (manager.update_camera_settings, manager.apply_camera_settings):
        with pytest.raises(ValueError, match="Cannot update"):
            await call(CAMERA, {"name": "new", setting: value})
    assert cm.console.writes == []


@pytest.mark.asyncio
async def test_a_camera_on_console_wide_recording_settings_refuses_its_own(cm):
    row(cm, "cameras", CAMERA)["useGlobal"] = True
    manager = CameraManager(cm)
    for call in (
        lambda: manager.update_camera_settings(CAMERA, {"motion_detection": True}),
        lambda: manager.apply_camera_settings(CAMERA, {"motion_detection": True}),
        lambda: manager.toggle_recording(CAMERA, False),
        lambda: manager.apply_toggle_recording(CAMERA, False),
    ):
        with pytest.raises(ValueError, match="console-wide recording settings"):
            await call()
    assert cm.console.writes == []


@pytest.mark.asyncio
async def test_light_preview_uses_the_force_setting_not_the_current_state(cm):
    row(cm, "lights", LIGHT).update(isLightOn=True, lightOnSettings={"isLedForceOn": False})
    result = await LightManager(cm).update_light(LIGHT, {"light_on": True})
    assert result["current_state"]["light_on"] is False
    assert result["proposed_changes"]["light_on"] is True
    assert cm.console.writes == []


@pytest.mark.asyncio
async def test_hdr_off_preview_does_not_report_the_normal_isp_mode(cm):
    row(cm, "cameras", CAMERA)["hdrMode"] = False
    result = await CameraManager(cm).update_camera_settings(CAMERA, {"hdr_mode": True})
    assert result["current_state"]["hdr_mode"] == "off"
    assert result["proposed_changes"]["hdr_mode"] == "auto"


@pytest.mark.asyncio
async def test_light_changes_at_the_same_time_keep_each_other(cm):
    manager = LightManager(cm)
    results = await asyncio.gather(
        manager.apply_light_settings(LIGHT, {"led_level": 4}),
        manager.apply_light_settings(LIGHT, {"sensitivity": 51, "duration_seconds": 90}),
    )
    assert all(not result.get("errors") for result in results)
    assert cm.console.writes[-1]["body"] == {
        "lightDeviceSettings": {
            "isIndicatorEnabled": True,
            "ledLevel": 4,
            "pirDuration": 90000,
            "pirSensitivity": 51,
        }
    }


@pytest.mark.asyncio
async def test_a_light_setting_the_console_does_not_report_is_not_made_up(cm):
    del row(cm, "lights", LIGHT)["lightDeviceSettings"]["isIndicatorEnabled"]
    await LightManager(cm).apply_light_settings(LIGHT, {"led_level": 4})
    assert "isIndicatorEnabled" not in cm.console.writes[0]["body"]["lightDeviceSettings"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("given", "body"),
    [
        ({}, None),
        ({"volume": 20}, {"volume": 20, "repeatTimes": 4}),
        ({"repeat_times": 2}, {"volume": 35, "repeatTimes": 2}),
    ],
    ids=["as configured", "volume only", "repeats only"],
)
async def test_a_chime_plays_with_the_settings_just_made(cm, given, body):
    manager = ChimeManager(cm)
    await manager.apply_chime_settings(CHIME, {"volume": 35, "repeat_times": 4, "name": "new"})
    result = await manager.trigger_chime(CHIME, **given)
    assert cm.console.writes[-1]["body"] == body
    assert result == {
        "chime_id": CHIME,
        "chime_name": "new",
        "triggered": True,
        "volume": given.get("volume", 35),
        "repeat_times": given.get("repeat_times", 4),
    }


@pytest.mark.asyncio
async def test_a_chime_is_not_played_with_an_invalid_value_or_an_unknown_id(cm):
    with pytest.raises(ValueError, match="less than or equal to 100"):
        await ChimeManager(cm).trigger_chime(CHIME, volume=101)
    with pytest.raises(UniFiNotFoundError):
        await ChimeManager(cm).trigger_chime("nope")
    assert cm.console.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "move",
    [
        lambda cameras, duration: cameras.ptz_move(PTZ_CAMERA, pan=100, tilt=-50, duration_ms=duration),
        lambda cameras, duration: cameras.ptz_zoom(PTZ_CAMERA, zoom_speed=750, duration_ms=duration),
    ],
    ids=["pan and tilt", "zoom"],
)
@pytest.mark.parametrize(("duration", "pauses", "requests"), [(0, [], 1), (250, [0.25], 2)])
async def test_a_ptz_movement_stops_after_its_duration(cm, monkeypatch, move, duration, pauses, requests):
    slept = []

    async def sleep(seconds: float) -> None:
        if seconds:  # the fixture console itself only yields
            slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    await move(CameraManager(cm), duration)
    assert slept == pauses
    assert len(cm.console.writes) == requests
    if requests == 2:
        assert cm.console.writes[-1]["body"]["payload"] == {"x": 0, "y": 0, "z": 0}


@pytest.mark.asyncio
async def test_ptz_requests_the_camera_cannot_follow_are_refused(cm):
    manager = CameraManager(cm)
    for call, message in (
        (lambda: manager.ptz_goto_preset(CAMERA, 1), "does not support PTZ"),
        (lambda: manager.ptz_move(CAMERA, pan=1), "does not support PTZ"),
        (lambda: manager.ptz_goto_preset(PTZ_CAMERA, 99), "Preset slot 99 not found"),
        (lambda: manager.ptz_move(PTZ_CAMERA, pan=1001), "pan must be between"),
        (lambda: manager.ptz_zoom(PTZ_CAMERA, zoom_speed=-1001), "zoom_speed must be between"),
    ):
        with pytest.raises(ValueError, match=message):
            await call()
    assert cm.console.writes == []


@pytest.mark.asyncio
async def test_an_unknown_device_is_not_found(cm):
    for call in (
        lambda: CameraManager(cm).apply_camera_settings("nope", {"name": "new"}),
        lambda: LightManager(cm).apply_light_settings("nope", {"name": "new"}),
        lambda: ChimeManager(cm).apply_chime_settings("nope", {"name": "new"}),
    ):
        with pytest.raises(UniFiNotFoundError):
            await call()


@pytest.mark.asyncio
async def test_streams_ask_the_public_api_only_with_a_key(cm):
    cm.client.get_camera_rtsps_streams = AsyncMock(return_value=None)
    await CameraManager(cm).get_camera_streams(CAMERA)
    cm.client.get_camera_rtsps_streams.assert_awaited_once_with(CAMERA)
    cm.require_public_api_key = _raise(ValueError("no key"))
    await CameraManager(cm).get_camera_streams(CAMERA)
    cm.client.get_camera_rtsps_streams.assert_awaited_once()
