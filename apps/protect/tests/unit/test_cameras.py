"""Tests for CameraManager and camera tools."""

import base64
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.redaction import REDACTED

# ---------------------------------------------------------------------------
# Fixtures: mock pyunifiprotect Camera model data
# ---------------------------------------------------------------------------


def _make_camera():
    cam = MagicMock()
    cam.get_snapshot = AsyncMock(return_value=b"\xff\xd8\xff\xe0JPEG")
    return cam


def _make_nvr(**overrides):
    nvr = MagicMock()
    nvr.host = overrides.get("host", "192.0.2.1")
    return nvr


def _make_bootstrap(cameras=None, nvr=None):
    bs = MagicMock()
    bs.cameras = cameras or {}
    bs.nvr = nvr or _make_nvr()
    return bs


@pytest.fixture
def mock_cm():
    """Create a mock ProtectConnectionManager with a mocked client.bootstrap."""
    cm = MagicMock()
    cm.host = "192.0.2.1"
    cm.validate_public_id_portability = AsyncMock()
    cam = _make_camera()
    cm.client.bootstrap = _make_bootstrap(cameras={"cam-001": cam})
    cm.client.api_request = AsyncMock(
        return_value={"id": "cam-001", "featureFlags": {"hasHdr": True, "hasMic": True}, "channels": [{"name": "High"}]}
    )
    return cm


# ===========================================================================
# CameraManager tests
# ===========================================================================


class TestCameraManagerGetCamera:
    @pytest.mark.asyncio
    async def test_not_found(self, mock_cm):
        from unifi_core.protect.managers.camera_manager import CameraManager

        mgr = CameraManager(mock_cm)
        with pytest.raises(UniFiNotFoundError):
            await mgr.get_camera("nonexistent")


class TestCameraManagerGetSnapshot:
    @pytest.mark.asyncio
    async def test_success(self, mock_cm):
        from unifi_core.protect.managers.camera_manager import CameraManager

        mgr = CameraManager(mock_cm)
        result = await mgr.get_snapshot("cam-001")
        assert isinstance(result, bytes)
        assert result == b"\xff\xd8\xff\xe0JPEG"

    @pytest.mark.asyncio
    async def test_with_dimensions(self, mock_cm):
        from unifi_core.protect.managers.camera_manager import CameraManager

        mgr = CameraManager(mock_cm)
        cam = mock_cm.client.bootstrap.cameras["cam-001"]
        await mgr.get_snapshot("cam-001", width=640, height=480)
        cam.get_snapshot.assert_awaited_once_with(width=640, height=480)

    @pytest.mark.asyncio
    async def test_none_snapshot_raises(self, mock_cm):
        from unifi_core.protect.managers.camera_manager import CameraManager

        cam = mock_cm.client.bootstrap.cameras["cam-001"]
        cam.get_snapshot = AsyncMock(return_value=None)
        mgr = CameraManager(mock_cm)
        with pytest.raises(RuntimeError, match="Failed to get snapshot"):
            await mgr.get_snapshot("cam-001")

    @pytest.mark.asyncio
    async def test_not_found(self, mock_cm):
        from unifi_core.protect.managers.camera_manager import CameraManager

        mgr = CameraManager(mock_cm)
        with pytest.raises(UniFiNotFoundError):
            await mgr.get_snapshot("nonexistent")


class TestCameraManagerGetCameraStreams:
    @pytest.mark.asyncio
    async def test_not_found(self, mock_cm):
        from unifi_core.protect.managers.camera_manager import CameraManager

        mgr = CameraManager(mock_cm)
        with pytest.raises(UniFiNotFoundError):
            await mgr.get_camera_streams("nonexistent")


