"""Access schedules as the console stores them (read-only)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from unifi_core.core_model import CoreModel


class Schedule(CoreModel):
    """Canonical Access schedule model (read-only)."""

    id: Optional[str] = Field(default=None, description="Schedule UUID", json_schema_extra={"mutable": False})
    name: Optional[str] = Field(default=None, description="Schedule display name", json_schema_extra={"mutable": False})
    weekly_pattern: Optional[Any] = Field(
        default=None,
        description='Time blocks of each day, by the console\'s day number ("0" to "6")',
        json_schema_extra={"mutable": False},
    )
    is_default: Optional[bool] = Field(
        default=None, description="Whether it is the console's built-in schedule", json_schema_extra={"mutable": False}
    )


MUTABLE_FIELDS = frozenset()
READ_ONLY_FIELDS = frozenset(Schedule.model_fields.keys())


def _weekly_pattern(raw: Dict[str, Any]) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    week = raw.get("week_schedule")
    days = week.get("week_schedule") if isinstance(week, dict) else None
    if not isinstance(days, dict):
        return None
    return {
        day: [{key: block.get(key) for key in ("start_time", "end_time")} for block in blocks or []]
        for day, blocks in days.items()
    }


def from_controller(raw: Any) -> Schedule:
    """Build a Schedule from the console's own record."""
    raw = raw if isinstance(raw, dict) else {}
    return Schedule(
        id=raw.get("unique_id"),
        name=raw.get("name"),
        weekly_pattern=_weekly_pattern(raw),
        is_default=raw.get("is_default"),
    )
