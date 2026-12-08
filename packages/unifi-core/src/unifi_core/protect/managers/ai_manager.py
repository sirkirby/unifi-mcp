"""AI device and AI feature-setting reads for UniFi Protect.

Reads the AI Key (``aiprocessors``), AI Ports (``aiports``) and the NVR's
``aiFeatureSettings`` from the private bootstrap document. The public
Integration API has no endpoint for any of these.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from unifi_core.protect.models.ai import AiDevice, AiSettings, ai_device_from_raw, ai_settings_from_raw

logger = logging.getLogger(__name__)

# Policies that are a plain on/off switch for the whole NVR. Camera-scoped and
# re-verification policies carry extra fields and are not writable through this manager.
TOGGLE_AI_POLICIES = (
    "objectIndexing",
    "aiSummary",
    "speechToText",
    "lprLegacy",
    "faceRecognitionLegacy",
    "deepUnderstanding",
)


class AiManager:
    """Reads AI Key / AI Port inventory and AI feature settings."""

    def __init__(self, connection_manager: ProtectConnectionManager) -> None:
        self._cm = connection_manager

    async def _raw_bootstrap(self) -> Dict[str, Any]:
        raw = await self._cm.client.api_request("bootstrap")
        if not isinstance(raw, dict):
            raise ValueError("Protect returned an unexpected bootstrap document.")
        return raw

    async def list_ai_devices(self) -> List[AiDevice]:
        """Return AI Keys first, then AI Ports."""
        raw = await self._raw_bootstrap()
        if "aiprocessors" not in raw and "aiports" not in raw:
            raise ValueError(
                "This Protect version does not report AI devices (no aiprocessors or aiports in bootstrap)."
            )
        devices: List[AiDevice] = []
        for key, kind in (("aiprocessors", "ai_key"), ("aiports", "ai_port")):
            if key not in raw:
                continue
            collection = raw[key]
            if not isinstance(collection, list):
                # A present-but-invalid collection is a bad controller response, not "no hardware".
                raise ValueError(f"Protect returned an unexpected {key} collection ({type(collection).__name__}).")
            for entry in collection:
                if isinstance(entry, dict):
                    devices.append(ai_device_from_raw(entry, kind))
        return devices

    async def get_ai_settings(self) -> AiSettings:
        """Return the NVR-level AI feature switches and their camera scope."""
        raw = await self._raw_bootstrap()
        nvr = raw.get("nvr")
        if not isinstance(nvr, dict):
            raise ValueError("Protect bootstrap carried no NVR section.")
        if "aiFeatureSettings" not in nvr:
            raise ValueError("This Protect version does not report AI feature settings (no aiFeatureSettings).")
        block = nvr["aiFeatureSettings"]
        if not isinstance(block, dict):
            raise ValueError(f"Protect returned unexpected aiFeatureSettings ({type(block).__name__}).")
        return ai_settings_from_raw(nvr)

    async def list_ai_policies(self) -> List[Dict[str, Any]]:
        """Return the NVR AI policies (private ``ai-policies`` endpoint)."""
        raw = await self._cm.client.api_request("ai-policies")
        if not isinstance(raw, list):
            raise ValueError("Protect returned an unexpected ai-policies document.")
        return [
            {"type": p.get("type"), "enabled": p.get("enabled"), "cameras": list(p.get("cameras") or [])}
            for p in raw
            if isinstance(p, dict)
        ]

    async def _current_policy(self, policy_type: str) -> Dict[str, Any]:
        if policy_type not in TOGGLE_AI_POLICIES:
            raise ValueError(f"Unsupported AI policy {policy_type!r}; supported: {', '.join(TOGGLE_AI_POLICIES)}.")
        for policy in await self.list_ai_policies():
            if policy["type"] == policy_type:
                return policy
        raise ValueError(f"This Protect console does not report the {policy_type!r} AI policy.")

    async def update_ai_policy(self, policy_type: str, enabled: bool) -> Dict[str, Any]:
        """Preview an AI policy switch: current and proposed state, no write."""
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false.")
        current = await self._current_policy(policy_type)
        return {
            "policy_type": policy_type,
            "current_state": {"enabled": current["enabled"]},
            "proposed_changes": {"enabled": enabled},
        }

    async def apply_ai_policy_update(self, policy_type: str, enabled: bool) -> Dict[str, Any]:
        """Switch an AI policy on or off, then read it back."""
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false.")
        before = await self._current_policy(policy_type)
        await self._cm.client.api_request(f"ai-policies/{policy_type}", method="patch", json={"enabled": enabled})
        after: Optional[Dict[str, Any]] = await self._current_policy(policy_type)
        if after["enabled"] is not enabled:
            raise ValueError(
                f"Protect accepted the request but {policy_type!r} still reports enabled={after['enabled']}."
            )
        return {
            "policy_type": policy_type,
            "previous": {"enabled": before["enabled"]},
            "current": {"enabled": after["enabled"]},
        }
