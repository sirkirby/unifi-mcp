"""Shared field models for Protect AI devices and AI feature settings.

- ``protect_list_ai_devices`` → ``AiDeviceList`` of ``AiDevice`` rows (AI Key / AI Port)
- ``protect_get_ai_settings`` → ``AiSettings`` of ``AiFeatureSetting`` rows

All shapes are read-only. Network identifiers (MAC, host, GUID) are deliberately not
part of the models.
"""

from __future__ import annotations

from typing import Any, List, Optional

from pydantic import BaseModel, Field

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


class AiDevice(BaseModel):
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


class AiDeviceList(BaseModel):
    devices: List[AiDevice] = Field(default_factory=list, json_schema_extra=_RO)
    count: int = Field(default=0, json_schema_extra=_RO)


class AiFeatureSetting(BaseModel):
    """One NVR-level AI feature switch and its camera scope."""

    feature: str = Field(description="Agent-facing feature name", json_schema_extra=_RO)
    enabled: Optional[bool] = Field(default=None, description="Feature switch", json_schema_extra=_RO)
    all_cameras: Optional[bool] = Field(default=None, description="Applies to every camera", json_schema_extra=_RO)
    camera_ids: Optional[List[str]] = Field(
        default=None, description="Camera IDs in scope when all_cameras is false", json_schema_extra=_RO
    )


class AiSettings(BaseModel):
    features: List[AiFeatureSetting] = Field(default_factory=list, json_schema_extra=_RO)
    smart_detection: Optional[Any] = Field(
        default=None, description="NVR smartDetection block (JSON pass-through)", json_schema_extra=_RO
    )
    ai_reporting_enabled: Optional[bool] = Field(default=None, description="NVR AI reporting", json_schema_extra=_RO)


def _s(v: Any) -> Optional[str]:
    return None if v is None else str(v)


def _connection_status(raw: dict) -> Optional[bool]:
    """Prefer ``isConnected``; fall back to ``state``; ``None`` when neither reports a status."""
    if raw.get("isConnected") is not None:
        return raw["isConnected"]
    state = raw.get("state")
    if state is None:
        return None
    return state == "CONNECTED"


def ai_device_from_raw(raw: dict, kind: str) -> AiDevice:
    """Shape one raw bootstrap ``aiprocessors`` / ``aiports`` entry."""
    paired = raw.get("pairedCameras")
    is_port = kind == "ai_port"
    return AiDevice(
        id=_s(raw.get("id")),
        kind=kind,
        name=_s(raw.get("name") or raw.get("displayName")),
        type=_s(raw.get("type")),
        market_name=_s(raw.get("marketName")),
        state=_s(raw.get("state")),
        is_connected=_connection_status(raw),
        is_adopted=raw.get("isAdopted"),
        is_updating=raw.get("isUpdating"),
        firmware_version=_s(raw.get("firmwareVersion")),
        latest_firmware_version=_s(raw.get("latestFirmwareVersion")),
        is_third_party=raw.get("isThirdPartyDevice"),
        connected_since=raw.get("connectedSince"),
        paired_camera_ids=[str(c) for c in paired] if is_port and isinstance(paired, list) else None,
        paired_camera_count=len(paired) if is_port and isinstance(paired, list) else None,
        capacity_points=raw.get("aiPortCapacityPoints") if is_port else None,
    )


def ai_settings_from_raw(nvr: dict) -> AiSettings:
    """Shape ``nvr.aiFeatureSettings`` plus the NVR smart-detection flags."""
    block = nvr.get("aiFeatureSettings")
    if not isinstance(block, dict):
        block = {}  # AiManager rejects invalid sections before shaping; keep the shaper total.
    rows: List[AiFeatureSetting] = []
    for name, key in AI_FEATURE_KEYS.items():
        item = block.get(key)
        if not isinstance(item, dict):
            continue
        cams = item.get("cameras")
        rows.append(
            AiFeatureSetting(
                feature=name,
                enabled=item.get("enabled"),
                all_cameras=item.get("allCameras"),
                camera_ids=[str(c) for c in cams] if isinstance(cams, list) else None,
            )
        )
    return AiSettings(
        features=rows,
        smart_detection=nvr.get("smartDetection"),
        ai_reporting_enabled=nvr.get("isAiReportingEnabled"),
    )
