"""Sensor management for UniFi Protect.

Provides methods to list UniFi Protect sensor devices (motion, door/window,
temperature, humidity, light level, leak detection) from the console's JSON
and update settings through the Protect public API.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from uiprotect.exceptions import ClientError

from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager, protect_api_key_remediation
from unifi_core.protect.managers.console_json import device_summary, iso_time, read_devices, section
from unifi_core.protect.models.sensors import to_agent_update

logger = logging.getLogger(__name__)


class SensorManager:
    """Domain logic for UniFi Protect sensors."""

    def __init__(self, connection_manager: ProtectConnectionManager) -> None:
        self._cm = connection_manager

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _format_sensor_summary(sensor: Dict[str, Any]) -> Dict[str, Any]:
        """Format a sensor into a summary dict with essential fields."""
        battery = section(sensor, "batteryStatus")
        readings = section(sensor, "stats")
        return {
            **device_summary(sensor),
            "mount_type": sensor.get("mountType"),
            "is_motion_detected": sensor.get("isMotionDetected"),
            "is_opened": sensor.get("isOpened"),
            "motion_detected_at": iso_time(sensor.get("motionDetectedAt")),
            "open_status_changed_at": iso_time(sensor.get("openStatusChangedAt")),
            "alarm_triggered_at": iso_time(sensor.get("alarmTriggeredAt")),
            "leak_detected_at": iso_time(sensor.get("leakDetectedAt")),
            "tampering_detected_at": iso_time(sensor.get("tamperingDetectedAt")),
            "battery": {"percentage": battery.get("percentage"), "is_low": battery.get("isLow")} if battery else {},
            "stats": {
                name: {"value": readings[name].get("value"), "status": readings[name].get("status")}
                for name in ("light", "humidity", "temperature")
                if readings.get(name)
            },
            "camera_id": sensor.get("camera"),
        }

    @staticmethod
    def _get_public_value(sensor: Any, key: str) -> Any:
        if isinstance(sensor, dict):
            return sensor.get(key)
        return getattr(sensor, key, None)

    @classmethod
    def _serialize_public_value(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {k: cls._serialize_public_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [cls._serialize_public_value(v) for v in value]
        if isinstance(value, tuple):
            return [cls._serialize_public_value(v) for v in value]
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            return model_dump(mode="json", exclude_none=True)
        enum_value = getattr(value, "value", None)
        if enum_value is not None:
            return enum_value
        return value

    def _raise_public_api_error(self, operation: str, sensor_id: str, exc: Exception) -> None:
        message = str(exc)
        message_lower = message.lower()
        if "404" in message or "not found" in message_lower:
            raise UniFiNotFoundError("sensor", sensor_id) from exc
        raise ValueError(
            f"Failed to {operation} for sensor {sensor_id}: {message}. "
            "Verify the sensor ID with protect_list_sensors. "
            f"{protect_api_key_remediation(getattr(self._cm, 'tls_env_prefix', None))}"
        ) from exc

    # ------------------------------------------------------------------
    # Read-only methods
    # ------------------------------------------------------------------

    async def list_sensors(self) -> List[Dict[str, Any]]:
        """Return all sensors as summary dicts."""
        return [self._format_sensor_summary(sensor) for sensor in await read_devices(self._cm.client, "sensors")]

    # ------------------------------------------------------------------
    # Mutation methods (preview / apply)
    # ------------------------------------------------------------------

    async def update_sensor_settings(self, sensor_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Return current and proposed sensor settings for preview."""
        self._cm.require_public_api_key("update sensor settings")
        try:
            sensor = await self._cm.client.get_sensor_public(sensor_id)
        except ClientError as exc:
            self._raise_public_api_error("preview sensor settings update", sensor_id, exc)

        current_state = to_agent_update(
            {key: self._serialize_public_value(self._get_public_value(sensor, key)) for key in settings.keys()}
        )
        proposed_changes = to_agent_update(
            {key: self._serialize_public_value(value) for key, value in settings.items()}
        )
        sensor_name = self._get_public_value(sensor, "name") or sensor_id

        return {
            "sensor_id": sensor_id,
            "sensor_name": sensor_name,
            "current_state": current_state,
            "proposed_changes": proposed_changes,
        }

    async def apply_sensor_settings(self, sensor_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Apply sensor settings through the Protect public API after confirmation."""
        self._cm.require_public_api_key("update sensor settings")
        try:
            sensor = await self._cm.client.update_sensor_public(sensor_id, **settings)
        except ClientError as exc:
            self._raise_public_api_error("update sensor settings", sensor_id, exc)

        sensor_name = self._get_public_value(sensor, "name") or sensor_id
        updated_state = to_agent_update(
            {key: self._serialize_public_value(self._get_public_value(sensor, key)) for key in settings.keys()}
        )

        return {
            "sensor_id": sensor_id,
            "sensor_name": sensor_name,
            "applied": to_agent_update({key: self._serialize_public_value(value) for key, value in settings.items()}),
            "updated_state": updated_state,
        }