class TestNormalizeHdrMode:
    @pytest.mark.parametrize(
        "value,expected",
        [
            (True, "auto"),
            (False, "off"),
            ("off", "off"),
            ("none", "off"),
            ("auto", "auto"),
            ("normal", "auto"),
            ("on", "auto"),
            ("always", "always"),
            ("super", "always"),
            ("superHdr", "always"),
            ("super_hdr", "always"),
            ("  SuperHDR  ", "always"),
        ],
    )
    def test_aliases(self, value, expected):
        from unifi_core.protect.managers.camera_manager import normalize_hdr_mode

        assert normalize_hdr_mode(value) == expected

    @pytest.mark.parametrize("value", ["ultra", "", 3, None])
    def test_invalid(self, value):
        from unifi_core.protect.managers.camera_manager import normalize_hdr_mode

        with pytest.raises(ValueError):
            normalize_hdr_mode(value)


# ===========================================================================
# Camera tools tests
# ===========================================================================


@pytest.fixture
def mock_camera_manager():
    """Patch camera_manager in the tools module."""
    mgr = MagicMock()
    with patch("unifi_protect_mcp.tools.cameras.camera_manager", mgr):
        yield mgr


class TestProtectListCamerasTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_list_cameras

        mock_camera_manager.list_cameras = AsyncMock(return_value=[{"id": "cam-001", "name": "Front Door"}])
        result = await protect_list_cameras()
        assert result["success"] is True
        assert result["data"]["count"] == 1
        assert result["data"]["cameras"][0]["id"] == "cam-001"

    @pytest.mark.asyncio
    async def test_empty(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_list_cameras

        mock_camera_manager.list_cameras = AsyncMock(return_value=[])
        result = await protect_list_cameras()
        assert result["success"] is True
        assert result["data"]["count"] == 0

    @pytest.mark.asyncio
    async def test_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_list_cameras

        mock_camera_manager.list_cameras = AsyncMock(side_effect=RuntimeError("connection lost"))
        result = await protect_list_cameras()
        assert result["success"] is False
        assert "connection lost" in result["error"]


class TestProtectGetCameraTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_camera

        mock_camera_manager.get_camera = AsyncMock(
            return_value={
                "id": "cam-001",
                "name": "Front Door",
                "firmware_version": "4.69.55",
                "ip_address": "192.0.2.10",
                "smart_detect_types": [],
                "is_ptz": False,
            }
        )
        result = await protect_get_camera("cam-001")
        assert result["success"] is True
        assert result["data"]["id"] == "cam-001"
        assert result["data"]["firmware_version"] == "4.69.55"
        assert result["data"]["host"] == "192.0.2.10"
        assert result["data"]["smart_detect_types"] == []
        assert result["data"]["is_ptz"] is False

    @pytest.mark.asyncio
    async def test_not_found(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_camera

        mock_camera_manager.get_camera = AsyncMock(side_effect=ValueError("Camera not found: bad-id"))
        result = await protect_get_camera("bad-id")
        assert result["success"] is False
        assert "Camera not found" in result["error"]

    @pytest.mark.asyncio
    async def test_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_camera

        mock_camera_manager.get_camera = AsyncMock(side_effect=RuntimeError("boom"))
        result = await protect_get_camera("cam-001")
        assert result["success"] is False
        assert "boom" in result["error"]


class TestProtectGetSnapshotTool:
    @pytest.mark.asyncio
    async def test_include_image(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        mock_camera_manager.get_snapshot = AsyncMock(return_value=b"\xff\xd8JPEG")
        result = await protect_get_snapshot("cam-001", include_image=True)
        assert result["success"] is True
        assert "image_base64" in result["data"]
        assert result["data"]["content_type"] == "image/jpeg"
        assert base64.b64decode(result["data"]["image_base64"]) == b"\xff\xd8JPEG"

    @pytest.mark.asyncio
    async def test_reference_url(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        result = await protect_get_snapshot("cam-001", include_image=False)
        assert result["success"] is True
        assert result["data"]["snapshot_url"] == "protect://cameras/cam-001/snapshot"
        mock_camera_manager.get_snapshot.assert_not_called()

    @pytest.mark.asyncio
    async def test_snapshot_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        mock_camera_manager.get_snapshot = AsyncMock(side_effect=RuntimeError("camera offline"))
        result = await protect_get_snapshot("cam-001", include_image=True)
        assert result["success"] is False
        assert "camera offline" in result["error"]

    @pytest.mark.asyncio
    async def test_not_found(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        mock_camera_manager.get_snapshot = AsyncMock(side_effect=ValueError("Camera not found: x"))
        result = await protect_get_snapshot("x", include_image=True)
        assert result["success"] is False
        assert "Camera not found" in result["error"]

    @pytest.mark.asyncio
    async def test_no_timestamp_or_high_quality_keeps_the_default_call(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        mock_camera_manager.get_snapshot = AsyncMock(return_value=b"\xff\xd8JPEG")
        result = await protect_get_snapshot("cam-001", include_image=True, width=320)
        assert result == {
            "success": True,
            "data": {"image_base64": base64.b64encode(b"\xff\xd8JPEG").decode(), "content_type": "image/jpeg"},
        }
        mock_camera_manager.get_snapshot.assert_awaited_once_with("cam-001", width=320, height=None)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("timestamp", "expected"),
        [
            ("2026-01-15T14:30:00Z", datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc)),
            ("2026-01-15T15:30:00+01:00", datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc)),
            ("2026-01-15T14:30:00", datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc)),
        ],
    )
    async def test_valid_timestamp_passes_dt_and_echoes_requested_timestamp(
        self, mock_camera_manager, timestamp, expected
    ):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        mock_camera_manager.get_snapshot = AsyncMock(return_value=b"\xff\xd8JPEG")
        result = await protect_get_snapshot("cam-001", include_image=True, timestamp=timestamp)
        assert result["success"] is True
        assert set(result["data"]) == {"image_base64", "content_type", "requested_timestamp"}
        assert base64.b64decode(result["data"]["image_base64"]) == b"\xff\xd8JPEG"
        assert result["data"]["content_type"] == "image/jpeg"
        assert datetime.fromisoformat(result["data"]["requested_timestamp"]) == expected
        mock_camera_manager.get_snapshot.assert_awaited_once()
        call = mock_camera_manager.get_snapshot.await_args
        assert call.args == ("cam-001",)
        assert call.kwargs == {"width": None, "height": None, "dt": expected}
        assert call.kwargs["dt"].tzinfo is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("high_quality", [True, False])
    async def test_high_quality_is_passed_to_the_manager(self, mock_camera_manager, high_quality):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        mock_camera_manager.get_snapshot = AsyncMock(return_value=b"\xff\xd8FULL")
        result = await protect_get_snapshot("cam-001", include_image=True, high_quality=high_quality)
        assert result == {
            "success": True,
            "data": {"image_base64": base64.b64encode(b"\xff\xd8FULL").decode(), "content_type": "image/jpeg"},
        }
        mock_camera_manager.get_snapshot.assert_awaited_once_with(
            "cam-001", width=None, height=None, high_quality=high_quality
        )

    @pytest.mark.asyncio
    async def test_high_quality_requires_include_image(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        result = await protect_get_snapshot("cam-001", high_quality=True)
        assert result["success"] is False
        assert "Failed to get snapshot: high_quality requires include_image=true" in result["error"]
        mock_camera_manager.get_snapshot.assert_not_called()

    @pytest.mark.asyncio
    async def test_high_quality_without_key_error_is_returned(self, mock_camera_manager, caplog):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        message = (
            "Cannot fetch a public API snapshot: UniFi Protect public Integration API access requires an API key. "
            "Set UNIFI_PROTECT_API_KEY and restart the server."
        )
        mock_camera_manager.get_snapshot = AsyncMock(side_effect=ValueError(message))
        with caplog.at_level("ERROR"):
            result = await protect_get_snapshot("cam-001", include_image=True, high_quality=True)
        assert result == {"success": False, "error": message}
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error_cls", "message"),
        [
            (
                "UniFiPermissionError",
                "The Protect public API refused the snapshot request for camera cam-001 (NotAuthorized). "
                "Set UNIFI_PROTECT_API_KEY to a valid Protect API key with public API access.",
            ),
            (
                "UniFiOperationError",
                "Public API snapshot for camera cam-001 returned no image. The camera does not report "
                "full-HD snapshot support; use high_quality=false, or omit high_quality for the default "
                "live snapshot.",
            ),
            ("UniFiOperationError", "Public API snapshot for camera cam-001 failed (NvrError)."),
        ],
    )
    async def test_high_quality_failure_is_an_expected_error_not_a_fallback(
        self, mock_camera_manager, caplog, error_cls, message
    ):
        import unifi_core.exceptions as core_exceptions
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        error = getattr(core_exceptions, error_cls)(message)
        mock_camera_manager.get_snapshot = AsyncMock(side_effect=error)
        with caplog.at_level("ERROR"):
            result = await protect_get_snapshot("cam-001", include_image=True, high_quality=True)
        assert result == {"success": False, "error": message}
        assert not [r for r in caplog.records if r.levelname == "ERROR"]
        mock_camera_manager.get_snapshot.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("timestamp", ["yesterday", "", "2026-13-45T99:00:00Z", "1700000000"])
    async def test_bad_timestamp_format(self, mock_camera_manager, timestamp):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        result = await protect_get_snapshot("cam-001", include_image=True, timestamp=timestamp)
        assert result["success"] is False
        assert "Failed to get snapshot: invalid timestamp" in result["error"]
        assert "ISO 8601" in result["error"]
        if timestamp:
            assert timestamp not in result["error"]
        mock_camera_manager.get_snapshot.assert_not_called()

    @pytest.mark.asyncio
    async def test_future_timestamp(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        result = await protect_get_snapshot("cam-001", include_image=True, timestamp=future)
        assert result["success"] is False
        assert "in the future" in result["error"]
        assert future not in result["error"]
        mock_camera_manager.get_snapshot.assert_not_called()

    @pytest.mark.asyncio
    async def test_timestamp_requires_include_image(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        result = await protect_get_snapshot("cam-001", timestamp="2026-01-15T14:30:00Z")
        assert result["success"] is False
        assert "include_image=true" in result["error"]
        mock_camera_manager.get_snapshot.assert_not_called()

    @pytest.mark.asyncio
    async def test_timestamp_permission_error_is_expected_not_logged_as_error(self, mock_camera_manager, caplog):
        from unifi_core.exceptions import UniFiPermissionError
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        message = (
            "Reading a historical snapshot from camera cam-001 requires the media-read "
            "(READ_MEDIA) permission on that camera; the Protect account lacks it."
        )
        mock_camera_manager.get_snapshot = AsyncMock(side_effect=UniFiPermissionError(message))
        with caplog.at_level("ERROR"):
            result = await protect_get_snapshot("cam-001", include_image=True, timestamp="2026-01-15T14:30:00Z")
        assert result == {"success": False, "error": message}
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    @pytest.mark.asyncio
    async def test_timestamp_none_result_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_snapshot

        mock_camera_manager.get_snapshot = AsyncMock(
            side_effect=RuntimeError("Failed to get historical snapshot from camera cam-001: the NVR returned no image")
        )
        result = await protect_get_snapshot("cam-001", include_image=True, timestamp="2026-01-15T14:30:00Z")
        assert result["success"] is False
        assert "the NVR returned no image" in result["error"]


class TestProtectGetCameraStreamsTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_camera_streams

        mock_camera_manager.get_camera_streams = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "channels": {"High": {"rtsp_alias": "abc123", "rtsps_url": "rtsps://nvr.local/abc123"}},
                "rtsps_streams": {"High": "rtsps://nvr.local/abc123"},
            }
        )
        result = await protect_get_camera_streams("cam-001")
        assert result["success"] is True
        assert "High" in result["data"]["channels"]
        assert result["data"]["channels"]["High"]["rtsp_alias"] == REDACTED
        assert result["data"]["channels"]["High"]["rtsps_url"] == REDACTED
        assert result["data"]["rtsps_streams"] == REDACTED

    @pytest.mark.asyncio
    async def test_policy_disabled_returns_raw_stream_urls(self, mock_camera_manager, monkeypatch):
        from unifi_protect_mcp.tools.cameras import protect_get_camera_streams

        monkeypatch.setenv("UNIFI_PROTECT_REDACT_SENSITIVE_FIELDS", "false")
        mock_camera_manager.get_camera_streams = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "channels": {"High": {"rtsp_alias": "abc123", "rtsps_url": "rtsps://nvr.local/abc123"}},
                "rtsps_streams": {"High": "rtsps://nvr.local/abc123"},
            }
        )
        result = await protect_get_camera_streams("cam-001")
        assert result["success"] is True
        assert result["data"]["channels"]["High"]["rtsp_alias"] == "abc123"
        assert result["data"]["channels"]["High"]["rtsps_url"] == "rtsps://nvr.local/abc123"
        assert result["data"]["rtsps_streams"]["High"] == "rtsps://nvr.local/abc123"

    @pytest.mark.asyncio
    async def test_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_camera_streams

        mock_camera_manager.get_camera_streams = AsyncMock(side_effect=RuntimeError("fail"))
        result = await protect_get_camera_streams("cam-001")
        assert result["success"] is False


class TestProtectGetCameraAnalyticsTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_camera_analytics

        mock_camera_manager.get_camera_analytics = AsyncMock(
            return_value={"camera_id": "cam-001", "detections": {"is_motion_detected": False}}
        )
        result = await protect_get_camera_analytics("cam-001")
        assert result["success"] is True
        assert result["data"]["camera_id"] == "cam-001"

    @pytest.mark.asyncio
    async def test_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_get_camera_analytics

        mock_camera_manager.get_camera_analytics = AsyncMock(side_effect=RuntimeError("err"))
        result = await protect_get_camera_analytics("cam-001")
        assert result["success"] is False


class TestProtectUpdateCameraSettingsTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_update_camera_settings

        mock_camera_manager.update_camera_settings = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "camera_name": "Front Door",
                "current_state": {"status_light_on": True},
                "proposed_changes": {"status_light_on": False},
            }
        )
        result = await protect_update_camera_settings("cam-001", {"status_light_on": False}, confirm=False)
        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["preview"]["current"]["status_light_on"] is True
        assert result["preview"]["proposed"]["status_light_on"] is False

    @pytest.mark.asyncio
    async def test_confirm(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_update_camera_settings

        mock_camera_manager.update_camera_settings = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "camera_name": "Front Door",
                "current_state": {"status_light_on": True},
                "proposed_changes": {"status_light_on": False},
            }
        )
        mock_camera_manager.apply_camera_settings = AsyncMock(
            return_value={"camera_id": "cam-001", "applied": ["status_light_on=False"]}
        )
        result = await protect_update_camera_settings("cam-001", {"status_light_on": False}, confirm=True)
        assert result["success"] is True
        assert "applied" in result["data"]

    @pytest.mark.asyncio
    async def test_empty_settings(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_update_camera_settings

        result = await protect_update_camera_settings("cam-001", {}, confirm=False)
        assert result["success"] is False
        assert "No settings provided" in result["error"]

    @pytest.mark.asyncio
    async def test_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_update_camera_settings

        mock_camera_manager.update_camera_settings = AsyncMock(side_effect=RuntimeError("boom"))
        result = await protect_update_camera_settings("cam-001", {"name": "test"}, confirm=False)
        assert result["success"] is False


class TestProtectToggleRecordingTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_toggle_recording

        mock_camera_manager.toggle_recording = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "camera_name": "Front Door",
                "current_recording_mode": "always",
                "proposed_recording_mode": "never",
                "is_recording": True,
            }
        )
        result = await protect_toggle_recording("cam-001", enabled=False, confirm=False)
        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["action"] == "toggle"

    @pytest.mark.asyncio
    async def test_confirm(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_toggle_recording

        mock_camera_manager.toggle_recording = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "camera_name": "Front Door",
                "current_recording_mode": "always",
                "proposed_recording_mode": "never",
                "is_recording": True,
            }
        )
        mock_camera_manager.apply_toggle_recording = AsyncMock(
            return_value={"camera_id": "cam-001", "recording_mode": "never", "enabled": False}
        )
        result = await protect_toggle_recording("cam-001", enabled=False, confirm=True)
        assert result["success"] is True
        assert result["data"]["recording_mode"] == "never"


class TestProtectToggleRtspTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_toggle_rtsp

        mock_camera_manager.toggle_rtsp = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "camera_name": "Front Door",
                "quality": "high",
                "channel_name": "High",
                "current_rtsp_enabled": False,
                "proposed_rtsp_enabled": True,
            }
        )
        result = await protect_toggle_rtsp("cam-001", enabled=True, confirm=False)
        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["action"] == "toggle"
        assert result["preview"]["proposed"]["rtsp_enabled"] is True

    @pytest.mark.asyncio
    async def test_confirm_redacts_urls(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_toggle_rtsp

        mock_camera_manager.toggle_rtsp = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "camera_name": "Front Door",
                "quality": "high",
                "channel_name": "High",
                "current_rtsp_enabled": False,
                "proposed_rtsp_enabled": True,
            }
        )
        mock_camera_manager.apply_toggle_rtsp = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "channel_name": "High",
                "rtsp_enabled": True,
                "rtsp_alias": "abc123",
                "rtsps_url": "rtsps://nvr.local:7441/abc123",
                "rtsp_url": "rtsp://nvr.local:7447/abc123",
            }
        )
        result = await protect_toggle_rtsp("cam-001", enabled=True, confirm=True)
        assert result["success"] is True
        # Stream alias/URLs are secret-bearing and redacted at the boundary
        assert result["data"]["rtsp_alias"] == REDACTED
        assert result["data"]["rtsps_url"] == REDACTED
        assert result["data"]["rtsp_url"] == REDACTED

    @pytest.mark.asyncio
    async def test_invalid_quality(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_toggle_rtsp

        result = await protect_toggle_rtsp("cam-001", enabled=True, quality="ultra", confirm=False)
        assert result["success"] is False
        assert "Invalid input" in result["error"]

    @pytest.mark.asyncio
    async def test_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_toggle_rtsp

        mock_camera_manager.toggle_rtsp = AsyncMock(side_effect=RuntimeError("boom"))
        result = await protect_toggle_rtsp("cam-001", enabled=True, confirm=False)
        assert result["success"] is False
        assert "Failed to toggle RTSP" in result["error"]


class TestProtectPTZMoveTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_ptz_move

        mock_camera_manager.get_camera = AsyncMock(return_value={"id": "cam-001", "name": "Front Door", "is_ptz": True})
        result = await protect_ptz_move("cam-001", pan=100, tilt=0)
        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["preview"]["proposed"]["pan"] == 100

    @pytest.mark.asyncio
    async def test_confirm(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_ptz_move

        mock_camera_manager.ptz_move = AsyncMock(
            return_value={"camera_id": "cam-001", "actions_taken": ["pan=100", "tilt=0", "duration_ms=250"]}
        )
        result = await protect_ptz_move("cam-001", pan=100, confirm=True)
        assert result["success"] is True
        assert "pan=100" in result["data"]["actions_taken"]

    @pytest.mark.asyncio
    async def test_not_ptz(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_ptz_move

        mock_camera_manager.ptz_move = AsyncMock(side_effect=ValueError("does not support PTZ"))
        result = await protect_ptz_move("cam-001", pan=100, confirm=True)
        assert result["success"] is False
        assert "PTZ" in result["error"]


class TestProtectPTZZoomTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_ptz_zoom

        mock_camera_manager.get_camera = AsyncMock(return_value={"id": "cam-001", "name": "Front Door", "is_ptz": True})
        result = await protect_ptz_zoom("cam-001", zoom_speed=750)
        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["preview"]["proposed"]["zoom_speed"] == 750

    @pytest.mark.asyncio
    async def test_confirm(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_ptz_zoom

        mock_camera_manager.ptz_zoom = AsyncMock(
            return_value={"camera_id": "cam-001", "actions_taken": ["zoom_speed=750", "duration_ms=250"]}
        )
        result = await protect_ptz_zoom("cam-001", zoom_speed=750, confirm=True)
        assert result["success"] is True
        assert "zoom_speed=750" in result["data"]["actions_taken"]


class TestProtectPTZPresetTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_ptz_preset

        mock_camera_manager.get_camera = AsyncMock(return_value={"id": "cam-001", "name": "Front Door", "is_ptz": True})
        result = await protect_ptz_preset("cam-001", preset_slot=1)
        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["preview"]["proposed"]["preset_slot"] == 1

    @pytest.mark.asyncio
    async def test_success(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_ptz_preset

        mock_camera_manager.ptz_goto_preset = AsyncMock(
            return_value={"camera_id": "cam-001", "preset_slot": 1, "available_presets": []}
        )
        result = await protect_ptz_preset("cam-001", preset_slot=1, confirm=True)
        assert result["success"] is True
        assert result["data"]["preset_slot"] == 1

    @pytest.mark.asyncio
    async def test_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_ptz_preset

        mock_camera_manager.ptz_goto_preset = AsyncMock(side_effect=ValueError("not found"))
        result = await protect_ptz_preset("cam-001", preset_slot=99, confirm=True)
        assert result["success"] is False


class TestProtectRebootCameraTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_reboot_camera

        mock_camera_manager.reboot_camera = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "camera_name": "Front Door",
                "state": "CONNECTED",
                "is_connected": True,
                "firmware_version": "4.69.55",
            }
        )
        result = await protect_reboot_camera("cam-001", confirm=False)
        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["action"] == "reboot"
        assert len(result.get("warnings", [])) > 0

    @pytest.mark.asyncio
    async def test_confirm(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_reboot_camera

        mock_camera_manager.reboot_camera = AsyncMock(
            return_value={
                "camera_id": "cam-001",
                "camera_name": "Front Door",
                "state": "CONNECTED",
                "is_connected": True,
                "firmware_version": "4.69.55",
            }
        )
        mock_camera_manager.apply_reboot_camera = AsyncMock(
            return_value={"camera_id": "cam-001", "status": "reboot_initiated"}
        )
        result = await protect_reboot_camera("cam-001", confirm=True)
        assert result["success"] is True
        assert result["data"]["status"] == "reboot_initiated"

    @pytest.mark.asyncio
    async def test_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_reboot_camera

        mock_camera_manager.reboot_camera = AsyncMock(side_effect=RuntimeError("failed"))
        result = await protect_reboot_camera("cam-001", confirm=False)
        assert result["success"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("applied", [[], ["name=new"]])
async def test_settings_failure_is_not_success(mock_camera_manager, applied):
    from unifi_protect_mcp.tools.cameras import protect_update_camera_settings

    mock_camera_manager.update_camera_settings = AsyncMock(return_value={})
    mock_camera_manager.apply_camera_settings = AsyncMock(
        return_value={"applied": applied, "errors": ["setting failed"]}
    )
    result = await protect_update_camera_settings("device", {"mic_volume": 51}, confirm=True)
    assert result["success"] is False
    assert "setting failed" in result["error"]
    assert result["data"]["applied"] == applied


class TestProtectListCameraDetectionAreasTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_list_camera_detection_areas

        payload = {
            "camera_id": "cam-1",
            "camera_name": "Front Door",
            "areas": [{"id": "1", "name": "Driveway", "kind": "line", "object_types": ["person"], "direction": "AB"}],
            "count": 1,
        }
        mock_camera_manager.list_camera_detection_areas = AsyncMock(return_value=payload)
        result = await protect_list_camera_detection_areas("cam-1")
        assert result == {"success": True, "data": payload}
        mock_camera_manager.list_camera_detection_areas.assert_awaited_once_with("cam-1")

    @pytest.mark.asyncio
    async def test_not_found(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_list_camera_detection_areas

        mock_camera_manager.list_camera_detection_areas = AsyncMock(side_effect=UniFiNotFoundError("camera", "nope"))
        result = await protect_list_camera_detection_areas("nope")
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_value_error_returns_the_plain_message(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_list_camera_detection_areas

        mock_camera_manager.list_camera_detection_areas = AsyncMock(side_effect=ValueError("bad camera"))
        result = await protect_list_camera_detection_areas("cam-1")
        assert result == {"success": False, "error": "bad camera"}

    @pytest.mark.asyncio
    async def test_unexpected_error(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_list_camera_detection_areas

        mock_camera_manager.list_camera_detection_areas = AsyncMock(side_effect=RuntimeError("boom"))
        result = await protect_list_camera_detection_areas("cam-1")
        assert result["success"] is False
        assert "boom" in result["error"]


class TestProtectRenameCameraDetectionAreaTool:
    _preview = {
        "camera_id": "cam-1",
        "camera_name": "Front Door",
        "kind": "line",
        "area_id": "1",
        "current_name": "Driveway",
        "proposed_name": "Street",
    }

    @pytest.mark.asyncio
    async def test_preview_does_not_apply(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_rename_camera_detection_area

        mock_camera_manager.rename_camera_detection_area = AsyncMock(return_value=self._preview)
        mock_camera_manager.apply_rename_camera_detection_area = AsyncMock()
        result = await protect_rename_camera_detection_area("cam-1", "line", "1", "Street")
        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["action"] == "rename"
        assert result["preview"]["current"] == {"kind": "line", "area_id": "1", "name": "Driveway"}
        assert result["preview"]["proposed"] == {"name": "Street"}
        mock_camera_manager.apply_rename_camera_detection_area.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_confirm_applies(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_rename_camera_detection_area

        applied = {**self._preview, "previous_name": "Driveway", "name": "Street", "changed": True, "verified": True}
        mock_camera_manager.rename_camera_detection_area = AsyncMock(return_value=self._preview)
        mock_camera_manager.apply_rename_camera_detection_area = AsyncMock(return_value=applied)
        result = await protect_rename_camera_detection_area("cam-1", "line", "1", "Street", confirm=True)
        assert result == {"success": True, "data": applied}
        mock_camera_manager.apply_rename_camera_detection_area.assert_awaited_once_with("cam-1", "line", "1", "Street")

    @pytest.mark.asyncio
    async def test_invalid_kind_rejected_before_manager(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_rename_camera_detection_area

        result = await protect_rename_camera_detection_area("cam-1", "motion_zone", "1", "Street")
        assert result["success"] is False
        assert "Invalid input" in result["error"]
        mock_camera_manager.rename_camera_detection_area.assert_not_called()

    @pytest.mark.asyncio
    async def test_refusal_is_reported(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_rename_camera_detection_area

        mock_camera_manager.rename_camera_detection_area = AsyncMock(side_effect=ValueError("already named"))
        result = await protect_rename_camera_detection_area("cam-1", "line", "1", "Street")
        assert result == {"success": False, "error": "already named"}

    @pytest.mark.asyncio
    async def test_readback_mismatch_is_reported(self, mock_camera_manager):
        from unifi_protect_mcp.tools.cameras import protect_rename_camera_detection_area

        mock_camera_manager.rename_camera_detection_area = AsyncMock(return_value=self._preview)
        mock_camera_manager.apply_rename_camera_detection_area = AsyncMock(
            side_effect=RuntimeError("read-back differs: item 1 sensitivity")
        )
        result = await protect_rename_camera_detection_area("cam-1", "line", "1", "Street", confirm=True)
        assert result["success"] is False
        assert "sensitivity" in result["error"]
