"""CameraManager.get_snapshot: live, public API (opt-in) and recorded frames."""

import traceback
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from uiprotect.exceptions import NotAuthorized, NvrError
from unifi_core.exceptions import UniFiNotFoundError, UniFiOperationError, UniFiPermissionError
from unifi_core.protect.managers.camera_manager import CameraManager
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager

PRIVATE = b"\xff\xd8\xff\xe0PRIVATE"
PUBLIC = b"\xff\xd8\xff\xe0PUBLIC"
WHEN = datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc)


def _camera(*, full_hd: bool = True) -> MagicMock:
    camera = MagicMock()
    camera.get_snapshot = AsyncMock(return_value=PRIVATE)
    camera.get_public_api_snapshot = AsyncMock(return_value=PUBLIC)
    camera.json = {"id": "cam-1", "featureFlags": {"supportFullHdSnapshot": full_hd}}
    return camera


def _manager(camera: MagicMock, *, api_key: str | None) -> CameraManager:
    cm = ProtectConnectionManager("192.0.2.1", "admin", "secret", api_key=api_key, tls_env_prefix="PROTECT")
    cm._client = MagicMock()
    cm._client.bootstrap.cameras = {"cam-1": camera}
    cm._client.api_request = AsyncMock(return_value=camera.json)
    cm._client.get_public_api_camera_snapshot = camera.get_public_api_snapshot
    cm._initialized = True
    return CameraManager(cm)


def _assert_chain_hidden(exc: BaseException, *secrets: str) -> None:
    """The SDK exception must not ride along in the chain, where tracebacks and exc_info logs would print it."""
    assert exc.__cause__ is None
    assert exc.__suppress_context__ is True
    formatted = "".join(traceback.format_exception(exc))
    for secret in secrets:
        assert secret not in formatted


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", [None, "key"])
async def test_default_is_the_private_live_call_with_or_without_a_key(api_key):
    camera = _camera()
    result = await _manager(camera, api_key=api_key).get_snapshot("cam-1", width=640, height=480)
    assert result == PRIVATE
    camera.get_snapshot.assert_awaited_once_with(width=640, height=480)
    camera.get_public_api_snapshot.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_camera_raises_not_found():
    with pytest.raises(UniFiNotFoundError):
        await _manager(_camera(), api_key=None).get_snapshot("nope")


@pytest.mark.asyncio
async def test_private_none_raises():
    camera = _camera()
    camera.get_snapshot = AsyncMock(return_value=None)
    with pytest.raises(RuntimeError, match="camera returned None"):
        await _manager(camera, api_key=None).get_snapshot("cam-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("high_quality", [True, False])
async def test_high_quality_uses_the_public_api_and_passes_the_value_through(high_quality):
    camera = _camera()
    manager = _manager(camera, api_key="key")
    result = await manager.get_snapshot("cam-1", width=640, high_quality=high_quality)
    assert result == PUBLIC
    manager._cm.client.api_request.assert_not_awaited()
    camera.get_public_api_snapshot.assert_awaited_once_with("cam-1", high_quality=high_quality)
    camera.get_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("high_quality", [True, False])
async def test_high_quality_without_a_key_names_the_key(high_quality):
    camera = _camera()
    with pytest.raises(ValueError, match="requires an API key") as excinfo:
        await _manager(camera, api_key=None).get_snapshot("cam-1", high_quality=high_quality)
    assert "UNIFI_PROTECT_API_KEY" in str(excinfo.value)
    camera.get_public_api_snapshot.assert_not_awaited()
    camera.get_snapshot.assert_not_awaited()


@pytest.mark.asyncio
async def test_public_exception_raises_naming_only_its_class_without_falling_back():
    camera = _camera()
    camera.get_public_api_snapshot = AsyncMock(side_effect=NvrError("NVR said secret-detail at 192.0.2.1"))
    with pytest.raises(UniFiOperationError) as excinfo:
        await _manager(camera, api_key="key").get_snapshot("cam-1", width=640, high_quality=True)
    message = str(excinfo.value)
    assert "NvrError" in message
    assert "cam-1" in message
    assert "secret-detail" not in message
    assert "192.0.2.1" not in message
    _assert_chain_hidden(excinfo.value, "secret-detail", "192.0.2.1")
    camera.get_snapshot.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_look_at_the_camera_does_not_reach_the_error():
    camera = _camera()
    camera.get_public_api_snapshot = AsyncMock(return_value=None)
    manager = _manager(camera, api_key="key")
    manager._cm.client.api_request = AsyncMock(side_effect=NvrError("NVR said secret-detail at 192.0.2.1"))
    with pytest.raises(UniFiOperationError, match="returned no image") as excinfo:
        await manager.get_snapshot("cam-1", high_quality=True)
    assert "secret-detail" not in "".join(traceback.format_exception(excinfo.value))


@pytest.mark.asyncio
async def test_public_not_authorized_raises_permission_error_pointing_at_the_key():
    camera = _camera()
    camera.get_public_api_snapshot = AsyncMock(side_effect=NotAuthorized("Cannot get public API snapshot"))
    with pytest.raises(UniFiPermissionError) as excinfo:
        await _manager(camera, api_key="key").get_snapshot("cam-1", high_quality=True)
    message = str(excinfo.value)
    assert "NotAuthorized" in message
    assert "UNIFI_PROTECT_API_KEY" in message
    assert "Cannot get public API snapshot" not in message
    _assert_chain_hidden(excinfo.value, "Cannot get public API snapshot")
    camera.get_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [None, b""])
