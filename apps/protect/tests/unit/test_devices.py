"""Tests for device managers (Light, Sensor, Chime) and device tools."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from uiprotect.exceptions import BadRequest

from unifi_core.exceptions import UniFiNotFoundError

# ---------------------------------------------------------------------------
# Mock factory: Light
# ---------------------------------------------------------------------------


def _make_light(**overrides):
    """Build a mock Light object."""
    light = MagicMock()
    light.id = overrides.get("id", "light-001")
    light.name = overrides.get("name", "Front Flood")
    # Async methods
    light.set_light_public = AsyncMock()
    light.set_led_level_public = AsyncMock()
    light.set_sensitivity_public = AsyncMock()
    light.set_duration_public = AsyncMock()
    light.set_status_light = AsyncMock()
    light.set_name = AsyncMock()

    return light


# ---------------------------------------------------------------------------
# Mock factory: Sensor
# ---------------------------------------------------------------------------


def _make_sensor() -> dict:
    """A sensor as the console's JSON holds it."""
    return {
        "id": "sensor-001",
        "name": "Front Door Sensor",
        "type": "UP Sensor",
        "state": "CONNECTED",
        "isConnected": True,
        "batteryStatus": {"percentage": 95, "isLow": False},
        "stats": {"temperature": {"value": 22.5, "status": "safe"}},
    }


class _FakePublicSetting:
    def __init__(self, **values):
        self._values = values

    def model_dump(self, **_kwargs):
        return dict(self._values)


def _make_public_sensor(**overrides):
    """Build a mock public API Sensor object."""
    return SimpleNamespace(
        id=overrides.get("id", "sensor-001"),
        name=overrides.get("name", "Front Door Sensor"),
        light_settings=overrides.get("light_settings", _FakePublicSetting(is_enabled=True, low_threshold=10)),
        humidity_settings=overrides.get("humidity_settings", None),
        temperature_settings=overrides.get("temperature_settings", None),
        motion_settings=overrides.get("motion_settings", _FakePublicSetting(is_enabled=True, sensitivity=50)),
        glass_break_settings=overrides.get("glass_break_settings", None),
        alarm_settings=overrides.get("alarm_settings", _FakePublicSetting(is_enabled=True)),
        schedule_mode=overrides.get("schedule_mode", "ALWAYS"),
        arm_profile_ids=overrides.get("arm_profile_ids", ["profile-1"]),
        has_custom_sensitivity_when_armed=overrides.get("has_custom_sensitivity_when_armed", False),
    )


def _make_public_ring_setting(**overrides):
    """Build a mock public API chime ring setting object."""
    return SimpleNamespace(
        camera_id=overrides.get("camera_id", "cam-001"),
        volume=overrides.get("volume", 80),
        repeat_times=overrides.get("repeat_times", 1),
        ringtone_id=overrides.get("ringtone_id", None),
    )


def _make_public_chime(**overrides):
    """Build a mock public API Chime object."""
    return SimpleNamespace(
        id=overrides.get("id", "chime-001"),
        name=overrides.get("name", "Front Door Chime"),
        camera_ids=overrides.get("camera_ids", ["cam-001", "cam-002"]),
        ring_settings=overrides.get(
            "ring_settings",
            [
                _make_public_ring_setting(camera_id="cam-001", volume=80, repeat_times=1, ringtone_id="tone-1"),
                _make_public_ring_setting(camera_id="cam-002", volume=70, repeat_times=2),
            ],
        ),
    )


# ---------------------------------------------------------------------------
# Mock factory: Chime
# ---------------------------------------------------------------------------


def _make_chime(**overrides):
    """Build a mock Chime object."""
    chime = MagicMock()
    chime.id = overrides.get("id", "chime-001")
    chime.name = overrides.get("name", "Front Door Chime")
    chime.volume = overrides.get("volume", 80)
    chime.repeat_times = overrides.get("repeat_times", 1)

    # Async methods
    chime.play = AsyncMock()
    chime.play_buzzer = AsyncMock()
    chime.set_volume = AsyncMock()
    chime.set_repeat_times = AsyncMock()
    chime.set_name = AsyncMock()

    return chime


# ---------------------------------------------------------------------------
# Bootstrap and CM fixtures
# ---------------------------------------------------------------------------


def _make_bootstrap(lights=None, chimes=None):
    bs = MagicMock()
    bs.lights = lights or {}
    bs.chimes = chimes or {}
    return bs


