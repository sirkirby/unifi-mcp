"""Alarm Manager tools for UniFi Protect MCP server.

Provides tools to:
* arm/disarm the UniFi Protect Alarm Manager and list configured arm profiles
* CRUD alarm rules (automations) — list, get, update, create, delete
* read the trigger/action catalog and fire webhook-triggered alarms

Requires UniFi Protect 6.1+ with Alarm Manager configured in the Protect
web UI. The rule CRUD endpoints are private REST under
``/proxy/protect/api/automations`` and not exposed by upstream uiprotect.
"""

import logging
from typing import Annotated, Any, Dict, Optional

from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from unifi_core.confirmation import delete_preview, preview_response, update_preview
from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.managers.alarm_manager_service import AlarmManagerPermissionError
from unifi_core.protect.models._actions import (
    AlarmArmInput,
    AlarmCreateRuleInput,
    AlarmDeleteRuleInput,
    AlarmDisarmInput,
    AlarmFireWebhookInput,
    AlarmGetRuleInput,
    AlarmUpdateRuleInput,
)
from unifi_core.protect.models._validators import require_non_empty_actions
from unifi_core.protect.models.alarms import (
    profile_from_controller,
    profile_list_from_controller,
    status_from_controller,
)
from unifi_core.redaction import REDACTED, is_sensitive_key, redact_sensitive_fields
from unifi_protect_mcp.runtime import alarm_facade, server, should_redact_sensitive_fields

logger = logging.getLogger(__name__)

# Standard MCP _meta key (reverse-DNS, project-owned) signalling that the active
# alarm backend is the legacy one — used when the UniFi-OS Alarm Manager (v2)
# returns no rules on this console, so any AI-powered alarms are not included.
# Anchored in the MCP _meta convention (see tasks.py).
_ALARM_COVERAGE_META = "com.github.sirkirby.unifi-mcp/alarm-coverage"
_ALARM_COVERAGE_NOTICE = (
    "Showing legacy Protect automations: the UniFi-OS Alarm Manager (/api/v2/alarms) "
    "returned no rules or is unavailable on this console, so AI-powered alarms "
    "(where supported) are not included."
)
_ALARM_PROFILE_COVERAGE_NOTICE = (
    "Showing legacy Protect arm profiles: the UniFi-OS Alarm Manager "
    "(/api/v2/alarms) returned no profiles or is unavailable on this console, "
    "so v2-only profile fields such as state and state_set_at are not included."
)


def _with_alarm_coverage_meta(
    result: Dict[str, Any], complete: bool, notice: str = _ALARM_COVERAGE_NOTICE
) -> Dict[str, Any]:
    if not complete:
        result["_meta"] = {_ALARM_COVERAGE_META: {"complete": False, "reason": notice}}
    return result


_BLANK_PROFILE_ID_ERROR = (
    "Invalid input: profile_id must not be blank. Pass a profile id from protect_alarm_list_profiles, or omit it."
)


def _is_blank(profile_id: Optional[str]) -> bool:
    """True for an explicit empty or whitespace-only profile_id (``None`` means omitted)."""
    return profile_id is not None and not profile_id.strip()


_WEBHOOK_URL_KEYS = frozenset(
    {
        "url",
        "webhook_url",
        "webhookurl",
        "target_url",
        "targeturl",
        "callback_url",
        "callbackurl",
        "endpoint",
    }
)


def _redact_action_value(obj: Any) -> Any:
    """Recursively redact webhook URLs and sensitive header list items within alarm actions."""
    if isinstance(obj, dict):
        header_name = obj.get("name") or obj.get("key")
        if (
            isinstance(header_name, str)
            and is_sensitive_key(header_name)
            and "value" in obj
            and obj["value"] is not None
            and not isinstance(obj["value"], bool)
        ):
            return {k: (REDACTED if k == "value" else _redact_action_value(v)) for k, v in obj.items()}
        return {
            k: (
                REDACTED
                if isinstance(k, str) and k.lower() in _WEBHOOK_URL_KEYS and isinstance(v, str) and v
                else _redact_action_value(v)
            )
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_redact_action_value(item) for item in obj]
    return obj


