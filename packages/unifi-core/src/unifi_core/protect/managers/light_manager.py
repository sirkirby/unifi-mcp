"""Light management for UniFi Protect.

Provides methods to list and update UniFi Protect floodlight devices. Their
state is read from the console's JSON. Power, brightness, sensitivity and
duration are changed through the public API, which needs an API key; the name
and the status light through the console's JSON.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List

from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from unifi_core.protect.managers.console_json import (
    change_device,
    change_public_device,
    device_summary,
    iso_time,
    read_device,
    read_devices,
    section,
)
from unifi_core.protect.models.lights import to_controller_update

logger = logging.getLogger(__name__)

_PUBLIC_DEVICE_SETTINGS = ("isIndicatorEnabled", "ledLevel", "pirDuration", "pirSensitivity")


class LightManager:
    """Domain logic for UniFi Protect lights (floodlights)."""

    def __init__(self, connection_manager: ProtectConnectionManager) -> None:
        self._cm = connection_manager
        # The public API takes the device settings as one complete object.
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

    async def _change_device_settings(self, light_id: str, **changes: int) -> None:
        """Change one of the settings the public API only takes together."""
        current = section(await self._read_light(light_id), "lightDeviceSettings")
        settings = {key: current[key] for key in _PUBLIC_DEVICE_SETTINGS if current.get(key) is not None}
        await change_public_device(self._cm.client, "lights", light_id, {"lightDeviceSettings": settings | changes})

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
        light = await self._read_light(light_id)
        settings = await self._validate_settings(settings)
        name = light.get("name")
        applied: List[str] = []
        errors: List[str] = []

        for key, value in settings.items():
            try:
                if key == "light_on":
                    await change_public_device(
                        self._cm.client, "lights", light_id, {"isLightForceEnabled": bool(value)}
                    )
                elif key == "led_level":
                    await self._change_device_settings(light_id, ledLevel=int(value))
                elif key == "sensitivity":
                    await self._change_device_settings(light_id, pirSensitivity=int(value))
                elif key == "duration_seconds":
                    await self._change_device_settings(light_id, pirDuration=int(value) * 1000)
                elif key == "status_light":
                    changes = {"lightDeviceSettings": {"isIndicatorEnabled": bool(value)}}
                    await change_device(self._cm.client, "lights", light_id, changes)
                elif key == "name":
                    await change_device(self._cm.client, "lights", light_id, {"name": str(value)})
                    name = value
                else:
                    errors.append(f"Unknown setting: {key}")
                    continue
                applied.append(f"{key}={value}")
            except Exception as exc:
                logger.error("Failed to apply light setting %s (%s)", key, type(exc).__name__)
                errors.append(f"{key}: {exc}")

        result: Dict[str, Any] = {
            "light_id": light_id,
            "light_name": name,
            "applied": applied,
        }
        if errors:
            result["errors"] = errors

        return result
