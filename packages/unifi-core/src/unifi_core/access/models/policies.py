"""Access policies as the console stores them, and the fields a person can change.

The console keeps a policy's doors in ``resources`` (a door sits in the ``sub_resources`` of its floor), its people in
``objects``, its schedule in ``rules`` and its on/off switch in ``configs``. It stores any other field name without an
error and ignores it, so nothing here accepts one.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Iterator, List, Optional

from pydantic import Field

from unifi_core.core_model import CoreModel

# Areas a policy opens as a whole. The console may list their doors as well.
_WHOLE_AREAS = frozenset({"doors_in_building", "access_group", "all_doors_of_company"})


class PolicyScope(CoreModel):
    """One door or area that a policy opens."""

    type: Optional[str] = Field(
        default=None,
        description="What it is, in the console's words: door, floor, doors_in_building, access_group, elevator",
    )
    id: Optional[str] = Field(default=None, description="Its ID on the console")
    name: Optional[str] = Field(default=None, description="Its name")


def _read_only(default: Any = None, **kwargs: Any) -> Any:
    return Field(default=default, json_schema_extra={"mutable": False}, **kwargs)


class Policy(CoreModel):
    """Canonical Access policy model (read + mutable update fields)."""

    id: Optional[str] = _read_only(description="Policy UUID")
    name: Optional[str] = Field(default=None, description="Policy display name")
    schedule_id: Optional[str] = Field(default=None, description="UUID of the schedule assigned to this policy")
    schedule_name: Optional[str] = _read_only(description="Name of that schedule")
    opens: List[PolicyScope] = Field(
        default_factory=list,
        description="Everything the policy opens: single doors and whole floors, buildings or door groups",
        json_schema_extra={"mutable": False},
    )
    door_ids: List[str] = Field(
        default_factory=list,
        description="UUIDs of the single doors it opens; whole floors, buildings and door groups are only in opens",
    )
    all_users: Optional[bool] = Field(default=None, description="Whether the policy is for every user")
    user_group_ids: List[str] = Field(default_factory=list, description="UUIDs of the user groups it is for")
    user_ids: List[str] = Field(
        default_factory=list,
        description="UUIDs of the single users it is for",
        json_schema_extra={"mutable": False},
    )
    enabled: Optional[bool] = Field(default=None, description="Whether the policy is currently active")

    def opens_door(self, door_id: str, places: Iterable[str] = ()) -> bool:
        """Whether it opens a door, on its own or with one of the door's ``places`` (``PolicyManager.door_places``)."""
        opening = {door_id, *places}
        return any(scope.id in opening or scope.type == "all_doors_of_company" for scope in self.opens)


MUTABLE_FIELDS: frozenset[str] = frozenset(
    name for name, field in Policy.model_fields.items() if (field.json_schema_extra or {}).get("mutable", True)
)

READ_ONLY_FIELDS: frozenset[str] = frozenset(Policy.model_fields) - MUTABLE_FIELDS


def _records(raw: Any, key: str) -> List[Dict[str, Any]]:
    rows = raw.get(key) if isinstance(raw, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _scopes(resources: List[Dict[str, Any]]) -> Iterator[PolicyScope]:
    """The doors inside each area, or the area itself where the policy opens all of it."""
    for resource in resources:
        inside = _records(resource, "sub_resources")
        if inside and resource.get("resource_type") not in _WHOLE_AREAS:
            yield from _scopes(inside)
        else:
            yield PolicyScope(
                type=resource.get("resource_type"),
                id=resource.get("resource_value") or None,
                name=resource.get("resource_name") or None,
            )


def from_controller(raw: Any) -> Policy:
    """Build a Policy from the console's own record."""
    raw = raw if isinstance(raw, dict) else {}
    opens = list(_scopes(_records(raw, "resources")))
    people = _records(raw, "objects")
    schedule = raw["schedule"] if isinstance(raw.get("schedule"), dict) else {}
    rule = next((rule for rule in _records(raw, "rules") if rule.get("rule_type") == "schedule_id"), {})
    configs = raw["configs"] if isinstance(raw.get("configs"), dict) else {}
    return Policy(
        id=raw.get("unique_id"),
        name=raw.get("name"),
        schedule_id=raw.get("schedule_id") or rule.get("rule_value") or None,
        schedule_name=schedule.get("name") or rule.get("rule_name") or None,
        opens=opens,
        door_ids=[scope.id for scope in opens if scope.type == "door" and scope.id],
        all_users=any(one.get("object_type") == "all_users" for one in people) if "objects" in raw else None,
        user_group_ids=[one["object_value"] for one in people if one.get("object_type") == "users_in_group"],
        user_ids=[one["object_value"] for one in people if one.get("object_type") == "user"],
        enabled=configs.get("is_active"),
    )


def to_controller_update(fields: Dict[str, Any]) -> Dict[str, Any]:
    """The fields of a request that can be changed and have a value; ``PolicyManager`` translates them."""
    return {k: v for k, v in fields.items() if k in MUTABLE_FIELDS and v is not None}
