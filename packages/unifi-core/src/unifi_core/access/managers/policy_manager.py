"""Policy management for UniFi Access.

Provides methods to query and manage access policies and schedules
via the Access controller API.

All methods use the proxy session path since policy management is
not exposed by the py-unifi-access API client.

Proxy paths discovered via browser inspection:
- ``access_policies?expand[]=schedule`` -- policies with schedule data
- ``access_policy/{id}`` -- single policy
- ``schedules?expand[]=week_schedule`` -- schedules with weekly detail
- ``devices/topology4`` -- buildings, their floors and their doors
- ``access_groups/resources`` -- door groups with their floors and doors
- ``user_groups`` (ULP path) -- user groups

The console answers a policy update with success whatever it holds: it ignores field names it does not know, and stores
a floor with an unknown door as the whole floor. Every change is therefore checked before it is sent, and read back.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterator, List, Tuple

from unifi_core.access.managers.connection_manager import AccessConnectionManager, reconnects_on_demand
from unifi_core.access.models.policies import MUTABLE_FIELDS, Policy, from_controller
from unifi_core.exceptions import UniFiConnectionError, UniFiOperationError, UniFiValidationError
from unifi_core.request_paths import object_id

logger = logging.getLogger(__name__)


@reconnects_on_demand
class PolicyManager:
    """Reads and mutates access policy data from the Access controller."""

    def __init__(self, connection_manager: AccessConnectionManager) -> None:
        self._cm = connection_manager

    # ------------------------------------------------------------------
    # Read-only methods
    # ------------------------------------------------------------------

    async def list_policies(self) -> List[Dict[str, Any]]:
        """Return all access policies as summary dicts."""
        if not self._cm.has_proxy:
            raise self._cm.unavailable_error("No proxy session available for list_policies")
        try:
            data = await self._cm.proxy_request("GET", "access_policies?expand[]=schedule")
            return self._cm.extract_data(data)
        except UniFiConnectionError:
            raise
        except Exception as e:
            logger.error("Failed to list policies: %s", e, exc_info=True)
            raise

    async def get_policy(self, policy_id: str) -> Dict[str, Any]:
        """Return detailed information for a single access policy.

        The single-policy endpoint uses the **singular** path
        ``access_policy/{id}`` (not ``access_policies/{id}``).
        """
        if not policy_id:
            raise ValueError("policy_id is required")
        policy_id = object_id(policy_id, "policy")
        if not self._cm.has_proxy:
            raise self._cm.unavailable_error("No proxy session available for get_policy")
        try:
            data = await self._cm.proxy_request("GET", f"access_policy/{policy_id}")
            return self._cm.extract_data(data)
        except (UniFiConnectionError, ValueError):
            raise
        except Exception as e:
            logger.error("Failed to get policy %s: %s", policy_id, e, exc_info=True)
            raise

    async def list_schedules(self) -> List[Dict[str, Any]]:
        """Return all access schedules."""
        if not self._cm.has_proxy:
            raise self._cm.unavailable_error("No proxy session available for list_schedules")
        try:
            data = await self._cm.proxy_request("GET", "schedules?expand[]=week_schedule")
            return self._cm.extract_data(data)
        except UniFiConnectionError:
            raise
        except Exception as e:
            logger.error("Failed to list schedules: %s", e, exc_info=True)
            raise

    # ------------------------------------------------------------------
    # Mutation methods (preview/confirm pattern)
    # ------------------------------------------------------------------

    async def update_policy(self, policy_id: str, changes: Dict[str, Any]) -> Dict[str, Any]:
        """Preview a policy update. Returns preview data for confirmation.

        Parameters
        ----------
        policy_id:
            UUID of the policy to update.
        changes:
            Fields to update, by their names in ``Policy``.
        """
        current, _, _ = await self._translate(policy_id, changes)
        shown = set(changes)
        if "door_ids" in changes:
            shown.add("opens")
        if shown & {"all_users", "user_group_ids"}:
            shown |= {"all_users", "user_group_ids", "user_ids"}
        return {
            "policy_id": current.id or policy_id,
            "policy_name": current.name,
            "current_state": {key: value for key, value in current.model_dump().items() if key in shown},
            "proposed_changes": changes,
        }

    async def apply_update_policy(self, policy_id: str, changes: Dict[str, Any]) -> Dict[str, Any]:
        """Change the policy on the console, and confirm that it now says so."""
        _, expected, body = await self._translate(policy_id, changes)
        policy_id = object_id(policy_id, "policy")
        try:
            await self._cm.proxy_request("PUT", f"access_policy/{policy_id}", json=body)
        except UniFiConnectionError:
            raise
        except Exception as e:
            logger.error("Failed to update policy %s: %s", policy_id, e, exc_info=True)
            raise
        try:
            stored = from_controller(await self.get_policy(policy_id))
        except Exception as e:
            raise UniFiOperationError(
                f"The console accepted the change, but the policy could not be read back to confirm it: {e}"
            ) from e
        wrong = [key for key, value in expected.items() if _comparable(getattr(stored, key)) != _comparable(value)]
        if wrong:
            raise UniFiOperationError(
                f"The console accepted the change, but the policy does not have the requested {', '.join(wrong)}. "
                "Check what it opens and who it is for in UniFi Access."
            )
        return {
            "policy_id": policy_id,
            "action": "update",
            "result": "success",
            "updated_fields": list(changes.keys()),
        }

    async def door_places(self) -> Dict[str, Tuple[str, ...]]:
        """Every door's ID with the IDs of what it is part of: its floor, its building and its door groups."""
        places: Dict[str, Tuple[str, ...]] = dict(await self._floors_and_buildings())
        groups = await self._cm.proxy_request("GET", "access_groups/resources?show_door=true&show_access_group=true")
        groups = self._cm.extract_data(groups)
        if not isinstance(groups, list):
            raise UniFiOperationError("The console did not answer with its door groups.")
        for group in groups:
            for door_id in set(_doors_in(group.get("group_resources"))):
                if group.get("group_id"):
                    places[door_id] = (*places.get(door_id, ()), group["group_id"])
        return places

    async def _floors_and_buildings(self) -> Dict[str, Tuple[str, str]]:
        buildings = self._cm.extract_data(await self._cm.proxy_request("GET", "devices/topology4"))
        return {
            door["unique_id"]: (floor["unique_id"], building["unique_id"])
            for building in buildings or []
            for floor in building.get("floors") or []
            for door in floor.get("doors") or []
        }

    async def _translate(
        self, policy_id: str, changes: Dict[str, Any]
    ) -> Tuple[Policy, Dict[str, Any], Dict[str, Any]]:
        """The policy as it is, the values it should have after the change, and the console's own form of the change."""
        if not policy_id:
            raise ValueError("policy_id is required")
        policy_id = object_id(policy_id, "policy")
        if not changes:
            raise ValueError("changes dict must not be empty")
        _check_values(changes)
        raw = await self.get_policy(policy_id)
        current = from_controller(raw)
        expected, body = dict(changes), {}
        if "name" in changes:
            body["name"] = changes["name"]
        if "enabled" in changes:
            body["configs"] = {**(raw.get("configs") or {}), "is_active": changes["enabled"]}
        if "schedule_id" in changes:
            known = {schedule.get("unique_id") for schedule in await self.list_schedules()}
            _refuse_unknown("schedule", [changes["schedule_id"]], known, "access_list_schedules")
            others = [rule for rule in raw.get("rules") or [] if rule.get("rule_type") != "schedule_id"]
            body["rules"] = [*others, {"rule_type": "schedule_id", "rule_value": changes["schedule_id"]}]
        if "door_ids" in changes:
            doors = await self._floors_and_buildings()
            _refuse_unknown("door", changes["door_ids"], doors, "access_list_doors")
            floors: Dict[str, List[Dict[str, str]]] = {}
            for door_id in dict.fromkeys(changes["door_ids"]):
                floors.setdefault(doors[door_id][0], []).append({"resource_type": "door", "resource_value": door_id})
            body["resources"] = [
                {"resource_type": "floor", "resource_value": floor, "sub_resources": inside}
                for floor, inside in floors.items()
            ]
            expected["opens"] = [{"id": door_id} for door_id in changes["door_ids"]]
        if "all_users" in changes or "user_group_ids" in changes:
            everyone = changes.get("all_users", current.all_users)
            groups = changes.get("user_group_ids", [] if changes.get("all_users") else current.user_group_ids)
            if everyone and groups:
                raise UniFiValidationError(
                    "A policy for all users cannot also be limited to user groups. Send all_users=false with "
                    "user_group_ids to limit it to those groups."
                )
            if "user_group_ids" in changes and groups:
                _refuse_unknown("user group", groups, await self._user_groups(), "the user groups in UniFi Access")
            users = [] if everyone else current.user_ids
            if everyone:
                body["objects"] = [{"object_type": "all_users", "object_value": ""}]
            else:
                body["objects"] = [
                    *({"object_type": "user", "object_value": user} for user in users),
                    *({"object_type": "users_in_group", "object_value": group} for group in dict.fromkeys(groups)),
                ]
            expected |= {"all_users": bool(everyone), "user_group_ids": groups, "user_ids": users}
        return current, expected, body

    async def _user_groups(self) -> set[str]:
        groups = self._cm.extract_data(await self._cm.proxy_request_ulp("GET", "user_groups"))
        return {group["unique_id"] for group in groups or []}


