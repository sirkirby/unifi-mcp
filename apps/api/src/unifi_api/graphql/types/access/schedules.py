"""Strawberry types for access/schedules.

``Schedule`` shows what ``unifi_core.access.models.schedules`` reads from the console's record
(access_list_schedules; there is no tool for a single schedule and none that changes one).
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import strawberry
from unifi_core.access.models.schedules import from_controller


@strawberry.type(description="A UniFi Access schedule (weekly access window).")
class Schedule:
    id: strawberry.ID | None
    name: str | None
    weekly_pattern: strawberry.scalars.JSON = strawberry.field(  # type: ignore[name-defined]
        description='Time blocks of each day, by the console\'s day number ("0" to "6")'
    )
    is_default: bool | None
    enabled: bool | None = strawberry.field(
        default=None, deprecation_reason="The console does not say this about a schedule; it is always null."
    )

    @classmethod
    def render_hint(cls, kind: str) -> dict:
        return {
            "kind": kind,
            "primary_key": "id",
            "display_columns": ["name", "is_default"],
        }

    @classmethod
    def from_manager_output(cls, obj: Any) -> "Schedule":
        schedule = from_controller(obj)
        return cls(
            id=schedule.id,
            name=schedule.name,
            weekly_pattern=schedule.weekly_pattern or {},
            is_default=schedule.is_default,
        )

    def to_dict(self) -> dict:
        out = asdict(self)
        return {k: v for k, v in out.items() if not k.startswith("_") and not callable(v)}
