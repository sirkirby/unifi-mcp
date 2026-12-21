"""Pydantic input models for Protect action tools.

Action tools (PTZ control, reboot, toggle, alarm arm/disarm, trigger,
export, delete, acknowledge) take typed action parameters rather than
a round-trip domain object. Each input class lives here.

The class-level ``__action_input__`` flag marks these as out-of-scope
for the cross-layer field-symmetry test — they have no Strawberry read
shape to compare against. Tools import the relevant input class and
validate kwargs via ``ToolInput(**kwargs)`` at the top of the body.
"""

from __future__ import annotations

import re
from typing import Any, ClassVar, Literal, Optional

from pydantic import ConfigDict, Field, field_validator

from unifi_core.core_model import CoreModel


class PtzMoveInput(CoreModel):
    """Input for ``protect_ptz_move``."""

    __action_input__: ClassVar[bool] = True

    camera_id: str = Field(description="Camera UUID of a PTZ-capable camera")
    pan: Optional[float] = Field(default=None, ge=-1000, le=1000, description="Pan speed (-1000..1000); 0 stops")
    tilt: Optional[float] = Field(default=None, ge=-1000, le=1000, description="Tilt speed (-1000..1000); 0 stops")
    duration_ms: int = Field(default=250, ge=0, le=5000, description="Movement duration before auto-stop (ms)")


class PtzZoomInput(CoreModel):
    """Input for ``protect_ptz_zoom``."""

    __action_input__: ClassVar[bool] = True

    camera_id: str = Field(description="Camera UUID of a PTZ-capable camera")
    zoom_speed: int = Field(default=0, ge=-1000, le=1000, description="Zoom speed (-1000..1000); 0 stops")
    duration_ms: int = Field(default=250, ge=0, le=5000, description="Zoom duration before auto-stop (ms)")


class PtzPresetInput(CoreModel):
    """Input for ``protect_ptz_preset``."""

    __action_input__: ClassVar[bool] = True

    camera_id: str = Field(description="Camera UUID of a PTZ-capable camera")
    preset_slot: int = Field(ge=0, description="Preset slot number to move the camera to")


class RebootCameraInput(CoreModel):
    """Input for ``protect_reboot_camera``."""

    __action_input__: ClassVar[bool] = True

    camera_id: str = Field(description="Camera UUID")


class ToggleRecordingInput(CoreModel):
    """Input for ``protect_toggle_recording``."""

    __action_input__: ClassVar[bool] = True

    camera_id: str = Field(description="Camera UUID")
    enabled: bool = Field(description="True enables recording (always); False disables (never)")


class ToggleRtspInput(CoreModel):
    """Input for ``protect_toggle_rtsp``."""

    __action_input__: ClassVar[bool] = True

    camera_id: str = Field(description="Camera UUID")
    enabled: bool = Field(description="True publishes an RTSP/RTSPS stream on the channel; False stops publishing it")
    quality: Literal["high", "medium", "low"] = Field(
        default="high",
        description="Channel quality to toggle: high, medium, or low",
    )


class RenameCameraDetectionAreaInput(CoreModel):
    """Input for ``protect_rename_camera_detection_area``."""

    __action_input__: ClassVar[bool] = True

    camera_id: str = Field(description="Camera UUID")
    kind: Literal["line", "zone", "loiter_zone"] = Field(
        description="Kind of area: line (crossing line), zone (smart-detect zone) or loiter_zone"
    )
    area_id: str = Field(description="Area id from protect_list_camera_detection_areas")
    new_name: str = Field(description="New name for the area")


class AlarmArmInput(CoreModel):
    """Input for ``protect_alarm_arm``."""

    __action_input__: ClassVar[bool] = True

    profile_id: Optional[str] = Field(
        default=None,
        description="Arm profile id or name; omit for the only profile (legacy: the selected profile)",
    )


class AlarmDisarmInput(CoreModel):
    """Input for ``protect_alarm_disarm``."""

    __action_input__: ClassVar[bool] = True

    profile_id: Optional[str] = Field(
        default=None,
        description="Arm profile id or name to disarm; omit to disarm every active profile (legacy: system-wide)",
    )


class AlarmGetRuleInput(CoreModel):
    """Input for ``protect_alarm_get_rule``."""

    __action_input__: ClassVar[bool] = True

    rule_id: str = Field(description="Alarm rule (automation) id")


class AlarmUpdateRuleInput(CoreModel):
    """Input for ``protect_alarm_update_rule``.

    Protect's PATCH endpoint requires the full rule payload, so ``body``
    is the complete rule dict (typically produced by reading via
    ``protect_alarm_get_rule`` and mutating the returned dict).
    """

    __action_input__: ClassVar[bool] = True

    rule_id: str = Field(description="Alarm rule (automation) id")
    body: dict = Field(
        description=(
            "Full rule payload (Protect rejects partial bodies). "
            "Read-modify-write: call protect_alarm_get_rule, mutate, pass back here."
        )
    )