def _doors_in(resources: Any) -> Iterator[str]:
    """The IDs of the doors a door group has, on their own or inside a floor."""
    for resource in resources or []:
        if resource.get("resource_type") == "door" and resource.get("resource_id"):
            yield resource["resource_id"]
        yield from _doors_in(resource.get("resources"))


def _check_values(changes: Dict[str, Any]) -> None:
    if unknown := sorted(set(changes) - MUTABLE_FIELDS):
        raise UniFiValidationError(
            f"A policy has no changeable field {', '.join(unknown)}. It has: {', '.join(sorted(MUTABLE_FIELDS))}."
        )
    for key, value in changes.items():
        if key in ("enabled", "all_users"):
            right, wanted = isinstance(value, bool), "true or false"
        elif key in ("door_ids", "user_group_ids"):
            right = isinstance(value, list) and all(isinstance(one, str) and one for one in value)
            wanted = "a list of IDs"
        else:
            right, wanted = isinstance(value, str) and bool(value.strip()), "text"
        if not right:
            raise UniFiValidationError(f"{key} must be {wanted}.")


def _refuse_unknown(what: str, wanted: List[str], known: Any, source: str) -> None:
    if missing := [one for one in wanted if one not in known]:
        raise UniFiValidationError(
            f"The console has no {what} with the ID {', '.join(missing)}. Nothing was changed. Take IDs from {source}."
        )


def _comparable(value: Any) -> Any:
    """Lists say which, not in what order."""
    if not isinstance(value, list):
        return value
    return {one if isinstance(one, str) else one["id"] if isinstance(one, dict) else one.id for one in value}
