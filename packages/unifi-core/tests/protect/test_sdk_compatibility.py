"""Check the installed SDK, rather than mocks that can invent removed methods."""

import inspect

import pytest
from uiprotect import ProtectApiClient
from uiprotect.data import Camera


@pytest.mark.parametrize(
    ("owner", "method"),
    [
        (Camera, "get_snapshot"),
        (Camera, "get_video"),
        (ProtectApiClient, "get_camera_rtsps_streams"),
        (ProtectApiClient, "get_event_thumbnail"),
        (ProtectApiClient, "get_presets_ptz_camera"),
        (ProtectApiClient, "play_speaker"),
        (ProtectApiClient, "get_public_api_camera_snapshot"),
        (ProtectApiClient, "ptz_goto_preset_public"),
        (ProtectApiClient, "get_chime_public"),
        (ProtectApiClient, "update_chime_public"),
        (ProtectApiClient, "get_sensor_public"),
        (ProtectApiClient, "update_sensor_public"),
        (ProtectApiClient, "get_viewer_public"),
        (ProtectApiClient, "update_viewer_public"),
        (ProtectApiClient, "get_liveview_public"),
        (ProtectApiClient, "send_alarm_webhook_public"),
    ],
)
def test_methods_the_managers_call_exist_in_the_installed_sdk(owner: type, method: str) -> None:
    assert inspect.iscoroutinefunction(getattr(owner, method, None)), (
        f"{owner.__name__}.{method} is unavailable; migrate the manager before upgrading uiprotect"
    )
