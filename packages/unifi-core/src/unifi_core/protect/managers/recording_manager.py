"""Recording management for UniFi Protect.

Provides methods to query recording status, export video clips, and manage
recordings via the uiprotect API.  Recordings are accessed through cameras
using time-range-based queries rather than discrete recording objects.

Key API surface:
- ``Camera.get_video(start, end, ...)`` -- export MP4 clip (bytes)
- ``recordingSettings``, ``isRecording``, ``hasRecordings`` and ``stats.video``
  of the console's camera JSON -- recording configuration, state and time range
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from unifi_core.protect.managers.console_json import read_device, read_devices, section, video_range

logger = logging.getLogger(__name__)


class RecordingManager:
    """Domain logic for UniFi Protect recordings."""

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

    async def _read_camera(self, camera_id: str) -> Dict[str, Any]:
        """Read a camera uiprotect knows fresh from the NVR, as the console's own JSON."""
        self._get_camera(camera_id)
        return await read_device(self._cm.client, "cameras", camera_id)

    # ------------------------------------------------------------------
    # Read-only methods
    # ------------------------------------------------------------------

    async def get_recording_status(self, camera_id: Optional[str] = None) -> Dict[str, Any]:
        """Return current recording state for one or all cameras.

        For each camera, reports recording mode, whether it is actively
        recording, and available recording time range from stats.
        """
        if camera_id:
            cameras = [await self._read_camera(camera_id)]
        else:
            cameras = await read_devices(self._cm.client, "cameras")
        return {
            "cameras": [self._format_recording_status(camera) for camera in cameras],
            "count": len(cameras),
        }

    @staticmethod
    def _format_recording_status(camera: Dict[str, Any]) -> Dict[str, Any]:
        """Format recording status for a single camera."""
        return {
            "camera_id": camera["id"],
            "camera_name": camera.get("name"),
            "recording_mode": section(camera, "recordingSettings").get("mode"),
            "is_recording": camera.get("isRecording"),
            "has_recordings": camera.get("hasRecordings"),
            "video_stats": video_range(camera) or {},
        }

    async def list_recordings(
        self,
        camera_id: str,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Return recording availability info for a camera in a time range.

        Note: uiprotect does not provide a discrete list of recording segments.
        Instead, recordings are accessible as continuous time ranges.  This
        method reports the available recording time window and whether footage
        exists for the requested period based on camera stats.
        """
        camera = await self._read_camera(camera_id)

        # Default time range: last 24 hours
        if end is None:
            end = datetime.now(tz=start.tzinfo if start and start.tzinfo else None)
        if start is None:
            start = end - timedelta(hours=24)

        available = video_range(camera) or {}
        return {
            "camera_id": camera_id,
            "camera_name": camera.get("name"),
            "requested_start": start.isoformat(),
            "requested_end": end.isoformat(),
            "is_recording": camera.get("isRecording"),
            "has_recordings": camera.get("hasRecordings"),
            "recording_mode": section(camera, "recordingSettings").get("mode"),
            "available_start": available.get("recording_start"),
            "available_end": available.get("recording_end"),
            "note": (
                "UniFi Protect stores recordings as continuous streams, not discrete segments. "
                "Use protect_export_clip to download a specific time range as MP4."
            ),
        }

    async def export_clip(
        self,
        camera_id: str,
        start: datetime,
        end: datetime,
        channel_index: int = 0,
        fps: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Export a video clip from a camera for a given time range.

        Returns metadata about the export.  The actual video bytes are large
        and not suitable for MCP tool responses; this method returns size and
        availability information.

        For timelapse exports, pass ``fps`` (e.g., 4 for 60x, 8 for 120x,
        20 for 300x, 40 for 600x).
        """
        camera = self._get_camera(camera_id)

        duration = end - start
        if duration.total_seconds() <= 0:
            raise ValueError("End time must be after start time.")
        if duration.total_seconds() > 7200:  # 2 hours max
            raise ValueError("Maximum export duration is 2 hours. Please specify a shorter range.")

        # Build kwargs for the API call
        kwargs: Dict[str, Any] = {
            "start": start,
            "end": end,
            "channel_index": channel_index,
        }
        if fps is not None:
            kwargs["fps"] = fps

        # Attempt the export
        video_bytes = await camera.get_video(**kwargs)

        if video_bytes is None:
            return {
                "camera_id": camera_id,
                "camera_name": camera.name,
                "exported": False,
                "message": "No recording available for the requested time range.",
                "start": start.isoformat(),
                "end": end.isoformat(),
            }

        return {
            "camera_id": camera_id,
            "camera_name": camera.name,
            "exported": True,
            "size_bytes": len(video_bytes),
            "duration_seconds": int(duration.total_seconds()),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "channel_index": channel_index,
            "is_timelapse": fps is not None,
            "fps": fps,
            "content_type": "video/mp4",
            "note": (
                "Video clip exported successfully. The clip data is available "
                "but too large to include inline. Use the Protect web UI or "
                "a direct API call to download the file."
            ),
        }

    # ------------------------------------------------------------------
    # Mutation methods (preview/confirm pattern)
    # ------------------------------------------------------------------

    async def delete_recording(
        self,
        camera_id: str,
        start: datetime,
        end: datetime,
    ) -> Dict[str, Any]:
        """Return preview data for deleting recordings in a time range.

        Note: uiprotect does not expose a public API for deleting individual
        recording segments.  Recording retention is managed at the NVR level
        via storage settings.  This method returns a preview explaining the
        limitation.
        """
        camera = self._get_camera(camera_id)

        return {
            "camera_id": camera_id,
            "camera_name": camera.name,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "supported": False,
            "message": (
                "Individual recording deletion is not supported by the uiprotect API. "
                "Recording retention is managed automatically by the NVR based on "
                "storage capacity and retention settings. Use the Protect web UI "
                "to manage storage settings."
            ),
        }

    # TODO: generate_timelapse is not a separate API in uiprotect.
    # Timelapse exports are supported via Camera.get_video(fps=N).
    # This is exposed through the export_clip method with the fps parameter.
