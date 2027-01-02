"""Tests for SystemManager and system tools."""

import asyncio
from datetime import datetime, timedelta, timezone
from enum import Enum
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from uiprotect.exceptions import BadRequest, NotAuthorized, NvrError, PublicOnlyModeError

from unifi_core.exceptions import UniFiNotFoundError

# ---------------------------------------------------------------------------
# Fixtures: mock pyunifiprotect data models
# ---------------------------------------------------------------------------


class _FakeStorageType(Enum):
    HDD = "hdd"


def _make_nvr(**overrides):
    """Build a mock NVR object with sensible defaults."""
    nvr = MagicMock()
    nvr.id = overrides.get("id", "nvr-001")
    nvr.name = overrides.get("name", "Test NVR")
    nvr.type = overrides.get("type", "UDR")
    nvr.hardware_platform = overrides.get("hardware_platform", "unvr")
    nvr.firmware_version = overrides.get("firmware_version", "4.0.10")
    nvr.version = overrides.get("version", "4.0.10")
    nvr.host = overrides.get("host", "192.0.2.1")
    nvr.mac = overrides.get("mac", "AA:BB:CC:DD:EE:FF")
    nvr.uptime = overrides.get("uptime", timedelta(hours=48))
    nvr.up_since = overrides.get("up_since", datetime(2026, 3, 15, tzinfo=timezone.utc))
    nvr.is_updating = overrides.get("is_updating", False)

    # storage_stats
    recording = MagicMock()
    recording.total = 1_000_000_000
    recording.used = 500_000_000
    recording.available = 500_000_000
    storage = MagicMock()
    storage.utilization = 50.0
    storage.recording_space = recording
    storage.capacity = timedelta(days=14)
    storage.remaining_capacity = timedelta(days=7)
    nvr.storage_stats = storage

    # system_info
    cpu = MagicMock()
    cpu.average_load = 0.42
    cpu.temperature = 55.0
    mem = MagicMock()
    mem.available = 2_000_000
    mem.free = 1_000_000
    mem.total = 4_000_000
    stor = MagicMock()
    stor.available = 500_000_000
    stor.size = 1_000_000_000
    stor.used = 500_000_000
    stor.is_recycling = False
    stor.type = _FakeStorageType.HDD
    sys_info = MagicMock()
    sys_info.cpu = cpu
    sys_info.memory = mem
    sys_info.storage = stor
    nvr.system_info = sys_info

    # firmware
    nvr.is_protect_updatable = False
    nvr.is_ucore_updatable = False
    nvr.last_device_fw_updates_checked_at = datetime(2026, 3, 16, tzinfo=timezone.utc)

    return nvr


def _make_viewer(**overrides):
    v = MagicMock()
    v.id = overrides.get("id", "viewer-001")
    v.name = overrides.get("name", "Office Viewer")
    v.type = overrides.get("type", "UP Viewport")
    v.mac = overrides.get("mac", "11:22:33:44:55:66")
    v.host = overrides.get("host", "192.0.2.50")
    v.firmware_version = overrides.get("firmware_version", "2.0.1")
    v.is_connected = overrides.get("is_connected", True)
    v.is_updating = overrides.get("is_updating", False)
    v.uptime = overrides.get("uptime", timedelta(hours=24))
    v.state = overrides.get("state", "CONNECTED")
    v.software_version = overrides.get("software_version", "2.0.1")
    v.liveview_id = overrides.get("liveview_id", "lv-001")
    v.latest_firmware_version = overrides.get("latest_firmware_version", "2.0.1")
    return v


def _make_public_viewer(**overrides):
    return SimpleNamespace(
        id=overrides.get("id", "viewer-001"),
        name=overrides.get("name", "Office Viewer"),
        liveview_id=overrides.get("liveview_id", "lv-001"),
    )


def _make_public_liveview(**overrides):
    return SimpleNamespace(
        id=overrides.get("id", "lv-002"),
        name=overrides.get("name", "Lobby Liveview"),
    )