@pytest.mark.parametrize(("high_quality", "full_hd"), [(False, False), (False, True), (True, True)])
async def test_public_empty_within_camera_support_raises_pointing_at_the_key(empty, high_quality, full_hd):
    # uiprotect sends this request with raise_exception=False: a 401/403 comes back as None.
    camera = _camera(full_hd=full_hd)
    camera.get_public_api_snapshot = AsyncMock(return_value=empty)
    with pytest.raises(UniFiOperationError) as excinfo:
        await _manager(camera, api_key="key").get_snapshot("cam-1", high_quality=high_quality)
    message = str(excinfo.value)
    assert "returned no image" in message
    assert "API key" in message
    assert "offline" in message
    assert "UNIFI_PROTECT_API_KEY" in message
    camera.get_snapshot.assert_not_awaited()


@pytest.mark.asyncio
async def test_public_empty_full_hd_on_a_camera_without_it_names_the_camera_first():
    camera = _camera(full_hd=False)
    camera.get_public_api_snapshot = AsyncMock(return_value=None)
    with pytest.raises(UniFiOperationError) as excinfo:
        await _manager(camera, api_key="key").get_snapshot("cam-1", high_quality=True)
    message = str(excinfo.value)
    assert "returned no image" in message
    assert "full-HD snapshot support" in message
    assert "high_quality=false" in message
    # A rejected key and an offline camera also come back empty, so the missing support is not the only cause.
    assert message.index("full-HD snapshot support") < message.index("offline") < message.index("UNIFI_PROTECT_API_KEY")
    camera.get_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", [None, "key"])
@pytest.mark.parametrize("high_quality", [None, True])
async def test_dt_reads_the_recording_and_ignores_high_quality(api_key, high_quality):
    camera = _camera()
    result = await _manager(camera, api_key=api_key).get_snapshot(
        "cam-1", width=640, dt=WHEN, high_quality=high_quality
    )
    assert result == PRIVATE
    camera.get_snapshot.assert_awaited_once_with(
        width=640, height=None, dt=datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc)
    )
    camera.get_public_api_snapshot.assert_not_awaited()


@pytest.mark.asyncio
async def test_naive_dt_is_read_as_utc():
    camera = _camera()
    await _manager(camera, api_key=None).get_snapshot("cam-1", dt=datetime(2026, 1, 15, 14, 30))
    sent = camera.get_snapshot.await_args.kwargs["dt"]
    assert sent == datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc)
    assert sent.tzinfo is not None


@pytest.mark.asyncio
async def test_aware_non_utc_dt_is_passed_unchanged():
    camera = _camera()
    plus_one = datetime.fromisoformat("2026-01-15T15:30:00+01:00")
    await _manager(camera, api_key=None).get_snapshot("cam-1", dt=plus_one)
    sent = camera.get_snapshot.await_args.kwargs["dt"]
    assert sent == datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc)
    assert sent.utcoffset() == plus_one.utcoffset()


@pytest.mark.asyncio
async def test_dt_not_authorized_raises_permission_error():
    camera = _camera()
    camera.get_snapshot = AsyncMock(side_effect=NotAuthorized("Do not have permission to read media"))
    with pytest.raises(UniFiPermissionError, match="READ_MEDIA") as excinfo:
        await _manager(camera, api_key=None).get_snapshot("cam-1", dt=WHEN)
    assert "Do not have permission" not in str(excinfo.value)
    _assert_chain_hidden(excinfo.value, "Do not have permission")


@pytest.mark.asyncio
async def test_dt_exception_raises_naming_only_its_class():
    camera = _camera()
    camera.get_snapshot = AsyncMock(side_effect=NvrError("NVR said secret-detail at 192.0.2.1"))
    with pytest.raises(UniFiOperationError, match="cam-1.*NvrError") as excinfo:
        await _manager(camera, api_key=None).get_snapshot("cam-1", dt=WHEN)
    _assert_chain_hidden(excinfo.value, "secret-detail", "192.0.2.1")


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [None, b""])
async def test_dt_empty_names_both_reasons(empty):
    camera = _camera()
    camera.get_snapshot = AsyncMock(return_value=empty)
    with pytest.raises(RuntimeError, match=r"historical snapshot.*2026-01-15T14:30:00\+00:00") as excinfo:
        await _manager(camera, api_key=None).get_snapshot("cam-1", dt=WHEN)
    assert "no recording at that time" in str(excinfo.value)
    assert "READ_MEDIA" in str(excinfo.value)