def _redact_alarm_actions(obj: Any) -> Any:
    """Walk an alarm rule or response envelope and sanitize any ``actions`` blocks."""
    if isinstance(obj, dict):
        return {k: (_redact_action_value(v) if k == "actions" else _redact_alarm_actions(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_alarm_actions(item) for item in obj]
    return obj


def _sanitize_alarm_response(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Redact sensitive fields and webhook action secrets according to Protect redaction policy."""
    if not should_redact_sensitive_fields():
        return payload
    redacted = redact_sensitive_fields(payload, redact_sensitive=True)
    return _redact_alarm_actions(redacted)


@server.tool(
    name="protect_alarm_list_profiles",
    description=(
        "Lists all configured UniFi Protect Alarm Manager profiles with their id, "
        "name, state, state_set_at timestamp, activation delay, schedule count, "
        "automation count, id_family, and arm_compatible flag. On Global-mode "
        "consoles (id_family alarm_manager_v2) protect_alarm_arm and "
        "protect_alarm_disarm take these profile ids or names; on legacy (Local-mode) "
        "consoles they take the legacy profile id. Requires Protect "
        "6.1+ with Alarm Manager configured in the web UI. Legacy fallback responses "
        "include _meta with complete=false because v2-only fields are unavailable."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_alarm_list_profiles() -> Dict[str, Any]:
    """List all arm profiles."""
    logger.info("protect_alarm_list_profiles tool called")
    try:
        profiles, complete = await alarm_facade.list_profiles()
        raw = {"profiles": profiles, "count": len(profiles)}
        shaped_list = profile_list_from_controller(raw)
        shaped_profiles = [
            profile_from_controller(p).model_dump(exclude_none=True) for p in (shaped_list.profiles or [])
        ]
        return _with_alarm_coverage_meta(
            {
                "success": True,
                "data": {**shaped_list.model_dump(exclude_none=True), "profiles": shaped_profiles},
            },
            complete,
            _ALARM_PROFILE_COVERAGE_NOTICE,
        )
    except Exception as e:
        logger.error("Error listing arm profiles: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list arm profiles: {e}"}


@server.tool(
    name="protect_alarm_get_status",
    description=(
        "Returns the current armed/disarmed state of the UniFi Protect Alarm "
        "Manager, including the active profile, raw status string, armed-at "
        "timestamp, and any breach info. Use this to check whether the security "
        "system is currently active."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_alarm_get_status() -> Dict[str, Any]:
    """Get the current arm status."""
    logger.info("protect_alarm_get_status tool called")
    try:
        state = await alarm_facade.get_arm_state()
        raw = {**state, "profile_count": len(state.get("profiles") or [])}
        shaped = status_from_controller(raw)
        return {
            "success": True,
            "data": shaped.model_dump(exclude_none=True),
        }
    except Exception as e:
        logger.error("Error getting arm status: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get arm status: {e}"}


@server.tool(
    name="protect_alarm_arm",
    description=(
        "Arms a UniFi Protect Alarm Manager profile. On consoles running the "
        "UniFi OS Alarm Manager (Global mode) the profile is armed through its "
        "v2 action endpoint and the result is verified against the controller "
        "state (arming/armed); legacy consoles use PATCH arm + POST arm/enable. "
        "profile_id is a profile id from protect_alarm_list_profiles; Global-mode "
        "consoles also accept the profile name, legacy consoles need the id. Omit it "
        "when there is a single profile (legacy: the selected profile); a blank value "
        "is rejected. "
        "Requires confirm=True to apply — otherwise returns a preview."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    permission_category="alarm",
    permission_action="update",
)
async def protect_alarm_arm(
    profile_id: Annotated[
        Optional[str],
        Field(
            description=(
                "Arm profile id from protect_alarm_list_profiles (Global-mode consoles also "
                "accept the profile name; legacy consoles need the id). Required when the "
                "console has several profiles; omit for the only profile (legacy consoles: "
                "the currently selected profile). Must not be blank."
            )
        ),
    ] = None,
    confirm: Annotated[
        bool,
        Field(description="When true, arms the system. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Arm the Protect Alarm Manager."""
    logger.info("protect_alarm_arm tool called (profile_id=%s, confirm=%s)", profile_id, confirm)
    try:
        try:
            AlarmArmInput(profile_id=profile_id)
        except ValidationError as e:
            return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}
        if _is_blank(profile_id):
            return {"success": False, "error": _BLANK_PROFILE_ID_ERROR}
        if not confirm:
            preview_data = await alarm_facade.preview_arm(profile_id)
            return preview_response(
                action="update",
                resource_type="alarm_system",
                resource_id=preview_data["target_profile_id"],
                current_state=preview_data["current_state"],
                proposed_changes=preview_data["proposed_changes"],
                resource_name=preview_data["target_profile_name"] or preview_data["target_profile_id"],
            )

        result = await alarm_facade.arm(profile_id)
        return {"success": True, "data": result}
    except (UniFiNotFoundError, ValueError, AlarmManagerPermissionError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error arming alarm: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to arm alarm: {e}"}


@server.tool(
    name="protect_alarm_disarm",
    description=(
        "Disarms the UniFi Protect Alarm Manager. On consoles running the UniFi "
        "OS Alarm Manager (Global mode) every active profile is disarmed through "
        "its v2 action endpoint, or only profile_id when given (an id or, in Global "
        "mode, a name; a blank value is rejected), and the result is verified against "
        "the controller state; legacy consoles use POST arm/disable system-wide. "
        "Requires confirm=True to apply — otherwise returns a preview."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    permission_category="alarm",
    permission_action="update",
)
async def protect_alarm_disarm(
    profile_id: Annotated[
        Optional[str],
        Field(
            description=(
                "Arm profile id to disarm (Global-mode consoles also accept the profile name). "
                "Omit to disarm every active profile; must not be blank. Legacy consoles "
                "disarm system-wide and ignore this."
            )
        ),
    ] = None,
    confirm: Annotated[
        bool,
        Field(description="When true, disarms the system. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Disarm the Protect Alarm Manager."""
    logger.info("protect_alarm_disarm tool called (profile_id=%s, confirm=%s)", profile_id, confirm)
    try:
        AlarmDisarmInput()
        if _is_blank(profile_id):
            return {"success": False, "error": _BLANK_PROFILE_ID_ERROR}
        if not confirm:
            preview_data = await alarm_facade.preview_disarm(profile_id)
            return preview_response(
                action="update",
                resource_type="alarm_system",
                resource_id=preview_data["active_profile_id"] or "system",
                current_state=preview_data["current_state"],
                proposed_changes=preview_data["proposed_changes"],
                resource_name=preview_data["active_profile_name"] or "alarm system",
            )

        result = await alarm_facade.disarm(profile_id)
        return {"success": True, "data": result}
    except (UniFiNotFoundError, ValueError, AlarmManagerPermissionError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error disarming alarm: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to disarm alarm: {e}"}


@server.tool(
    name="protect_alarm_get_catalog",
    description=(
        "Returns the triggers and actions a UniFi OS Alarm Manager (Global-mode) "
        "console accepts in alarm rules, read from the Alarm Manager manifest. Each "
        "trigger has trigger_id, title, category_id, category_title and options_schema "
        "(the JSON schema of the data the trigger takes); each action has action_id, "
        "title, category_id, category_title, options_schema and target_ids. scope is "
        "the schema for a rule's scope. Use these ids with protect_alarm_create_rule "
        "and protect_alarm_update_rule. options_schema and scope are left out unless "
        "include_schemas is true; the full catalog is large, so filter with search and "
        "ask for schemas only for the entries you will write."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_alarm_get_catalog(
    search: Annotated[
        Optional[str],
        Field(description="Keep only triggers/actions whose id, title or category contains this (case-insensitive)."),
    ] = None,
    include_schemas: Annotated[
        bool,
        Field(description="Include each entry's options_schema and the scope schema (large). Default false."),
    ] = False,
) -> Dict[str, Any]:
    """Get the alarm trigger/action catalog."""
    logger.info("protect_alarm_get_catalog tool called (search=%s, include_schemas=%s)", search, include_schemas)
    try:
        return {
            "success": True,
            "data": await alarm_facade.list_catalog(search=search, include_schemas=include_schemas),
        }
    except AlarmManagerPermissionError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error getting alarm catalog: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get alarm catalog: {e}"}


@server.tool(
    name="protect_alarm_fire_webhook",
    auth="both",
    description=(
        "Fires every alarm rule whose Webhook trigger has the given trigger_id (the "
        "rule's own webhook id, not a catalog trigger_id), as if the webhook had been "
        "called; the rules' actions run for real. Needs a Protect API key: "
        "UNIFI_PROTECT_API_KEY, or UNIFI_API_KEY on the UNIFI_HOST console. "
        "Requires confirm=True to apply — otherwise returns a preview."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
    permission_category="alarm",
    permission_action="update",
)
async def protect_alarm_fire_webhook(
    trigger_id: Annotated[
        str,
        Field(
            description=(
                "The alarm rule's own webhook id: the data.webhook value set on its Webhook trigger. "
                "This is not a trigger_id from protect_alarm_get_catalog such as protect:webhook.webhook."
            )
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, fires the webhook. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Fire a webhook-triggered alarm."""
    try:
        try:
            AlarmFireWebhookInput(trigger_id=trigger_id)
        except ValidationError as e:
            return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}
        logger.info("protect_alarm_fire_webhook tool called (trigger_id=%s, confirm=%s)", trigger_id, confirm)
        if not confirm:
            return preview_response(
                action="update",
                resource_type="alarm_webhook",
                resource_id=trigger_id,
                current_state={},
                proposed_changes={"fire": True},
                resource_name=trigger_id,
            )

        return {"success": True, "data": await alarm_facade.fire_webhook(trigger_id)}
    except ValueError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error firing alarm webhook %s: %s", trigger_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to fire alarm webhook: {e}"}


@server.tool(
    name="protect_alarm_list_rules",
    description=(
        "Lists every UniFi Protect alarm rule, including AI-powered alarms "
        "(e.g. AI Natural Language). Each rule is normalized to id, title, "
        "enabled, triggers, actions, scope, and stats. Use protect_alarm_get_rule "
        "for a single rule."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_alarm_list_rules() -> Dict[str, Any]:
    """List all alarm rules (version-agnostic; AI alarms included when accessible)."""
    logger.info("protect_alarm_list_rules tool called")
    try:
        rules, complete = await alarm_facade.list_rules()
        return _sanitize_alarm_response(
            _with_alarm_coverage_meta({"success": True, "data": {"rules": rules, "count": len(rules)}}, complete)
        )
    except Exception as e:
        logger.error("Error listing alarm rules: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list alarm rules: {e}"}


@server.tool(
    name="protect_alarm_get_rule",
    description=(
        "Fetches a single UniFi Protect alarm rule by id (normalized: id, title, "
        "enabled, triggers, actions, scope, stats), including AI-powered alarms."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def protect_alarm_get_rule(
    rule_id: Annotated[
        str,
        Field(description="Alarm rule id from protect_alarm_list_rules"),
    ],
) -> Dict[str, Any]:
    """Get a single alarm rule (version-agnostic)."""
    logger.info("protect_alarm_get_rule tool called (rule_id=%s)", rule_id)
    try:
        try:
            AlarmGetRuleInput(rule_id=rule_id)
        except ValidationError as e:
            return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}
        rule, complete = await alarm_facade.get_rule(rule_id)
        return _sanitize_alarm_response(_with_alarm_coverage_meta({"success": True, "data": rule}, complete))
    except (UniFiNotFoundError, ValueError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error getting alarm rule %s: %s", rule_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to get alarm rule: {e}"}


@server.tool(
    name="protect_alarm_update_rule",
    description=(
        "Updates an alarm rule. Pass only the fields you want to change — current "
        "values are automatically preserved. Field keys use the canonical alarm "
        "rule shape returned by protect_alarm_list_rules/protect_alarm_get_rule: "
        "title, enabled, triggers, actions, and scope. Requires confirm=True to apply — "
        "otherwise returns a preview of the proposed changes."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    permission_category="alarm",
    permission_action="update",
)
async def protect_alarm_update_rule(
    rule_id: Annotated[str, Field(description="Alarm rule id to update")],
    fields: Annotated[
        Dict[str, Any],
        Field(
            description=(
                "Partial set of canonical rule fields to change (e.g. title, enabled, triggers, actions, scope)."
            )
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, applies the update. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Update an alarm rule via fetch-merge-put."""
    logger.info("protect_alarm_update_rule tool called (rule_id=%s, confirm=%s)", rule_id, confirm)
    try:
        field_data = fields.model_dump(exclude_unset=True) if hasattr(fields, "model_dump") else dict(fields)
        if not field_data:
            return {"success": False, "error": "No fields provided. Specify at least one field to update."}
        try:
            AlarmUpdateRuleInput(rule_id=rule_id, body=field_data)
        except ValidationError as e:
            return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}
        if "actions" in field_data:
            require_non_empty_actions(field_data.get("actions"))

        if not confirm:
            current, complete = await alarm_facade.get_rule(rule_id)
            return _sanitize_alarm_response(
                update_preview(
                    resource_type="alarm_rule",
                    resource_id=rule_id,
                    resource_name=current.get("title") or rule_id,
                    current_state={key: current.get(key) for key in field_data},
                    updates=field_data,
                )
            )

        result, complete = await alarm_facade.update_rule(rule_id, field_data)
        return _sanitize_alarm_response(_with_alarm_coverage_meta({"success": True, "data": result}, complete))
    except (UniFiNotFoundError, ValueError, TypeError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error updating alarm rule %s: %s", rule_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to update alarm rule: {e}"}


@server.tool(
    name="protect_alarm_create_rule",
    description=(
        "Creates a new alarm rule via POST. Body uses the canonical alarm rule "
        "shape returned by protect_alarm_list_rules/protect_alarm_get_rule: title, "
        "enabled, triggers, actions, and scope. Take trigger_id and action_id values "
        "from protect_alarm_get_catalog. On Global-mode consoles scope must be "
        '{mode, data} (e.g. {"mode": "include", "data": {...}}); an empty scope '
        "is rejected. The server assigns the rule id and "
        "returns the created rule. ``actions`` must be a non-empty list — the "
        "controller will accept an empty actions list but the resulting rule cannot "
        "be opened in the Protect UI. "
        "Requires confirm=True to apply — otherwise returns a preview."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
    permission_category="alarm",
    permission_action="create",
)
async def protect_alarm_create_rule(
    body: Annotated[
        Dict[str, Any],
        Field(description="Full canonical alarm rule payload: title, enabled, triggers, actions, and scope."),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, creates the rule. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Create a new alarm rule."""
    logger.info("protect_alarm_create_rule tool called (confirm=%s)", confirm)
    try:
        try:
            AlarmCreateRuleInput(body=body)
        except ValidationError as e:
            return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}
        require_non_empty_actions(body.get("actions"))
        if not confirm:
            return _sanitize_alarm_response(
                preview_response(
                    action="create",
                    resource_type="alarm_rule",
                    resource_id=body.get("id") or "<server-assigned>",
                    current_state={},
                    proposed_changes=body,
                    resource_name=body.get("title") or "new alarm rule",
                )
            )

        result, complete = await alarm_facade.create_rule(body)
        return _sanitize_alarm_response(_with_alarm_coverage_meta({"success": True, "data": result}, complete))
    except (UniFiNotFoundError, ValueError, TypeError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error creating alarm rule: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to create alarm rule: {e}"}


@server.tool(
    name="protect_alarm_delete_rule",
    description=(
        "Deletes an alarm rule (automation) by id. Requires confirm=True to "
        "apply — otherwise returns a preview showing the rule that would be "
        "deleted. Destructive — the rule and its configured webhook actions "
        "cannot be recovered through the API."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="alarm",
    permission_action="delete",
)
async def protect_alarm_delete_rule(
    rule_id: Annotated[str, Field(description="Alarm rule id to delete: v2 UUID or legacy 24-character ObjectID")],
    confirm: Annotated[
        bool,
        Field(description="When true, deletes the rule. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Delete an alarm rule."""
    logger.info("protect_alarm_delete_rule tool called (rule_id=%s, confirm=%s)", rule_id, confirm)
    try:
        try:
            AlarmDeleteRuleInput(rule_id=rule_id)
        except ValidationError as e:
            return {"success": False, "error": f"Invalid input: {e.errors()[0]['msg']}"}
        if not confirm:
            current, complete = await alarm_facade.get_rule(rule_id)
            return delete_preview(
                resource_type="alarm_rule",
                resource_id=rule_id,
                resource_data={"rule_id": rule_id, "title": current.get("title")},
                resource_name=current.get("title") or rule_id,
            )

        result, complete = await alarm_facade.delete_rule(rule_id)
        return _with_alarm_coverage_meta({"success": True, "data": result}, complete)
    except (UniFiNotFoundError, ValueError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error deleting alarm rule %s: %s", rule_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to delete alarm rule: {e}"}


logger.info(
    "Alarm tools registered: "
    "protect_alarm_list_profiles, protect_alarm_get_status, protect_alarm_arm, protect_alarm_disarm, "
    "protect_alarm_get_catalog, protect_alarm_fire_webhook, protect_alarm_list_rules, protect_alarm_get_rule, protect_alarm_update_rule, "
    "protect_alarm_create_rule, protect_alarm_delete_rule"
)
