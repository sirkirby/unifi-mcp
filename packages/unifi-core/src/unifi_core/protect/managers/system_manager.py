"""System management for UniFi Protect.

Provides methods to query NVR system information, health, viewers,
and firmware status from the console's JSON. Protect app and console
firmware updates come from UniFi OS, which offers them.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from typing import Any, Dict, Optional, Tuple

from uiprotect.exceptions import ClientError, NotAuthorized, PublicOnlyModeError

from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager, protect_api_key_remediation
from unifi_core.protect.managers.console_json import adopted, iso_time, read_devices, section
from unifi_core.protect.models.system import to_viewer_public_update, viewer_public_update_to_agent

logger = logging.getLogger(__name__)

# UniFi OS (not Protect) lists and installs Protect app and console firmware
# updates; the console's Updates page reads these endpoints.
_UNIFI_OS_API_PATH = "/api/"
# The Protect client's session has no request timeout of its own; an unanswered
# UniFi OS read must not hold up the firmware report.
_UNIFI_OS_TIMEOUT_S = 10.0


def _unifi_os_error(what: str, exc: BaseException) -> str:
    """Fixed text for a failed UniFi OS read; the exception can carry the console URL."""
    if isinstance(exc, PublicOnlyModeError):
        return f"{what} unknown: reading UniFi OS updates needs a username and password login"
    if isinstance(exc, NotAuthorized):
        return f"{what} unknown: UniFi OS refused the request for the configured account"
    return f"{what} unknown: the UniFi OS request failed"


def _version_tuple(version: Any) -> Optional[Tuple[int, int, int]]:
    """``"6.1.7"`` -> ``(6, 1, 7)``; None when it is not a plain dotted version."""
    parts = str(version).split(".") if version else []
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


class SystemManager:
    """Reads system-level data of one Protect console."""

    def __init__(self, connection_manager: ProtectConnectionManager) -> None:
        self._cm = connection_manager

    @staticmethod
    def _bootstrap_collection(bootstrap: Any, name: str) -> Dict[str, Any]:
        """Return a Protect bootstrap device collection when present."""
        return getattr(bootstrap, name, None) or {}

    @staticmethod
    def _get_public_value(obj: Any, key: str) -> Any:
        if isinstance(obj, dict):
            return obj.get(key)
        return getattr(obj, key, None)

    def _raise_public_api_error(self, operation: str, resource_type: str, resource_id: str, exc: Exception) -> None:
        message = str(exc)
        message_lower = message.lower()
        if "404" in message or "not found" in message_lower:
            raise UniFiNotFoundError(resource_type, resource_id) from exc
        raise ValueError(
            f"Failed to {operation} for {resource_type} {resource_id}: {message}. "
            "Verify viewer_id with protect_list_viewers and liveview_id with protect_list_liveviews. "
            f"{protect_api_key_remediation(getattr(self._cm, 'tls_env_prefix', None))}"
        ) from exc

    async def _get_public_viewer(self, viewer_id: str, operation: str) -> Any:
        try:
            return await self._cm.client.get_viewer_public(viewer_id)
        except ClientError as exc:
            self._raise_public_api_error(operation, "viewer", viewer_id, exc)

    async def _validate_public_liveview(self, liveview_id: str) -> None:
        try:
            await self._cm.client.get_liveview_public(liveview_id)
        except ClientError as exc:
            self._raise_public_api_error("validate liveview assignment", "liveview", liveview_id, exc)

    @classmethod
    def _viewer_update_state(cls, viewer: Any, public_update: Dict[str, Any]) -> tuple[Dict[str, Any], Dict[str, Any]]:
        proposed = viewer_public_update_to_agent(public_update)
        current: Dict[str, Any] = {}
        if "name" in proposed:
            current["name"] = cls._get_public_value(viewer, "name")
        if "liveview_id" in proposed:
            current["liveview_id"] = cls._get_public_value(viewer, "liveview_id")
        return current, proposed

    # ------------------------------------------------------------------
    # Public methods
    # ------------------------------------------------------------------

    async def _read_nvr(self) -> Dict[str, Any]:
        return await self._cm.client.api_request_obj("nvr")

    @staticmethod
    def _uptime_seconds(nvr: Dict[str, Any]) -> Optional[int]:
        """Seconds since the console started; newer Protect versions report only when that was."""
        if nvr.get("uptime"):
            return int(nvr["uptime"]) // 1000
        if nvr.get("upSince"):
            return max(0, int(time.time() - nvr["upSince"] / 1000))
        return None

    async def get_system_info(self) -> Dict[str, Any]:
        """Return NVR model, version, uptime, and storage overview."""
        nvr = await self._read_nvr()
        bootstrap = self._cm.client.bootstrap

        def span(milliseconds: Optional[int]) -> Optional[str]:
            return str(timedelta(milliseconds=milliseconds)) if milliseconds else None

        storage = section(nvr, "storageStats")
        storage_info: Dict[str, Any] = {}
        if storage:
            recording = section(storage, "recordingSpace")
            storage_info = {
                "utilization_pct": storage.get("utilization"),
                "recording_space_total_bytes": recording.get("total"),
                "recording_space_used_bytes": recording.get("used"),
                "recording_space_available_bytes": recording.get("available"),
                "capacity": span(storage.get("capacity")),
                "remaining_capacity": span(storage.get("remainingCapacity")),
            }

        return {
            "id": nvr["id"],
            "name": nvr.get("name"),
            "model": nvr.get("type"),
            "hardware_platform": nvr.get("hardwarePlatform"),
            "firmware_version": nvr.get("firmwareVersion"),
            "version": nvr.get("version"),
            "host": nvr.get("host"),
            "mac": nvr.get("mac"),
            "uptime_seconds": self._uptime_seconds(nvr),
            "up_since": iso_time(nvr.get("upSince")),
            "is_updating": nvr.get("isUpdating"),
            "storage": storage_info,
            "camera_count": len(self._bootstrap_collection(bootstrap, "cameras")),
            "light_count": len(self._bootstrap_collection(bootstrap, "lights")),
            "sensor_count": len(self._bootstrap_collection(bootstrap, "sensors")),
            "viewer_count": len(self._bootstrap_collection(bootstrap, "viewers")),
            "chime_count": len(self._bootstrap_collection(bootstrap, "chimes")),
        }

    async def get_health(self) -> Dict[str, Any]:
        """Return system health summary — CPU, memory, storage, temperature."""
        nvr = await self._read_nvr()
        system = section(nvr, "systemInfo")
        cpu = section(system, "cpu")
        memory = section(system, "memory")
        storage = section(system, "storage")

        def from_kib(value: Optional[int]) -> Optional[int]:
            return value * 1024 if value is not None else None

        return {
            "cpu": {
                "average_load": cpu.get("averageLoad"),
                "temperature_c": cpu.get("temperature"),
            },
            # Protect reports memory in KiB.
            "memory": {
                "available_bytes": from_kib(memory.get("available")),
                "free_bytes": from_kib(memory.get("free")),
                "total_bytes": from_kib(memory.get("total")),
            },
            "storage": {
                "available_bytes": storage.get("available"),
                "size_bytes": storage.get("size"),
                "used_bytes": storage.get("used"),
                "is_recycling": storage.get("isRecycling"),
                "type": storage.get("type"),
            },
            "is_updating": nvr.get("isUpdating"),
            "uptime_seconds": self._uptime_seconds(nvr),
        }

    async def list_viewers(self) -> list[Dict[str, Any]]:
        """Return a list of connected Protect viewers."""
        return [
            {
                "id": viewer["id"],
                "name": viewer.get("name"),
                "type": viewer.get("type"),
                "mac": viewer.get("mac"),
                "host": viewer.get("host"),
                "firmware_version": viewer.get("firmwareVersion"),
                "is_connected": viewer.get("isConnected"),
                "is_updating": viewer.get("isUpdating"),
                "uptime_seconds": int(viewer["uptime"]) // 1000 if viewer.get("uptime") else None,
                "state": viewer.get("state"),
                "software_version": viewer.get("softwareVersion"),
                "liveview_id": viewer.get("liveview"),
            }
            for viewer in await read_devices(self._cm.client, "viewers")
        ]

    async def update_viewer(self, viewer_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Return current and proposed viewer settings for preview."""
        public_update = to_viewer_public_update(settings)
        self._cm.require_public_api_key("update viewer")

        viewer = await self._get_public_viewer(viewer_id, "preview viewer update")
        liveview_id = public_update.get("liveview")
        if liveview_id is not None:
            await self._validate_public_liveview(str(liveview_id))

        current_state, proposed_changes = self._viewer_update_state(viewer, public_update)
        viewer_name = self._get_public_value(viewer, "name") or viewer_id

        return {
            "viewer_id": viewer_id,
            "viewer_name": viewer_name,
            "current_state": current_state,
            "proposed_changes": proposed_changes,
        }

    async def apply_viewer_update(self, viewer_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Apply viewer settings through the Protect public API after confirmation."""
        public_update = to_viewer_public_update(settings)
        self._cm.require_public_api_key("update viewer")

        viewer = await self._get_public_viewer(viewer_id, "validate viewer update")
        liveview_id = public_update.get("liveview")
        if liveview_id is not None:
            await self._validate_public_liveview(str(liveview_id))

        update_kwargs: Dict[str, Any] = {}
        if "name" in public_update:
            update_kwargs["name"] = public_update["name"]
        if "liveview" in public_update:
            update_kwargs["liveview"] = public_update["liveview"]

        try:
            updated = await self._cm.client.update_viewer_public(viewer_id, **update_kwargs)
        except ClientError as exc:
            self._raise_public_api_error("update viewer", "viewer", viewer_id, exc)

        updated_state, _ = self._viewer_update_state(updated, public_update)
        viewer_name = self._get_public_value(updated, "name") or self._get_public_value(viewer, "name") or viewer_id

        return {
            "viewer_id": viewer_id,
            "viewer_name": viewer_name,
            "applied": viewer_public_update_to_agent(public_update),
            "updated_state": updated_state,
        }

    async def get_firmware_status(self) -> Dict[str, Any]:
        """Return firmware update availability for NVR and all devices."""
        bootstrap = await self._cm.client.api_request_obj("bootstrap")
        nvr = section(bootstrap, "nvr")

        devices: list[Dict[str, Any]] = []
        for category in ("camera", "light", "sensor", "viewer", "chime", "bridge", "doorlock"):
            for device in adopted(bootstrap.get(f"{category}s")):
                latest_fw = device.get("latestFirmwareVersion")
                current_fw = device.get("firmwareVersion")
                devices.append(
                    {
                        "id": device["id"],
                        "name": device.get("name"),
                        "type": category,
                        "model": device.get("type"),
                        "current_firmware": current_fw,
                        "latest_firmware": latest_fw,
                        "update_available": None not in (latest_fw, current_fw) and latest_fw != current_fw,
                        "is_updating": device.get("isUpdating"),
                    }
                )

        update_status = await self._nvr_update_status(nvr.get("firmwareVersion"))

        return {
            "nvr": {
                "id": nvr.get("id"),
                "name": nvr.get("name"),
                "current_firmware": nvr.get("firmwareVersion"),
                "version": nvr.get("version"),
                "is_updating": nvr.get("isUpdating"),
                "is_protect_updatable": nvr.get("isProtectUpdatable"),
                "is_ucore_updatable": nvr.get("isUcoreUpdatable"),
                "last_device_fw_check": iso_time(nvr.get("lastDeviceFWUpdatesCheckedAt")),
                **update_status,
            },
            "devices": devices,
            "total_devices": len(devices),
            "devices_with_updates": sum(1 for d in devices if d["update_available"]),
        }

    async def _unifi_os_get(self, url: str) -> Any:
        async with asyncio.timeout(_UNIFI_OS_TIMEOUT_S):
            return await self._cm.client.api_request(url, method="get", api_path=_UNIFI_OS_API_PATH)

    async def _protect_app_update(self) -> Tuple[Optional[str], Optional[bool], Optional[str]]:
        """(latest Protect version, update offered, error) from UniFi OS ``GET /api/apps``."""
        try:
            apps = await self._unifi_os_get("apps")
        except (ClientError, OSError) as exc:
            logger.warning("Could not read UniFi OS app updates: %s", type(exc).__name__)
            return None, None, _unifi_os_error("Protect app update", exc)
        controllers = apps.get("controllers") if isinstance(apps, dict) else None
        protect = next(
            (c for c in controllers or [] if isinstance(c, dict) and c.get("name") == "protect"),
            None,
        )
        if protect is None or not protect.get("version"):
            return None, None, "Protect app update unknown: UniFi OS lists no installed Protect app"
        offered = protect.get("updateAvailable")
        return offered or protect["version"], bool(offered), None

    async def _os_firmware_update(self, current: Any) -> Tuple[Optional[str], Optional[bool], Optional[str]]:
        """(latest console firmware, update offered, error) from UniFi OS ``GET /api/firmware/update``."""
        try:
            firmware = await self._unifi_os_get("firmware/update")
        except (ClientError, OSError) as exc:
            logger.warning("Could not read UniFi OS firmware update: %s", type(exc).__name__)
            return None, None, _unifi_os_error("UniFi OS firmware update", exc)
        fields = ("version_major", "version_minor", "version_patch")
        latest = tuple(firmware.get(f) for f in fields) if isinstance(firmware, dict) else ()
        installed = _version_tuple(current)
        if len(latest) != 3 or not all(isinstance(part, int) for part in latest) or installed is None:
            return None, None, "UniFi OS firmware update unknown: unexpected firmware version format"
        return ".".join(str(part) for part in latest), latest > installed, None

    async def _nvr_update_status(self, firmware_version: Optional[str]) -> Dict[str, Any]:
        """Protect app and console firmware updates as UniFi OS offers them; None = unknown."""
        (latest_version, protect_update, app_error), (latest_firmware, os_update, os_error) = await asyncio.gather(
            self._protect_app_update(), self._os_firmware_update(firmware_version)
        )
        if protect_update or os_update:
            update_available: Optional[bool] = True
        elif protect_update is None or os_update is None:
            update_available = None
        else:
            update_available = False
        status: Dict[str, Any] = {
            "latest_version": latest_version,
            "latest_firmware": latest_firmware,
            "protect_update_available": protect_update,
            "os_update_available": os_update,
            "update_available": update_available,
        }
        errors = [e for e in (app_error, os_error) if e]
        if errors:
            status["update_check_error"] = "; ".join(errors)
        return status
