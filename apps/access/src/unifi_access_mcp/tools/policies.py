"""Policy tools for UniFi Access MCP server.

Provides tools for listing, inspecting, and updating access policies and schedules.
"""

import logging
from typing import Annotated, Any, Dict

from mcp.types import ToolAnnotations
from pydantic import Field

from unifi_access_mcp.runtime import policy_manager, server
from unifi_core.access.models.policies import (
    from_controller as policy_from_controller,
)
from unifi_core.access.models.schedules import from_controller as schedule_from_controller
from unifi_core.confirmation import preview_response
from unifi_core.exceptions import UniFiNotFoundError, UniFiOperationError, UniFiValidationError

logger = logging.getLogger(__name__)


@server.tool(
    name="access_list_policies",
    description=(
        "Lists all access policies: what each opens (single doors, whole floors or buildings), "
        "for whom (all users, user groups, single users), on which schedule, and whether it is active."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="policy",
    permission_action="read",
    auth="local_only",
)
async def access_list_policies() -> Dict[str, Any]:
    """List all access policies."""
    logger.info("access_list_policies tool called")
    try:
        raw_policies = await policy_manager.list_policies()
        policies = [policy_from_controller(p).model_dump(exclude_none=True) for p in raw_policies]
        return {"success": True, "data": {"policies": policies, "count": len(policies)}}
    except Exception as e:
        logger.error("Error listing policies: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list policies: {e}"}


@server.tool(
    name="access_get_policy",
    description=("Returns one access policy: what it opens, for whom, on which schedule, and whether it is active."),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="policy",
    permission_action="read",
    auth="local_only",
)
async def access_get_policy(
    policy_id: Annotated[str, Field(description="Policy UUID (from access_list_policies)")],
) -> Dict[str, Any]:
    """Get detailed policy information by ID."""
    logger.info("access_get_policy tool called for %s", policy_id)
    try:
        raw = await policy_manager.get_policy(policy_id)
        detail = policy_from_controller(raw).model_dump(exclude_none=True)
        return {"success": True, "data": detail}
    except (UniFiNotFoundError, ValueError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error getting policy %s: %s", policy_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to get policy: {e}"}


@server.tool(
    name="access_list_schedules",
    description="Lists all access schedules with their ID, name and weekly time blocks.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="schedule",
    permission_action="read",
    auth="local_only",
)
async def access_list_schedules() -> Dict[str, Any]:
    """List all access schedules."""
    logger.info("access_list_schedules tool called")
    try:
        raw_schedules = await policy_manager.list_schedules()
        schedules = [schedule_from_controller(s).model_dump(exclude_none=True) for s in raw_schedules]
        return {"success": True, "data": {"schedules": schedules, "count": len(schedules)}}
    except Exception as e:
        logger.error("Error listing schedules: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list schedules: {e}"}


@server.tool(
    name="access_update_policy",
    description=(
        "Update an access policy: its name, schedule, doors, user groups or whether it is active. "
        "Lists replace what the policy has. Requires confirm=true to apply. Only available via local proxy session."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="policy",
    permission_action="update",
    risk="none",
    auth="local_only",
)
async def access_update_policy(
    policy_id: Annotated[str, Field(description="Policy UUID (from access_list_policies)")],
    changes: Annotated[
        dict,
        Field(
            description=(
                "Dictionary of fields to update. Supported keys: "
                "name (string), "
                "schedule_id (string, from access_list_schedules), "
                "door_ids (list[str] from access_list_doors; the policy then opens only these doors, also where it "
                "opened a whole floor or building before), "
                "user_group_ids (list[str]; single users stay), "
                "all_users (bool; false together with user_group_ids limits a policy for everyone to those groups), "
                "enabled (bool)."
            )
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, applies the update. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Update a policy with preview/confirm."""
    logger.info("access_update_policy tool called for %s (confirm=%s)", policy_id, confirm)
    try:
        if not changes:
            return {"success": False, "error": "No changes provided. Specify at least one field to update."}

        if confirm:
            result = await policy_manager.apply_update_policy(policy_id, changes)
            return {"success": True, "data": result}

        preview_data = await policy_manager.update_policy(policy_id, changes)
        # Not update_preview(): it shows only the changed fields, and doors or people also replace other ones.
        return preview_response(
            action="update",
            resource_type="access_policy",
            resource_id=policy_id,
            resource_name=preview_data.get("policy_name"),
            current_state=preview_data["current_state"],
            proposed_changes=preview_data["proposed_changes"],
        )
    except (UniFiNotFoundError, UniFiValidationError, UniFiOperationError, ValueError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error updating policy %s: %s", policy_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to update policy: {e}"}


logger.info(
    "Policy tools registered: access_list_policies, access_get_policy, access_list_schedules, access_update_policy"
)
