"""AI device tools for UniFi Protect MCP server.

Read-only visibility into AI Keys, AI Ports and the NVR's AI feature settings.
"""

import logging
from typing import Annotated, Any, Dict, Literal

from mcp.types import ToolAnnotations
from pydantic import Field

from unifi_core.confirmation import preview_response
from unifi_core.protect.models.ai import AiDeviceList
from unifi_protect_mcp.runtime import ai_manager, server

logger = logging.getLogger(__name__)


@server.tool(
    name="protect_list_ai_devices",
    description=(
        "Lists the AI Keys and AI Ports adopted by Protect (including virtual ones such as Keystone) "
        "with connection state, firmware, and, for AI Ports, the paired cameras and capacity. "
        "Reads the NVR's private bootstrap data; the public API does not expose these devices."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_list_ai_devices() -> Dict[str, Any]:
    """List Protect AI Keys and AI Ports."""
    logger.info("protect_list_ai_devices tool called")
    try:
        devices = [d.model_dump(exclude_none=True) for d in await ai_manager.list_ai_devices()]
        data = AiDeviceList(devices=devices, count=len(devices)).model_dump(exclude_none=True)
        return {"success": True, "data": data}
    except Exception as e:
        logger.error("Error listing AI devices: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list AI devices: {e}"}


@server.tool(
    name="protect_get_ai_settings",
    description=(
        "Returns the NVR's AI feature settings: face recognition, face enhance, license plate recognition, "
        "recognize anything (search), speech to text, AI summary, and deep understanding, each with its "
        "enabled switch and camera scope, plus the smart-detection flags. Read-only."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_get_ai_settings() -> Dict[str, Any]:
    """Get Protect AI feature settings."""
    logger.info("protect_get_ai_settings tool called")
    try:
        data = (await ai_manager.get_ai_settings()).model_dump(exclude_none=True)
        return {"success": True, "data": data}
    except Exception as e:
        logger.error("Error getting AI settings: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get AI settings: {e}"}


@server.tool(
    name="protect_list_ai_policies",
    description=(
        "Lists the NVR AI policies (object indexing, AI summary, speech to text, license plate and face "
        "recognition legacy switches, deep understanding) with their enabled state and camera scope: an empty "
        "cameras list is NVR-wide, null means the NVR reported no scope. Read-only."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_list_ai_policies() -> Dict[str, Any]:
    """List Protect AI policies."""
    logger.info("protect_list_ai_policies tool called")
    try:
        policies = await ai_manager.list_ai_policies()
        return {"success": True, "data": {"policies": policies, "count": len(policies)}}
    except Exception as e:
        logger.error("Error listing AI policies: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list AI policies: {e}"}


@server.tool(
    name="protect_update_ai_policy",
    description=(
        "Switches one NVR-wide AI policy on or off. Get the current state from protect_list_ai_policies. "
        "Requires confirm=True to apply; the result is read back from the NVR. Refuses a policy whose scope "
        "is camera-specific or unreported. If the change was sent but could not be read back, the error says "
        "the outcome is unknown: check protect_list_ai_policies before retrying. Another client editing "
        "the same policy at the same moment can overwrite the change. Uses a private NVR endpoint."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    permission_category="system",
    permission_action="update",
)
async def protect_update_ai_policy(
    policy_type: Annotated[
        Literal[
            "objectIndexing", "aiSummary", "speechToText", "lprLegacy", "faceRecognitionLegacy", "deepUnderstanding"
        ],
        Field(description="AI policy to switch"),
    ],
    enabled: Annotated[bool, Field(description="True to turn the policy on, false to turn it off")],
    confirm: Annotated[
        bool,
        Field(description="When true, executes the change. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Switch a Protect AI policy with preview/confirm."""
    logger.info("protect_update_ai_policy tool called for %s (confirm=%s)", policy_type, confirm)
    try:
        if not confirm:
            preview = await ai_manager.update_ai_policy(policy_type, enabled)
            return preview_response(
                action="update",
                resource_type="ai_policy",
                resource_id=policy_type,
                current_state=preview["current_state"],
                proposed_changes=preview["proposed_changes"],
                resource_name=policy_type,
            )
        return {"success": True, "data": await ai_manager.apply_ai_policy_update(policy_type, enabled)}
    except ValueError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error updating AI policy %s: %s", policy_type, e, exc_info=True)
        return {"success": False, "error": f"Failed to update AI policy: {e}"}


logger.info(
    "AI tools registered: protect_list_ai_devices, protect_get_ai_settings, "
    "protect_list_ai_policies, protect_update_ai_policy"
)