class AlarmCreateRuleInput(CoreModel):
    """Input for ``protect_alarm_create_rule``.

    The tool layer translates snake_case keys in ``body`` (as returned by
    ``protect_alarm_get_rule``) to the camelCase shape the controller
    requires on POST, so a natural read-modify-write flow works for clone-
    style creates. Both casings of a field are accepted; the camelCase
    value wins if both are present.
    """

    __action_input__: ClassVar[bool] = True

    body: dict = Field(
        description=(
            "Full rule payload matching the Protect automations schema "
            "(name, enable, sources, conditions, actions, cooldown). "
            "Server assigns the id and returns the created rule. "
            "``actions`` MUST be a non-empty list -- the controller accepts "
            "an empty actions list but the resulting rule cannot be opened "
            "in the Protect UI."
        )
    )


class AlarmDeleteRuleInput(CoreModel):
    """Input for ``protect_alarm_delete_rule``."""

    __action_input__: ClassVar[bool] = True

    rule_id: str = Field(description="Alarm rule (automation) id to delete")


# The id becomes one segment of the Integration API path. uiprotect quotes it,
# but "." and ".." stay whole segments and move the request to another path.
_NOT_ONE_SEGMENT = re.compile(r"[/\\?#%\x00-\x1f\x7f]")
_WEBHOOK_ID_RULE = "must not be '.' or '..' or contain / \\ ? # % or control characters"


def require_alarm_webhook_id(value: Any) -> str:
    """Return ``value`` if it is a usable alarm webhook id, else raise ``ValueError`` without echoing it."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("trigger_id is required")
    if value in (".", "..") or _NOT_ONE_SEGMENT.search(value):
        raise ValueError(f"trigger_id {_WEBHOOK_ID_RULE}")
    return value


class AlarmFireWebhookInput(CoreModel):
    """Input for ``protect_alarm_fire_webhook``."""

    __action_input__: ClassVar[bool] = True
    model_config = ConfigDict(hide_input_in_errors=True)

    trigger_id: str = Field(
        description=(
            "The alarm rule's own webhook id: the data.webhook value set on its Webhook trigger. "
            "This is not a trigger_id from protect_alarm_get_catalog such as protect:webhook.webhook."
        )
    )

    @field_validator("trigger_id", mode="before")
    @classmethod
    def _validate_trigger_id(cls, value: Any) -> str:
        return require_alarm_webhook_id(value)


class TriggerChimeInput(CoreModel):
    """Input for ``protect_trigger_chime``."""

    __action_input__: ClassVar[bool] = True

    chime_id: str = Field(description="Chime device UUID")
    volume: Optional[int] = Field(default=None, ge=0, le=100, description="One-shot volume override (0-100)")
    repeat_times: Optional[int] = Field(default=None, ge=1, le=6, description="One-shot repeat count override (1-6)")


class ExportClipInput(CoreModel):
    """Input for ``protect_export_clip``."""

    __action_input__: ClassVar[bool] = True

    camera_id: str = Field(description="Camera UUID to export footage from")
    start: str = Field(description="ISO 8601 start timestamp")
    end: str = Field(description="ISO 8601 end timestamp (max 2 hours after start)")
    channel_index: int = Field(default=0, ge=0, le=2, description="Channel index: 0=high, 1=med, 2=low")
    fps: Optional[int] = Field(default=None, ge=1, description="Timelapse fps; omit for normal speed")


class DeleteRecordingInput(CoreModel):
    """Input for ``protect_delete_recording``."""

    __action_input__: ClassVar[bool] = True

    camera_id: str = Field(description="Camera UUID to delete recordings from")
    start: str = Field(description="ISO 8601 start of deletion range")
    end: str = Field(description="ISO 8601 end of deletion range")


class DeleteLiveviewInput(CoreModel):
    """Input for ``protect_delete_liveview``."""

    __action_input__: ClassVar[bool] = True

    liveview_id: str = Field(description="Liveview UUID")


class AcknowledgeEventInput(CoreModel):
    """Input for ``protect_acknowledge_event``."""

    __action_input__: ClassVar[bool] = True

    event_id: str = Field(description="Event UUID to acknowledge")


class MergeKnownFacesInput(CoreModel):
    """Input for ``protect_merge_known_faces``."""

    __action_input__: ClassVar[bool] = True

    source_face_id: str = Field(description="Face group UUID that will be folded into the target")
    target_face_id: str = Field(description="Face group UUID that survives the merge")


class DeleteKnownFaceInput(CoreModel):
    """Input for ``protect_delete_known_face``."""

    __action_input__: ClassVar[bool] = True

    face_id: str = Field(description="Face group UUID to remove")


class DeleteKnownLicensePlateInput(CoreModel):
    """Input for ``protect_delete_known_license_plate``."""

    __action_input__: ClassVar[bool] = True

    plate_id: str = Field(description="License-plate group id to remove")
