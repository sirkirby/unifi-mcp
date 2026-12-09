"""Shared field models for Protect AI devices and AI feature settings.

- ``protect_list_ai_devices`` → ``AiDeviceList`` of ``AiDevice`` rows (AI Key / AI Port)
- ``protect_get_ai_settings`` → ``AiSettings`` of ``AiFeatureSetting`` rows
- ``protect_list_ai_policies`` → ``AiPolicyList`` of ``AiPolicy`` rows

All shapes are read-only. Network identifiers (MAC, host, GUID) are deliberately not
part of the models.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from unifi_core.core_model import CoreModel

_RO = {"mutable": False}

# Feature settings the NVR reports under ``aiFeatureSettings``, keyed by the agent-facing name.
AI_FEATURE_KEYS = {
    "face_recognition": "faceRecognitionSettings",
    "face_enhance": "faceEnhanceSettings",
    "license_plate_recognition": "licensePlateRecognitionSettings",
    "recognize_anything": "recognizeAnythingSettings",
    "speech_to_text": "speechToTextSettings",
    "ai_summary": "aiSummarySettings",
    "deep_understanding": "deepUnderstandingSettings",
}


class AiDevice(CoreModel):
    """One AI Key (``ai_key``) or AI Port (``ai_port``) adopted by Protect."""

    id: Optional[str] = Field(default=None, description="Device ID", json_schema_extra=_RO)
    kind: Optional[str] = Field(default=None, description="'ai_key' or 'ai_port'", json_schema_extra=_RO)
    name: Optional[str] = Field(default=None, description="Display name", json_schema_extra=_RO)
    type: Optional[str] = Field(default=None, description="Device type, e.g. UP-AI-KEY", json_schema_extra=_RO)
    market_name: Optional[str] = Field(default=None, description="Marketing name", json_schema_extra=_RO)
    state: Optional[str] = Field(default=None, description="Connection state", json_schema_extra=_RO)
    is_connected: Optional[bool] = Field(default=None, description="Connected to the NVR", json_schema_extra=_RO)
    is_adopted: Optional[bool] = Field(default=None, description="Adopted by this NVR", json_schema_extra=_RO)
    is_updating: Optional[bool] = Field(default=None, description="Firmware update in progress", json_schema_extra=_RO)
    firmware_version: Optional[str] = Field(default=None, description="Installed firmware", json_schema_extra=_RO)
    latest_firmware_version: Optional[str] = Field(
        default=None, description="Latest firmware the NVR knows about", json_schema_extra=_RO
    )
    is_third_party: Optional[bool] = Field(
        default=None, description="True for a virtual/third-party AI device", json_schema_extra=_RO
    )
    connected_since: Optional[int] = Field(
        default=None, description="Epoch milliseconds of the current connection start", json_schema_extra=_RO
    )
    paired_camera_ids: Optional[List[str]] = Field(
        default=None, description="AI Port only: camera IDs paired to this port", json_schema_extra=_RO
    )
    paired_camera_count: Optional[int] = Field(
        default=None, description="AI Port only: number of paired cameras", json_schema_extra=_RO
    )
    capacity_points: Optional[float] = Field(
        default=None, description="AI Port only: reported capacity points", json_schema_extra=_RO
    )


class AiDeviceList(CoreModel):
    devices: List[AiDevice] = Field(default_factory=list, json_schema_extra=_RO)
    count: int = Field(default=0, json_schema_extra=_RO)


class AiFeatureSetting(CoreModel):
    """One NVR-level AI feature switch and its camera scope."""

    feature: str = Field(description="Agent-facing feature name", json_schema_extra=_RO)
    enabled: Optional[bool] = Field(default=None, description="Feature switch", json_schema_extra=_RO)
    all_cameras: Optional[bool] = Field(default=None, description="Applies to every camera", json_schema_extra=_RO)
    camera_ids: Optional[List[str]] = Field(
        default=None, description="Camera IDs in scope when all_cameras is false", json_schema_extra=_RO
    )


class AiSettings(CoreModel):
    features: List[AiFeatureSetting] = Field(default_factory=list, json_schema_extra=_RO)
    smart_detection: Optional[Dict[str, Any]] = Field(
        default=None,
        description="NVR smart-detection switches (allowlisted scalar fields only)",
        json_schema_extra=_RO,
    )
    ai_reporting_enabled: Optional[bool] = Field(default=None, description="NVR AI reporting", json_schema_extra=_RO)


class AiPolicy(CoreModel):
    """One NVR AI policy from the private ``ai-policies`` endpoint."""

    type: str = Field(description="Policy type, e.g. aiSummary", json_schema_extra=_RO)
    enabled: Optional[bool] = Field(default=None, description="Policy switch", json_schema_extra=_RO)
    camera_ids: Optional[List[str]] = Field(
        default=None,
        description="Camera IDs the policy is limited to; empty means NVR-wide, null means Protect reported no scope",
        json_schema_extra=_RO,
    )


class AiPolicyList(CoreModel):
    policies: List[AiPolicy] = Field(default_factory=list, json_schema_extra=_RO)
    count: int = Field(default=0, json_schema_extra=_RO)


# Scalar NVR ``smartDetection`` fields surfaced as-is; anything else in the block is dropped.
SMART_DETECTION_FIELDS = (
    "enable",
    "faceRecognition",
    "licensePlateRecognition",
    "precision",
    "ulpUserFaceGroupLinking",
)


def _s(v: Any) -> Optional[str]:
    return None if v is None else str(v)


def _optional_bool(value: Any, field: str) -> Optional[bool]:
    if value is None or isinstance(value, bool):
        return value
    raise ValueError(f"Protect reported a non-boolean {field} ({type(value).__name__}).")


def camera_ids(value: Any, field: str) -> Optional[List[str]]:
    """Validate a camera-ID list. ``None`` stays ``None``; anything but a list of IDs is an error.

    Entries may be plain ID strings or objects carrying a string ``id``; only the ID is kept,
    so no other field of a camera object can leak through.
    """
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError(f"Protect reported {field} as {type(value).__name__}, expected a list of camera IDs.")
    ids: List[str] = []
    for item in value:
        if isinstance(item, str):
            ids.append(item)
        elif isinstance(item, dict) and isinstance(item.get("id"), str):
            ids.append(item["id"])
        else:
            raise ValueError(f"Protect reported an invalid camera entry in {field} ({type(item).__name__}).")
    return ids


def _connection_status(raw: dict) -> Optional[bool]:
    """Prefer ``isConnected``; fall back to ``state``; ``None`` when neither reports a status."""
    if raw.get("isConnected") is not None:
        return _optional_bool(raw["isConnected"], "isConnected")
    state = raw.get("state")
    if state is None:
        return None
    return state == "CONNECTED"


def ai_device_from_raw(raw: dict, kind: str) -> AiDevice:
    """Shape one raw bootstrap ``aiprocessors`` / ``aiports`` entry."""
    is_port = kind == "ai_port"
    paired = camera_ids(raw.get("pairedCameras"), "pairedCameras") if is_port else None
    return AiDevice(
        id=_s(raw.get("id")),
        kind=kind,
        name=_s(raw.get("name") or raw.get("displayName")),
        type=_s(raw.get("type")),
        market_name=_s(raw.get("marketName")),
        state=_s(raw.get("state")),
        is_connected=_connection_status(raw),
        is_adopted=_optional_bool(raw.get("isAdopted"), "isAdopted"),
        is_updating=_optional_bool(raw.get("isUpdating"), "isUpdating"),
        firmware_version=_s(raw.get("firmwareVersion")),
        latest_firmware_version=_s(raw.get("latestFirmwareVersion")),
        is_third_party=_optional_bool(raw.get("isThirdPartyDevice"), "isThirdPartyDevice"),
        connected_since=raw.get("connectedSince"),
        paired_camera_ids=paired,
        paired_camera_count=len(paired) if paired is not None else None,
        capacity_points=raw.get("aiPortCapacityPoints") if is_port else None,
    )


def _smart_detection(value: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(value, dict):
        return None
    return {
        k: value[k]
        for k in SMART_DETECTION_FIELDS
        if k in value and (value[k] is None or isinstance(value[k], (bool, str, int, float)))
    }


def ai_policy_from_raw(raw: Any) -> AiPolicy:
    """Shape one ``ai-policies`` row; a row without a type or with a non-boolean switch is an error.

    ``camera_ids`` stays ``None`` when Protect does not report a scope: unknown, not NVR-wide.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"Protect returned an invalid ai-policies entry ({type(raw).__name__}).")
    policy_type = raw.get("type")
    if not isinstance(policy_type, str):
        raise ValueError("Protect returned an ai-policies entry without a policy type.")
    enabled = raw.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        raise ValueError(f"Protect reported a non-boolean enabled for {policy_type!r} ({type(enabled).__name__}).")
    return AiPolicy(
        type=policy_type, enabled=enabled, camera_ids=camera_ids(raw.get("cameras"), f"{policy_type}.cameras")
    )


