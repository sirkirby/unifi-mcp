"""Test helpers for actions with a risk class or a core check."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

from unifi_api.services.preview_tokens import PreviewTokenStore, request_digest
from unifi_core.protect.models.ai import AiPolicy

# The manager methods RISK_ASSESSORS call, with a passing result.
CORE_CHECK_RESULTS: dict[str, Any] = {
    "preview_device_ip_settings": {"current": {}, "ip": None, "reachability": {"checks": []}},
    "assess_network_change": {"checks": []},
    "assess_radio_update": {"checks": []},
    "assess_outlet_state": {"checks": []},
    "plan_port_overrides": {"reachability": {"checks": []}},
    "assess_port_profile_change": {"checks": []},
    "check_autobackup_retention": None,
    # An NVR-wide policy that is off: switching it on or off is never refused.
    "list_ai_policies": [AiPolicy(type="faceRecognitionLegacy", enabled=False, camera_ids=[])],
}


def stub_core_checks(manager: Any) -> Any:
    """Give a mock manager passing core checks, so a dispatch test reaches the write it is about."""
    for name, result in CORE_CHECK_RESULTS.items():
        setattr(manager, name, AsyncMock(return_value=result))
    return manager


def issued_token(
    store: PreviewTokenStore,
    *,
    tool_name: str,
    args: dict[str, Any],
    controller_id: str = "cid",
    site: str = "default",
    key_id: str = "",
) -> str:
    """A token as a preview of this exact request would have issued it."""
    return store.issue(
        request_digest(tool_name=tool_name, controller_id=controller_id, site=site, key_id=key_id, args=args)
    )


def confirm_kwargs(tool_name: str, args: dict[str, Any], **binding: Any) -> dict[str, Any]:
    """``dispatch_action`` keyword arguments that let a forced-preview action confirm."""
    store = PreviewTokenStore()
    return {
        "preview_tokens": store,
        "preview_token": issued_token(store, tool_name=tool_name, args=args, **binding),
    }
