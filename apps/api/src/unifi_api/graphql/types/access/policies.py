"""Strawberry types for access/policies.

``Policy`` shows what ``unifi_core.access.models.policies`` reads from the console's record
(access_list_policies and access_get_policy). The mutation ack (``access_update_policy``) stays in
``serializers/access/policies.py``.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import strawberry
from unifi_core.access.models.policies import from_controller


@strawberry.type(description="One door or area that an Access policy opens.")
class PolicyScope:
    type: str | None = strawberry.field(
        description="door, floor, doors_in_building, access_group or elevator, in the console's words"
    )
    id: strawberry.ID | None
    name: str | None


@strawberry.type(description="A UniFi Access policy (who-can-access-what binding).")
class Policy:
    id: strawberry.ID | None
    name: str | None
    schedule_id: str | None
    schedule_name: str | None
    opens: list[PolicyScope] = strawberry.field(
        description="Everything the policy opens: single doors and whole floors, buildings or door groups"
    )
    door_ids: list[str] = strawberry.field(
        description="The single doors it opens; whole floors and buildings are only in opens"
    )
    all_users: bool | None
    user_group_ids: list[str]
    user_ids: list[str]
    enabled: bool | None

    # Context for relationship edges — NOT in SDL, NOT in to_dict().
    _controller_id: strawberry.Private[str | None] = None

    @classmethod
    def render_hint(cls, kind: str) -> dict:
        return {
            "kind": kind,
            "primary_key": "id",
            "display_columns": ["name", "schedule_name", "enabled"],
        }

    @classmethod
    def from_manager_output(cls, obj: Any) -> "Policy":
        policy = from_controller(obj)
        fields = {name: getattr(policy, name) for name in type(policy).model_fields}
        fields["opens"] = [PolicyScope(type=one.type, id=one.id, name=one.name) for one in policy.opens]
        return cls(**fields)

    def to_dict(self) -> dict:
        out = asdict(self)
        return {k: v for k, v in out.items() if not k.startswith("_") and not callable(v)}
