"""An Access console's policies, schedules, doors and groups, as a real one (Access 4.4) stores and changes them.

It repeats what makes policy updates treacherous: every change is answered with success, unknown field names are
ignored, a door outside its floor is never found, and a floor with a door it does not have becomes the whole floor.
"""

from __future__ import annotations

import copy
from typing import Any

BUILDING, FLOOR, UPSTAIRS = "building-1", "floor-1", "floor-2"
FRONT, BACK, ROOF = "door-front", "door-back", "door-roof"
STAFF, CLEANERS, PERSON = "group-staff", "group-cleaners", "user-1"
ALWAYS, WEEKDAYS = "schedule-always", "schedule-weekdays"
POLICY = "policy-1"

_TIMES = {str(day): [{"id": f"block-{day}", "start_time": "08:00:00", "end_time": "18:00:00"}] for day in range(7)}


def _schedule(unique_id: str, name: str, default: bool) -> dict[str, Any]:
    return {
        "unique_id": unique_id,
        "name": name,
        "type": "" if default else "user_entry",
        "status": 1,
        "is_default": default,
        "schedule_type": "access",
        "week_schedule": {"id": "w", "unique_id": "w", "name": "week", "week_schedule": _TIMES},
    }


def building_policy() -> dict[str, Any]:
    """The policy a console starts with: everyone, every door of the building, always."""
    return {
        "unique_id": POLICY,
        "uid_id": "",
        "name": "Everyone",
        "configs": {"is_system": True, "is_active": True, "is_leave_unlock": False, "is_default": True},
        "objects": [{"object_type": "all_users", "object_value": ""}],
        "rules": [
            {"rule_type": "schedule_id", "rule_value": ALWAYS, "rule_name": "Always Access", "is_private": False}
        ],
        "resources": [
            {
                "resource_type": "doors_in_building",
                "resource_value": BUILDING,
                "resource_name": "Office",
                "resource_extra": {"total_door": 3},
            }
        ],
        "resource": [{"id": BUILDING, "type": "door_group"}],
        "schedule_id": ALWAYS,
        "schedule": {"unique_id": ALWAYS, "name": "Always Access"},
    }


class AccessPolicies:
    """Answers the policy requests of one console; pass ``reply`` to ``FakeController.access_reply``."""

    def __init__(self, *policies: dict[str, Any]) -> None:
        self.policies = {policy["unique_id"]: policy for policy in policies or (building_policy(),)}
        self.sent: list[dict[str, Any]] = []
        self.keeps_writes = True
        self.schedules = [_schedule(ALWAYS, "Always Access", True), _schedule(WEEKDAYS, "Weekdays", False)]
        self.doors = {FRONT: (FLOOR, "Front"), BACK: (FLOOR, "Back"), ROOF: (UPSTAIRS, "Roof")}
        self.groups = {STAFF: "Staff", CLEANERS: "Cleaners"}
        self.door_groups: dict[str, list[str]] = {}

    def reply(self, method: str, path: str, body: Any) -> Any:
        if path == "access_policies":
            return copy.deepcopy(list(self.policies.values()))
        if path == "schedules":
            return self.schedules
        if path == "user_groups":
            return [{"unique_id": group, "name": name, "user_count": 1} for group, name in self.groups.items()]
        if path == "devices/topology4":
            return [{"unique_id": BUILDING, "name": "Office", "floors": [self._floor(FLOOR), self._floor(UPSTAIRS)]}]
        if path == "access_groups/resources":
            building = {"group_id": BUILDING, "group_type": "building", "group_resources": self._on_floors(self.doors)}
            # The console also lists sections without an ID or without doors.
            sections = [{"group_id": "", "group_type": "resource", "group_resources": []}]
            return [
                building,
                *sections,
                *(
                    {"group_id": group, "group_type": "access_group", "group_resources": self._on_floors(doors)}
                    for group, doors in self.door_groups.items()
                ),
            ]
        if path.startswith("access_policy/"):
            policy = self.policies[path.partition("/")[2]]
            if method == "PUT":
                self.sent.append(body)
                if self.keeps_writes:
                    self._store(policy, body)
            return copy.deepcopy(policy)
        return []

    def _floor(self, floor: str) -> dict[str, Any]:
        doors = [{"unique_id": door, "name": name} for door, (on, name) in self.doors.items() if on == floor]
        return {"unique_id": floor, "name": floor, "doors": doors}

    def _on_floors(self, doors: Any) -> list[dict[str, Any]]:
        floors = dict.fromkeys(self.doors[door][0] for door in doors)
        return [
            {
                "resource_type": "floor",
                "resource_id": floor,
                "resources": [
                    {"resource_type": "door", "resource_id": one} for one in doors if self.doors[one][0] == floor
                ],
            }
            for floor in floors
        ]

    def _store(self, policy: dict[str, Any], body: dict[str, Any]) -> None:
        policy.update({key: body[key] for key in ("name", "configs", "objects") if key in body})
        for rule in body.get("rules", []):
            if rule["rule_type"] == "schedule_id":
                name = next((one["name"] for one in self.schedules if one["unique_id"] == rule["rule_value"]), "")
                policy["rules"] = [{**rule, "rule_name": name, "is_private": False}]
                policy["schedule_id"] = rule["rule_value"]
                policy["schedule"] = {"unique_id": rule["rule_value"], "name": name}
        if "resources" in body:
            policy["resources"] = [self._resource(one) for one in body["resources"]]

    def _resource(self, sent: dict[str, Any]) -> dict[str, Any]:
        stored = {"resource_type": sent["resource_type"], "resource_value": sent["resource_value"]}
        if sent["resource_type"] not in ("floor", "doors_in_building"):
            return {**stored, "resource_name": ""}
        stored["resource_name"] = sent["resource_value"]
        known = [
            {**door, "resource_name": self.doors[door["resource_value"]][1]}
            for door in sent.get("sub_resources", [])
            if door["resource_value"] in self.doors and self.doors[door["resource_value"]][0] == sent["resource_value"]
        ]
        return {**stored, "sub_resources": known} if known else stored