def _make_camera(**overrides):
    c = MagicMock()
    c.id = overrides.get("id", "cam-001")
    c.name = overrides.get("name", "Front Door")
    c.type = overrides.get("type", "G4 Bullet")
    c.firmware_version = overrides.get("firmware_version", "4.69.55")
    c.latest_firmware_version = overrides.get("latest_firmware_version", "4.69.55")
    c.is_updating = overrides.get("is_updating", False)
    return c


def _make_bootstrap(
    nvr=None, cameras=None, lights=None, sensors=None, viewers=None, chimes=None, bridges=None, doorlocks=None
):
    bs = MagicMock()
    bs.nvr = nvr or _make_nvr()
    bs.cameras = cameras or {}
    bs.lights = lights or {}
    bs.sensors = sensors or {}
    bs.viewers = viewers or {}
    bs.chimes = chimes or {}
    bs.bridges = bridges or {}
    bs.doorlocks = doorlocks or {}
    return bs


def _unifi_os_apps(protect_version="4.0.10", update_available=None):
    """A UniFi OS ``GET /api/apps`` body with an installed Protect controller."""
    return {
        "apps": [{"name": "users", "version": "1.0.0", "isInstalled": True}],
        "controllers": [
            {"name": "access", "version": "4.0.0", "isInstalled": True, "updateAvailable": "4.0.1"},
            {
                "name": "protect",
                "version": protect_version,
                "isInstalled": True,
                "installState": "installed",
                "updateAvailable": update_available,
            },
        ],
    }


def _unifi_os_firmware(major=4, minor=0, patch=10):
    """A UniFi OS ``GET /api/firmware/update`` body for the latest console firmware."""
    return {
        "channel": "release",
        "version": f"v{major}.{minor}.{patch}+abc1234",
        "version_major": major,
        "version_minor": minor,
        "version_patch": patch,
    }


_HANG = object()  # a UniFi OS read that never answers


def _mock_unifi_os(cm, apps=None, firmware=None):
    """Route ``client.api_request`` UniFi OS reads; a value that is an exception is raised."""
    responses = {
        "apps": _unifi_os_apps() if apps is None else apps,
        "firmware/update": _unifi_os_firmware() if firmware is None else firmware,
    }

    async def api_request(url, method="get", api_path=None, **kwargs):
        assert api_path == "/api/"
        assert method == "get"
        value = responses[url]
        if value is _HANG:
            await asyncio.Event().wait()
        if isinstance(value, BaseException):
            raise value
        return value

    cm.client.api_request = AsyncMock(side_effect=api_request)
    return cm


@pytest.fixture
def mock_cm():
    """Create a mock ProtectConnectionManager with a mocked client.bootstrap."""
    cm = MagicMock()
    cm.client.bootstrap = _make_bootstrap()
    _mock_unifi_os(cm)
    return cm


# ===========================================================================
# SystemManager tests
# ===========================================================================


