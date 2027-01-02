"""Chime management for UniFi Protect.

Provides methods to list, update, and trigger UniFi Protect chime devices.
Their state and general settings are read and changed in the console's JSON;
the ring settings of one camera go through the public API.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from uiprotect.exceptions import ClientError

from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager, protect_api_key_remediation
from unifi_core.protect.managers.console_json import (
    change_device,
    device_summary,
    iso_time,
    read_device,
    read_devices,
)
from unifi_core.protect.models.chimes import to_controller_update, to_ring_setting_update

logger = logging.getLogger(__name__)


class ChimeManager:
    """Domain logic for UniFi Protect chimes."""

    def __init__(self, connection_manager: ProtectConnectionManager) -> None:
        self._cm = connection_manager

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_chime(self, chime_id: str):
        """Retrieve a Chime object by ID, raising UniFiNotFoundError if not found."""
        chimes = self._cm.client.bootstrap.chimes
        chime = chimes.get(chime_id)
        if chime is None:
            raise UniFiNotFoundError("chime", chime_id)
        return chime

    async def _read_chime(self, chime_id: str) -> Dict[str, Any]:
        """Read a chime uiprotect knows fresh from the NVR, as the console's own JSON."""
        self._get_chime(chime_id)
        return await read_device(self._cm.client, "chimes", chime_id)

    @staticmethod
    def _with_ring_settings(chime: Dict[str, Any], field: str, value: int) -> Dict[str, Any]:
        """Change a general setting, and the ring setting of each camera that had the same value."""
        changes: Dict[str, Any] = {field: value}
        rings = chime.get("ringSettings") or []
        if any(ring.get(field) == chime.get(field) for ring in rings):
            changes["ringSettings"] = [
                {**ring, field: value} if ring.get(field) == chime.get(field) else ring for ring in rings
            ]
        return changes

    @staticmethod
    def _format_chime_summary(chime: Dict[str, Any]) -> Dict[str, Any]:
        """Format a chime into a summary dict with essential fields."""
        return {
            **device_summary(chime),
            "volume": chime.get("volume"),
            "last_ring": iso_time(chime.get("lastRing")),
            "camera_ids": chime.get("cameraIds") or [],
            "repeat_times": chime.get("repeatTimes"),
            "ring_settings": [
                {
                    "camera_id": setting.get("camera") or setting.get("cameraId"),
                    "volume": setting.get("volume"),
                    "repeat_times": setting.get("repeatTimes"),
                    "ringtone_id": setting.get("ringtoneId"),
                    "track_no": setting.get("trackNo"),
                }
                for setting in chime.get("ringSettings") or []
            ],
            "available_tracks": [
                {"track_no": track.get("track_no"), "name": track.get("name"), "state": track.get("state")}
                for track in chime.get("speakerTrackList") or []
            ],
        }

    @staticmethod
    def _get_public_value(obj: Any, key: str) -> Any:
        if isinstance(obj, dict):
            return obj.get(key)
        return getattr(obj, key, None)

    @staticmethod
    def _get_ring_setting_value(setting: Any, key: str) -> Any:
        aliases = {
            "camera_id": "cameraId",
            "repeat_times": "repeatTimes",
            "ringtone_id": "ringtoneId",
        }
        if isinstance(setting, dict):
            if key in setting:
                return setting[key]
            return setting.get(aliases.get(key, key))
        value = getattr(setting, key, None)
        enum_value = getattr(value, "value", None)
        return enum_value if enum_value is not None else value

    @classmethod
    def _ring_setting_to_agent(cls, setting: Any) -> Dict[str, Any]:
        data = {
            "camera_id": cls._get_ring_setting_value(setting, "camera_id"),
            "volume": cls._get_ring_setting_value(setting, "volume"),
            "repeat_times": cls._get_ring_setting_value(setting, "repeat_times"),
            "ringtone_id": cls._get_ring_setting_value(setting, "ringtone_id"),
        }
        return {key: value for key, value in data.items() if value is not None}

    def _raise_public_api_error(self, operation: str, chime_id: str, exc: Exception) -> None:
        message = str(exc)
        message_lower = message.lower()
        if "404" in message or "not found" in message_lower:
            raise UniFiNotFoundError("chime", chime_id) from exc
        raise ValueError(
            f"Failed to {operation} for chime {chime_id}: {message}. "
            "Verify the chime ID and camera ID with protect_list_chimes. "
            f"{protect_api_key_remediation(getattr(self._cm, 'tls_env_prefix', None))}"
        ) from exc

    @classmethod
    def _find_ring_setting(cls, ring_settings: List[Dict[str, Any]], camera_id: str) -> Dict[str, Any] | None:
        for setting in ring_settings:
            if setting.get("camera_id") == camera_id:
                return setting
        return None

    @classmethod
    def _ring_setting_to_public_request(cls, chime_id: str, setting: Dict[str, Any]) -> Dict[str, Any]:
        camera_id = setting.get("camera_id")
        missing = [key for key in ("camera_id", "volume", "repeat_times") if setting.get(key) is None]
        if missing:
            joined = ", ".join(missing)
            raise ValueError(
                f"Cannot update chime ring settings for chime {chime_id}: current ring setting "
                f"for camera {camera_id or '<unknown>'} is missing required field(s): {joined}."
            )

        payload: Dict[str, Any] = {
            "cameraId": str(camera_id),
            "volume": int(setting["volume"]),
            "repeatTimes": int(setting["repeat_times"]),
        }
        if setting.get("ringtone_id") is not None:
            payload["ringtoneId"] = setting["ringtone_id"]
        return payload

    @classmethod
    def _prepare_ring_settings_update(
        cls,
        chime_id: str,
        public_chime: Any,
        settings: Dict[str, Any],
    ) -> Dict[str, Any]:
        ring_update = to_ring_setting_update(settings)
        camera_id = ring_update["camera_id"]
        camera_ids = cls._get_public_value(public_chime, "camera_ids") or []
        if camera_ids and camera_id not in camera_ids:
            raise ValueError(
                f"Camera {camera_id} is not paired with chime {chime_id}. "
                "Verify camera_id and chime_id with protect_list_chimes."
            )

        raw_ring_settings = cls._get_public_value(public_chime, "ring_settings") or []
        ring_settings = [cls._ring_setting_to_agent(item) for item in raw_ring_settings]
        current = cls._find_ring_setting(ring_settings, camera_id)
        if current is None:
            raise ValueError(
                f"Camera {camera_id} does not have a ring setting on chime {chime_id}. "
                "Verify camera_id and chime_id with protect_list_chimes."
            )

        proposed = dict(current)
        for key in ("volume", "repeat_times"):
            if key in ring_update:
                proposed[key] = ring_update[key]

        request_ring_settings: List[Dict[str, Any]] = []
        preserved_ring_settings: List[Dict[str, Any]] = []
        for setting in ring_settings:
            item = proposed if setting.get("camera_id") == camera_id else setting
            request_ring_settings.append(cls._ring_setting_to_public_request(chime_id, item))
            if setting.get("camera_id") != camera_id:
                preserved_ring_settings.append(setting)

        return {
            "camera_id": camera_id,
            "current": current,
            "proposed": proposed,
            "request_ring_settings": request_ring_settings,
            "preserved_ring_settings": preserved_ring_settings,
        }

    # ------------------------------------------------------------------
    # Read-only methods
    # ------------------------------------------------------------------

    async def list_chimes(self) -> List[Dict[str, Any]]:
        """Return all chimes as summary dicts."""
        return [self._format_chime_summary(chime) for chime in await read_devices(self._cm.client, "chimes")]

    # ------------------------------------------------------------------
    # Mutation methods (preview / apply)
    # ------------------------------------------------------------------

    async def update_chime(self, chime_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Return current and proposed chime state for preview.

        Supported settings keys:
        - volume: int (0-100) -- speaker volume
        - repeat_times: int (1-6) -- how many times to repeat ring
        - name: str -- device name
        - camera_id: str -- when supplied, volume/repeat_times apply to that camera's ring setting
        """
        if "camera_id" in settings:
            self._cm.require_public_api_key("update chime ring settings")
            try:
                public_chime = await self._cm.client.get_chime_public(chime_id)
            except ClientError as exc:
                self._raise_public_api_error("preview chime ring settings update", chime_id, exc)
            prepared = self._prepare_ring_settings_update(chime_id, public_chime, settings)
            return {
                "chime_id": chime_id,
                "chime_name": self._get_public_value(public_chime, "name") or chime_id,
                "current_state": prepared["current"],
                "proposed_changes": prepared["proposed"],
                "preserved_ring_settings": prepared["preserved_ring_settings"],
            }

        settings = to_controller_update(settings)
        chime = await self._read_chime(chime_id)

        current_state: Dict[str, Any] = {}
        proposed_changes: Dict[str, Any] = {}

        for key, value in settings.items():
            if key == "volume":
                current_state["volume"] = chime.get("volume")
                proposed_changes["volume"] = value
            elif key == "repeat_times":
                current_state["repeat_times"] = chime.get("repeatTimes")
                proposed_changes["repeat_times"] = value
            elif key == "name":
                current_state["name"] = chime.get("name")
                proposed_changes["name"] = value
            else:
                logger.warning("Unknown chime setting key: %s", key)

        return {
            "chime_id": chime_id,
            "chime_name": chime.get("name"),
            "current_state": current_state,
            "proposed_changes": proposed_changes,
        }

    async def apply_chime_settings(self, chime_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Apply chime settings after confirmation."""
        if "camera_id" in settings:
            self._cm.require_public_api_key("update chime ring settings")
            try:
                public_chime = await self._cm.client.get_chime_public(chime_id)
                prepared = self._prepare_ring_settings_update(chime_id, public_chime, settings)
                updated = await self._cm.client.update_chime_public(
                    chime_id,
                    ring_settings=prepared["request_ring_settings"],
                )
            except ClientError as exc:
                self._raise_public_api_error("update chime ring settings", chime_id, exc)

            updated_ring_settings = [
                self._ring_setting_to_agent(item) for item in (self._get_public_value(updated, "ring_settings") or [])
            ]
            updated_state = (
                self._find_ring_setting(
                    updated_ring_settings,
                    prepared["camera_id"],
                )
                or prepared["proposed"]
            )
            return {
                "chime_id": chime_id,
                "chime_name": self._get_public_value(updated, "name")
                or self._get_public_value(public_chime, "name")
                or chime_id,
                "applied": prepared["proposed"],
                "updated_state": updated_state,
            }

        settings = to_controller_update(settings)
        chime = await self._read_chime(chime_id)
        applied: List[str] = []
        errors: List[str] = []

        for key, value in settings.items():
            try:
                if key == "volume":
                    changes = self._with_ring_settings(chime, "volume", value)
                elif key == "repeat_times":
                    changes = self._with_ring_settings(chime, "repeatTimes", value)
                elif key == "name":
                    changes = {"name": value}
                else:
                    errors.append(f"Unknown setting: {key}")
                    continue
                await change_device(self._cm.client, "chimes", chime_id, changes)
                chime |= changes
                applied.append(f"{key}={value}")
            except Exception as exc:
                logger.error("Error applying chime setting %s=%s: %s", key, value, exc, exc_info=True)
                errors.append(f"{key}: {exc}")

        result: Dict[str, Any] = {
            "chime_id": chime_id,
            "chime_name": chime.get("name"),
            "applied": applied,
        }
        if errors:
            result["errors"] = errors

        return result

    async def trigger_chime(
        self,
        chime_id: str,
        volume: Optional[int] = None,
        repeat_times: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Play the chime tone.

        uiprotect fills a value left out with the one it last saw, so a single
        given value is sent with the chime's current other one.
        """
        from unifi_core.protect.models._actions import TriggerChimeInput

        validated = TriggerChimeInput(chime_id=chime_id, volume=volume, repeat_times=repeat_times)
        chime_id = validated.chime_id
        chime = await self._read_chime(chime_id)
        playback = {
            "volume": chime.get("volume") if validated.volume is None else validated.volume,
            "repeat_times": chime.get("repeatTimes") if validated.repeat_times is None else validated.repeat_times,
        }
        as_configured = validated.volume is None and validated.repeat_times is None
        await self._cm.client.play_speaker(chime_id, **({} if as_configured else playback))

        return {"chime_id": chime_id, "chime_name": chime.get("name"), "triggered": True, **playback}
