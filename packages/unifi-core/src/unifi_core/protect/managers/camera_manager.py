"""Camera management for UniFi Protect.

Provides methods to query camera state, fetch snapshots, manage streams,
update settings, and control PTZ functions. Camera state is read and changed in
the console's JSON; uiprotect serves media and the public API.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from uiprotect.data.types import PublicHdrMode, RecordingMode
from uiprotect.exceptions import NotAuthorized

from unifi_core.exceptions import UniFiNotFoundError, UniFiOperationError, UniFiPermissionError
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager, protect_api_key_remediation
from unifi_core.protect.managers.console_json import (
    change_device,
    change_public_device,
    iso_time,
    read_device,
    read_devices,
    section,
    video_range,
)
from unifi_core.protect.models.cameras import normalize_hdr_mode, to_controller_update

logger = logging.getLogger(__name__)

PTZ_MIN_SPEED = -1000
PTZ_MAX_SPEED = 1000
PTZ_MAX_DURATION_MS = 5000
IR_LED_MODES = ("auto", "on", "off", "autoFilterOnly", "manual", "custom", "customFilterOnly")

# Public kind -> raw camera key. Read raw: uiprotect models zones but not
# lines or loiter zones.
DETECTION_AREA_KINDS = {
    "line": "smartDetectLines",
    "zone": "smartDetectZones",
    "loiter_zone": "smartDetectLoiterZones",
}

# How many of a camera's newest detections the analytics read looks through for
# the last one of each kind. A busy console needs seconds to find 100.
RECENT_DETECTIONS = 20
_OBJECT_DETECTION_EVENTS = ["smartDetectZone", "smartDetectLine", "smartDetectLoiterZone"]
_AUDIO_DETECTION_EVENT = "smartAudioDetect"
# Detection type in the console's JSON -> key in ``currently_detected``.
_CURRENT_DETECTION_KEYS = {
    "person": "person",
    "vehicle": "vehicle",
    "animal": "animal",
    "package": "package",
    "face": "face",
    "licensePlate": "license_plate",
}
# Settings the console takes as part of the camera -> the fields each one sends.
_CAMERA_FIELDS: Dict[str, Callable[[Any], Dict[str, Any]]] = {
    "ir_led_mode": lambda value: {"ispSettings": {"irLedMode": value}},
    "mic_enabled": lambda value: {"isMicEnabled": bool(value)},
    "status_light_on": lambda value: {"ledSettings": {"isEnabled": bool(value)}},
    "speaker_volume": lambda value: {"speakerSettings": {"speakerVolume": int(value)}},
    "name": lambda value: {"name": str(value)},
    "motion_detection": lambda value: {"recordingSettings": {"enableMotionDetection": bool(value)}},
}
# Setting -> the feature flag a camera needs for it, and what to say without it.
_NEEDED_FEATURES = {
    "hdr_mode": ("hasHdr", "Cannot update HDR: this camera does not support HDR"),
    "mic_volume": ("hasMic", "Cannot update microphone volume: this camera has no microphone"),
    "ir_led_mode": ("hasLedIr", "Cannot update the infrared mode: this camera has no infrared LED"),
    "status_light_on": ("hasLedStatus", "Cannot update the status light: this camera has none"),
    "speaker_volume": ("hasSpeaker", "Cannot update speaker volume: this camera has no speaker"),
}


class CameraManager:
    """Reads and changes cameras of one Protect console."""

    def __init__(self, connection_manager: ProtectConnectionManager) -> None:
        self._cm = connection_manager

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_camera(self, camera_id: str):
        """Retrieve a Camera object by ID, raising UniFiNotFoundError if not found."""
        cameras = self._cm.client.bootstrap.cameras
        camera = cameras.get(camera_id)
        if camera is None:
            raise UniFiNotFoundError("camera", camera_id)
        return camera

    async def _read_ptz_camera(self, camera_id: str) -> Dict[str, Any]:
        camera = await self._read_raw_camera(camera_id)
        if not section(camera, "featureFlags").get("isPtz"):
            raise ValueError(f"Camera {camera_id} ({camera.get('name')}) does not support PTZ")
        return camera

    @staticmethod
    def _validate_ptz_speed(value: Optional[float], field: str) -> int:
        speed = int(value or 0)
        if speed < PTZ_MIN_SPEED or speed > PTZ_MAX_SPEED:
            raise ValueError(f"{field} must be between {PTZ_MIN_SPEED} and {PTZ_MAX_SPEED}")
        return speed

    @staticmethod
    def _validate_ptz_duration(duration_ms: int) -> int:
        duration = int(duration_ms)
        if duration < 0 or duration > PTZ_MAX_DURATION_MS:
            raise ValueError(f"duration_ms must be between 0 and {PTZ_MAX_DURATION_MS}")
        return duration

    async def _send_ptz_continuous(
        self,
        camera_id: str,
        *,
        x: int = 0,
        y: int = 0,
        z: int = 0,
        duration_ms: int = 250,
    ) -> Dict[str, Any]:
        """Send a UniFi Protect PTZ continuous-move command and stop after duration."""
        payload = {"type": "continuous", "payload": {"x": x, "y": y, "z": z}}
        result = await self._cm.client.api_request(f"cameras/{camera_id}/move", method="post", json=payload)

        if duration_ms and any((x, y, z)):
            await asyncio.sleep(duration_ms / 1000)
            stop_payload = {"type": "continuous", "payload": {"x": 0, "y": 0, "z": 0}}
            await self._cm.client.api_request(f"cameras/{camera_id}/move", method="post", json=stop_payload)

        return {"command": payload, "controller_response": result}

    @staticmethod
    def _format_camera_summary(camera: Dict[str, Any]) -> Dict[str, Any]:
        """Format a camera into a summary dict with essential fields."""
        return {
            "id": camera["id"],
            "name": camera.get("name"),
            "type": camera.get("type"),
            "model": camera.get("marketName") or camera.get("type"),
            "state": camera.get("state"),
            "is_connected": camera.get("isConnected"),
            "last_seen": iso_time(camera.get("lastSeen")),
            "recording_mode": section(camera, "recordingSettings").get("mode"),
            "is_recording": camera.get("isRecording"),
            "is_ptz": bool(section(camera, "featureFlags").get("isPtz")),
        }

    # ------------------------------------------------------------------
    # Read-only methods
    # ------------------------------------------------------------------

    async def list_cameras(self) -> List[Dict[str, Any]]:
        """Return all cameras as summary dicts."""
        return [self._format_camera_summary(camera) for camera in await read_devices(self._cm.client, "cameras")]

    async def get_camera(self, camera_id: str) -> Dict[str, Any]:
        """Return detailed information for a single camera."""
        camera = await self._read_raw_camera(camera_id)
        isp = section(camera, "ispSettings")
        uptime_ms = camera.get("uptime")

        return {
            **self._format_camera_summary(camera),
            "firmware_version": camera.get("firmwareVersion"),
            "ip_address": camera.get("host"),
            "mac": camera.get("mac"),
            "up_since": iso_time(camera.get("upSince")),
            "uptime_seconds": int(uptime_ms) // 1000 if uptime_ms else None,
            "mic_enabled": camera.get("isMicEnabled"),
            "mic_volume": camera.get("micVolume"),
            "status_light_enabled": section(camera, "ledSettings").get("isEnabled"),
            "ir_led_mode": isp.get("irLedMode"),
            "hdr_mode": isp.get("hdrMode"),
            "video_mode": camera.get("videoMode"),
            "is_dark": camera.get("isDark"),
            "is_motion_detected": camera.get("isMotionDetected"),
            "last_motion": iso_time(camera.get("lastMotion")),
            "smart_detect_types": section(camera, "smartDetectSettings").get("objectTypes") or [],
            "channels": [
                {
                    "id": channel.get("id"),
                    "name": channel.get("name"),
                    "enabled": channel.get("enabled"),
                    "is_rtsp_enabled": channel.get("isRtspEnabled"),
                    "width": channel.get("width"),
                    "height": channel.get("height"),
                    "fps": channel.get("fps"),
                    "bitrate": channel.get("bitrate"),
                }
                for channel in camera.get("channels") or []
            ],
            "has_speaker": camera.get("hasSpeaker"),
            "has_wifi": camera.get("hasWifi"),
            "speaker_volume": section(camera, "speakerSettings").get("volume"),
        }

    async def get_snapshot(
        self,
        camera_id: str,
        width: Optional[int] = None,
        height: Optional[int] = None,
        dt: Optional[datetime] = None,
        high_quality: Optional[bool] = None,
    ) -> bytes:
        """Fetch a JPEG snapshot from the camera.

        By default (``dt`` and ``high_quality`` both None) this is the private
        live endpoint, as before. The controller decides the resolution and
        may ignore ``width`` and ``height``.

        With ``dt`` set, uiprotect reads the frame nearest that time from the
        recording instead of the live view (approximate, +/- a few seconds).
        A naive ``dt`` is read as UTC: uiprotect would read it as the server's
        local time. Recorded frames come back at full size and the NVR ignores
        ``width`` and ``height``. They need the media-read permission:
        uiprotect refuses up front with ``NotAuthorized`` when the bootstrap
        says the account lacks it, and returns None when the NVR refuses or
        has no recording at that time. ``high_quality`` does not apply.

        With ``high_quality`` set (True or False) and no ``dt``, the live
        snapshot comes from the public Integration API, which needs an API
        key; True asks for the camera's full-HD frame. There is no fallback to
        the private endpoint: a refused call raises ``UniFiPermissionError``,
        and an empty result or any other failure raises
        ``UniFiOperationError``. Messages name the likely cause and only the
        exception class, never NVR text.

        Returns raw JPEG bytes. The tool layer handles base64 encoding.
        """
        camera = self._get_camera(camera_id)
        if dt is not None:
            return await self._get_recorded_snapshot(camera, camera_id, width, height, dt)

        if high_quality is not None:
            self._cm.require_public_api_key("fetch a public API snapshot")
            return await self._get_public_api_snapshot(camera_id, high_quality)

        snapshot = await camera.get_snapshot(width=width, height=height)
        if snapshot is None:
            raise RuntimeError(f"Failed to get snapshot from camera {camera_id}: camera returned None")
        return snapshot

    async def _get_recorded_snapshot(
        self, camera, camera_id: str, width: Optional[int], height: Optional[int], dt: datetime
    ) -> bytes:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        try:
            snapshot = await camera.get_snapshot(width=width, height=height, dt=dt)
        except NotAuthorized:
            raise UniFiPermissionError(
                f"Reading a historical snapshot from camera {camera_id} requires the media-read "
                "(READ_MEDIA) permission on that camera; the Protect account lacks it."
            ) from None
        except Exception as exc:
            raise UniFiOperationError(
                f"Historical snapshot for camera {camera_id} failed ({type(exc).__name__})."
            ) from None
        if not snapshot:
            raise RuntimeError(
                f"Failed to get historical snapshot from camera {camera_id} at {dt.isoformat()}: "
                "the NVR returned no image. There may be no recording at that time, or the "
                "Protect account may lack the media-read (READ_MEDIA) permission."
            )
        return snapshot

    async def _get_public_api_snapshot(self, camera_id: str, high_quality: bool) -> bytes:
        """Fetch a live snapshot via the public API, raising a specific error on failure.

        uiprotect sends this request with ``raise_exception=False``, so a
        rejected key (401/403) comes back as None, the same as a camera that
        cannot serve the requested quality. Only the exception class is
        reported: its text can carry NVR detail.
        """
        remediation = protect_api_key_remediation(getattr(self._cm, "tls_env_prefix", None))
        try:
            snapshot = await self._cm.client.get_public_api_camera_snapshot(camera_id, high_quality=high_quality)
        except NotAuthorized:
            raise UniFiPermissionError(
                f"The Protect public API refused the snapshot request for camera {camera_id} "
                f"(NotAuthorized). {remediation}"
            ) from None
        except Exception as exc:
            raise UniFiOperationError(
                f"Public API snapshot for camera {camera_id} failed ({type(exc).__name__})."
            ) from None
        if snapshot:
            return snapshot
        if high_quality and await self._lacks_full_hd_snapshots(camera_id):
            raise UniFiOperationError(
                f"Public API snapshot for camera {camera_id} returned no image. The camera does not "
                "report full-HD snapshot support; use high_quality=false, or omit high_quality for "
                "the default live snapshot. The camera may also be offline, or the API key may be "
                f"rejected. {remediation}"
            )
        raise UniFiOperationError(
            f"Public API snapshot for camera {camera_id} returned no image. The API key may be "
            "rejected or invalid, or the camera may be offline or unable to serve a snapshot right now "
            f"(all of these come back with no image). {remediation}"
        )

    async def _lacks_full_hd_snapshots(self, camera_id: str) -> bool:
        """Whether the camera says so; a failed read must not replace the error it would only add detail to."""
        try:
            return not section(await self._read_raw_camera(camera_id), "featureFlags").get("supportFullHdSnapshot")
        except Exception:
            return False

    async def get_camera_streams(self, camera_id: str) -> Dict[str, Any]:
        """Extract RTSP/RTSPS stream information from camera channels.

        Returns channel-based stream info. For RTSPS URLs via public API,
        the camera must have RTSP enabled on the desired channel.
        """
        camera = await self._read_raw_camera(camera_id)

        streams: Dict[str, Any] = {}
        for channel in camera.get("channels") or []:
            alias = channel.get("rtspAlias")
            if channel.get("isRtspEnabled") and alias:
                streams[channel.get("name")] = {
                    "channel_id": channel.get("id"),
                    "enabled": channel.get("enabled"),
                    "rtsp_alias": alias,
                    **self._rtsp_stream_urls(alias),
                    "width": channel.get("width"),
                    "height": channel.get("height"),
                    "fps": channel.get("fps"),
                    "bitrate": channel.get("bitrate"),
                }

        # Also try to get RTSPS streams from the public API if available
        rtsps_info: Dict[str, Any] = {}
        try:
            self._cm.require_public_api_key("read RTSPS streams")
            rtsps = await self._cm.client.get_camera_rtsps_streams(camera_id)
            if rtsps:
                for quality in rtsps.get_active_stream_qualities():
                    url = rtsps.get_stream_url(quality)
                    if url:
                        rtsps_info[quality] = url
        except Exception as exc:
            logger.debug("Could not fetch RTSPS streams for camera %s: %s", camera_id, exc)

        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "channels": streams,
            "rtsps_streams": rtsps_info,
        }

    async def _recent_detections(self, camera_id: str) -> List[Dict[str, Any]]:
        """The camera's newest smart detections, newest first."""
        return await self._cm.client.api_request_list(
            "events",
            params={
                "orderDirection": "DESC",
                "limit": RECENT_DETECTIONS,
                "withoutDescriptions": "true",
                "types": [*_OBJECT_DETECTION_EVENTS, _AUDIO_DETECTION_EVENT],
                "cameras": [camera_id],
            },
        )

    async def get_camera_analytics(self, camera_id: str) -> Dict[str, Any]:
        """Get motion/smart detection analytics for a camera.

        Returns the current detection state and when each kind of object and
        sound was last detected, from the camera's newest detections. Use the
        events API for historical data.
        """
        camera, recent = await asyncio.gather(self._read_raw_camera(camera_id), self._recent_detections(camera_id))

        last_objects: Dict[str, str | None] = {}
        last_sounds: Dict[str, str | None] = {}
        ongoing: Dict[str, bool] = {}
        for event in recent:
            last_seen = last_sounds if event.get("type") == _AUDIO_DETECTION_EVENT else last_objects
            for kind in event.get("smartDetectTypes") or []:
                last_seen.setdefault(kind, iso_time(event.get("start")))
                # Only the newest event of a kind counts: the console leaves some older ones open.
                ongoing.setdefault(kind, event.get("end") is None)
        detecting = bool(camera.get("isSmartDetected"))
        # A full page may leave out an older detection that is still going on.
        unseen = None if detecting and len(recent) >= RECENT_DETECTIONS else False

        stats_info: Dict[str, Any] = {}
        video = video_range(camera)
        if video:
            stats_info["video"] = video
        storage = section(section(camera, "stats"), "storage")
        if storage:
            stats_info["storage_used_bytes"] = storage.get("used")

        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "detections": {
                "is_motion_detected": camera.get("isMotionDetected"),
                "is_smart_detected": camera.get("isSmartDetected"),
                "last_motion": iso_time(camera.get("lastMotion")),
            },
            "smart_detects": last_objects,
            "smart_audio_detects": last_sounds,
            "currently_detected": {
                key: detecting and ongoing.get(kind, unseen) for kind, key in _CURRENT_DETECTION_KEYS.items()
            },
            "motion_zone_count": len(camera.get("motionZones") or []),
            "smart_detect_zone_count": len(camera.get("smartDetectZones") or []),
            "stats": stats_info,
            "note": (
                f"Last detections come from the camera's newest {RECENT_DETECTIONS} smart detections. "
                "A current detection is null when they cannot tell. "
                "For historical event data, use the events API tools."
            ),
        }

    # ------------------------------------------------------------------
    # Mutation methods
    # ------------------------------------------------------------------

    async def _validate_settings(self, camera: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
        settings = to_controller_update(settings)
        if not settings:
            raise ValueError("No supported camera settings provided")
        if settings.get("ir_led_mode", "auto") not in IR_LED_MODES:
            raise ValueError(f"ir_led_mode is not an infrared mode. Use one of: {', '.join(IR_LED_MODES)}")
        features = section(camera, "featureFlags")
        for setting, (feature, problem) in _NEEDED_FEATURES.items():
            if setting in settings and not features.get(feature):
                raise ValueError(problem)
        if "motion_detection" in settings:
            self._require_own_recording_settings(camera, "motion detection")
        if settings.keys() & {"hdr_mode", "mic_volume"}:
            self._cm.require_public_api_key("update camera HDR or microphone volume")
            await self._cm.validate_public_id_portability(
                resource_type="cameras", bootstrap_collection="cameras", public_list_method="get_cameras_public"
            )
        return settings

    @staticmethod
    def _require_own_recording_settings(camera: Dict[str, Any], what: str) -> None:
        if camera.get("useGlobal"):
            raise ValueError(f"Cannot update {what}: this camera follows the console-wide recording settings")

    async def update_camera_settings(self, camera_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Update camera settings. Returns dict with current and proposed state.

        Supported settings keys:
        - ir_led_mode: str (auto, on, off, autoFilterOnly)
        - hdr_mode: str (auto, off, always)
        - mic_enabled: bool
        - mic_volume: int (1-100; public API requires an API key)
        - status_light_on: bool
        - speaker_volume: int (0-100)
        - name: str
        - motion_detection: bool
        """
        camera = await self._read_raw_camera(camera_id)
        settings = await self._validate_settings(camera, settings)

        current_state: Dict[str, Any] = {}
        proposed_changes: Dict[str, Any] = {}

        for key, value in settings.items():
            if key == "ir_led_mode":
                current_state["ir_led_mode"] = section(camera, "ispSettings").get("irLedMode")
                proposed_changes["ir_led_mode"] = value
            elif key == "hdr_mode":
                current_isp_hdr = section(camera, "ispSettings").get("hdrMode")
                current_state["hdr_mode"] = (
                    "off"
                    if not camera.get("hdrMode")
                    else normalize_hdr_mode(current_isp_hdr)
                    if current_isp_hdr
                    else None
                )
                # Normalize so the preview shows what will actually be applied
                # (and rejects invalid values before confirmation).
                proposed_changes["hdr_mode"] = normalize_hdr_mode(value)
            elif key == "mic_enabled":
                current_state["mic_enabled"] = camera.get("isMicEnabled")
                proposed_changes["mic_enabled"] = value
            elif key == "mic_volume":
                current_state["mic_volume"] = camera.get("micVolume")
                proposed_changes["mic_volume"] = value
            elif key == "status_light_on":
                current_state["status_light_on"] = section(camera, "ledSettings").get("isEnabled")
                proposed_changes["status_light_on"] = value
            elif key == "speaker_volume":
                current_state["speaker_volume"] = section(camera, "speakerSettings").get("speakerVolume")
                proposed_changes["speaker_volume"] = value
            elif key == "name":
                current_state["name"] = camera.get("name")
                proposed_changes["name"] = value
            elif key == "motion_detection":
                recording = section(camera, "recordingSettings")
                current_state["motion_detection"] = (
                    recording.get("mode") != RecordingMode.NEVER.value
                    and recording.get("enableMotionDetection") is not False
                )
                proposed_changes["motion_detection"] = value
            else:
                logger.warning("Unknown camera setting key: %s", key)

        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "current_state": current_state,
            "proposed_changes": proposed_changes,
        }

    async def apply_camera_settings(self, camera_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Apply camera settings after confirmation, one request per setting."""
        camera = await self._read_raw_camera(camera_id)
        settings = await self._validate_settings(camera, settings)
        name = camera.get("name")
        applied: List[str] = []
        errors: List[str] = []

        for key, value in settings.items():
            try:
                if key == "hdr_mode":
                    mode = PublicHdrMode.ON if value == "always" else PublicHdrMode(value)
                    await change_public_device(self._cm.client, "cameras", camera_id, {"hdrType": mode.value})
                elif key == "mic_volume":
                    await change_public_device(self._cm.client, "cameras", camera_id, {"micVolume": value})
                elif key in _CAMERA_FIELDS:
                    await change_device(self._cm.client, "cameras", camera_id, _CAMERA_FIELDS[key](value))
                    name = value if key == "name" else name
                else:
                    errors.append(f"Unknown setting: {key}")
                    continue
                applied.append(f"{key}={value}")
            except Exception as exc:
                logger.error("Failed to apply camera setting %s (%s)", key, type(exc).__name__)
                errors.append(f"{key}: {exc}")

        result: Dict[str, Any] = {
            "camera_id": camera_id,
            "camera_name": name,
            "applied": applied,
        }
        if errors:
            result["errors"] = errors

        return result

    async def toggle_recording(self, camera_id: str, enabled: bool) -> Dict[str, Any]:
        """Return current and proposed recording state for preview."""
        camera = await self._read_raw_camera(camera_id)
        self._require_own_recording_settings(camera, "recording")
        current_mode = section(camera, "recordingSettings").get("mode") or "unknown"
        proposed_mode = RecordingMode.ALWAYS.value if enabled else RecordingMode.NEVER.value

        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "current_recording_mode": current_mode,
            "proposed_recording_mode": proposed_mode,
            "is_recording": camera.get("isRecording"),
        }

    async def apply_toggle_recording(self, camera_id: str, enabled: bool) -> Dict[str, Any]:
        """Apply recording mode change after confirmation."""
        camera = await self._read_raw_camera(camera_id)
        self._require_own_recording_settings(camera, "recording")
        mode = RecordingMode.ALWAYS if enabled else RecordingMode.NEVER
        await change_device(self._cm.client, "cameras", camera_id, {"recordingSettings": {"mode": mode.value}})
        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "recording_mode": mode.value,
            "enabled": enabled,
        }

    @staticmethod
    def _find_channel(camera: Dict[str, Any], quality: str) -> Dict[str, Any]:
        """Return the camera channel with a quality name (high/medium/low), ignoring case."""
        named = [channel for channel in camera.get("channels") or [] if channel.get("name")]
        for channel in named:
            if channel["name"].lower() == quality.strip().lower():
                return channel
        raise ValueError(
            "quality is not one of this camera's channels. "
            f"Available channels: {', '.join(channel['name'] for channel in named)}"
        )

    def _rtsp_stream_urls(self, alias: str) -> Dict[str, str]:
        """Build the RTSPS/RTSP URLs for a channel alias from the NVR host."""
        host = str(self._cm.client.bootstrap.nvr.host) if self._cm.client.bootstrap.nvr.host else self._cm.host
        return {
            "rtsps_url": f"rtsps://{host}:7441/{alias}",
            "rtsp_url": f"rtsp://{host}:7447/{alias}",
        }

    async def toggle_rtsp(self, camera_id: str, enabled: bool, quality: str = "high") -> Dict[str, Any]:
        """Return current and proposed RTSP state for a channel (preview)."""
        camera = await self._read_raw_camera(camera_id)
        channel = self._find_channel(camera, quality)
        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "quality": quality,
            "channel_name": channel["name"],
            "current_rtsp_enabled": channel.get("isRtspEnabled"),
            "proposed_rtsp_enabled": enabled,
        }

    async def apply_toggle_rtsp(self, camera_id: str, enabled: bool, quality: str = "high") -> Dict[str, Any]:
        """Enable or disable RTSP publishing on a channel after confirmation.

        Protect replaces the whole channel list on write, so the camera is read
        fresh and the list sent back with this one value changed. The controller
        assigns the alias when RTSP is first enabled, so the camera is read
        again for the resulting stream URLs (redacted at the tool boundary).
        """
        camera = await self._read_raw_camera(camera_id)
        channel = self._find_channel(camera, quality)

        if bool(channel.get("isRtspEnabled")) != enabled:
            channel["isRtspEnabled"] = enabled
            await change_device(self._cm.client, "cameras", camera_id, {"channels": camera["channels"]})
            channel = self._find_channel(await self._read_raw_camera(camera_id), quality)

        result: Dict[str, Any] = {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "quality": quality,
            "channel_name": channel["name"],
            "rtsp_enabled": channel.get("isRtspEnabled"),
        }
        alias = channel.get("rtspAlias")
        if channel.get("isRtspEnabled") and alias:
            result["rtsp_alias"] = alias
            result.update(self._rtsp_stream_urls(alias))
        return result

    # ------------------------------------------------------------------
    # Detection areas (crossing lines, smart-detect zones, loiter zones)
    # ------------------------------------------------------------------

    async def _read_raw_camera(self, camera_id: str) -> Dict[str, Any]:
        """Read a camera uiprotect knows fresh from the NVR, as the console's own JSON."""
        self._get_camera(camera_id)
        return await read_device(self._cm.client, "cameras", camera_id)

    @staticmethod
    def _find_detection_area(raw: Dict[str, Any], kind: str, area_id: str) -> Dict[str, Any]:
        """Return the raw item of ``kind`` with ``area_id``, raising ValueError if absent."""
        for item in raw.get(DETECTION_AREA_KINDS[kind]) or []:
            if str(item.get("id")) == area_id:
                return item
        raise ValueError(f"Camera has no {kind} with id '{area_id}'")

    @staticmethod
    def _check_detection_area_rename(
        raw: Dict[str, Any], kind: str, area_id: str, new_name: str
    ) -> tuple[Dict[str, Any], str]:
        """Validate a rename against the camera's current data; return the item and trimmed name."""
        if kind not in DETECTION_AREA_KINDS:
            raise ValueError(f"Unknown kind '{kind}'. Use one of: {', '.join(DETECTION_AREA_KINDS)}")
        name = new_name.strip() if isinstance(new_name, str) else ""
        if not name:
            raise ValueError("new_name must not be blank")
        item = CameraManager._find_detection_area(raw, kind, area_id)
        if item.get("name") == name:
            return item, name
        for other in raw.get(DETECTION_AREA_KINDS[kind]) or []:
            if other is not item and str(other.get("name") or "").strip().casefold() == name.casefold():
                raise ValueError(f"Another {kind} on this camera is already named '{name}'")
        return item, name

    async def list_camera_detection_areas(self, camera_id: str) -> Dict[str, Any]:
        """List a camera's crossing lines, smart-detect zones and loiter zones."""
        raw = await self._read_raw_camera(camera_id)
        areas: List[Dict[str, Any]] = []
        for kind, key in DETECTION_AREA_KINDS.items():
            for item in raw.get(key) or []:
                area: Dict[str, Any] = {
                    "id": str(item.get("id")),
                    "name": item.get("name"),
                    "kind": kind,
                    "object_types": item.get("objectTypes") or [],
                }
                if kind == "line":
                    area["direction"] = item.get("direction")
                areas.append(area)
        return {"camera_id": camera_id, "camera_name": raw.get("name"), "areas": areas, "count": len(areas)}

    async def rename_camera_detection_area(
        self, camera_id: str, kind: str, area_id: str, new_name: str
    ) -> Dict[str, Any]:
        """Return current and proposed name for a detection area (preview)."""
        raw = await self._read_raw_camera(camera_id)
        item, name = self._check_detection_area_rename(raw, kind, area_id, new_name)
        return {
            "camera_id": camera_id,
            "camera_name": raw.get("name"),
            "kind": kind,
            "area_id": area_id,
            "current_name": item.get("name"),
            "proposed_name": name,
        }

    async def apply_rename_camera_detection_area(
        self, camera_id: str, kind: str, area_id: str, new_name: str
    ) -> Dict[str, Any]:
        """Rename one crossing line, smart-detect zone or loiter zone after confirmation.

        Protect replaces the whole list on write, so the camera is read fresh,
        the matching item's ``name`` is the only value changed, and the whole
        list is sent back. The camera is then read again and every item of the
        list is compared with what was read before; any difference raises.

        Known risk: an edit made in the Protect app to another item of the
        same list between the fresh read and the write is overwritten and is
        not reported; the write sends the list as read, so the read-back
        matches it. The read-back only catches changes the controller makes
        on save.
        """
        raw = await self._read_raw_camera(camera_id)
        item, name = self._check_detection_area_rename(raw, kind, area_id, new_name)
        previous_name = item.get("name")
        result: Dict[str, Any] = {
            "camera_id": camera_id,
            "camera_name": raw.get("name"),
            "kind": kind,
            "area_id": area_id,
            "previous_name": previous_name,
            "name": name,
        }
        if previous_name == name:
            return {**result, "changed": False}

        key = DETECTION_AREA_KINDS[kind]
        expected = copy.deepcopy(raw[key])
        for item in expected:
            if str(item.get("id")) == area_id:
                item["name"] = name
        await change_device(self._cm.client, "cameras", camera_id, {key: expected})

        after = (await self._read_raw_camera(camera_id)).get(key) or []
        problems = self._diff_detection_areas(expected, after)
        if problems:
            raise RuntimeError(
                f"The rename of {kind} '{area_id}' on camera {camera_id} was sent to the NVR, "
                "but the read-back differs from what was sent: " + "; ".join(problems)
            )
        return {**result, "changed": True, "verified": True}

    @staticmethod
    def _diff_detection_areas(expected: List[Dict[str, Any]], actual: List[Dict[str, Any]]) -> List[str]:
        """Describe every difference between two lists of raw detection areas, matched by id."""
        actual_by_id = {str(item.get("id")): item for item in actual}
        problems: List[str] = []
        for want in expected:
            item_id = str(want.get("id"))
            got = actual_by_id.pop(item_id, None)
            if got is None:
                problems.append(f"item {item_id} is missing")
                continue
            for field in sorted(set(want) | set(got)):
                if want.get(field) != got.get(field):
                    problems.append(f"item {item_id} {field}: expected {want.get(field)!r}, got {got.get(field)!r}")
        problems.extend(f"item {item_id} was added" for item_id in actual_by_id)
        return problems

    async def ptz_goto_preset(self, camera_id: str, preset_slot: int) -> Dict[str, Any]:
        """Move a PTZ camera to a named preset position through the public API."""
        camera = await self._read_ptz_camera(camera_id)
        presets = await self._cm.client.get_presets_ptz_camera(camera_id)
        preset_slots = [p.slot for p in presets] if presets else []

        if preset_slots and preset_slot not in preset_slots:
            raise ValueError(f"Preset slot {preset_slot} not found. Available slots: {preset_slots}")

        await self._cm.client.ptz_goto_preset_public(camera_id, slot=preset_slot)

        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "preset_slot": preset_slot,
            "available_presets": [{"slot": p.slot, "name": p.name, "id": p.id} for p in (presets or [])],
        }

    async def ptz_move(
        self, camera_id: str, pan: Optional[float] = None, tilt: Optional[float] = None, duration_ms: int = 250
    ) -> Dict[str, Any]:
        """Move a PTZ camera using the Protect continuous movement API."""
        camera = await self._read_ptz_camera(camera_id)
        x = self._validate_ptz_speed(pan, "pan")
        y = self._validate_ptz_speed(tilt, "tilt")
        duration = self._validate_ptz_duration(duration_ms)

        result: Dict[str, Any] = {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "movement": {"pan": x, "tilt": y, "duration_ms": duration},
        }

        command = await self._send_ptz_continuous(camera_id, x=x, y=y, z=0, duration_ms=duration)
        result["controller_response"] = command["controller_response"]
        result["actions_taken"] = [f"pan={x}", f"tilt={y}", f"duration_ms={duration}"]

        return result

    async def ptz_zoom(self, camera_id: str, zoom_speed: int = 0, duration_ms: int = 250) -> Dict[str, Any]:
        """Zoom a PTZ camera using the Protect continuous movement API."""
        camera = await self._read_ptz_camera(camera_id)
        z = self._validate_ptz_speed(zoom_speed, "zoom_speed")
        duration = self._validate_ptz_duration(duration_ms)

        command = await self._send_ptz_continuous(camera_id, x=0, y=0, z=z, duration_ms=duration)
        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "movement": {"zoom_speed": z, "duration_ms": duration},
            "controller_response": command["controller_response"],
            "actions_taken": [f"zoom_speed={z}", f"duration_ms={duration}"],
        }

    async def reboot_camera(self, camera_id: str) -> Dict[str, Any]:
        """Return camera info for reboot preview."""
        camera = await self._read_raw_camera(camera_id)
        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "state": camera.get("state"),
            "is_connected": camera.get("isConnected"),
            "firmware_version": camera.get("firmwareVersion"),
        }

    async def apply_reboot_camera(self, camera_id: str) -> Dict[str, Any]:
        """Execute camera reboot after confirmation."""
        camera = await self._read_raw_camera(camera_id)
        await self._cm.client.api_request_raw(f"cameras/{camera_id}/reboot", method="post")
        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "status": "reboot_initiated",
        }