class TestSystemManagerGetSystemInfo:
    @pytest.mark.asyncio
    async def test_basic_fields(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        mgr = SystemManager(mock_cm)
        info = await mgr.get_system_info()

        assert info["id"] == "nvr-001"
        assert info["name"] == "Test NVR"
        assert info["model"] == "UDR"
        assert info["firmware_version"] == "4.0.10"
        assert info["uptime_seconds"] == 48 * 3600
        assert info["is_updating"] is False
        assert info["camera_count"] == 0
        assert "storage" in info

    @pytest.mark.asyncio
    async def test_storage_info(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        mgr = SystemManager(mock_cm)
        info = await mgr.get_system_info()

        storage = info["storage"]
        assert storage["utilization_pct"] == 50.0
        assert storage["recording_space_total_bytes"] == 1_000_000_000
        assert storage["recording_space_used_bytes"] == 500_000_000

    @pytest.mark.asyncio
    async def test_device_counts(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        bs = _make_bootstrap(
            cameras={"c1": _make_camera()},
            viewers={"v1": _make_viewer()},
        )
        cm = MagicMock()
        cm.client.bootstrap = bs

        mgr = SystemManager(cm)
        info = await mgr.get_system_info()
        assert info["camera_count"] == 1
        assert info["viewer_count"] == 1

    @pytest.mark.asyncio
    async def test_none_uptime(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        nvr = _make_nvr(uptime=None, up_since=None)
        cm = MagicMock()
        cm.client.bootstrap = _make_bootstrap(nvr=nvr)

        mgr = SystemManager(cm)
        info = await mgr.get_system_info()
        assert info["uptime_seconds"] is None
        assert info["up_since"] is None

    @pytest.mark.asyncio
    async def test_missing_hardware_platform(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        nvr = _make_nvr()
        del nvr.hardware_platform
        cm = MagicMock()
        cm.client.bootstrap = _make_bootstrap(nvr=nvr)

        mgr = SystemManager(cm)
        info = await mgr.get_system_info()
        assert info["hardware_platform"] is None


class TestSystemManagerGetHealth:
    @pytest.mark.asyncio
    async def test_health_fields(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        mgr = SystemManager(mock_cm)
        health = await mgr.get_health()

        assert health["cpu"]["average_load"] == 0.42
        assert health["cpu"]["temperature_c"] == 55.0
        assert health["memory"] == {
            "available_bytes": 2_048_000_000,
            "free_bytes": 1_024_000_000,
            "total_bytes": 4_096_000_000,
        }
        assert health["storage"]["size_bytes"] == 1_000_000_000
        assert health["is_updating"] is False


class TestSystemManagerListViewers:
    @pytest.mark.asyncio
    async def test_empty_viewers(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        mgr = SystemManager(mock_cm)
        viewers = await mgr.list_viewers()
        assert viewers == []

    @pytest.mark.asyncio
    async def test_with_viewer(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        viewer = _make_viewer()
        bs = _make_bootstrap(viewers={"v1": viewer})
        cm = MagicMock()
        cm.client.bootstrap = bs

        mgr = SystemManager(cm)
        viewers = await mgr.list_viewers()
        assert len(viewers) == 1
        assert viewers[0]["id"] == "viewer-001"
        assert viewers[0]["name"] == "Office Viewer"
        assert viewers[0]["is_connected"] is True


class TestSystemManagerUpdateViewer:
    @pytest.mark.asyncio
    async def test_missing_api_key_fails_before_public_get_call(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock(
            side_effect=ValueError(
                "Cannot update viewer: UniFi Protect public Integration API access requires an API key."
            )
        )
        cm.client.get_viewer_public = AsyncMock()
        mgr = SystemManager(cm)

        with pytest.raises(ValueError, match="requires an API key"):
            await mgr.update_viewer("viewer-001", {"name": "Lobby Viewer"})

        cm.require_public_api_key.assert_called_once_with("update viewer")
        cm.client.get_viewer_public.assert_not_called()

    @pytest.mark.asyncio
    async def test_preview_returns_current_and_proposed_name_and_liveview(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.get_viewer_public = AsyncMock(
            return_value=_make_public_viewer(name="Office Viewer", liveview_id="lv-001")
        )
        cm.client.get_liveview_public = AsyncMock(return_value=_make_public_liveview(id="lv-002"))
        mgr = SystemManager(cm)

        result = await mgr.update_viewer(
            "viewer-001",
            {"name": "Lobby Viewer", "liveview_id": "lv-002"},
        )

        assert result["viewer_id"] == "viewer-001"
        assert result["viewer_name"] == "Office Viewer"
        assert result["current_state"] == {"name": "Office Viewer", "liveview_id": "lv-001"}
        assert result["proposed_changes"] == {"name": "Lobby Viewer", "liveview_id": "lv-002"}
        cm.require_public_api_key.assert_called_once_with("update viewer")
        cm.client.get_viewer_public.assert_awaited_once_with("viewer-001")
        cm.client.get_liveview_public.assert_awaited_once_with("lv-002")

    @pytest.mark.asyncio
    async def test_preview_name_only_leaves_liveview_unchanged(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.get_viewer_public = AsyncMock(
            return_value=_make_public_viewer(name="Office Viewer", liveview_id="lv-001")
        )
        cm.client.get_liveview_public = AsyncMock()
        mgr = SystemManager(cm)

        result = await mgr.update_viewer("viewer-001", {"name": "Lobby Viewer"})

        assert result["current_state"] == {"name": "Office Viewer"}
        assert result["proposed_changes"] == {"name": "Lobby Viewer"}
        cm.client.get_liveview_public.assert_not_called()

    @pytest.mark.asyncio
    async def test_confirm_validates_liveview_and_passes_public_liveview_kwarg(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.get_viewer_public = AsyncMock(
            return_value=_make_public_viewer(name="Office Viewer", liveview_id="lv-001")
        )
        cm.client.get_liveview_public = AsyncMock(return_value=_make_public_liveview(id="lv-002"))
        cm.client.update_viewer_public = AsyncMock(
            return_value=_make_public_viewer(name="Office Viewer", liveview_id="lv-002")
        )
        mgr = SystemManager(cm)

        result = await mgr.apply_viewer_update("viewer-001", {"liveview_id": "lv-002"})

        assert result["viewer_id"] == "viewer-001"
        assert result["viewer_name"] == "Office Viewer"
        assert result["applied"] == {"liveview_id": "lv-002"}
        assert result["updated_state"] == {"liveview_id": "lv-002"}
        cm.client.get_viewer_public.assert_awaited_once_with("viewer-001")
        cm.client.get_liveview_public.assert_awaited_once_with("lv-002")
        cm.client.update_viewer_public.assert_awaited_once_with("viewer-001", liveview="lv-002")

    @pytest.mark.asyncio
    async def test_confirm_clear_liveview_passes_null_public_liveview_kwarg(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.get_viewer_public = AsyncMock(
            return_value=_make_public_viewer(name="Office Viewer", liveview_id="lv-001")
        )
        cm.client.get_liveview_public = AsyncMock()
        cm.client.update_viewer_public = AsyncMock(
            return_value=_make_public_viewer(name="Office Viewer", liveview_id=None)
        )
        mgr = SystemManager(cm)

        result = await mgr.apply_viewer_update("viewer-001", {"clear_liveview": True})

        assert result["applied"] == {"liveview_id": None}
        assert result["updated_state"] == {"liveview_id": None}
        cm.client.get_liveview_public.assert_not_called()
        cm.client.update_viewer_public.assert_awaited_once_with("viewer-001", liveview=None)

    @pytest.mark.asyncio
    async def test_empty_settings_fail_cleanly(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        mgr = SystemManager(cm)

        with pytest.raises(ValueError, match="No viewer settings provided"):
            await mgr.update_viewer("viewer-001", {})

        cm.require_public_api_key.assert_not_called()

    @pytest.mark.asyncio
    async def test_conflicting_liveview_args_fail_cleanly(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        mgr = SystemManager(cm)

        with pytest.raises(ValueError, match="liveview_id and clear_liveview=True cannot be used together"):
            await mgr.update_viewer("viewer-001", {"liveview_id": "lv-002", "clear_liveview": True})

        cm.require_public_api_key.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_liveview_maps_to_not_found(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.get_viewer_public = AsyncMock(return_value=_make_public_viewer())
        cm.client.get_liveview_public = AsyncMock(
            side_effect=BadRequest("Request failed: /v1/liveviews/missing - Status: 404 - Reason: Not Found")
        )
        mgr = SystemManager(cm)

        with pytest.raises(UniFiNotFoundError) as exc_info:
            await mgr.update_viewer("viewer-001", {"liveview_id": "missing"})

        assert "missing" in str(exc_info.value)


class TestSystemManagerGetFirmwareStatus:
    @pytest.mark.asyncio
    async def test_no_devices(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        mgr = SystemManager(mock_cm)
        status = await mgr.get_firmware_status()

        assert status["nvr"]["id"] == "nvr-001"
        assert status["total_devices"] == 0
        assert status["devices_with_updates"] == 0

    @pytest.mark.asyncio
    async def test_device_with_update(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cam = _make_camera(
            firmware_version="4.69.50",
            latest_firmware_version="4.69.55",
        )
        bs = _make_bootstrap(cameras={"c1": cam})
        cm = MagicMock()
        cm.client.bootstrap = bs
        _mock_unifi_os(cm)

        mgr = SystemManager(cm)
        status = await mgr.get_firmware_status()

        assert status["total_devices"] == 1
        assert status["devices_with_updates"] == 1
        assert status["devices"][0]["update_available"] is True
        assert status["devices"][0]["current_firmware"] == "4.69.50"
        assert status["devices"][0]["latest_firmware"] == "4.69.55"

    @pytest.mark.asyncio
    async def test_device_up_to_date(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cam = _make_camera()  # same version for current and latest
        bs = _make_bootstrap(cameras={"c1": cam})
        cm = MagicMock()
        cm.client.bootstrap = bs
        _mock_unifi_os(cm)

        mgr = SystemManager(cm)
        status = await mgr.get_firmware_status()
        assert status["devices_with_updates"] == 0
        assert status["devices"][0]["update_available"] is False

    @pytest.mark.asyncio
    async def test_missing_optional_device_collection(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        cam = _make_camera()
        bs = _make_bootstrap(cameras={"c1": cam})
        del bs.doorlocks
        cm = MagicMock()
        cm.client.bootstrap = bs
        _mock_unifi_os(cm)

        mgr = SystemManager(cm)
        status = await mgr.get_firmware_status()

        assert status["total_devices"] == 1
        assert status["devices"][0]["type"] == "camera"

    @pytest.mark.asyncio
    async def test_nvr_reports_protect_update_offered_by_unifi_os(self):
        from unifi_core.protect.managers.system_manager import SystemManager

        # The bootstrap flag says "not updatable" while UniFi OS offers a newer Protect.
        cm = MagicMock()
        cm.client.bootstrap = _make_bootstrap(nvr=_make_nvr(firmware_version="4.0.10", version="5.1.2"))
        _mock_unifi_os(cm, apps=_unifi_os_apps(protect_version="5.1.2", update_available="5.1.3"))

        status = await SystemManager(cm).get_firmware_status()

        nvr = status["nvr"]
        assert nvr["latest_version"] == "5.1.3"
        assert nvr["protect_update_available"] is True
        assert nvr["latest_firmware"] == "4.0.10"
        assert nvr["os_update_available"] is False
        assert nvr["update_available"] is True
        assert "update_check_error" not in nvr
        assert nvr["is_protect_updatable"] is False

    @pytest.mark.asyncio
    async def test_nvr_up_to_date(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["latest_version"] == "4.0.10"
        assert nvr["protect_update_available"] is False
        assert nvr["latest_firmware"] == "4.0.10"
        assert nvr["os_update_available"] is False
        assert nvr["update_available"] is False
        assert "update_check_error" not in nvr

    @pytest.mark.asyncio
    async def test_nvr_reports_unifi_os_firmware_update(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, firmware=_unifi_os_firmware(4, 1, 2))

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["latest_firmware"] == "4.1.2"
        assert nvr["os_update_available"] is True
        assert nvr["protect_update_available"] is False
        assert nvr["update_available"] is True

    @pytest.mark.asyncio
    async def test_older_offered_firmware_is_not_an_update(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, firmware=_unifi_os_firmware(3, 9, 0))

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["latest_firmware"] == "3.9.0"
        assert nvr["os_update_available"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error, reason",
        [
            (NotAuthorized("Request failed: https://192.0.2.1/api/apps - Status: 403"), "refused"),
            (PublicOnlyModeError("API key only"), "username and password"),
            (NvrError("Request failed: https://192.0.2.1/api/apps - Status: 500"), "failed"),
            (TimeoutError(), "failed"),
        ],
    )
    async def test_unreadable_app_updates_are_unknown_not_false(self, mock_cm, error, reason):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, apps=error)

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["latest_version"] is None
        assert nvr["protect_update_available"] is None
        assert nvr["update_available"] is None
        assert nvr["os_update_available"] is False
        assert reason in nvr["update_check_error"]
        assert "192.0.2.1" not in nvr["update_check_error"]

    @pytest.mark.asyncio
    async def test_unreadable_firmware_is_unknown(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, firmware=NvrError("Request failed - Status: 404"))

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["latest_firmware"] is None
        assert nvr["os_update_available"] is None
        assert nvr["protect_update_available"] is False
        assert nvr["update_available"] is None
        assert "firmware" in nvr["update_check_error"]

    @pytest.mark.asyncio
    async def test_one_known_update_is_enough(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(
            mock_cm,
            apps=_unifi_os_apps(update_available="4.0.11"),
            firmware=NvrError("Request failed - Status: 404"),
        )

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["protect_update_available"] is True
        assert nvr["os_update_available"] is None
        assert nvr["update_available"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "apps",
        [
            {"controllers": [{"name": "access", "version": "4.0.0"}]},
            {"unexpected": True},
            [],
        ],
    )
    async def test_app_list_without_protect_is_unknown(self, mock_cm, apps):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, apps=apps)

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["protect_update_available"] is None
        assert nvr["latest_version"] is None
        assert "Protect" in nvr["update_check_error"]

    @pytest.mark.asyncio
    async def test_unparseable_firmware_is_unknown(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, firmware={"channel": "release"})

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["latest_firmware"] is None
        assert nvr["os_update_available"] is None
        assert "firmware" in nvr["update_check_error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("firmware_version", ["4.0.10-beta", "4.0", None])
    async def test_unparseable_installed_firmware_is_unknown(self, firmware_version):
        from unifi_core.protect.managers.system_manager import SystemManager

        cm = MagicMock()
        cm.client.bootstrap = _make_bootstrap(nvr=_make_nvr(firmware_version=firmware_version))
        _mock_unifi_os(cm)

        nvr = (await SystemManager(cm).get_firmware_status())["nvr"]

        assert nvr["latest_firmware"] is None
        assert nvr["os_update_available"] is None
        assert nvr["update_available"] is None
        assert "firmware" in nvr["update_check_error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "controllers",
        [
            [{"name": "protect", "isInstalled": False, "version": "", "updateAvailable": None}],
            [{"name": "protect", "updateAvailable": "4.0.11"}],
        ],
    )
    async def test_protect_entry_without_version_is_unknown(self, mock_cm, controllers):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, apps={"controllers": controllers})

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["protect_update_available"] is None
        assert nvr["latest_version"] is None
        assert "Protect" in nvr["update_check_error"]

    @pytest.mark.asyncio
    async def test_non_object_controller_entries_are_skipped(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        controllers = [None, "protect", {"name": "protect", "version": "4.0.10", "updateAvailable": "4.0.11"}]
        _mock_unifi_os(mock_cm, apps={"controllers": controllers})

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["protect_update_available"] is True
        assert nvr["latest_version"] == "4.0.11"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("firmware", [[], "v4.0.10", None])
    async def test_non_object_firmware_body_is_unknown(self, mock_cm, firmware):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm)
        if firmware is None:
            mock_cm.client.api_request.side_effect = None
            mock_cm.client.api_request.return_value = None
        else:
            _mock_unifi_os(mock_cm, firmware=firmware)

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["os_update_available"] is None
        assert "firmware" in nvr["update_check_error"]

    @pytest.mark.asyncio
    async def test_firmware_read_timeout_is_unknown(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, firmware=TimeoutError())

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["os_update_available"] is None
        assert nvr["protect_update_available"] is False
        assert nvr["update_check_error"] == "UniFi OS firmware update unknown: the UniFi OS request failed"

    @pytest.mark.asyncio
    async def test_both_reads_failing_reports_both(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, apps=NotAuthorized("403"), firmware=NvrError("500"))

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["update_available"] is None
        assert nvr["protect_update_available"] is None
        assert nvr["os_update_available"] is None
        assert nvr["update_check_error"] == (
            "Protect app update unknown: UniFi OS refused the request for the configured account; "
            "UniFi OS firmware update unknown: the UniFi OS request failed"
        )

    @pytest.mark.asyncio
    async def test_os_update_with_unknown_app_update_is_an_update(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, apps=NvrError("500"), firmware=_unifi_os_firmware(4, 0, 11))

        nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["protect_update_available"] is None
        assert nvr["os_update_available"] is True
        assert nvr["update_available"] is True

    @pytest.mark.asyncio
    async def test_unanswered_unifi_os_reads_time_out_as_unknown(self, mock_cm):
        from unifi_core.protect.managers import system_manager
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, apps=_HANG, firmware=_HANG)

        with patch.object(system_manager, "_UNIFI_OS_TIMEOUT_S", 0.05):
            status = await asyncio.wait_for(SystemManager(mock_cm).get_firmware_status(), timeout=2)

        nvr = status["nvr"]
        assert nvr["update_available"] is None
        assert nvr["update_check_error"] == (
            "Protect app update unknown: the UniFi OS request failed; "
            "UniFi OS firmware update unknown: the UniFi OS request failed"
        )

    @pytest.mark.asyncio
    async def test_unifi_os_errors_log_only_the_exception_class(self, mock_cm, caplog):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(
            mock_cm,
            apps=NotAuthorized("Request failed: https://192.0.2.1/api/apps - Status: 403"),
            firmware=NvrError("Request failed: https://192.0.2.1/api/firmware/update - Status: 500"),
        )

        await SystemManager(mock_cm).get_firmware_status()

        assert "NotAuthorized" in caplog.text
        assert "NvrError" in caplog.text
        assert "192.0.2.1" not in caplog.text

    @pytest.mark.asyncio
    async def test_connection_reset_is_unknown(self, mock_cm):
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm, apps=ConnectionResetError("reset"))

        status = await SystemManager(mock_cm).get_firmware_status()

        assert status["nvr"]["protect_update_available"] is None
        assert status["nvr"]["update_check_error"] == "Protect app update unknown: the UniFi OS request failed"

    @pytest.mark.asyncio
    async def test_unifi_os_reads_run_concurrently(self, mock_cm):
        from unifi_core.protect.managers import system_manager
        from unifi_core.protect.managers.system_manager import SystemManager

        _mock_unifi_os(mock_cm)
        answer = mock_cm.client.api_request.side_effect
        both_started = asyncio.Barrier(2)

        async def api_request(url, **kwargs):
            await both_started.wait()  # each read answers only once the other has started
            return await answer(url, **kwargs)

        mock_cm.client.api_request.side_effect = api_request

        with patch.object(system_manager, "_UNIFI_OS_TIMEOUT_S", 0.5):
            nvr = (await SystemManager(mock_cm).get_firmware_status())["nvr"]

        assert nvr["update_available"] is False
        assert "update_check_error" not in nvr


# ===========================================================================
# System tools tests
# ===========================================================================


@pytest.fixture
def mock_system_manager():
    """Patch system_manager in the tools module."""
    mgr = MagicMock()
    with patch("unifi_protect_mcp.tools.system.system_manager", mgr):
        yield mgr


class TestProtectGetSystemInfoTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_get_system_info

        mock_system_manager.get_system_info = AsyncMock(return_value={"id": "nvr-001", "name": "Test"})
        result = await protect_get_system_info()
        assert result["success"] is True
        assert result["data"]["id"] == "nvr-001"

    @pytest.mark.asyncio
    async def test_error(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_get_system_info

        mock_system_manager.get_system_info = AsyncMock(side_effect=RuntimeError("boom"))
        result = await protect_get_system_info()
        assert result["success"] is False
        assert "boom" in result["error"]


class TestProtectGetHealthTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_get_health

        mock_system_manager.get_health = AsyncMock(
            return_value={"memory": {"total_bytes": 8_358_936_576, "free_bytes": 0, "available_bytes": None}}
        )
        result = await protect_get_health()
        assert result["success"] is True
        assert result["data"]["memory"] == {"total_bytes": 8_358_936_576, "free_bytes": 0, "available_bytes": None}

    @pytest.mark.asyncio
    async def test_error(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_get_health

        mock_system_manager.get_health = AsyncMock(side_effect=RuntimeError("fail"))
        result = await protect_get_health()
        assert result["success"] is False


class TestProtectListViewersTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_list_viewers

        mock_system_manager.list_viewers = AsyncMock(return_value=[{"id": "v1"}])
        result = await protect_list_viewers()
        assert result["success"] is True
        assert result["data"]["count"] == 1

    @pytest.mark.asyncio
    async def test_error(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_list_viewers

        mock_system_manager.list_viewers = AsyncMock(side_effect=RuntimeError("x"))
        result = await protect_list_viewers()
        assert result["success"] is False


class TestProtectUpdateViewerTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_update_viewer

        mock_system_manager.update_viewer = AsyncMock(
            return_value={
                "viewer_id": "viewer-001",
                "viewer_name": "Office Viewer",
                "current_state": {"name": "Office Viewer", "liveview_id": "lv-001"},
                "proposed_changes": {"name": "Lobby Viewer", "liveview_id": "lv-002"},
            }
        )

        result = await protect_update_viewer(
            "viewer-001",
            {"name": "Lobby Viewer", "liveview_id": "lv-002"},
            confirm=False,
        )

        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["resource_type"] == "viewer_settings"
        assert result["preview"]["current"]["liveview_id"] == "lv-001"
        assert result["preview"]["proposed"]["liveview_id"] == "lv-002"
        mock_system_manager.update_viewer.assert_awaited_once_with(
            "viewer-001",
            {"name": "Lobby Viewer", "liveview_id": "lv-002"},
        )

    @pytest.mark.asyncio
    async def test_confirm(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_update_viewer

        mock_system_manager.apply_viewer_update = AsyncMock(
            return_value={
                "viewer_id": "viewer-001",
                "viewer_name": "Office Viewer",
                "applied": {"liveview_id": None},
                "updated_state": {"liveview_id": None},
            }
        )

        result = await protect_update_viewer("viewer-001", {"clear_liveview": True}, confirm=True)

        assert result["success"] is True
        assert result["data"]["applied"] == {"liveview_id": None}
        mock_system_manager.apply_viewer_update.assert_awaited_once_with(
            "viewer-001",
            {"clear_liveview": True},
        )

    @pytest.mark.asyncio
    async def test_validation_error(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_update_viewer

        mock_system_manager.update_viewer = AsyncMock(
            side_effect=ValueError("liveview_id and clear_liveview=True cannot be used together")
        )

        result = await protect_update_viewer(
            "viewer-001",
            {"liveview_id": "lv-002", "clear_liveview": True},
            confirm=False,
        )

        assert result["success"] is False
        assert "liveview_id and clear_liveview=True cannot be used together" in result["error"]

    @pytest.mark.asyncio
    async def test_manager_exception_maps_to_operation_error(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_update_viewer

        mock_system_manager.update_viewer = AsyncMock(side_effect=RuntimeError("network down"))

        result = await protect_update_viewer("viewer-001", {"name": "Lobby Viewer"}, confirm=False)

        assert result["success"] is False
        assert result["error"] == "Failed to update viewer: network down"


class TestProtectGetFirmwareStatusTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_get_firmware_status

        mock_system_manager.get_firmware_status = AsyncMock(return_value={"total_devices": 3})
        result = await protect_get_firmware_status()
        assert result["success"] is True
        assert result["data"]["total_devices"] == 3

    @pytest.mark.asyncio
    async def test_error(self, mock_system_manager):
        from unifi_protect_mcp.tools.system import protect_get_firmware_status

        mock_system_manager.get_firmware_status = AsyncMock(side_effect=RuntimeError("err"))
        result = await protect_get_firmware_status()
        assert result["success"] is False
