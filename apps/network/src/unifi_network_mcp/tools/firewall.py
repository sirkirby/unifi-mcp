"""
Firewall policy tools for Unifi Network MCP server.
"""

import json
import logging
from collections import Counter
from typing import Annotated, Any, Dict, Optional

from mcp.types import ToolAnnotations
from pydantic import Field

from unifi_core.confirmation import create_preview, delete_preview, toggle_preview, update_preview
from unifi_core.exceptions import UniFiNotFoundError, http_status
from unifi_core.merge import deep_merge
from unifi_core.network.firewall_snapshot_store import FirewallSnapshotStore, StoredFirewallSnapshot
from unifi_core.network.models.firewall import (
    FirewallGroup,
    firewall_group_from_controller,
    firewall_lockout_candidate,
    firewall_zone_from_controller,
    legacy_firewall_rule_from_controller,
    legacy_policy_error,
    normalize_policy_enums,
    normalize_policy_update,
    prepare_policy_update,
    validate_group_create,
    validate_group_update,
    validate_policy_port_targeting,
    validate_policy_selectors,
    validate_zone_targeting,
)
from unifi_core.network.models.firewall_snapshot import compact_firewall_diff, diff_firewall_snapshots
from unifi_core.network.read_views import LEGACY_ENGINE_HINT, shape_firewall_policy_list
from unifi_core.redaction import redact_sensitive_fields
from unifi_network_mcp.runtime import firewall_manager, server, should_redact_sensitive_fields

logger = logging.getLogger(__name__)

# Snapshots stay in this process's memory, never on disk: they hold private network details.
firewall_snapshots = FirewallSnapshotStore()


