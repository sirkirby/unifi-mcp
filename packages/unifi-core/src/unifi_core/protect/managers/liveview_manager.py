"""Liveview management for UniFi Protect.

Provides methods to list, create, and delete liveview configurations. They
are read from the console's JSON.

Liveviews are multi-camera layout configurations used by the Protect app
and UniFi Viewport devices.  Each liveview has:
- A name and layout grid size
- A list of slots, each containing camera IDs and cycle settings
- An owner (user who created it)
- Global/default flags

uiprotect has no call to create or delete a liveview.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from unifi_core.protect.managers.console_json import read_device, read_devices

logger = logging.getLogger(__name__)


class LiveviewManager:
    """Domain logic for UniFi Protect liveviews."""

    def __init__(self, connection_manager: ProtectConnectionManager) -> None:
        self._cm = connection_manager

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _read_liveview(self, liveview_id: str) -> Dict[str, Any]:
        """Read a liveview uiprotect knows fresh from the NVR, as the console's own JSON."""
        if liveview_id not in self._cm.client.bootstrap.liveviews:
            raise UniFiNotFoundError("liveview", liveview_id)
        return await read_device(self._cm.client, "liveviews", liveview_id)

    @staticmethod
    def _format_liveview_summary(liveview: Dict[str, Any]) -> Dict[str, Any]:
        """Format a liveview into a summary dict with essential fields."""
        slots = [
            {
                "camera_ids": slot.get("cameras") or [],
                "cycle_mode": slot.get("cycleMode"),
                "cycle_interval": slot.get("cycleInterval"),
            }
            for slot in liveview.get("slots") or []
        ]
        return {
            "id": liveview["id"],
            "name": liveview.get("name"),
            "is_default": liveview.get("isDefault"),
            "is_global": liveview.get("isGlobal"),
            "layout": liveview.get("layout"),
            "owner_id": liveview.get("owner"),
            "slots": slots,
            "slot_count": len(slots),
            "camera_count": sum(len(slot["camera_ids"]) for slot in slots),
        }

    # ------------------------------------------------------------------
    # Read-only methods
    # ------------------------------------------------------------------

    async def list_liveviews(self) -> List[Dict[str, Any]]:
        """Return all liveviews as summary dicts."""
        return [self._format_liveview_summary(row) for row in await read_devices(self._cm.client, "liveviews")]

    # ------------------------------------------------------------------
    # Mutation methods (preview / apply)
    # ------------------------------------------------------------------

    async def create_liveview(self, name: str, camera_ids: List[str]) -> Dict[str, Any]:
        """Return preview data for creating a new liveview.

        Note: uiprotect does not expose a public create_liveview API method.
        Liveview creation requires either the internal REST API or the
        save_device pattern which is not well-suited for new object creation.

        This method validates the input and returns a preview of what would
        be created.
        """
        # Validate camera IDs exist
        cameras = self._cm.client.bootstrap.cameras
        valid_ids: List[str] = []
        invalid_ids: List[str] = []
        for cid in camera_ids:
            if cid in cameras:
                valid_ids.append(cid)
            else:
                invalid_ids.append(cid)

        return {
            "name": name,
            "camera_ids": valid_ids,
            "invalid_camera_ids": invalid_ids,
            "camera_count": len(valid_ids),
            "supported": False,
            "message": (
                "Liveview creation is not directly supported by the uiprotect Python API. "
                "Liveviews are typically created through the Protect web UI or the UniFi OS "
                "REST API. The camera IDs have been validated and are listed above."
            ),
        }

    async def delete_liveview(self, liveview_id: str) -> Dict[str, Any]:
        """Return preview data for deleting a liveview.

        Note: uiprotect does not expose a public delete_liveview API method.
        This returns information about the liveview and the limitation.
        """
        liveview = await self._read_liveview(liveview_id)

        return {
            "liveview_id": liveview_id,
            "liveview_name": liveview.get("name"),
            "is_default": liveview.get("isDefault"),
            "is_global": liveview.get("isGlobal"),
            "slot_count": len(liveview.get("slots") or []),
            "supported": False,
            "message": (
                "Liveview deletion is not directly supported by the uiprotect Python API. "
                "Liveviews can be deleted through the Protect web UI or the UniFi OS REST API."
            ),
        }
