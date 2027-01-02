"""Light management for UniFi Protect.

Provides methods to list and update UniFi Protect floodlight devices. Their
state is read from the console's JSON.

Key API surface on ``Light``:
- ``set_light_public(enabled, led_level=None)`` -- turn on/off, optionally set level
- ``set_led_level_public(level)`` -- set LED brightness (1-6)
- ``set_sensitivity_public(sensitivity)`` -- set PIR motion sensitivity (0-100)
- ``set_duration_public(duration)`` -- set motion-triggered on duration (timedelta)
- ``set_status_light(enabled)`` -- toggle the status indicator LED
- ``set_name(name)`` -- rename the device
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any, Dict, List

from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from unifi_core.protect.managers.console_json import device_summary, iso_time, read_device, read_devices, section
from unifi_core.protect.models.lights import to_controller_update

logger = logging.getLogger(__name__)


class LightManager:
    """Domain logic for UniFi Protect lights (floodlights)."""

    def __init__(self, connection_manager: ProtectConnectionManager) -> None:
        self._cm = connection_manager
        # Public SDK setters copy the complete light_device_settings object.
        # Serialize writes so concurrent requests cannot send stale sibling fields.
        self._settings_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_light(self, light_id: str):
        """Retrieve a Light object by ID, raising UniFiNotFoundError if not found."""
        lights = self._cm.client.bootstrap.lights
        light = lights.get(light_id)
        if light is None:
            raise UniFiNotFoundError("light", light_id)
        return light

    async def _read_light(self, light_id: str) -> Dict[str, Any]:
        """Read a light uiprotect knows fresh from the NVR, as the console's own JSON."""
        self._get_light(light_id)
        return await read_device(self._cm.client, "lights", light_id)

    @staticmethod
    def _device_settings(light: Dict[str, Any]) -> Dict[str, Any]:
        settings = section(light, "lightDeviceSettings")
        if not settings:
            return {}
        duration_ms = settings.get("pirDuration")
        return {
            "is_indicator_enabled": settings.get("isIndicatorEnabled"),
            "led_level": settings.get("ledLevel"),
            "pir_duration_seconds": int(duration_ms) // 1000 if duration_ms else None,
            "pir_sensitivity": settings.get("pirSensitivity"),
        }

    @classmethod
    def _format_light_summary(cls, light: Dict[str, Any]) -> Dict[str, Any]:
        """Format a light into a summary dict with essential fields."""
        light_on = section(light, "lightOnSettings")
        mode = section(light, "lightModeSettings")
        return {
            **device_summary(light),
            "is_light_on": light.get("isLightOn"),
            "is_dark": light.get("isDark"),
            "is_pir_motion_detected": light.get("isPirMotionDetected"),
            "last_motion": iso_time(light.get("lastMotion")),
            "camera_id": light.get("camera"),
            "is_camera_paired": light.get("isCameraPaired"),
            "device_settings": cls._device_settings(light),
            "light_on_settings": {"is_led_force_on": light_on.get("isLedForceOn")} if light_on else {},
            "mode_settings": {"mode": mode.get("mode"), "enable_at": mode.get("enableAt")} if mode else {},
        }

    # ------------------------------------------------------------------
    # Read-only methods
    # ------------------------------------------------------------------

    async def list_lights(self) -> List[Dict[str, Any]]:
        """Return all lights as summary dicts."""
        return [self._format_light_summary(light) for light in await read_devices(self._cm.client, "lights")]

    # ------------------------------------------------------------------
    # Mutation methods (preview / apply)
    # ------------------------------------------------------------------

    async def _validate_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        settings = to_controller_update(settings)
        if not settings:
            raise ValueError("No supported light settings provided")
        if settings.keys() & {"light_on", "led_level", "sensitivity", "duration_seconds"}:
            self._cm.require_public_api_key("update light power, brightness, sensitivity or duration")
            await self._cm.validate_public_id_portability(
                resource_type="lights", bootstrap_collection="lights", public_list_method="get_lights_public"
            )
        return settings

    async def update_light(self, light_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Return current and proposed light state for preview.

        Supported settings keys:
        - light_on: bool -- turn light on/off
        - led_level: int (1-6) -- LED brightness level
        - sensitivity: int (0-100) -- PIR motion sensitivity
        - duration_seconds: int (15-900) -- motion-triggered on duration
        - status_light: bool -- status indicator LED
        - name: str -- device name
        """
        self._get_light(light_id)
        settings = await self._validate_settings(settings)
        light = await self._read_light(light_id)
        device_settings = self._device_settings(light)

        current_state: Dict[str, Any] = {}
        proposed_changes: Dict[str, Any] = {}

        for key, value in settings.items():
            if key == "light_on":
                current_state["light_on"] = section(light, "lightOnSettings").get("isLedForceOn")
                proposed_changes["light_on"] = value
            elif key == "led_level":
                current_state["led_level"] = device_settings.get("led_level")
                proposed_changes["led_level"] = value
            elif key == "sensitivity":
                current_state["sensitivity"] = device_settings.get("pir_sensitivity")
                proposed_changes["sensitivity"] = value
            elif key == "duration_seconds":
                current_state["duration_seconds"] = device_settings.get("pir_duration_seconds")
                proposed_changes["duration_seconds"] = value
            elif key == "status_light":
                current_state["status_light"] = device_settings.get("is_indicator_enabled")
                proposed_changes["status_light"] = value
            elif key == "name":
                current_state["name"] = light.get("name")
                proposed_changes["name"] = value
            else:
                logger.warning("Unknown light setting key: %s", key)

        return {
            "light_id": light_id,
            "light_name": light.get("name"),
            "current_state": current_state,
            "proposed_changes": proposed_changes,
        }

    async def apply_light_settings(self, light_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Apply light settings after confirmation."""
        async with self._settings_lock:
            return await self._apply_light_settings(light_id, settings)

    async def _apply_light_settings(self, light_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        light = self._get_light(light_id)
        settings = await self._validate_settings(settings)
        applied: List[str] = []
        errors: List[str] = []

        for key, value in settings.items():
            try:
                if key == "light_on":
                    await light.set_light_public(bool(value))
                    applied.append(f"light_on={value}")
                elif key == "led_level":
                    await light.set_led_level_public(int(value))
                    applied.append(f"led_level={value}")
                elif key == "sensitivity":
                    await light.set_sensitivity_public(int(value))
                    applied.append(f"sensitivity={value}")
                elif key == "duration_seconds":
                    await light.set_duration_public(timedelta(seconds=int(value)))
                    applied.append(f"duration_seconds={value}")
                elif key == "status_light":
                    await light.set_status_light(bool(value))
                    applied.append(f"status_light={value}")
                elif key == "name":
                    await light.set_name(str(value))
                    applied.append(f"name={value}")
                else:
                    errors.append(f"Unknown setting: {key}")
            except Exception as exc:
                logger.error("Failed to apply light setting %s (%s)", key, type(exc).__name__)
                errors.append(f"{key}: {exc}")

        result: Dict[str, Any] = {
            "light_id": light_id,
            "light_name": light.name,
            "applied": applied,
        }
        if errors:
            result["errors"] = errors

        return result