def ai_settings_from_raw(nvr: dict) -> AiSettings:
    """Shape ``nvr.aiFeatureSettings`` plus the NVR smart-detection flags.

    A missing section or a missing/null feature yields no row; a present feature that is
    not an object, or carries a malformed switch or camera list, is an error.
    """
    block = nvr.get("aiFeatureSettings")
    if block is None:
        block = {}
    if not isinstance(block, dict):
        raise ValueError(f"Protect returned unexpected aiFeatureSettings ({type(block).__name__}).")
    rows: List[AiFeatureSetting] = []
    for name, key in AI_FEATURE_KEYS.items():
        item = block.get(key)
        if item is None:
            continue
        if not isinstance(item, dict):
            raise ValueError(f"Protect returned unexpected {key} ({type(item).__name__}).")
        rows.append(
            AiFeatureSetting(
                feature=name,
                enabled=_optional_bool(item.get("enabled"), f"{key}.enabled"),
                all_cameras=_optional_bool(item.get("allCameras"), f"{key}.allCameras"),
                camera_ids=camera_ids(item.get("cameras"), f"{key}.cameras"),
            )
        )
    return AiSettings(
        features=rows,
        smart_detection=_smart_detection(nvr.get("smartDetection")),
        ai_reporting_enabled=_optional_bool(nvr.get("isAiReportingEnabled"), "isAiReportingEnabled"),
    )
