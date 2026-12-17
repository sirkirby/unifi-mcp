"""AI tools for UniFi Protect MCP server.

AI Keys, AI Ports, the NVR's AI feature settings, and the NVR-wide AI policy switches.
Null fields are kept: a null connection status or camera scope means Protect did not report it.
"""

import logging
from typing import Annotated, Any, Dict, Literal

from mcp.types import ToolAnnotations
from pydantic import Field

from unifi_core.confirmation import preview_response
from unifi_core.protect.models.ai import AiDeviceList, AiPolicyList
from unifi_protect_mcp.runtime import ai_manager, server

logger = logging.getLogger(__name__)


@server.tool(
    name="protect_list_ai_devices",
    permission_action="read",
    description=(
        "List the AI Keys and AI Ports adopted by Protect: connection state, firmware, "
        "and for AI Ports the paired cameras and capacity."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_list_ai_devices() -> Dict[str, Any]:
    """List Protect AI Keys and AI Ports."""
    logger.info("protect_list_ai_devices tool called")
    try:
        devices = await ai_manager.list_ai_devices()
        data = AiDeviceList(devices=devices, count=len(devices)).model_dump()
        return {"success": True, "data": data}
    except Exception as e:
        logger.error("Error listing AI devices: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list AI devices: {e}"}


@server.tool(
    name="protect_get_ai_settings",
    permission_action="read",
    description=(
        "Get the NVR's AI feature settings: each feature's switch and camera scope, plus the smart-detection flags."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_get_ai_settings() -> Dict[str, Any]:
    """Get Protect AI feature settings."""
    logger.info("protect_get_ai_settings tool called")
    try:
        data = (await ai_manager.get_ai_settings()).model_dump()
        return {"success": True, "data": data}
    except Exception as e:
        logger.error("Error getting AI settings: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get AI settings: {e}"}


@server.tool(
    name="protect_list_ai_policies",
    permission_action="read",
    description="List the AI policies the NVR reports, with each policy's switch and camera scope.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_list_ai_policies() -> Dict[str, Any]:
    """List Protect AI policies."""
    logger.info("protect_list_ai_policies tool called")
    try:
        policies = await ai_manager.list_ai_policies()
        return {"success": True, "data": AiPolicyList(policies=policies, count=len(policies)).model_dump()}
    except Exception as e:
        logger.error("Error listing AI policies: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list AI policies: {e}"}


@server.tool(
    name="protect_update_ai_policy",
    description=(
        "Switch one NVR-wide AI policy on or off (preview, then confirm=True). "
        "Turning off face, plate or object-index policies needs the Protect AI destructive gate. "
        "Camera-scoped policies are refused; an 'outcome unknown' error means check "
        "protect_list_ai_policies before retrying."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    permission_category="ai",
    permission_action="update",
    risk="none",
    destructive_inputs=True,
)
async def protect_update_ai_policy(
    policy_type: Annotated[
        Literal[
            "objectIndexing", "aiSummary", "speechToText", "lprLegacy", "faceRecognitionLegacy", "deepUnderstanding"
        ],
        Field(description="AI policy type, as listed by protect_list_ai_policies"),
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
