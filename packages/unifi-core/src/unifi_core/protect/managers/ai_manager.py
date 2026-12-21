"""AI device and AI feature-setting reads for UniFi Protect.

Reads the AI Key (``aiprocessors``), AI Ports (``aiports``) and the NVR's
``aiFeatureSettings`` from the private bootstrap document. The public
Integration API has no endpoint for any of these.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable, Dict, List

from uiprotect.exceptions import BadRequest

from unifi_core.policy_gate import PolicyGateChecker
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from unifi_core.protect.models.ai import (
    AiDevice,
    AiPolicy,
    AiSettings,
    ai_device_from_raw,
    ai_policy_from_raw,
    ai_settings_from_raw,
)
from unifi_core.write_verification import settle_readback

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


# uiprotect BadRequest exposes the HTTP status only in its fixed message format.
_POLICY_ENDPOINT_NOT_FOUND = re.compile(
    r"^Request failed: (?:https?://[^/\s]+)?/proxy/protect/api/ai-policies - Status: 404 - Reason:"
)


class AiFeatureUnsupportedError(ValueError):
    """The requested AI capability was absent from this Protect controller."""


# Policies whose OFF switch may discard what they have built (the face or plate
# library, the object index). Protect does not document whether it keeps them,
# so turning one off needs the Protect destructive gate for the ``ai`` category.
# Turning a policy on, or off when it already is, is never refused.
GATED_OFF_AI_POLICIES = frozenset({"faceRecognitionLegacy", "lprLegacy", "objectIndexing"})
AI_GATE_CATEGORY = "ai"


class AiPolicyGateRefused(ValueError):
    """Turning this policy off may discard stored data and the destructive gate is closed."""


class AiPolicyNotToggleable(ValueError):
    """The switch is refused before anything is sent: the policy type is not one a switch may act on,
    or the console does not report exactly one NVR-wide row of it with a boolean switch."""


def ai_policy_off_refusal(policy_type: str, currently_enabled: bool, enabled: bool) -> str | None:
    """Why switching *policy_type* is refused, or ``None`` when it is allowed."""
    if enabled or not currently_enabled or policy_type not in GATED_OFF_AI_POLICIES:
        return None
    checker = PolicyGateChecker("protect")
    if checker.check_destructive(AI_GATE_CATEGORY):
        return None
    category_var, server_var = checker.destructive_env_var_names(AI_GATE_CATEGORY)
    return (
        f"Turning off {policy_type!r} may discard the library or index it has built, and Protect does not "
        f"document whether it is kept. This needs the Protect destructive gate: set {category_var}=true "
        f"(or {server_var}=true). Read-only mode refuses it regardless."
    )


class AiPolicyVerificationError(ValueError):
    """The PATCH was sent, but its outcome could not be confirmed (read-back failed or was malformed)."""


class AiManager:
    """Reads AI Key / AI Port inventory and AI feature settings."""

    def __init__(
        self,
        connection_manager: ProtectConnectionManager,
        *,
        readback_sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        """``readback_sleep`` waits between read-backs while a write settles; tests pass a fake."""
        self._cm = connection_manager
        self._readback_sleep = readback_sleep

    async def _raw_bootstrap(self) -> Dict[str, Any]:
        raw = await self._cm.client.api_request("bootstrap")
        if not isinstance(raw, dict):
            raise ValueError("Protect returned an unexpected bootstrap document.")
        return raw

    async def list_ai_devices(self) -> List[AiDevice]:
        """Return AI Keys first, then AI Ports."""
        raw = await self._raw_bootstrap()
        if "aiprocessors" not in raw and "aiports" not in raw:
            if not isinstance(raw.get("nvr"), dict):
                raise ValueError("Protect bootstrap carried no NVR section.")
            raise AiFeatureUnsupportedError(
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
                if not isinstance(entry, dict):
                    raise ValueError(f"Protect returned an invalid {key} entry ({type(entry).__name__}).")
                devices.append(ai_device_from_raw(entry, kind))
        return devices

    async def get_ai_settings(self) -> AiSettings:
        """Return the NVR-level AI feature switches and their camera scope."""
        raw = await self._raw_bootstrap()
        nvr = raw.get("nvr")
        if not isinstance(nvr, dict):
            raise ValueError("Protect bootstrap carried no NVR section.")
        if "aiFeatureSettings" not in nvr:
            raise AiFeatureUnsupportedError(
                "This Protect version does not report AI feature settings (no aiFeatureSettings)."
            )
        block = nvr["aiFeatureSettings"]
        if not isinstance(block, dict):
            raise ValueError(f"Protect returned unexpected aiFeatureSettings ({type(block).__name__}).")
        return ai_settings_from_raw(nvr)

    async def list_ai_policies(self) -> List[AiPolicy]:
        """Return the NVR AI policies (private ``ai-policies`` endpoint)."""
        try:
            raw = await self._cm.client.api_request("ai-policies")
        except BadRequest as exc:
            if _POLICY_ENDPOINT_NOT_FOUND.match(str(exc)):
                raise AiFeatureUnsupportedError("This Protect version does not expose AI policies.") from None
            raise
        if not isinstance(raw, list):
            raise ValueError("Protect returned an unexpected ai-policies document.")
        return [ai_policy_from_raw(p) for p in raw]

    @staticmethod
    def _require_toggleable(matches: List[AiPolicy], policy_type: str) -> AiPolicy:
        """Exactly one row, with a boolean switch and an explicit empty (NVR-wide) camera scope."""
        if not matches:
            raise AiPolicyNotToggleable(f"This Protect console does not report the {policy_type!r} AI policy.")
        if len(matches) > 1:
            raise AiPolicyNotToggleable(
                f"Protect reports {len(matches)} {policy_type!r} AI policies; refusing to guess which."
            )
        policy = matches[0]
        if not isinstance(policy.enabled, bool):
            raise AiPolicyNotToggleable(
                f"Protect reports no boolean enabled for {policy_type!r}; refusing to change it."
            )
        if policy.camera_ids is None:
            raise AiPolicyNotToggleable(
                f"Protect reports no camera scope for {policy_type!r}; cannot confirm it is NVR-wide."
            )
        if policy.camera_ids:
            raise AiPolicyNotToggleable(
                f"{policy_type!r} is camera-scoped on this console; this tool only switches NVR-wide policies."
            )
        return policy

    async def _current_policy(self, policy_type: str) -> AiPolicy:
        """Return the one NVR-wide policy of this type, refusing anything a toggle cannot safely act on."""
        if policy_type not in TOGGLE_AI_POLICIES:
            raise AiPolicyNotToggleable(
                f"policy_type is not a supported AI policy; supported: {', '.join(TOGGLE_AI_POLICIES)}."
            )
        matches = [p for p in await self.list_ai_policies() if p.type == policy_type]
        return self._require_toggleable(matches, policy_type)

    async def update_ai_policy(self, policy_type: str, enabled: bool) -> Dict[str, Any]:
        """Preview an AI policy switch: current and proposed state, no write."""
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false.")
        current = await self._current_policy(policy_type)
        refusal = ai_policy_off_refusal(policy_type, current.enabled, enabled)
        if refusal:
            raise AiPolicyGateRefused(refusal)
        return {
            "policy_type": policy_type,
            "current_state": {"enabled": current.enabled},
            "proposed_changes": {"enabled": enabled},
        }

    async def _read_back(self, policy_type: str) -> AiPolicy:
        """Read the policy after a sent write; any failure leaves the outcome unknown."""
        try:
            rows = await self.list_ai_policies()
        except Exception as exc:
            raise AiPolicyVerificationError(
                f"Sent the {policy_type!r} change but could not read it back ({exc}); outcome unknown."
            ) from exc
        try:
            return self._require_toggleable([p for p in rows if p.type == policy_type], policy_type)
        except ValueError as exc:
            raise AiPolicyVerificationError(
                f"Sent the {policy_type!r} change but the read-back no longer shows one NVR-wide policy ({exc}); "
                "outcome unknown."
            ) from exc

    async def apply_ai_policy_update(self, policy_type: str, enabled: bool) -> Dict[str, Any]:
        """Switch an AI policy on or off, then read it back until it shows the change.

        A policy already in the requested state is not written (``changed`` is false).
        Raises ``AiPolicyVerificationError`` when the PATCH was sent but the read-back failed
        or no longer shows one NVR-wide policy: the write may or may not have taken effect.
        """
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false.")
        before = await self._current_policy(policy_type)
        if before.enabled is enabled:
            return {
                "policy_type": policy_type,
                "changed": False,
                "previous": {"enabled": before.enabled},
                "current": {"enabled": before.enabled},
            }
        refusal = ai_policy_off_refusal(policy_type, before.enabled, enabled)
        if refusal:
            raise AiPolicyGateRefused(refusal)
        # Raw request: the reply body is unused and may be empty, which the JSON helper would reject.
        await self._cm.client.api_request_raw(f"ai-policies/{policy_type}", method="patch", json={"enabled": enabled})
        settled = await settle_readback(
            lambda: self._read_back(policy_type),
            lambda policy: policy.enabled is enabled,
            sleep=self._readback_sleep,
        )
        if not settled.matched:
            raise ValueError(
                f"Protect accepted the request but {policy_type!r} still reports enabled={settled.value.enabled} "
                f"after waiting {settled.waited_seconds:.1f}s."
            )
        return {
            "policy_type": policy_type,
            "changed": True,
            "previous": {"enabled": before.enabled},
            "current": {"enabled": settled.value.enabled},
        }