@server.tool(
    name="unifi_list_firewall_policies",
    permission_action="read",
    auth="either",
    description=(
        "List firewall policies configured on the Unifi Network controller. "
        "Returns V2 zone-based targeting (zone_id, matching_target, matching_target_type, "
        "IPs, network IDs, client MACs, IP/port groups, port matching).\n\n"
        "Filters: search (name substring), action (ALLOW/BLOCK/REJECT), enabled_only, "
        "limit (default 50), include_predefined. By default (summary=true) returns a curated "
        "entry per policy (id, name, enabled, action, rule_index, description, protocol + "
        "source/destination targeting incl. port_matching_type/port/port_group_id when set). "
        "Set summary=false for the full fw_from_controller().model_dump() shape including "
        "schedule, logging, ip_version, connection_state_type, index, etc."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_firewall_policies(
    search: Annotated[
        Optional[str],
        Field(description="Filter by policy name (case-insensitive substring match)"),
    ] = None,
    action: Annotated[
        Optional[str],
        Field(description="Filter by action: ALLOW, BLOCK, or REJECT (V2 firmware). Case-insensitive."),
    ] = None,
    enabled_only: Annotated[
        bool,
        Field(description="If true, only return enabled policies. Default false."),
    ] = False,
    limit: Annotated[int, Field(description="Maximum number of policies to return (default 50)")] = 50,
    summary: Annotated[
        bool,
        Field(
            description=(
                "Controls per-policy shape. When true (default), returns a curated 6-key entry "
                "plus narrowed source/destination targeting. When false, returns the full "
                "fw_from_controller().model_dump() shape (protocol, schedule, logging, ip_version, "
                "index, full source/destination dicts)."
            )
        ),
    ] = True,
    include_predefined: Annotated[
        bool,
        Field(
            description="When true, includes predefined system policies in results. Default false (user-defined only)"
        ),
    ] = False,
) -> Dict[str, Any]:
    """Lists firewall policies for the current UniFi site.

    Returns V2 zone-based policy fields (zone_id, matching_target, matching_target_type)
    in source/destination. Legacy V1 ruleset support has been removed.
    """
    try:
        policies = await firewall_manager.get_firewall_policies(include_predefined=True)
        return shape_firewall_policy_list(
            policies,
            site=firewall_manager._connection.site,
            search=search,
            action=action,
            enabled_only=enabled_only,
            limit=limit,
            summary=summary,
            include_predefined=include_predefined,
        )
    except Exception as e:
        logger.error("Error listing firewall policies: %s", e, exc_info=True)
        return {"success": False, "error": "Failed to list firewall policies: %s" % e}


@server.tool(
    name="unifi_get_firewall_policy_details",
    permission_action="read",
    auth="either",
    description="Get detailed configuration for a specific firewall policy by ID.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_firewall_policy_details(
    policy_id: Annotated[
        str,
        Field(description="Unique identifier (_id) of the firewall policy (from unifi_list_firewall_policies)"),
    ],
) -> Dict[str, Any]:
    """
    Gets the detailed configuration of a specific firewall policy by its ID.

    Args:
        policy_id (str): The unique identifier (_id) of the firewall policy.

    Returns:
        A dictionary containing:
        - success (bool): Indicates if the operation was successful.
        - policy_id (str): The ID of the policy requested.
        - details (Dict[str, Any]): A dictionary containing the raw configuration details
          of the firewall policy as returned by the UniFi controller.
        - error (str, optional): An error message if the operation failed (e.g., policy not found).

    Example response (success):
    {
        "success": True,
        "policy_id": "60b8a7f1e4b0f4a7f7d6e8c0",
        "details": {
            "_id": "60b8a7f1e4b0f4a7f7d6e8c0",
            "name": "Allow Established/Related",
            "enabled": True,
            "action": "accept",
            "rule_index": 2000,
            "ruleset": "WAN_IN",
            "description": "Allow established and related sessions",
            "protocol_match_excepted": False,
            "logging": False,
            "state_established": True,
            "state_invalid": False,
            "state_new": False,
            "state_related": True,
            "site_id": "...",
            # ... other fields
        }
    }
    """
    redact_sensitive = should_redact_sensitive_fields()
    try:
        if not policy_id:
            return {"success": False, "error": "policy_id is required"}
        policy = await _read_policy(policy_id)
        if not policy:
            return {
                "success": False,
                "error": f"Firewall policy with ID '{policy_id}' not found.",
            }
        return redact_sensitive_fields(
            {
                "success": True,
                "policy_id": policy_id,
                "details": json.loads(json.dumps(policy, default=str)),
            },
            redact_sensitive=redact_sensitive,
        )
    except Exception as e:
        logger.error("Error getting firewall policy details for %s: %s", policy_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to get firewall policy details for {policy_id}: {e}"}


@server.tool(
    name="unifi_toggle_firewall_policy",
    description="Enable or disable a specific firewall policy by ID.",
    permission_category="firewall_policies",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False),
)
async def toggle_firewall_policy(
    policy_id: Annotated[
        str,
        Field(
            description="Unique identifier (_id) of the firewall policy to toggle (from unifi_list_firewall_policies)"
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, executes the toggle. When false (default), returns a preview of the changes"),
    ] = False,
) -> Dict[str, Any]:
    """
    Enables or disables a specific firewall policy. Requires confirmation.

    Args:
        policy_id (str): The unique identifier (_id) of the firewall policy to toggle.
        confirm (bool): Must be explicitly set to `True` to execute the toggle operation. Defaults to `False`.

    Returns:
        A dictionary containing:
        - success (bool): Indicates if the operation was successful.
        - policy_id (str): The ID of the policy toggled.
        - enabled (bool): The new state of the policy (True if enabled, False if disabled).
        - message (str): A confirmation message indicating the action taken.
        - error (str, optional): An error message if the operation failed.

    Example response (success):
    {
        "success": True,
        "policy_id": "60b8a7f1e4b0f4a7f7d6e8c0",
        "enabled": false,
        "message": "Firewall policy 'Allow Established/Related' (60b8a7f1e4b0f4a7f7d6e8c0) toggled to disabled."
    }
    """
    try:
        policy = await _read_policy(policy_id)
        if not policy:
            return {
                "success": False,
                "error": f"Firewall policy with ID '{policy_id}' not found.",
            }

        current_state = policy.get("enabled", False)
        policy_name = policy.get("name", policy_id)
        new_state = not current_state

        if not confirm:
            if new_state and (refusal := await _lockout_error({**policy, "enabled": True})):
                return refusal
            return toggle_preview(
                resource_type="firewall_policy",
                resource_id=policy_id,
                resource_name=policy_name,
                current_enabled=current_state,
                additional_info={
                    "action": policy.get("action"),
                    "index": policy.get("index"),
                },
            )

        logger.info("Attempting to toggle firewall policy '%s' (%s) to %s", policy_name, policy_id, new_state)

        success = await firewall_manager.toggle_firewall_policy(policy_id)

        if success:
            toggled_policy = await _read_policy(policy_id)
            final_state = toggled_policy.get("enabled", False) if toggled_policy else new_state

            logger.info("Successfully toggled firewall policy '%s' (%s) to %s", policy_name, policy_id, final_state)
            return {
                "success": True,
                "policy_id": policy_id,
                "enabled": final_state,
                "message": f"Firewall policy '{policy_name}' ({policy_id}) toggled successfully to {'enabled' if final_state else 'disabled'}.",
            }
        else:
            logger.error("Failed to toggle firewall policy '%s' (%s). Manager returned false.", policy_name, policy_id)
            policy_after_toggle = await _read_policy(policy_id)
            state_after = policy_after_toggle.get("enabled", False) if policy_after_toggle else "unknown"
            return {
                "success": False,
                "policy_id": policy_id,
                "state_after_attempt": state_after,
                "error": f"Failed to toggle firewall policy '{policy_name}' ({policy_id}). Check server logs.",
            }
    except Exception as e:
        logger.error("Error toggling firewall policy %s: %s", policy_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to toggle firewall policy {policy_id}: {e}"}


async def _lockout_error(policy: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The preview's refusal of a policy that would cut off device management, or None.

    The check reads the controller's firewall zones. When that read fails the
    preview cannot vouch for the policy, so it refuses with the exception class
    and status only: controller errors can quote the request URL.
    """
    if not firewall_lockout_candidate(policy):
        return None
    try:
        await firewall_manager.check_firewall_policy_lockout(policy)
    except ValueError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        status = http_status(e)
        detail = type(e).__name__ if status is None else f"{type(e).__name__}, HTTP {status}"
        logger.error("Firewall lockout check failed: %s", detail)
        return {
            "success": False,
            "error": (
                f"Could not check whether this policy would cut off device management: reading the "
                f"firewall zones failed ({detail}). Nothing was changed. Check that the controller is "
                "reachable (unifi_list_firewall_zones reads the same data), then request the preview again."
            ),
        }
    return None


def _validate_zone_targeting(validated_data: Dict[str, Any]) -> str | None:
    """Every targeting rule, as one message or None, for the create preview.

    A delegate: the rules themselves live in ``unifi_core`` so the API dispatcher and
    the update path apply the same ones. Kept under this name because the create tool
    reads better for it.
    """
    if error := validate_zone_targeting(validated_data):
        return error
    try:
        validate_policy_port_targeting(validated_data)
        validate_policy_selectors(validated_data)
    except ValueError as exc:
        return str(exc)
    return None


def _selector_applied(key: str, expected: Any, actual: Dict[str, Any]) -> bool:
    """Whether the controller's re-read shows an updated endpoint key as applied.

    ``prepare_policy_update`` marks a retired selector with ``None`` and the manager
    removes the key from the PUT body, so the controller may answer with the key gone
    or with its own empty default. Both mean retired; only a surviving value does not.
    A caller clearing a selector with ``[]`` or ``""`` gets the same answer: the
    controller drops an empty selector rather than storing it. So does an inversion
    flag set to ``False``, by the caller or by retirement when the update leaves the
    target it belongs to: under the new target the controller drops the key.
    """
    if expected is None or expected is False or expected == [] or expected == "":
        return not actual.get(key)
    return actual.get(key) == expected


def _field_applied(field: str, expected: Any, actual: Dict[str, Any]) -> bool:
    """Whether the re-read policy shows an updated top-level, non-dict field as applied.

    A text field cleared with ``""`` (``description``) counts as applied when the
    controller answers with an empty string or omits the key; any other value
    must match exactly.
    """
    if expected == "":
        return not actual.get(field)
    return actual.get(field) == expected


async def _read_policy(policy_id: str) -> Dict[str, Any] | None:
    """The stored policy document, or None when the controller has no such policy."""
    try:
        policy = await firewall_manager.get_firewall_policy_by_id(policy_id)
    except UniFiNotFoundError:
        return None
    return policy.raw if isinstance(policy.raw, dict) else None


@server.tool(
    name="unifi_create_firewall_policy",
    description=(
        "Create a V2 zone-based firewall policy with schema validation. "
        "Required: name, action (ALLOW/BLOCK/REJECT), source (zone_id + "
        "matching_target), destination (same structure). For specific IP "
        "targeting: matching_target='IP', matching_target_type='SPECIFIC', "
        "ips=[...]. For network targeting: matching_target='NETWORK', "
        "matching_target_type='OBJECT', network_ids=[...]. For any in zone: "
        "matching_target='ANY'. For client targeting: matching_target='CLIENT', "
        "client_macs=[...]. For port targeting (same source/destination dict): "
        "port_matching_type='SPECIFIC', port='53,853' (a single string, not a 'ports' "
        "array) or port_matching_type='OBJECT', port_group_id=<port group>; set protocol "
        "to tcp, udp or tcp_udp. Use unifi_list_firewall_zones to discover zone_ids; "
        "unifi_list_networks for network_ids; unifi_list_firewall_groups for "
        "ip_group_id/port_group_id."
    ),
    permission_category="firewall_policies",
    permission_action="create",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False),
)
async def create_firewall_policy(
    policy_data: Annotated[
        Dict[str, Any],
        Field(
            description=(
                "V2 zone-based firewall policy dict. Required: name, action "
                "(ALLOW/BLOCK/REJECT), source (object with zone_id, matching_target), "
                "destination (same structure). For IP targeting: matching_target='IP', "
                "matching_target_type='SPECIFIC', ips=[...]. For network targeting: "
                "matching_target='NETWORK', matching_target_type='OBJECT', "
                "network_ids=[...]. For any in zone: matching_target='ANY'. For clients: "
                "matching_target='CLIENT', client_macs=[...]. Ports on either side: "
                "port_matching_type='SPECIFIC' + port='53,853' (a single string, not a "
                "'ports' array) or 'OBJECT' + port_group_id. Optional: enabled, description, "
                "protocol, connection_state_type, connection_states, ip_version, "
                "schedule, logging."
            )
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, creates the policy. When false (default), validates and returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Create a V2 zone-based firewall policy."""
    redact_sensitive = should_redact_sensitive_fields()
    if not isinstance(policy_data, dict) or not policy_data:
        return {
            "success": False,
            "error": "policy_data must be a non-empty dictionary.",
        }

    # Reject legacy V1 fields up front with an actionable migration error.
    legacy_error = legacy_policy_error(policy_data)
    if legacy_error:
        return {"success": False, "error": legacy_error}

    # Controller's V2 enums are strictly upper-case. Normalize common
    # mixed-case input before validation so users can pass natural forms
    # like "IPv4" or lowercase state names.
    try:
        policy_data = normalize_policy_enums(policy_data)
    except ValueError as e:
        return {"success": False, "error": str(e)}

    # Validate required fields and apply schema defaults directly.
    _required = ("name", "action", "source", "destination")
    _missing = [f for f in _required if f not in policy_data]
    if _missing:
        err = "Missing required fields: %s" % ", ".join(_missing)
        logger.warning("Invalid firewall policy data: %s", err)
        return {"success": False, "error": "Validation Error: %s" % err}

    # Reject unknown top-level keys (mirrors additionalProperties: False in the schema).
    _allowed_keys = frozenset(
        {
            "name",
            "action",
            "enabled",
            "index",
            "protocol",
            "ip_version",
            "logging",
            "connection_state_type",
            "connection_states",
            "create_allow_respond",
            "match_ip_sec",
            "match_opposite_protocol",
            "icmp_typename",
            "icmp_v6_typename",
            "schedule",
            "source",
            "destination",
            "description",
        }
    )
    _unknown = sorted(set(policy_data.keys()) - _allowed_keys)
    if _unknown:
        err = "Additional properties not allowed: %s" % ", ".join(_unknown)
        logger.warning("Invalid firewall policy data: %s", err)
        return {"success": False, "error": "Validation Error: %s" % err}

    # Apply controller-required V2 defaults for create only. Do not move these
    # into shared update validation; omitted update fields must remain untouched.
    validated_data: Dict[str, Any] = {
        "enabled": True,
        "protocol": "all",
        "ip_version": "BOTH",
        "logging": False,
        "connection_state_type": "ALL",
        "schedule": {"mode": "ALWAYS"},
        **policy_data,
    }
    if validated_data.get("schedule") is None:
        validated_data["schedule"] = {"mode": "ALWAYS"}

    # Validate zone targeting requirements (matching_target_type, ips, network_ids)
    targeting_error = _validate_zone_targeting(validated_data)
    if targeting_error:
        return {"success": False, "error": targeting_error}
    # Normalize action to uppercase and require V2 enum
    action = validated_data.get("action", "")
    if not isinstance(action, str) or action.upper() not in ("ALLOW", "BLOCK", "REJECT"):
        return {"success": False, "error": "Invalid action '%s'. Must be ALLOW, BLOCK, or REJECT." % action}
    validated_data["action"] = action.upper()
    if validated_data["action"] in ("BLOCK", "REJECT"):
        if validated_data.get("create_allow_respond") is True:
            return {
                "success": False,
                "error": "create_allow_respond must be false for BLOCK/REJECT firewall policies.",
            }
        validated_data.setdefault("create_allow_respond", False)

    policy_name = validated_data.get("name", "Unnamed Policy")

    if not confirm:
        if refusal := await _lockout_error(validated_data):
            return refusal
        return redact_sensitive_fields(
            create_preview(
                resource_type="firewall_policy",
                resource_data=validated_data,
                resource_name=policy_name,
            ),
            redact_sensitive=redact_sensitive,
        )

    logger.info("Creating firewall policy '%s'", policy_name)

    try:
        created_policy_obj = await firewall_manager.create_firewall_policy(validated_data)

        if created_policy_obj and hasattr(created_policy_obj, "raw"):
            created_policy_details = created_policy_obj.raw
            new_policy_id = created_policy_details.get("_id", "unknown")
            logger.info("Created firewall policy '%s' with ID %s", policy_name, new_policy_id)
            return redact_sensitive_fields(
                {
                    "success": True,
                    "message": "Firewall policy '%s' created successfully." % policy_name,
                    "policy_id": new_policy_id,
                    "details": json.loads(json.dumps(created_policy_details, default=str)),
                },
                redact_sensitive=redact_sensitive,
            )
        else:
            logger.error("Failed to create firewall policy '%s'. Manager returned None.", policy_name)
            return {
                "success": False,
                "error": "Failed to create firewall policy '%s'. Check server logs." % policy_name,
            }

    except Exception as e:
        logger.error("Error creating firewall policy '%s': %s", policy_name, e, exc_info=True)
        return {"success": False, "error": "Failed to create firewall policy '%s': %s" % (policy_name, e)}


@server.tool(
    name="unifi_update_firewall_policy",
    description=(
        "Update specific fields of an existing V2 zone-based firewall policy by ID. "
        "Accepts: name, description, action (ALLOW/BLOCK/REJECT), enabled, source, "
        "destination, protocol, ip_version, logging, connection_state_type, "
        "connection_states, schedule. source/destination are deep-merged with the current policy and accept "
        "the same targeting and port fields as create (matching_target, port_matching_type, "
        "port, port_group_id, client_macs); the merged result is checked for port shape and "
        "selector activation, while the zone/IP/NETWORK completeness rules are checked on "
        "create only. To change policy order use unifi_reorder_firewall_policies; index is "
        "rejected here."
    ),
    permission_category="firewall_policies",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def update_firewall_policy(
    policy_id: Annotated[
        str,
        Field(
            description="Unique identifier (_id) of the firewall policy to update (from unifi_list_firewall_policies)"
        ),
    ],
    update_data: Annotated[
        Dict[str, Any],
        Field(
            description=(
                "Dictionary of V2 zone-based fields to update: name, description "
                "('' clears it), action (ALLOW/BLOCK/REJECT), enabled, source, destination, "
                "protocol, ip_version, logging, connection_state_type, connection_states, "
                "schedule. Any other top-level key is refused by name, not dropped. "
                "Partial source/destination dicts are merged with the current policy; "
                "port_matching_type='SPECIFIC' needs port, 'OBJECT' needs port_group_id, and "
                "switching port_matching_type, matching_target or matching_target_type "
                "retires the stored selectors the new values no longer use "
                "(port/port_group_id/client_macs/ips/ip_group_id/network_ids) automatically. "
                "index is not accepted here; use unifi_reorder_firewall_policies to change order."
            )
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, applies the update. When false (default), returns a preview of the changes"),
    ] = False,
) -> Dict[str, Any]:
    """Update specific fields of an existing V2 zone-based firewall policy. Requires confirmation."""
    redact_sensitive = should_redact_sensitive_fields()
    if not policy_id:
        return {"success": False, "error": "policy_id is required"}
    if not update_data:
        return {"success": False, "error": "update_data cannot be empty"}
    try:
        # normalize_policy_update is the shared MCP/API boundary; it rejects index
        # (the V2 endpoint silently ignores it) before any controller read or write.
        validated_data = normalize_policy_update(update_data)
    except ValueError as e:
        return {"success": False, "error": str(e)}

    updated_fields_list = list(validated_data.keys())

    try:
        current = await _read_policy(policy_id)
        if not current:
            return {
                "success": False,
                "error": "Firewall policy with ID '%s' not found." % policy_id,
            }

        # Retire deactivated selectors and validate each updated side as merged. The
        # manager runs the same step before its PUT; it is repeated here so the preview
        # shows the retired selectors and fails the same way.
        try:
            validated_data = prepare_policy_update(current, validated_data)
        except ValueError as e:
            return {"success": False, "error": str(e)}
        if not confirm and (refusal := await _lockout_error(deep_merge(current, validated_data))):
            return refusal

        if not confirm:
            return redact_sensitive_fields(
                update_preview(
                    resource_type="firewall_policy",
                    resource_id=policy_id,
                    resource_name=current.get("name"),
                    current_state=current,
                    updates=validated_data,
                ),
                redact_sensitive=redact_sensitive,
            )

        logger.info("Updating firewall policy '%s' fields: %s", policy_id, ", ".join(updated_fields_list))

        # The stored document just read is passed on, so the manager merges into it
        # without reading the policy a second time.
        success = await firewall_manager.update_firewall_policy(policy_id, validated_data, current=current)

        if success:
            updated_details = await _read_policy(policy_id) or {}

            # Verify the controller actually applied the requested changes.
            # For nested dicts (source, destination, schedule), check that each
            # requested key-value is present in the response (subset check),
            # since deep_merge preserves unmentioned sibling keys.
            # The log names the field, never the value: an update payload can carry a
            # MAC address, and a MAC never goes to a log.
            mismatched = []
            for field, expected in validated_data.items():
                actual = updated_details.get(field)
                if isinstance(expected, dict) and isinstance(actual, dict):
                    for k, v in expected.items():
                        if not _selector_applied(k, v, actual):
                            mismatched.append(field)
                            logger.warning("Firewall policy %s field '%s.%s' not applied", policy_id, field, k)
                            break
                elif not _field_applied(field, expected, updated_details):
                    mismatched.append(field)
                    logger.warning("Firewall policy %s field '%s' not applied", policy_id, field)
            if mismatched:
                return redact_sensitive_fields(
                    {
                        "success": False,
                        "policy_id": policy_id,
                        "error": "Controller accepted the request but did not apply changes to: %s"
                        % ", ".join(mismatched),
                        "details": json.loads(json.dumps(updated_details, default=str)),
                    },
                    redact_sensitive=redact_sensitive,
                )

            logger.info("Updated firewall policy (%s)", policy_id)
            return redact_sensitive_fields(
                {
                    "success": True,
                    "policy_id": policy_id,
                    "updated_fields": updated_fields_list,
                    "details": json.loads(json.dumps(updated_details, default=str)),
                },
                redact_sensitive=redact_sensitive,
            )
        else:
            logger.error("Failed to update firewall policy (%s). Manager returned false.", policy_id)
            return {
                "success": False,
                "policy_id": policy_id,
                "error": "Failed to update firewall policy (%s). Check server logs." % policy_id,
            }

    except Exception as e:
        logger.error("Error updating firewall policy %s: %s", policy_id, e, exc_info=True)
        return {"success": False, "error": "Failed to update firewall policy %s: %s" % (policy_id, e)}


@server.tool(
    name="unifi_get_firewall_policy_ordering",
    permission_action="read",
    auth="both",
    description=(
        "Get user-defined firewall policy ordering for a source/destination firewall zone pair. "
        "Returns policy IDs from the UniFi public integration API (UUIDs); these IDs are scoped "
        "to the ordering tool family — pass them ONLY to unifi_reorder_firewall_policies. They "
        "do NOT correspond to the policy IDs returned by unifi_list_firewall_policies or any "
        "other controller-API firewall tool. Requires UNIFI_NETWORK_API_KEY (or UNIFI_API_KEY on "
        "the UNIFI_HOST console) and session credentials. "
        "The current ordering path requires a legacy connection even when Integration zone UUIDs are supplied."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_firewall_policy_ordering(
    source_firewall_zone_id: Annotated[
        str,
        Field(description="Source firewall zone ID from unifi_list_firewall_zones"),
    ],
    destination_firewall_zone_id: Annotated[
        str,
        Field(description="Destination firewall zone ID from unifi_list_firewall_zones"),
    ],
) -> Dict[str, Any]:
    """Get user-defined firewall policy ordering for a zone pair."""
    try:
        if not source_firewall_zone_id or not destination_firewall_zone_id:
            return {"success": False, "error": "source_firewall_zone_id and destination_firewall_zone_id are required"}

        ordering = await firewall_manager.get_firewall_policy_ordering(
            source_firewall_zone_id,
            destination_firewall_zone_id,
        )
        return {
            "success": True,
            "source_firewall_zone_id": source_firewall_zone_id,
            "destination_firewall_zone_id": destination_firewall_zone_id,
            "ordering": ordering.get("orderedFirewallPolicyIds", ordering),
        }
    except Exception as e:
        logger.error("Error getting firewall policy ordering: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get firewall policy ordering: {e}"}


@server.tool(
    name="unifi_reorder_firewall_policies",
    auth="both",
    description=(
        "Reorder user-defined firewall policies for a source/destination firewall zone pair. "
        "Pass the complete orderedFirewallPolicyIds object obtained from "
        "unifi_get_firewall_policy_ordering (beforeSystemDefined + afterSystemDefined arrays). "
        "These IDs are integration-API UUIDs scoped to the ordering tool family — they are NOT "
        "the policy IDs returned by unifi_list_firewall_policies. Requires confirmation, "
        "UNIFI_NETWORK_API_KEY (or UNIFI_API_KEY on the UNIFI_HOST console) and session credentials. "
        "The current ordering path requires a legacy connection even when Integration zone UUIDs are supplied."
    ),
    permission_category="firewall_policies",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def reorder_firewall_policies(
    source_firewall_zone_id: Annotated[
        str,
        Field(description="Source firewall zone ID from unifi_list_firewall_zones"),
    ],
    destination_firewall_zone_id: Annotated[
        str,
        Field(description="Destination firewall zone ID from unifi_list_firewall_zones"),
    ],
    ordered_firewall_policy_ids: Annotated[
        Dict[str, list[str]],
        Field(
            description=(
                "Complete ordering object: {'beforeSystemDefined': [...], 'afterSystemDefined': [...]}. "
                "Preserve all existing policy IDs unless intentionally moving them."
            )
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, applies the reorder. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Reorder user-defined firewall policies for a zone pair."""
    try:
        if not source_firewall_zone_id or not destination_firewall_zone_id:
            return {"success": False, "error": "source_firewall_zone_id and destination_firewall_zone_id are required"}

        if not isinstance(ordered_firewall_policy_ids, dict):
            return {"success": False, "error": "ordered_firewall_policy_ids must be an object"}

        before = ordered_firewall_policy_ids.get("beforeSystemDefined")
        after = ordered_firewall_policy_ids.get("afterSystemDefined")
        if not isinstance(before, list) or not isinstance(after, list):
            return {
                "success": False,
                "error": "ordered_firewall_policy_ids must include beforeSystemDefined and afterSystemDefined arrays",
            }
        requested_order = before + after
        if not all(isinstance(policy_id, str) and policy_id for policy_id in requested_order):
            return {
                "success": False,
                "error": "ordered_firewall_policy_ids arrays must contain only non-empty policy ID strings",
            }
        duplicate_ids = sorted(policy_id for policy_id, count in Counter(requested_order).items() if count > 1)
        if duplicate_ids:
            return {
                "success": False,
                "error": "Reorder payload contains duplicate policy IDs: %s" % ", ".join(duplicate_ids),
            }

        current = await firewall_manager.get_firewall_policy_ordering(
            source_firewall_zone_id,
            destination_firewall_zone_id,
        )
        current_ordering = current.get("orderedFirewallPolicyIds", current)
        if not isinstance(current_ordering, dict):
            return {
                "success": False,
                "error": "Current firewall policy ordering response did not include an ordering object",
            }
        current_order = current_ordering.get("beforeSystemDefined", []) + current_ordering.get("afterSystemDefined", [])
        requested_counts = Counter(requested_order)
        current_counts = Counter(current_order)
        if requested_counts != current_counts:
            missing_ids = sorted((current_counts - requested_counts).elements())
            unexpected_ids = sorted((requested_counts - current_counts).elements())
            return {
                "success": False,
                "error": (
                    "Reorder payload must preserve the exact current policy ID set. "
                    "Missing: %s; unexpected: %s"
                    % (
                        ", ".join(missing_ids) or "none",
                        ", ".join(unexpected_ids) or "none",
                    )
                ),
                "current_ordering": current_ordering,
            }

        if not confirm:
            return update_preview(
                resource_type="firewall_policy_ordering",
                resource_id=f"{source_firewall_zone_id}->{destination_firewall_zone_id}",
                resource_name="Firewall policy ordering",
                current_state={"orderedFirewallPolicyIds": current_ordering},
                updates={"orderedFirewallPolicyIds": ordered_firewall_policy_ids},
            )

        result = await firewall_manager.reorder_firewall_policies(
            source_firewall_zone_id,
            destination_firewall_zone_id,
            ordered_firewall_policy_ids,
        )
        return {
            "success": True,
            "source_firewall_zone_id": source_firewall_zone_id,
            "destination_firewall_zone_id": destination_firewall_zone_id,
            "ordering": result.get("orderedFirewallPolicyIds", result),
        }
    except Exception as e:
        logger.error("Error reordering firewall policies: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to reorder firewall policies: {e}"}


_V2_ORDER_SCOPE = (
    "These IDs are scoped to the V2 firewall policy tool family — do not pass them to "
    "unifi_get_firewall_policy_ordering, unifi_reorder_firewall_policies or other Integration API tools."
)
_V2_ZONE_ID = "V2 firewall zone ID from unifi_list_firewall_zones"


@server.tool(
    name="unifi_get_firewall_policy_order",
    permission_action="read",
    auth="local_only",
    description=(
        "Get the order of the user-defined firewall policies between two zones through the V2 API, "
        "as V2 policy IDs split into before_predefined_ids and after_predefined_ids. "
        "Requires Network session credentials. " + _V2_ORDER_SCOPE
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_firewall_policy_order(
    source_zone_id: Annotated[str, Field(description="Source " + _V2_ZONE_ID)],
    destination_zone_id: Annotated[str, Field(description="Destination " + _V2_ZONE_ID)],
) -> Dict[str, Any]:
    """Get the V2 order of the user-defined firewall policies for a zone pair."""
    try:
        order = await firewall_manager.get_firewall_policy_order_v2(source_zone_id, destination_zone_id)
        return {
            "success": True,
            "source_zone_id": source_zone_id,
            "destination_zone_id": destination_zone_id,
            "order": order,
        }
    except Exception as e:
        logger.error("Error getting V2 firewall policy order: %s", e, exc_info=True)
        return {"success": False, "error": "Failed to get firewall policy order: %s" % e}


@server.tool(
    name="unifi_set_firewall_policy_order",
    auth="local_only",
    description=(
        "Reorder the user-defined firewall policies between two zones through the V2 API, with a "
        "read-back of the applied order. Pass every current policy ID from "
        "unifi_get_firewall_policy_order. Requires confirmation and Network session credentials. " + _V2_ORDER_SCOPE
    ),
    permission_category="firewall_policies",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def set_firewall_policy_order(
    source_zone_id: Annotated[str, Field(description="Source " + _V2_ZONE_ID)],
    destination_zone_id: Annotated[str, Field(description="Destination " + _V2_ZONE_ID)],
    before_predefined_ids: Annotated[
        list[str],
        Field(description="V2 policy IDs to place before the predefined policies, first match first"),
    ],
    after_predefined_ids: Annotated[
        list[str],
        Field(
            description=(
                "V2 policy IDs to place after the predefined policies, first match first. Together with "
                "before_predefined_ids, exactly the pair's current user policy IDs"
            )
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, applies the reorder. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Reorder the user-defined firewall policies for a zone pair through the V2 API."""
    try:
        if not confirm:
            preview = await firewall_manager.preview_reorder_firewall_policies_v2(
                source_zone_id,
                destination_zone_id,
                before_predefined_ids,
                after_predefined_ids,
            )
            return update_preview(
                resource_type="firewall_policy_order",
                resource_id=f"{source_zone_id}->{destination_zone_id}",
                resource_name="Firewall policy order",
                current_state=preview["current"],
                updates=preview["requested"],
            )

        order = await firewall_manager.reorder_firewall_policies_v2(
            source_zone_id,
            destination_zone_id,
            before_predefined_ids,
            after_predefined_ids,
        )
        return {
            "success": True,
            "source_zone_id": source_zone_id,
            "destination_zone_id": destination_zone_id,
            "order": order,
        }
    except Exception as e:
        logger.error("Error reordering firewall policies through the V2 API: %s", e, exc_info=True)
        return {"success": False, "error": "Failed to reorder firewall policies: %s" % e}


@server.tool(
    name="unifi_list_firewall_zones",
    permission_action="read",
    auth="either",
    description="List controller firewall zones (V2 API) with the network IDs assigned to each "
    "(networks; resolve them with unifi_list_networks). Returned IDs are V2 controller "
    "ObjectIDs, not Integration API UUIDs; use them with the firewall-zone CRUD tools and "
    "network firewall_zone_id.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_firewall_zones() -> Dict[str, Any]:
    try:
        zones = await firewall_manager.get_firewall_zones()
        formatted = [firewall_zone_from_controller(z).model_dump(exclude_none=True) for z in zones]
        result = {
            "success": True,
            "site": firewall_manager._connection.site,
            "count": len(formatted),
            "zones": formatted,
        }
        if not formatted:
            result["note"] = LEGACY_ENGINE_HINT
        return result
    except Exception as exc:
        logger.error("Error listing firewall zones: %s", exc, exc_info=True)
        return {"success": False, "error": f"Failed to list firewall zones: {exc}"}


@server.tool(
    name="unifi_create_firewall_zone",
    description="Create a new firewall zone. Zones group networks for zone-based "
    "firewall policy targeting. Network assignment happens separately via "
    "firewall_zone_id on unifi_update_network. Requires UNIFI_NETWORK_API_KEY "
    "(or UNIFI_API_KEY on the UNIFI_HOST console) and session authentication. "
    "Returns a V2 controller ObjectID, not an Integration API UUID. Requires confirmation.",
    permission_category="firewall",
    permission_action="create",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
    auth="both",
)
async def create_firewall_zone(
    name: Annotated[str, Field(description="Name of the firewall zone (must be unique)")],
    confirm: Annotated[
        bool,
        Field(description="When true, creates the zone. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Creates a new firewall zone."""
    name = name.strip()
    if not name:
        return {"success": False, "error": "name is required"}

    if not confirm:
        return create_preview(
            resource_type="firewall_zone",
            resource_data={"name": name, "networkIds": []},
            resource_name=name,
        )

    try:
        zone = await firewall_manager.create_firewall_zone(name)
        return {
            "success": True,
            "message": f"Firewall zone '{name}' created successfully.",
            "zone": firewall_zone_from_controller(zone).model_dump(exclude_none=True),
        }
    except Exception as e:
        logger.error("Error creating firewall zone: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to create firewall zone: {e}"}


@server.tool(
    name="unifi_update_firewall_zone",
    description="Rename an existing firewall zone by ID. Only the name is mutable; "
    "network membership is managed via firewall_zone_id on the network. Requires UNIFI_NETWORK_API_KEY "
    "(or UNIFI_API_KEY on the UNIFI_HOST console) and session authentication. The ID must come from "
    "unifi_list_firewall_zones; it is a V2 controller ObjectID, not an Integration API UUID. Requires confirmation.",
    permission_category="firewall",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    auth="both",
)
async def update_firewall_zone(
    zone_id: Annotated[
        str,
        Field(description="V2 controller ObjectID from unifi_list_firewall_zones; not an Integration API UUID"),
    ],
    name: Annotated[str, Field(description="New name for the zone")],
    confirm: Annotated[
        bool,
        Field(description="When true, updates the zone. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Renames an existing firewall zone."""
    if not zone_id:
        return {"success": False, "error": "zone_id is required"}
    name = name.strip()
    if not name:
        return {"success": False, "error": "name is required"}

    if not confirm:
        try:
            current = await firewall_manager.get_firewall_zone_by_id(zone_id)
            if current.get("default_zone"):
                return {
                    "success": False,
                    "error": f"Cannot rename system-defined firewall zone '{current.get('name')}'.",
                }
            current_state = firewall_zone_from_controller(current).model_dump(exclude_none=True)
            return update_preview(
                resource_type="firewall_zone",
                resource_id=zone_id,
                resource_name=current_state.get("name") or zone_id,
                current_state=current_state,
                updates={"name": name},
            )
        except Exception as e:
            logger.error("Error previewing firewall zone update %s: %s", zone_id, e, exc_info=True)
            return {"success": False, "error": f"Failed to preview firewall zone update '{zone_id}': {e}"}

    try:
        success = await firewall_manager.update_firewall_zone(zone_id, name)
        if success:
            return {"success": True, "message": f"Firewall zone '{zone_id}' renamed to '{name}'."}
        return {"success": False, "error": f"Failed to update firewall zone '{zone_id}'."}
    except Exception as e:
        logger.error("Error updating firewall zone %s: %s", zone_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to update firewall zone '{zone_id}': {e}"}


@server.tool(
    name="unifi_delete_firewall_zone",
    description="Delete a firewall zone by ID. System-defined zones cannot be deleted. "
    "Requires UNIFI_NETWORK_API_KEY (or UNIFI_API_KEY on the UNIFI_HOST console) and session "
    "authentication. The ID must come from unifi_list_firewall_zones; it is a V2 controller ObjectID, "
    "not an Integration API UUID. Requires confirmation.",
    permission_category="firewall",
    permission_action="delete",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
    auth="both",
)
async def delete_firewall_zone(
    zone_id: Annotated[
        str,
        Field(description="V2 controller ObjectID from unifi_list_firewall_zones; not an Integration API UUID"),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, deletes the zone. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Deletes a firewall zone."""
    if not zone_id:
        return {"success": False, "error": "zone_id is required"}

    if not confirm:
        try:
            current = await firewall_manager.get_firewall_zone_by_id(zone_id)
            if current.get("default_zone"):
                return {
                    "success": False,
                    "error": f"Cannot delete system-defined firewall zone '{current.get('name')}'.",
                }
            current_state = firewall_zone_from_controller(current).model_dump(exclude_none=True)
            return delete_preview(
                resource_type="firewall_zone",
                resource_id=zone_id,
                resource_data=current_state,
                resource_name=current_state.get("name") or zone_id,
                warnings=[
                    "System-defined zones cannot be deleted.",
                    "Reassign member networks and review policies before deleting this zone.",
                ],
            )
        except Exception as e:
            logger.error("Error previewing firewall zone deletion %s: %s", zone_id, e, exc_info=True)
            return {"success": False, "error": f"Failed to preview firewall zone deletion '{zone_id}': {e}"}

    try:
        success = await firewall_manager.delete_firewall_zone(zone_id)
        if success:
            return {"success": True, "message": f"Firewall zone '{zone_id}' deleted successfully."}
        return {"success": False, "error": f"Failed to delete firewall zone '{zone_id}'."}
    except Exception as e:
        logger.error("Error deleting firewall zone %s: %s", zone_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to delete firewall zone '{zone_id}': {e}"}


# ---- Legacy Firewall Rules (v1 REST) ----


@server.tool(
    name="unifi_list_legacy_firewall_rules",
    permission_action="read",
    description=(
        "List legacy pre-zone-based firewall rules from the UniFi controller. "
        "Use this on sites that still use the legacy firewall engine and return no "
        "V2 zone-based firewall policies. Returns ruleset, rule_index, action "
        "(lowercase accept/drop/reject), source and destination addresses, ports, "
        "networks and firewall groups, protocol, connection-state matching, "
        "logging, and enabled state."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_legacy_firewall_rules() -> Dict[str, Any]:
    """Lists legacy firewall rules for the current UniFi site."""
    redact_sensitive = should_redact_sensitive_fields()
    try:
        rules = await firewall_manager.get_legacy_firewall_rules()
        formatted = [legacy_firewall_rule_from_controller(r).model_dump(exclude_none=True) for r in rules]
        return redact_sensitive_fields(
            {
                "success": True,
                "engine": "legacy",
                "site": firewall_manager._connection.site,
                "count": len(formatted),
                "rules": formatted,
            },
            redact_sensitive=redact_sensitive,
        )
    except Exception as e:
        logger.error("Error listing legacy firewall rules: %s", e, exc_info=True)
        return {
            "success": False,
            "engine": "legacy",
            "error": f"Failed to list legacy firewall rules: {e}",
        }


# ---- Firewall Groups (address-group, port-group) ----


@server.tool(
    name="unifi_list_firewall_groups",
    permission_action="read",
    description="List firewall groups (address and port groups) used as reusable objects in firewall policies. "
    "Address groups contain IP addresses/CIDRs, port groups contain port numbers/ranges. "
    "These are referenced by firewall policies via ip_group_id and port_group_id fields.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_firewall_groups() -> Dict[str, Any]:
    """Lists all firewall groups."""
    try:
        groups = await firewall_manager.get_firewall_groups()
        formatted = [firewall_group_from_controller(g).model_dump(exclude_none=True) for g in groups]
        return {
            "success": True,
            "site": firewall_manager._connection.site,
            "count": len(formatted),
            "groups": formatted,
        }
    except Exception as e:
        logger.error("Error listing firewall groups: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list firewall groups: {e}"}


# ---- Firewall snapshots (before/after a change) ----


def _snapshot_summary(stored: StoredFirewallSnapshot) -> Dict[str, Any]:
    snapshot = stored.snapshot
    summary: Dict[str, Any] = {
        "snapshot_id": stored.snapshot_id,
        "site": snapshot.site,
        "engine": snapshot.engine,
        "captured_at": snapshot.captured_at.isoformat().replace("+00:00", "Z"),
        "kept_until": stored.kept_until.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "counts": snapshot.counts.model_dump(),
    }
    if snapshot.unmodeled_keys:
        summary["not_compared"] = snapshot.unmodeled_keys
    return summary


async def _take_snapshot() -> StoredFirewallSnapshot:
    return firewall_snapshots.save(await firewall_manager.get_firewall_snapshot())


@server.tool(
    name="unifi_save_firewall_snapshot",
    permission_action="read",
    description=(
        "Read the whole firewall configuration fresh (policies, zones, firewall groups, legacy rules) and keep it "
        "on the server as a snapshot. Returns its snapshot_id and counts, not the records. Take one before a "
        "firewall change and pass its ID to unifi_compare_firewall_snapshots after. Snapshots live in the "
        f"server's memory only: up to {firewall_snapshots.max_snapshots}, for 24 hours or until the server restarts."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def save_firewall_snapshot() -> Dict[str, Any]:
    try:
        return {"success": True, **_snapshot_summary(await _take_snapshot())}
    except Exception as e:
        logger.error("Error saving firewall snapshot: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to save firewall snapshot: {e}"}


@server.tool(
    name="unifi_compare_firewall_snapshots",
    permission_action="read",
    description=(
        "Compare two firewall snapshots from unifi_save_firewall_snapshot and return only what changed: records "
        "added and removed (whole), and for changed records just the fields that differ. Leave "
        "after_snapshot_id out to compare against the firewall as it is now; that snapshot is saved too and "
        "its ID returned. Both snapshots must come from the same console and site."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def compare_firewall_snapshots(
    before_snapshot_id: Annotated[str, Field(description="snapshot_id of the earlier snapshot")],
    after_snapshot_id: Annotated[
        Optional[str],
        Field(description="snapshot_id of the later snapshot; leave out to snapshot the firewall now"),
    ] = None,
) -> Dict[str, Any]:
    redact_sensitive = should_redact_sensitive_fields()
    try:
        before = firewall_snapshots.get(before_snapshot_id)
        after = firewall_snapshots.get(after_snapshot_id) if after_snapshot_id else await _take_snapshot()
        diff = compact_firewall_diff(diff_firewall_snapshots(before.snapshot, after.snapshot))
        return redact_sensitive_fields(
            {
                "success": True,
                "before_snapshot_id": before.snapshot_id,
                "after_snapshot_id": after.snapshot_id,
                "site": after.snapshot.site,
                **diff,
            },
            redact_sensitive=redact_sensitive,
        )
    except (UniFiNotFoundError, ValueError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error comparing firewall snapshots: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to compare firewall snapshots: {e}"}


@server.tool(
    name="unifi_get_firewall_group_details",
    permission_action="read",
    description="Get detailed configuration for a specific firewall group by ID.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_firewall_group_details(
    group_id: Annotated[str, Field(description="The unique identifier (_id) of the firewall group")],
) -> Dict[str, Any]:
    """Gets a specific firewall group."""
    redact_sensitive = should_redact_sensitive_fields()
    try:
        if not group_id:
            return {"success": False, "error": "group_id is required"}

        group = await firewall_manager.get_firewall_group_by_id(group_id)
        if not group:
            return {"success": False, "error": f"Firewall group '{group_id}' not found."}

        return redact_sensitive_fields(
            {
                "success": True,
                "group_id": group_id,
                "details": firewall_group_from_controller(group).model_dump(exclude_none=True),
            },
            redact_sensitive=redact_sensitive,
        )
    except Exception as e:
        logger.error("Error getting firewall group %s: %s", group_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to get firewall group {group_id}: {e}"}


@server.tool(
    name="unifi_create_firewall_group",
    description="Create a new firewall group (address or port group). "
    "group_type must be 'address-group' (for IPs/CIDRs), 'ipv6-address-group', or 'port-group' (for port numbers/ranges). "
    "IMPORTANT: group_type cannot be changed after creation. "
    "members format: addresses use ['10.0.0.1', '10.0.0.0/24'], ports use ['80', '443', '8080-8090']. "
    "Requires confirmation.",
    permission_category="firewall",
    permission_action="create",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
)
async def create_firewall_group(
    group_data: Annotated[
        dict,
        Field(description="Firewall group fields: name, group_type, and members"),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, creates the group. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Creates a new firewall group."""
    redact_sensitive = should_redact_sensitive_fields()
    try:
        controller_data = validate_group_create(group_data)
        public_data = FirewallGroup(**group_data).model_dump(exclude_none=True)
        name = public_data["name"]

        if not confirm:
            return redact_sensitive_fields(
                create_preview(
                    resource_type="firewall_group",
                    resource_data=public_data,
                    resource_name=name,
                ),
                redact_sensitive=redact_sensitive,
            )

        result = await firewall_manager.create_firewall_group(controller_data)
        if result:
            return redact_sensitive_fields(
                {
                    "success": True,
                    "message": f"Firewall group '{name}' created successfully.",
                    "group": firewall_group_from_controller(result).model_dump(exclude_none=True),
                },
                redact_sensitive=redact_sensitive,
            )
        return {"success": False, "error": f"Failed to create firewall group '{name}'."}
    except Exception as e:
        logger.error("Error creating firewall group: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to create firewall group: {e}"}


@server.tool(
    name="unifi_update_firewall_group",
    description="Update an existing firewall group. Pass only the fields you want to change — current values are "
    "automatically preserved. Accepted fields are name and members; group_type cannot be changed. Requires confirmation.",
    permission_category="firewall",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def update_firewall_group(
    group_id: Annotated[str, Field(description="The ID of the group to update")],
    update_data: Annotated[
        dict,
        Field(description="Fields to update: name and/or members"),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, updates the group. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Updates an existing firewall group."""
    redact_sensitive = should_redact_sensitive_fields()
    if not isinstance(group_id, str) or not group_id.strip():
        return {"success": False, "error": "group_id is required"}
    try:
        controller_updates = validate_group_update(update_data)
        public_updates = FirewallGroup(**update_data).model_dump(include=set(update_data), exclude_none=True)

        if not confirm:
            current = await firewall_manager.get_firewall_group_by_id(group_id)
            if current is None:
                return {"success": False, "error": f"Firewall group '{group_id}' not found."}
            public_current = firewall_group_from_controller(current).model_dump(exclude_none=True)
            return redact_sensitive_fields(
                update_preview(
                    resource_type="firewall_group",
                    resource_id=group_id,
                    resource_name=public_current.get("name"),
                    current_state=public_current,
                    updates=public_updates,
                ),
                redact_sensitive=redact_sensitive,
            )

        success = await firewall_manager.update_firewall_group(group_id, controller_updates)
        if success:
            return {"success": True, "message": f"Firewall group '{group_id}' updated successfully."}
        return {"success": False, "error": f"Failed to update firewall group '{group_id}'."}
    except Exception as e:
        logger.error("Error updating firewall group %s: %s", group_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to update firewall group '{group_id}': {e}"}


@server.tool(
    name="unifi_delete_firewall_group",
    description="Delete a firewall group. Requires confirmation. "
    "WARNING: Firewall policies referencing this group via ip_group_id or port_group_id may break.",
    permission_category="firewall",
    permission_action="delete",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def delete_firewall_group(
    group_id: Annotated[str, Field(description="The ID of the group to delete")],
    confirm: Annotated[
        bool,
        Field(description="When true, deletes the group. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Deletes a firewall group."""
    if not confirm:
        return delete_preview(
            resource_type="firewall_group",
            resource_id=group_id,
            resource_data={"group_id": group_id},
            resource_name=group_id,
            warnings=["Firewall policies referencing this group via ip_group_id or port_group_id may break."],
        )

    try:
        success = await firewall_manager.delete_firewall_group(group_id)
        if success:
            return {"success": True, "message": f"Firewall group '{group_id}' deleted successfully."}
        return {"success": False, "error": f"Failed to delete firewall group '{group_id}'."}
    except Exception as e:
        logger.error("Error deleting firewall group %s: %s", group_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to delete firewall group '{group_id}': {e}"}


@server.tool(
    name="unifi_delete_firewall_policy",
    description=(
        "Delete a firewall policy by ID. Requires confirmation. "
        "WARNING: Removing an ALLOW rule may block traffic. Removing a BLOCK rule may open access."
    ),
    permission_category="firewall_policies",
    permission_action="delete",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def delete_firewall_policy(
    policy_id: Annotated[
        str,
        Field(
            description="Unique identifier (_id) of the firewall policy to delete (from unifi_list_firewall_policies)"
        ),
    ],
    confirm: Annotated[
        bool,
        Field(
            description="When true, deletes the policy. When false (default), returns a preview. "
            "WARNING: Removing an ALLOW rule may block traffic"
        ),
    ] = False,
) -> Dict[str, Any]:
    """Delete a firewall policy by ID."""
    if not confirm:
        return delete_preview(
            resource_type="firewall_policy",
            resource_id=policy_id,
            resource_data={"policy_id": policy_id},
            resource_name=policy_id,
            warnings=["Removing an ALLOW rule may block traffic. Removing a BLOCK rule may open access."],
        )

    try:
        success = await firewall_manager.delete_firewall_policy(policy_id)
        if success:
            return {"success": True, "message": "Firewall policy '%s' deleted successfully." % policy_id}
        return {"success": False, "error": "Failed to delete firewall policy '%s'." % policy_id}
    except Exception as e:
        logger.error("Error deleting firewall policy %s: %s", policy_id, e, exc_info=True)
        return {"success": False, "error": "Failed to delete firewall policy %s: %s" % (policy_id, e)}