@pytest.fixture
def mock_cm_lights():
    cm = MagicMock()
    cm.validate_public_id_portability = AsyncMock()
    light = _make_light()
    cm.client.bootstrap = _make_bootstrap(lights={"light-001": light})
    return cm


@pytest.fixture
def mock_cm_chimes():
    cm = MagicMock()
    chime = _make_chime()
    cm.client.bootstrap = _make_bootstrap(chimes={"chime-001": chime})
    cm.client.api_request = AsyncMock(return_value={"id": "chime-001", "name": "Front Door Chime", "volume": 80})
    return cm


# ===========================================================================
# LightManager tests
# ===========================================================================


class TestLightManagerUpdateLight:
    @pytest.mark.asyncio
    async def test_not_found(self, mock_cm_lights):
        from unifi_core.protect.managers.light_manager import LightManager

        mgr = LightManager(mock_cm_lights)
        with pytest.raises(UniFiNotFoundError):
            await mgr.update_light("bad-id", {"light_on": True})


class TestLightManagerApply:
    @pytest.mark.parametrize(
        ("field", "value", "applied", "setter", "controller_value"),
        [
            ("light_on", True, "light_on=True", "set_light_public", True),
            ("led_level", 3, "led_level=3", "set_led_level_public", 3),
            (
                "duration_seconds",
                60,
                "duration_seconds=60",
                "set_duration_public",
                timedelta(seconds=60),
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_apply_settings(self, mock_cm_lights, field, value, applied, setter, controller_value):
        from unifi_core.protect.managers.light_manager import LightManager

        mgr = LightManager(mock_cm_lights)
        light = mock_cm_lights.client.bootstrap.lights["light-001"]
        result = await mgr.apply_light_settings("light-001", {field: value})
        assert applied in result["applied"]
        getattr(light, setter).assert_awaited_once_with(controller_value)

    @pytest.mark.asyncio
    async def test_apply_error(self, mock_cm_lights):
        from unifi_core.protect.managers.light_manager import LightManager

        light = mock_cm_lights.client.bootstrap.lights["light-001"]
        light.set_light_public = AsyncMock(side_effect=RuntimeError("API error"))
        mgr = LightManager(mock_cm_lights)
        result = await mgr.apply_light_settings("light-001", {"light_on": True})
        assert "errors" in result
        assert any("API error" in e for e in result["errors"])


# ===========================================================================
# SensorManager tests
# ===========================================================================


class TestSensorManagerUpdateSettings:
    @pytest.mark.asyncio
    async def test_missing_api_key_fails_before_public_update_call(self):
        from unifi_core.protect.managers.sensor_manager import SensorManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock(
            side_effect=ValueError(
                "Cannot update sensor settings: UniFi Protect public Integration API access requires an API key."
            )
        )
        cm.client.update_sensor_public = AsyncMock()
        mgr = SensorManager(cm)

        with pytest.raises(ValueError, match="requires an API key"):
            await mgr.apply_sensor_settings("sensor-001", {"name": "Front Door"})

        cm.require_public_api_key.assert_called_once_with("update sensor settings")
        cm.client.update_sensor_public.assert_not_called()

    @pytest.mark.asyncio
    async def test_preview_missing_api_key_fails_before_public_get_call(self):
        from unifi_core.protect.managers.sensor_manager import SensorManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock(
            side_effect=ValueError(
                "Cannot update sensor settings: UniFi Protect public Integration API access requires an API key."
            )
        )
        cm.client.get_sensor_public = AsyncMock()
        mgr = SensorManager(cm)

        with pytest.raises(ValueError, match="requires an API key"):
            await mgr.update_sensor_settings("sensor-001", {"name": "Front Door"})

        cm.require_public_api_key.assert_called_once_with("update sensor settings")
        cm.client.get_sensor_public.assert_not_called()

    @pytest.mark.asyncio
    async def test_preview_fetches_current_public_sensor_state(self):
        from unifi_core.protect.managers.sensor_manager import SensorManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.get_sensor_public = AsyncMock(
            return_value=_make_public_sensor(
                name="Front Door",
                motion_settings=_FakePublicSetting(is_enabled=True, sensitivity=50),
                schedule_mode="ALWAYS",
            )
        )
        mgr = SensorManager(cm)

        result = await mgr.update_sensor_settings(
            "sensor-001",
            {
                "motion_settings": {"isEnabled": True, "sensitivity": 80},
                "schedule_mode": "when_armed",
            },
        )

        assert result["sensor_id"] == "sensor-001"
        assert result["sensor_name"] == "Front Door"
        assert result["current_state"]["motion_settings"] == {"is_enabled": True, "sensitivity": 50}
        assert result["current_state"]["schedule_mode"] == "ALWAYS"
        assert result["proposed_changes"]["motion_settings"] == {"is_enabled": True, "sensitivity": 80}
        assert result["proposed_changes"]["schedule_mode"] == "when_armed"
        cm.require_public_api_key.assert_called_once_with("update sensor settings")
        cm.client.get_sensor_public.assert_awaited_once_with("sensor-001")

    @pytest.mark.asyncio
    async def test_confirm_calls_public_sensor_update(self):
        from unifi_core.protect.managers.sensor_manager import SensorManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.update_sensor_public = AsyncMock(
            return_value=_make_public_sensor(
                name="Garage Door",
                motion_settings=_FakePublicSetting(is_enabled=True, sensitivity=80),
                schedule_mode="NEVER",
            )
        )
        mgr = SensorManager(cm)

        result = await mgr.apply_sensor_settings(
            "sensor-001",
            {
                "motion_settings": {"isEnabled": True, "sensitivity": 80},
                "schedule_mode": "when_armed",
            },
        )

        assert result["sensor_id"] == "sensor-001"
        assert result["sensor_name"] == "Garage Door"
        assert result["applied"] == {
            "motion_settings": {"is_enabled": True, "sensitivity": 80},
            "schedule_mode": "when_armed",
        }
        assert result["updated_state"]["motion_settings"] == {"is_enabled": True, "sensitivity": 80}
        cm.client.update_sensor_public.assert_awaited_once_with(
            "sensor-001",
            motion_settings={"isEnabled": True, "sensitivity": 80},
            schedule_mode="when_armed",
        )

    @pytest.mark.asyncio
    async def test_public_not_found_maps_to_unifi_not_found(self):
        from unifi_core.protect.managers.sensor_manager import SensorManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.get_sensor_public = AsyncMock(
            side_effect=BadRequest("Request failed: /v1/sensors/missing - Status: 404 - Reason: Not Found")
        )
        mgr = SensorManager(cm)

        with pytest.raises(UniFiNotFoundError) as exc_info:
            await mgr.update_sensor_settings("missing", {"name": "Garage"})

        assert "missing" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_public_api_exceptions_map_to_actionable_value_error(self):
        from unifi_core.protect.managers.sensor_manager import SensorManager

        cm = MagicMock()
        cm.tls_env_prefix = "PROTECT"
        cm.require_public_api_key = MagicMock()
        cm.client.update_sensor_public = AsyncMock(side_effect=BadRequest("invalid public API payload"))
        mgr = SensorManager(cm)

        with pytest.raises(ValueError) as exc_info:
            await mgr.apply_sensor_settings("sensor-001", {"name": "Garage"})

        message = str(exc_info.value)
        assert "Failed to update sensor settings for sensor sensor-001" in message
        assert "protect_list_sensors" in message
        assert "UNIFI_PROTECT_API_KEY" in message


# ===========================================================================
# ChimeManager tests
# ===========================================================================


class TestChimeManagerUpdateChime:
    @pytest.mark.asyncio
    async def test_not_found(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        mgr = ChimeManager(mock_cm_chimes)
        with pytest.raises(UniFiNotFoundError):
            await mgr.update_chime("bad-id", {"volume": 50})

    @pytest.mark.asyncio
    async def test_global_preview_does_not_require_public_api_key(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        mock_cm_chimes.require_public_api_key = MagicMock(side_effect=AssertionError("public API not expected"))
        mock_cm_chimes.client.get_chime_public = AsyncMock()
        mgr = ChimeManager(mock_cm_chimes)

        result = await mgr.update_chime("chime-001", {"volume": 50})

        assert result["current_state"]["volume"] == 80
        mock_cm_chimes.require_public_api_key.assert_not_called()
        mock_cm_chimes.client.get_chime_public.assert_not_called()

    @pytest.mark.asyncio
    async def test_per_camera_preview_missing_api_key_fails_before_public_get_call(self):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock(
            side_effect=ValueError(
                "Cannot update chime ring settings: UniFi Protect public Integration API access requires an API key."
            )
        )
        cm.client.get_chime_public = AsyncMock()
        mgr = ChimeManager(cm)

        with pytest.raises(ValueError, match="requires an API key"):
            await mgr.update_chime("chime-001", {"camera_id": "cam-001", "volume": 50})

        cm.require_public_api_key.assert_called_once_with("update chime ring settings")
        cm.client.get_chime_public.assert_not_called()

    @pytest.mark.asyncio
    async def test_per_camera_preview_rejects_unknown_camera_on_chime(self):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.get_chime_public = AsyncMock(return_value=_make_public_chime(camera_ids=["cam-001"]))
        mgr = ChimeManager(cm)

        with pytest.raises(ValueError) as exc_info:
            await mgr.update_chime("chime-001", {"camera_id": "cam-missing", "volume": 50})

        message = str(exc_info.value)
        assert "Camera cam-missing is not paired with chime chime-001" in message
        assert "protect_list_chimes" in message

    @pytest.mark.asyncio
    async def test_per_camera_preview_includes_current_proposed_and_preserved_settings(self):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.get_chime_public = AsyncMock(return_value=_make_public_chime())
        mgr = ChimeManager(cm)

        result = await mgr.update_chime("chime-001", {"camera_id": "cam-001", "volume": 55})

        assert result["chime_id"] == "chime-001"
        assert result["chime_name"] == "Front Door Chime"
        assert result["current_state"] == {
            "camera_id": "cam-001",
            "volume": 80,
            "repeat_times": 1,
            "ringtone_id": "tone-1",
        }
        assert result["proposed_changes"] == {
            "camera_id": "cam-001",
            "volume": 55,
            "repeat_times": 1,
            "ringtone_id": "tone-1",
        }
        assert result["preserved_ring_settings"] == [{"camera_id": "cam-002", "volume": 70, "repeat_times": 2}]
        cm.client.get_chime_public.assert_awaited_once_with("chime-001")


class TestChimeManagerApply:
    @pytest.mark.asyncio
    async def test_apply_volume(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        mgr = ChimeManager(mock_cm_chimes)
        chime = mock_cm_chimes.client.bootstrap.chimes["chime-001"]
        result = await mgr.apply_chime_settings("chime-001", {"volume": 50})
        assert "volume=50" in result["applied"]
        chime.set_volume.assert_awaited_once_with(50)

    @pytest.mark.asyncio
    async def test_apply_repeat_times(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        mgr = ChimeManager(mock_cm_chimes)
        chime = mock_cm_chimes.client.bootstrap.chimes["chime-001"]
        result = await mgr.apply_chime_settings("chime-001", {"repeat_times": 3})
        assert "repeat_times=3" in result["applied"]
        chime.set_repeat_times.assert_awaited_once_with(3)

    @pytest.mark.asyncio
    async def test_apply_error(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        chime = mock_cm_chimes.client.bootstrap.chimes["chime-001"]
        chime.set_volume = AsyncMock(side_effect=RuntimeError("API error"))
        mgr = ChimeManager(mock_cm_chimes)
        result = await mgr.apply_chime_settings("chime-001", {"volume": 50})
        assert "errors" in result

    @pytest.mark.asyncio
    async def test_global_apply_uses_existing_private_helpers(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        mock_cm_chimes.require_public_api_key = MagicMock(side_effect=AssertionError("public API not expected"))
        mock_cm_chimes.client.update_chime_public = AsyncMock()
        mgr = ChimeManager(mock_cm_chimes)
        chime = mock_cm_chimes.client.bootstrap.chimes["chime-001"]

        result = await mgr.apply_chime_settings("chime-001", {"volume": 50, "repeat_times": 3})

        assert "volume=50" in result["applied"]
        assert "repeat_times=3" in result["applied"]
        chime.set_volume.assert_awaited_once_with(50)
        chime.set_repeat_times.assert_awaited_once_with(3)
        mock_cm_chimes.require_public_api_key.assert_not_called()
        mock_cm_chimes.client.update_chime_public.assert_not_called()

    @pytest.mark.asyncio
    async def test_per_camera_apply_calls_public_update_with_complete_ring_settings(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        cm = MagicMock()
        cm.require_public_api_key = MagicMock()
        cm.client.get_chime_public = AsyncMock(return_value=_make_public_chime())
        cm.client.update_chime_public = AsyncMock(
            return_value=_make_public_chime(
                ring_settings=[
                    _make_public_ring_setting(camera_id="cam-001", volume=55, repeat_times=1, ringtone_id="tone-1"),
                    _make_public_ring_setting(camera_id="cam-002", volume=70, repeat_times=2),
                ]
            )
        )
        mgr = ChimeManager(cm)
        private_chime = mock_cm_chimes.client.bootstrap.chimes["chime-001"]
        cm.client.bootstrap = _make_bootstrap(chimes={"chime-001": private_chime})

        result = await mgr.apply_chime_settings("chime-001", {"camera_id": "cam-001", "volume": 55})

        assert result["chime_id"] == "chime-001"
        assert result["applied"] == {
            "camera_id": "cam-001",
            "volume": 55,
            "repeat_times": 1,
            "ringtone_id": "tone-1",
        }
        assert result["updated_state"] == {
            "camera_id": "cam-001",
            "volume": 55,
            "repeat_times": 1,
            "ringtone_id": "tone-1",
        }
        cm.require_public_api_key.assert_called_once_with("update chime ring settings")
        cm.client.get_chime_public.assert_awaited_once_with("chime-001")
        cm.client.update_chime_public.assert_awaited_once_with(
            "chime-001",
            ring_settings=[
                {"cameraId": "cam-001", "volume": 55, "repeatTimes": 1, "ringtoneId": "tone-1"},
                {"cameraId": "cam-002", "volume": 70, "repeatTimes": 2},
            ],
        )
        private_chime.set_volume.assert_not_called()
        private_chime.set_repeat_times.assert_not_called()


class TestChimeManagerTrigger:
    @pytest.mark.asyncio
    async def test_trigger_default(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        mgr = ChimeManager(mock_cm_chimes)
        chime = mock_cm_chimes.client.bootstrap.chimes["chime-001"]
        result = await mgr.trigger_chime("chime-001")
        assert result["triggered"] is True
        assert result["volume"] == 80
        chime.play.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_trigger_with_overrides(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        mgr = ChimeManager(mock_cm_chimes)
        chime = mock_cm_chimes.client.bootstrap.chimes["chime-001"]
        result = await mgr.trigger_chime("chime-001", volume=50, repeat_times=3)
        assert result["triggered"] is True
        assert result["volume"] == 50
        assert result["repeat_times"] == 3
        chime.play.assert_awaited_once_with(volume=50, repeat_times=3)

    @pytest.mark.asyncio
    async def test_trigger_rejects_invalid_overrides_before_play(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        mgr = ChimeManager(mock_cm_chimes)
        chime = mock_cm_chimes.client.bootstrap.chimes["chime-001"]

        with pytest.raises(ValueError, match="less than or equal to 100"):
            await mgr.trigger_chime("chime-001", volume=101)

        chime.play.assert_not_called()

    @pytest.mark.asyncio
    async def test_trigger_not_found(self, mock_cm_chimes):
        from unifi_core.protect.managers.chime_manager import ChimeManager

        mgr = ChimeManager(mock_cm_chimes)
        with pytest.raises(UniFiNotFoundError):
            await mgr.trigger_chime("bad-id")


# ===========================================================================
# Device tools tests
# ===========================================================================


@pytest.fixture
def mock_light_manager():
    mgr = MagicMock()
    with patch("unifi_protect_mcp.tools.devices.light_manager", mgr):
        yield mgr


@pytest.fixture
def mock_sensor_manager():
    mgr = MagicMock()
    with patch("unifi_protect_mcp.tools.devices.sensor_manager", mgr):
        yield mgr


@pytest.fixture
def mock_chime_manager():
    mgr = MagicMock()
    with patch("unifi_protect_mcp.tools.devices.chime_manager", mgr):
        yield mgr


class TestProtectListLightsTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_light_manager):
        from unifi_protect_mcp.tools.devices import protect_list_lights

        mock_light_manager.list_lights = AsyncMock(return_value=[{"id": "light-001", "name": "Front Flood"}])
        result = await protect_list_lights()
        assert result["success"] is True
        assert result["data"]["count"] == 1

    @pytest.mark.asyncio
    async def test_empty(self, mock_light_manager):
        from unifi_protect_mcp.tools.devices import protect_list_lights

        mock_light_manager.list_lights = AsyncMock(return_value=[])
        result = await protect_list_lights()
        assert result["success"] is True
        assert result["data"]["count"] == 0

    @pytest.mark.asyncio
    async def test_error(self, mock_light_manager):
        from unifi_protect_mcp.tools.devices import protect_list_lights

        mock_light_manager.list_lights = AsyncMock(side_effect=RuntimeError("fail"))
        result = await protect_list_lights()
        assert result["success"] is False


class TestProtectUpdateLightTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_light_manager):
        from unifi_protect_mcp.tools.devices import protect_update_light

        mock_light_manager.update_light = AsyncMock(
            return_value={
                "light_id": "light-001",
                "light_name": "Front Flood",
                "current_state": {"light_on": False},
                "proposed_changes": {"light_on": True},
            }
        )
        result = await protect_update_light("light-001", {"is_light_on": True}, confirm=False)
        assert result["success"] is True
        assert result["requires_confirmation"] is True

    @pytest.mark.asyncio
    async def test_confirm(self, mock_light_manager):
        from unifi_protect_mcp.tools.devices import protect_update_light

        mock_light_manager.update_light = AsyncMock(
            return_value={
                "light_id": "light-001",
                "light_name": "Front Flood",
                "current_state": {"light_on": False},
                "proposed_changes": {"light_on": True},
            }
        )
        mock_light_manager.apply_light_settings = AsyncMock(
            return_value={"light_id": "light-001", "applied": ["light_on=True"]}
        )
        result = await protect_update_light("light-001", {"is_light_on": True}, confirm=True)
        assert result["success"] is True
        assert "applied" in result["data"]

    @pytest.mark.asyncio
    async def test_empty_settings(self, mock_light_manager):
        from unifi_protect_mcp.tools.devices import protect_update_light

        result = await protect_update_light("light-001", {}, confirm=False)
        assert result["success"] is False
        assert "No settings" in result["error"]


class TestProtectListSensorsTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_sensor_manager):
        from unifi_core.protect.managers.sensor_manager import SensorManager
        from unifi_protect_mcp.tools.devices import protect_list_sensors

        summary = SensorManager._format_sensor_summary(
            _make_sensor() | {"motionDetectedAt": 1773662280000, "camera": "cam-001"}
        )
        mock_sensor_manager.list_sensors = AsyncMock(return_value=[summary])
        result = await protect_list_sensors()
        assert result["success"] is True
        assert result["data"]["count"] == 1
        # Every field the manager emits must survive the tool projection.
        assert result["data"]["sensors"][0] == {k: v for k, v in summary.items() if v is not None}

    @pytest.mark.asyncio
    async def test_error(self, mock_sensor_manager):
        from unifi_protect_mcp.tools.devices import protect_list_sensors

        mock_sensor_manager.list_sensors = AsyncMock(side_effect=RuntimeError("fail"))
        result = await protect_list_sensors()
        assert result["success"] is False


class TestProtectUpdateSensorSettingsTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_sensor_manager):
        from unifi_protect_mcp.tools.devices import protect_update_sensor_settings

        mock_sensor_manager.update_sensor_settings = AsyncMock(
            return_value={
                "sensor_id": "sensor-001",
                "sensor_name": "Front Door",
                "current_state": {"motion_settings": {"is_enabled": True, "sensitivity": 50}},
                "proposed_changes": {"motion_settings": {"is_enabled": True, "sensitivity": 80}},
            }
        )

        result = await protect_update_sensor_settings(
            "sensor-001",
            {"motion_settings": {"is_enabled": True, "sensitivity": 80}},
            confirm=False,
        )

        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["resource_type"] == "sensor_settings"
        assert result["preview"]["proposed"]["motion_settings"] == {"is_enabled": True, "sensitivity": 80}
        mock_sensor_manager.update_sensor_settings.assert_awaited_once_with(
            "sensor-001",
            {"motion_settings": {"isEnabled": True, "sensitivity": 80}},
        )

    @pytest.mark.asyncio
    async def test_confirm(self, mock_sensor_manager):
        from unifi_protect_mcp.tools.devices import protect_update_sensor_settings

        mock_sensor_manager.apply_sensor_settings = AsyncMock(
            return_value={
                "sensor_id": "sensor-001",
                "sensor_name": "Front Door",
                "applied": {"name": "Front Door Sensor"},
            }
        )

        result = await protect_update_sensor_settings("sensor-001", {"name": "Front Door Sensor"}, confirm=True)

        assert result["success"] is True
        assert result["data"]["applied"] == {"name": "Front Door Sensor"}
        mock_sensor_manager.apply_sensor_settings.assert_awaited_once_with("sensor-001", {"name": "Front Door Sensor"})

    @pytest.mark.asyncio
    async def test_empty_settings(self, mock_sensor_manager):
        from unifi_protect_mcp.tools.devices import protect_update_sensor_settings

        result = await protect_update_sensor_settings("sensor-001", {}, confirm=False)

        assert result["success"] is False
        assert "No sensor settings provided" in result["error"]
        mock_sensor_manager.update_sensor_settings.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_settings(self, mock_sensor_manager):
        from unifi_protect_mcp.tools.devices import protect_update_sensor_settings

        result = await protect_update_sensor_settings("sensor-001", {"unsupported": True}, confirm=False)

        assert result["success"] is False
        assert "Unsupported sensor setting fields" in result["error"]
        mock_sensor_manager.update_sensor_settings.assert_not_called()

    @pytest.mark.asyncio
    async def test_read_only_settings(self, mock_sensor_manager):
        from unifi_protect_mcp.tools.devices import protect_update_sensor_settings

        result = await protect_update_sensor_settings("sensor-001", {"id": "new-id"}, confirm=False)

        assert result["success"] is False
        assert "read-only sensor fields" in result["error"]
        mock_sensor_manager.update_sensor_settings.assert_not_called()

    @pytest.mark.asyncio
    async def test_invalid_scalar_settings(self, mock_sensor_manager):
        from unifi_protect_mcp.tools.devices import protect_update_sensor_settings

        result = await protect_update_sensor_settings("sensor-001", {"arm_profile_ids": "profile-1"}, confirm=False)

        assert result["success"] is False
        assert "arm_profile_ids" in result["error"]
        mock_sensor_manager.update_sensor_settings.assert_not_called()

    @pytest.mark.asyncio
    async def test_manager_error(self, mock_sensor_manager):
        from unifi_protect_mcp.tools.devices import protect_update_sensor_settings

        mock_sensor_manager.update_sensor_settings = AsyncMock(
            side_effect=ValueError("Cannot update sensor settings: missing API key")
        )

        result = await protect_update_sensor_settings("sensor-001", {"name": "Garage"}, confirm=False)

        assert result["success"] is False
        assert "Cannot update sensor settings" in result["error"]


class TestProtectListChimesTool:
    @pytest.mark.asyncio
    async def test_success(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_list_chimes

        mock_chime_manager.list_chimes = AsyncMock(return_value=[{"id": "chime-001", "name": "Front Door Chime"}])
        result = await protect_list_chimes()
        assert result["success"] is True
        assert result["data"]["count"] == 1

    @pytest.mark.asyncio
    async def test_error(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_list_chimes

        mock_chime_manager.list_chimes = AsyncMock(side_effect=RuntimeError("fail"))
        result = await protect_list_chimes()
        assert result["success"] is False


class TestProtectUpdateChimeTool:
    @pytest.mark.asyncio
    async def test_preview(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_update_chime

        mock_chime_manager.update_chime = AsyncMock(
            return_value={
                "chime_id": "chime-001",
                "chime_name": "Front Door Chime",
                "current_state": {"volume": 80},
                "proposed_changes": {"volume": 50},
            }
        )
        result = await protect_update_chime("chime-001", {"volume": 50}, confirm=False)
        assert result["success"] is True
        assert result["requires_confirmation"] is True

    @pytest.mark.asyncio
    async def test_confirm(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_update_chime

        mock_chime_manager.update_chime = AsyncMock(
            return_value={
                "chime_id": "chime-001",
                "chime_name": "Front Door Chime",
                "current_state": {"volume": 80},
                "proposed_changes": {"volume": 50},
            }
        )
        mock_chime_manager.apply_chime_settings = AsyncMock(
            return_value={"chime_id": "chime-001", "applied": ["volume=50"]}
        )
        result = await protect_update_chime("chime-001", {"volume": 50}, confirm=True)
        assert result["success"] is True
        assert "applied" in result["data"]

    @pytest.mark.asyncio
    async def test_empty_settings(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_update_chime

        result = await protect_update_chime("chime-001", {}, confirm=False)
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_global_update_rejects_mixed_unknown_fields(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_update_chime

        result = await protect_update_chime(
            "chime-001",
            {"volume": 50, "volumee": 60},
            confirm=False,
        )

        assert result["success"] is False
        assert "Unsupported chime setting fields" in result["error"]
        assert "volumee" in result["error"]
        mock_chime_manager.update_chime.assert_not_called()

    @pytest.mark.asyncio
    async def test_per_camera_preview(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_update_chime

        mock_chime_manager.update_chime = AsyncMock(
            return_value={
                "chime_id": "chime-001",
                "chime_name": "Front Door Chime",
                "current_state": {"camera_id": "cam-001", "volume": 80, "repeat_times": 1},
                "proposed_changes": {"camera_id": "cam-001", "volume": 55, "repeat_times": 1},
            }
        )

        result = await protect_update_chime(
            "chime-001",
            {"camera_id": "cam-001", "volume": 55},
            confirm=False,
        )

        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["preview"]["proposed"]["camera_id"] == "cam-001"
        mock_chime_manager.update_chime.assert_awaited_once_with(
            "chime-001",
            {"camera_id": "cam-001", "volume": 55},
        )

    @pytest.mark.asyncio
    async def test_per_camera_confirm(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_update_chime

        mock_chime_manager.update_chime = AsyncMock(
            return_value={
                "chime_id": "chime-001",
                "chime_name": "Front Door Chime",
                "current_state": {"camera_id": "cam-001", "volume": 80, "repeat_times": 1},
                "proposed_changes": {"camera_id": "cam-001", "volume": 55, "repeat_times": 1},
            }
        )
        mock_chime_manager.apply_chime_settings = AsyncMock(
            return_value={
                "chime_id": "chime-001",
                "chime_name": "Front Door Chime",
                "applied": {"camera_id": "cam-001", "volume": 55, "repeat_times": 1},
            }
        )

        result = await protect_update_chime(
            "chime-001",
            {"camera_id": "cam-001", "volume": 55},
            confirm=True,
        )

        assert result["success"] is True
        assert result["data"]["applied"]["camera_id"] == "cam-001"
        mock_chime_manager.apply_chime_settings.assert_awaited_once_with(
            "chime-001",
            {"camera_id": "cam-001", "volume": 55},
        )

    @pytest.mark.asyncio
    async def test_per_camera_rejects_ringtone_id_until_supported(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_update_chime

        result = await protect_update_chime(
            "chime-001",
            {"camera_id": "cam-001", "ringtone_id": "tone-2"},
            confirm=False,
        )

        assert result["success"] is False
        assert "ringtone_id" in result["error"]
        assert "not currently supported" in result["error"]
        mock_chime_manager.update_chime.assert_not_called()


class TestProtectTriggerChimeTool:
    @pytest.mark.asyncio
    async def test_requires_confirmation(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_trigger_chime

        result = await protect_trigger_chime("chime-001")

        assert result["success"] is True
        assert result["requires_confirmation"] is True
        mock_chime_manager.trigger_chime.assert_not_called()

    @pytest.mark.asyncio
    async def test_success(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_trigger_chime

        mock_chime_manager.trigger_chime = AsyncMock(
            return_value={"chime_id": "chime-001", "triggered": True, "volume": 80}
        )
        result = await protect_trigger_chime("chime-001", confirm=True)
        assert result["success"] is True
        assert result["data"]["triggered"] is True

    @pytest.mark.asyncio
    async def test_with_overrides(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_trigger_chime

        mock_chime_manager.trigger_chime = AsyncMock(
            return_value={"chime_id": "chime-001", "triggered": True, "volume": 50, "repeat_times": 3}
        )
        result = await protect_trigger_chime("chime-001", volume=50, repeat_times=3, confirm=True)
        assert result["success"] is True
        assert result["data"]["volume"] == 50

    @pytest.mark.asyncio
    async def test_not_found(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_trigger_chime

        mock_chime_manager.trigger_chime = AsyncMock(side_effect=ValueError("Chime not found: bad-id"))
        result = await protect_trigger_chime("bad-id", confirm=True)
        assert result["success"] is False
        assert "Chime not found" in result["error"]

    @pytest.mark.asyncio
    async def test_error(self, mock_chime_manager):
        from unifi_protect_mcp.tools.devices import protect_trigger_chime

        mock_chime_manager.trigger_chime = AsyncMock(side_effect=RuntimeError("network error"))
        result = await protect_trigger_chime("chime-001", confirm=True)
        assert result["success"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("applied", [[], ["name=new"]])
async def test_settings_failure_is_not_success(mock_light_manager, applied):
    from unifi_protect_mcp.tools.devices import protect_update_light

    mock_light_manager.update_light = AsyncMock(return_value={})
    mock_light_manager.apply_light_settings = AsyncMock(return_value={"applied": applied, "errors": ["setting failed"]})
    result = await protect_update_light("device", {"led_level": 4}, confirm=True)
    assert result["success"] is False
    assert "setting failed" in result["error"]
    assert result["data"]["applied"] == applied
