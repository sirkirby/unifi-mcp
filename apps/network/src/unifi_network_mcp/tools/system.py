"""
Unifi Network MCP system tools.

This module provides MCP tools to interact with a Unifi Network Controller's system functions.
"""

import logging
import re
from typing import Annotated, Any, Dict, Literal, Optional

from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError, WithJsonSchema

from unifi_core.config_helpers import parse_config_bool
from unifi_core.confirmation import create_preview, delete_preview, update_preview
from unifi_core.exceptions import UniFiNotFoundError, UniFiValidationError, http_status
from unifi_core.network.models.ips_suppression import (
    IpsSuppressionConflict,
    IpsSuppressionCreate,
    IpsSuppressionDelete,
)
from unifi_core.network.models.mdns import mdns_to_controller_update, validate_mdns_service_selection
from unifi_core.network.models.system import (
    autobackup_to_controller_update,
    backup_from_controller,
    mgmt_from_controller,
    network_health_from_controller,
    site_settings_from_controller,
    snmp_from_controller,
    snmp_to_controller_update,
    system_info_from_controller,
)
from unifi_core.network.models.threat_management import (
    ThreatManagementToolInput,
    ThreatManagementValidationError,
    threat_management_input_schema,
    threat_management_to_controller_update,
)
from unifi_core.redaction import redact_sensitive_fields
from unifi_core.write_verification import format_tool_payload
from unifi_network_mcp.runtime import server, should_redact_sensitive_fields, system_manager

logger = logging.getLogger(__name__)


# Explicitly retrieve and log the server instance to confirm it's being used
logger.info("System tools module loaded, server instance: %s", server)


@server.tool(
    name="unifi_summarize_support_file",
    permission_action="read",
    auth="either",
    description=(
        "Summarize a selected interface in the operator-configured local UniFi OS support archive. "
        "Single-console stdio only. Returns retained ranges and separate kernel and journal counts, never raw logs. "
        "Use boot=latest or previous relative to the last retained boot. Start inclusive, end exclusive, with UTC offsets."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def summarize_support_file(
    interface: Annotated[str, Field(description="Exact Linux interface name, for example eth2")],
    boot: Literal["all", "latest", "previous"] = "all",
    start: str | None = None,
    end: str | None = None,
) -> Dict[str, Any]:
    from unifi_network_mcp import runtime

    try:
        config = runtime.get_config().server
        # Match resolve_http_config before its process-specific port binding decision.
        http_enabled = parse_config_bool(config.get("http", {}).get("enabled", False))
        if http_enabled or len(runtime.console_handles()) != 1:
            return {"success": False, "error": "Local support files require a single-console stdio-only server."}
        path = config.get("support_file")
        if not path:
            return {
                "success": False,
                "error": "Set UNIFI_NETWORK_SUPPORT_FILE to opt in to local support file analysis.",
            }
        summary = await system_manager.summarize_support_file(path, interface, boot, start, end)
        return {"success": True, "data": summary}
    except UniFiValidationError as exc:
        return {"success": False, "error": str(exc)}
    except Exception:
        return {"success": False, "error": "Cannot summarize the selected support file."}


@server.tool(
    name="unifi_get_mdns_settings",
    permission_action="read",
    auth="either",
    description="Get site-wide mDNS service settings and read-only network scope.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_mdns_settings() -> Dict[str, Any]:
    try:
        settings = await system_manager.get_mdns_settings()
        return redact_sensitive_fields(
            {"success": True, "site": system_manager._connection.site, "mdns_settings": settings.model_dump()},
            redact_sensitive=should_redact_sensitive_fields(),
        )
    except Exception as exc:
        logger.error("Failed to get mDNS settings: %s", type(exc).__name__)
        return {"success": False, "error": "Failed to get mDNS settings"}


@server.tool(
    name="unifi_update_mdns_settings",
    auth="local_only",
    description=(
        "Update site-wide mDNS service mode, predefined services, or custom services. "
        "Pass only the fields you want to change — current values are automatically preserved. "
        "Each provided service list replaces the entire list. "
        "Mode 'all' requires both service lists empty; mode 'custom' requires at least one service. "
        "Network scope (enabled_for and enabled_for_network_ids) is read-only and preserved. "
        "Changes may affect service discovery. Requires confirmation."
    ),
    permission_category="system",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
)
async def update_mdns_settings(
    update_data: Annotated[
        Dict[str, Any],
        Field(description="Partial mDNS service settings: mode, predefined_services, custom_services only"),
    ],
    confirm: Annotated[bool, Field(description="Apply update when true; preview when false")] = False,
) -> Dict[str, Any]:
    try:
        updates = mdns_to_controller_update(update_data)
    except ValueError as exc:
        return {"success": False, "error": str(exc)}
    if not confirm:
        try:
            current = (await system_manager.get_mdns_settings()).model_dump()
            try:
                validate_mdns_service_selection({**current, **updates})
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
            return redact_sensitive_fields(
                update_preview(
                    resource_type="mdns_settings",
                    resource_id=current.get("id") or "mdns",
                    resource_name="mDNS Settings",
                    current_state=current,
                    updates=updates,
                    warnings=["Changes may affect service discovery; network scope is preserved."],
                ),
                redact_sensitive=should_redact_sensitive_fields(),
            )
        except Exception as exc:
            logger.error("Failed to prepare mDNS preview: %s", type(exc).__name__)
            return {"success": False, "error": "Failed to prepare mDNS settings preview"}
    try:
        result = await system_manager.update_mdns_settings(updates)
        return redact_sensitive_fields(
            format_tool_payload(
                result,
                site=system_manager._connection.site,
                success_message="mDNS settings updated and verified.",
            ),
            redact_sensitive=should_redact_sensitive_fields(),
        )
    except Exception as exc:
        logger.error("Failed to update mDNS settings: %s", type(exc).__name__)
        return {"success": False, "error": "Failed to update mDNS settings"}


@server.tool(
    name="unifi_update_threat_management_settings",
    input_schema=threat_management_input_schema(ThreatManagementToolInput),
    auth="local_only",
    description=(
        "Update site-wide IPS mode/category selection or traffic identification settings and verify persistence. "
        "Pass only the fields you want to change — current values are automatically preserved. "
        "Use separate calls for IPS and traffic identification fields. Category lists replace the full list and "
        "select manual filtering; codes are validated against the gateway catalog. Disabling IPS also disables "
        "filtering and clears categories; enabling requires protected networks and nonempty manual categories. "
        "Network scope is read-only. ipsInline can only be preserved if already in use. Changes may reduce "
        "inspection or disrupt traffic identification and require confirmation. MCP previews show live before/after "
        "state; API action previews show submitted arguments only."
    ),
    permission_category="system",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def update_threat_management_settings(
    update_data: Annotated[Dict[str, Any], WithJsonSchema(threat_management_input_schema())],
    confirm: Annotated[bool, Field(description="Apply when true; return a live preview when false")] = False,
) -> Dict[str, Any]:
    """Delegate validated preview/apply operations to the shared manager."""
    try:
        updates = threat_management_to_controller_update(update_data)
        if not confirm:
            prepared = await system_manager.preview_threat_management_settings(updates)
            result = update_preview(
                resource_type="threat_management_settings",
                resource_id=prepared["section"],
                resource_name="Threat Management Settings",
                current_state=prepared["current"],
                updates=prepared["after"],
                warnings=[
                    "May reduce threat inspection or traffic identification while the gateway provisions changes."
                ],
            )
        else:
            result = format_tool_payload(
                await system_manager.update_threat_management_settings(updates),
                site=system_manager._connection.site,
                success_message="Threat management settings updated and verified.",
            )
        return redact_sensitive_fields(result, redact_sensitive=should_redact_sensitive_fields())
    except ThreatManagementValidationError as exc:
        return {"success": False, "error": f"Failed to update threat management settings: {exc}"}
    except Exception as exc:
        logger.error("Failed to update threat management settings: %s", type(exc).__name__)
        return {
            "success": False,
            "error": "Failed to update threat management settings; check Network session and controller compatibility",
        }


@server.tool(
    name="unifi_get_threat_management_settings",
    permission_action="read",
    auth="either",
    description="Get site-wide threat management (IDS/IPS) and traffic identification settings.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_threat_management_settings() -> Dict[str, Any]:
    """Get site-wide threat management (IDS/IPS) and traffic identification settings."""
    try:
        settings = await system_manager.get_threat_management_settings()
        return redact_sensitive_fields(
            {
                "success": True,
                "site": system_manager._connection.site,
                "threat_management_settings": settings.model_dump(),
            },
            redact_sensitive=should_redact_sensitive_fields(),
        )
    except Exception as exc:
        logger.error("Failed to get threat management settings: %s", type(exc).__name__)
        return {"success": False, "error": "Failed to get threat management settings"}


@server.tool(
    name="unifi_list_ips_suppressions",
    permission_action="read",
    auth="either",
    description=(
        "List IPS signature suppressions (one entry per signature and target, with scope global, source, "
        "destination, or both) and detection exclusions. Use to explain missing IPS events or audit stale "
        "suppressions. The controller records no creation time."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_ips_suppressions() -> Dict[str, Any]:
    """List IPS signature suppressions and detection exclusions."""
    try:
        result = await system_manager.list_ips_suppressions()
        return redact_sensitive_fields(
            {
                "success": True,
                "site": system_manager._connection.site,
                "count": len(result.suppressions),
                **result.model_dump(),
            },
            redact_sensitive=should_redact_sensitive_fields(),
        )
    except Exception as exc:
        logger.error("Failed to list IPS suppressions: %s", type(exc).__name__)
        return {"success": False, "error": "Failed to list IPS suppressions"}


_CREATE_FIELDS = IpsSuppressionCreate.model_fields
_DELETE_FIELDS = IpsSuppressionDelete.model_fields
_SUPPRESSION_WARNING = "A suppressed signature raises no IPS event for the traffic it covers."


def _validation_text(exc: ValidationError) -> str:
    """The first problem, without the rejected value."""
    return exc.errors()[0]["msg"].removeprefix("Value error, ")


def _preview_fields(request: IpsSuppressionCreate | IpsSuppressionDelete, prepared: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "resource_type": "ips_suppression",
        "resource_id": f"{request.gid}:{request.signature_id}",
        "resource_name": None,
        "current_state": {"suppressions": prepared["current"]},
        "updates": {"suppressions": prepared["after"]},
        "warnings": [_SUPPRESSION_WARNING],
    }


@server.tool(
    name="unifi_create_ips_suppression",
    auth="local_only",
    description=(
        "Suppress an IPS signature for all traffic, or for one address or CIDR subnet in one direction, and "
        "verify persistence. Adds to the signature's existing suppression. Suppressing hides real detections and "
        "requires confirmation; the preview shows the signature's live before/after entries."
    ),
    permission_category="system",
    permission_action="create",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def create_ips_suppression(
    signature_id: Annotated[int, Field(gt=0, description=_CREATE_FIELDS["signature_id"].description)],
    scope: Annotated[
        Literal["global", "source", "destination", "both"], Field(description=_CREATE_FIELDS["scope"].description)
    ],
    target: Annotated[Optional[str], Field(description=_CREATE_FIELDS["target"].description)] = None,
    gid: Annotated[int, Field(gt=0, description=_CREATE_FIELDS["gid"].description)] = 1,
    signature: Annotated[Optional[str], Field(description=_CREATE_FIELDS["signature"].description)] = None,
    category: Annotated[Optional[str], Field(description=_CREATE_FIELDS["category"].description)] = None,
    confirm: Annotated[bool, Field(description="Apply when true; return a live preview when false")] = False,
) -> Dict[str, Any]:
    """Suppress an IPS signature."""
    try:
        request = IpsSuppressionCreate(
            signature_id=signature_id, gid=gid, scope=scope, target=target, signature=signature, category=category
        )
        if not confirm:
            prepared = await system_manager.preview_ips_suppression_change(request)
            result = update_preview(**_preview_fields(request, prepared))
        else:
            result = format_tool_payload(
                await system_manager.create_ips_suppression(request),
                site=system_manager._connection.site,
                success_message="IPS suppression created and verified.",
            )
        return redact_sensitive_fields(result, redact_sensitive=should_redact_sensitive_fields())
    except ValidationError as exc:
        return {"success": False, "error": f"Failed to create IPS suppression: {_validation_text(exc)}"}
    except IpsSuppressionConflict as exc:
        return {"success": False, "error": f"Failed to create IPS suppression: {exc}"}
    except Exception as exc:
        logger.error("Failed to create IPS suppression: %s", type(exc).__name__)
        return {
            "success": False,
            "error": "Failed to create IPS suppression; check Network session and controller compatibility",
        }


@server.tool(
    name="unifi_delete_ips_suppression",
    auth="local_only",
    description=(
        "Remove an IPS signature's suppression, or one of its targets, and verify persistence. Removing the last "
        "target removes the suppression. Requires confirmation; the preview shows the signature's live before/after "
        "entries."
    ),
    permission_category="system",
    permission_action="delete",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def delete_ips_suppression(
    signature_id: Annotated[int, Field(gt=0, description=_DELETE_FIELDS["signature_id"].description)],
    target: Annotated[Optional[str], Field(description=_DELETE_FIELDS["target"].description)] = None,
    scope: Annotated[
        Optional[Literal["source", "destination", "both"]], Field(description=_DELETE_FIELDS["scope"].description)
    ] = None,
    gid: Annotated[int, Field(gt=0, description=_DELETE_FIELDS["gid"].description)] = 1,
    confirm: Annotated[bool, Field(description="Apply when true; return a live preview when false")] = False,
) -> Dict[str, Any]:
    """Remove an IPS signature suppression or one of its targets."""
    try:
        request = IpsSuppressionDelete(signature_id=signature_id, gid=gid, target=target, scope=scope)
        if not confirm:
            prepared = await system_manager.preview_ips_suppression_change(request)
            result = update_preview(**_preview_fields(request, prepared))
        else:
            result = format_tool_payload(
                await system_manager.delete_ips_suppression(request),
                site=system_manager._connection.site,
                success_message="IPS suppression removed and verified.",
            )
        return redact_sensitive_fields(result, redact_sensitive=should_redact_sensitive_fields())
    except ValidationError as exc:
        return {"success": False, "error": f"Failed to delete IPS suppression: {_validation_text(exc)}"}
    except IpsSuppressionConflict as exc:
        return {"success": False, "error": f"Failed to delete IPS suppression: {exc}"}
    except UniFiNotFoundError:
        return {"success": False, "error": "Failed to delete IPS suppression: no such suppression or target"}
    except Exception as exc:
        logger.error("Failed to delete IPS suppression: %s", type(exc).__name__)
        return {
            "success": False,
            "error": "Failed to delete IPS suppression; check Network session and controller compatibility",
        }


@server.tool(
    name="unifi_get_threat_posture",
    permission_action="read",
    auth="local_only",
    description=(
        "Get CyberSecure threat posture for HOUR, DAY, WEEK, or MONTH, including allowlisted gateway signature status. "
        "Requires Network session credentials. Counts and timestamps may be unknown (null); timestamps are milliseconds. "
        "Gateway device IDs are scoped to the legacy Network device family, not public Integration API device UUIDs."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_threat_posture(period: str = "DAY") -> Dict[str, Any]:
    """Read site CyberSecure summary and gateway signature status."""
    try:
        posture = await system_manager.get_threat_posture(period=period)
        return redact_sensitive_fields(
            {"success": True, "site": system_manager._connection.site, "threat_posture": posture.model_dump()},
            redact_sensitive=should_redact_sensitive_fields(),
        )
    except ValueError:
        return {"success": False, "error": "Failed to get threat posture: period must be HOUR, DAY, WEEK, or MONTH"}
    except Exception as exc:
        logger.error("Failed to get threat posture: %s", type(exc).__name__)
        return {"success": False, "error": "Failed to get threat posture"}


@server.tool(
    name="unifi_get_system_info",
    permission_action="read",
    auth="either",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    description=(
        "Returns controller version, uptime, hostname, device and client counts, update availability, "
        "and console CPU and memory usage. "
        "Use for basic 'is the controller healthy?' checks. "
        "For network subsystem status (WAN/LAN/WLAN), use unifi_get_network_health instead. "
        "For network subsystem details, use unifi_get_network_health."
    ),
)
async def get_system_info() -> Dict[str, Any]:
    """Implementation for getting system info."""
    logger.info("unifi_get_system_info tool called")
    try:
        info = await system_manager.get_system_info()
        shaped = system_info_from_controller(info).model_dump(exclude_none=False)
        return {
            "success": True,
            "site": system_manager._connection.site,
            "system_info": shaped,
        }
    except Exception as e:
        logger.error("Error getting system info: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get system info: {e}"}


@server.tool(
    name="unifi_get_network_health",
    permission_action="read",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    description=(
        "Returns per-subsystem health for WAN, WWW, LAN, WLAN, and VPN: status, device counts "
        "(gateways/switches/APs, adopted, disconnected, pending), active user counts, and "
        "WAN/WWW details (WAN IP, ISP, latency, drops, last speed test, per-WAN "
        "connectivity-monitor availability and latency). Use to check WAN "
        "connectivity or find which segment is degraded. Fields the controller does not "
        "report are omitted; a limited admin role may get no VPN details. "
        "For controller-level info (version, uptime), use unifi_get_system_info."
    ),
)
async def get_network_health() -> Dict[str, Any]:
    """Implementation for getting network health.

    Returns a dict with ``health_summary`` containing a list of per-subsystem dicts.
    """
    logger.info("unifi_get_network_health tool called")
    try:
        health = await system_manager.get_network_health()
        subsystems = health if isinstance(health, list) else [health]
        shaped = [network_health_from_controller(s).model_dump(exclude_none=True) for s in subsystems]
        return {
            "success": True,
            "site": system_manager._connection.site,
            "health_summary": shaped,
        }
    except Exception as e:
        logger.error("Error getting network health: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get network health: {e}"}


@server.tool(
    name="unifi_get_site_settings",
    permission_action="read",
    auth="either",
    description="Get current site settings: site identity, regulatory country code, timezone, "
    "connectivity monitor (enabled, uplink type) and NTP servers.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_site_settings() -> Dict[str, Any]:
    """Implementation for getting site settings."""
    logger.info("unifi_get_site_settings tool called")
    try:
        settings = await system_manager.get_site_settings()
        shaped = site_settings_from_controller(settings).model_dump(exclude_none=False)
        return redact_sensitive_fields(
            {"success": True, "site": system_manager._connection.site, "site_settings": shaped},
            redact_sensitive=should_redact_sensitive_fields(),
        )
    except Exception as e:
        logger.error("Error getting site settings: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get site settings: {e}"}


def _error_detail(exc: BaseException) -> str:
    """What to tell the caller about a failed settings call: the controller's
    ``api.err.*`` code when it sent one, else the exception class.

    Never the message: the settings document carries secrets (the SNMPv3 and
    device-SSH passwords) and a controller validation error can quote it.
    """
    body = exc.args[0] if exc.args else None
    meta = body.get("meta") if isinstance(body, dict) else None
    msg = meta.get("msg") if isinstance(meta, dict) else None
    if isinstance(msg, str) and msg.startswith("api.err.") and msg.replace(".", "").isalnum():
        return msg
    return type(exc).__name__


@server.tool(
    name="unifi_get_snmp_settings",
    permission_action="read",
    auth="either",
    description="Get current SNMP settings for the site: v1/v2c enabled state and community string, "
    "SNMPv3 enabled state and user name. The two services are independent flags on one record. "
    "The community string and the v3 password are returned by the controller and always shown redacted by this tool.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_snmp_settings() -> Dict[str, Any]:
    """Implementation for getting SNMP settings."""
    logger.info("unifi_get_snmp_settings tool called")
    redact_sensitive = should_redact_sensitive_fields()
    try:
        settings_list = await system_manager.get_settings("snmp")
        shaped = snmp_from_controller(settings_list).model_dump(exclude_none=False)
        return redact_sensitive_fields(
            {
                "success": True,
                "site": system_manager._connection.site,
                "snmp_settings": shaped,
            },
            redact_sensitive=redact_sensitive,
        )
    except Exception as e:
        # The record carries the v3 password; a parse error quotes the input.
        logger.error("Error getting SNMP settings: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to get SNMP settings: {_error_detail(e)}"}


@server.tool(
    name="unifi_update_snmp_settings",
    description="Update SNMP settings for the site: v1/v2c (enabled, community) and SNMPv3 (enabled_v3, username, "
    "x_password). The two services are independent; disabling one leaves the other listening. "
    "Pass only the fields you want to change — current values are automatically preserved. "
    "Requires confirm=true to apply changes.",
    permission_category="snmp",
    permission_action="update",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
)
async def update_snmp_settings(
    enabled: Annotated[
        Optional[bool],
        Field(description="Enable (true) or disable (false) SNMP v1/v2c. Omit to keep the current value"),
    ] = None,
    community: Annotated[
        Optional[str],
        Field(description="SNMP v1/v2c community string (e.g., 'public'). Omit to keep the current value"),
    ] = None,
    enabled_v3: Annotated[
        Optional[bool],
        Field(description="Enable (true) or disable (false) SNMPv3. Omit to keep the current value"),
    ] = None,
    username: Annotated[
        Optional[str],
        Field(description="SNMPv3 user name. Omit to keep the current value"),
    ] = None,
    x_password: Annotated[
        Optional[str],
        Field(description="SNMPv3 password. Omit to keep the current value; shown redacted in previews and results"),
    ] = None,
    confirm: Annotated[
        bool,
        Field(description="When true, applies the changes. When false (default), returns a preview of the changes"),
    ] = False,
) -> Dict[str, Any]:
    """Implementation for updating SNMP settings.

    Only the fields passed are sent; the controller keeps the rest of the
    record. Errors are reported by controller error code or exception class,
    never by message, because the request body carries a secret that a
    controller validation error can quote.
    """
    logger.info("unifi_update_snmp_settings tool called (confirm=%s)", confirm)
    redact_sensitive = should_redact_sensitive_fields()

    # Redaction-marker write-back (e.g. community="***REDACTED***") is rejected
    # centrally at the MCP dispatch boundary (StrictKwargFastMCP.call_tool).
    field_values = {
        "enabled": enabled,
        "community": community,
        "enabled_v3": enabled_v3,
        "username": username,
        "x_password": x_password,
    }
    updates: Dict[str, Any] = {key: value for key, value in field_values.items() if value is not None}

    validated_data = snmp_to_controller_update(updates)
    if not validated_data:
        return {"success": False, "error": "No valid fields to update after validation."}

    if not confirm:
        try:
            settings_list = await system_manager.get_settings("snmp")
            current = snmp_from_controller(settings_list).model_dump(exclude_none=False)
            return redact_sensitive_fields(
                update_preview(
                    resource_type="snmp_settings",
                    resource_id="snmp",
                    resource_name="SNMP Settings",
                    current_state=current,
                    updates=updates,
                ),
                redact_sensitive=redact_sensitive,
            )
        except Exception as e:
            logger.error("Error preparing SNMP settings preview: %s", type(e).__name__)
            return {"success": False, "error": f"Failed to prepare SNMP settings preview: {_error_detail(e)}"}

    try:
        success = await system_manager.update_settings("snmp", validated_data)
        if success:
            return redact_sensitive_fields(
                {"success": True, "site": system_manager._connection.site, "snmp_settings": updates},
                redact_sensitive=redact_sensitive,
            )
        return {"success": False, "error": "Failed to update SNMP settings."}
    except Exception as e:
        logger.error("Error updating SNMP settings: %s", type(e).__name__)
        return {"success": False, "error": f"Failed to update SNMP settings: {_error_detail(e)}"}


@server.tool(
    name="unifi_get_mgmt_settings",
    permission_action="read",
    auth="either",
    description="Get the site's device management (mgmt) settings, read-only: device SSH state and user name, "
    "password-auth flag, authorised-key count, whether an SSH password, password hash, management key and API "
    "token are stored (presence only; values never returned), debug tools, auto-upgrade and its hour.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_mgmt_settings() -> Dict[str, Any]:
    """Implementation for getting device management settings.

    ``mgmt_from_controller`` is the allowlist: the shaped record holds no
    credential, hash or key material, so there is nothing left to redact.
    """
    logger.info("unifi_get_mgmt_settings tool called")
    try:
        settings_list = await system_manager.get_settings("mgmt")
        shaped = mgmt_from_controller(settings_list).model_dump(exclude_none=False)
        return {"success": True, "site": system_manager._connection.site, "mgmt_settings": shaped}
    except Exception as e:
        logger.error("Error getting management settings: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get management settings: {e}"}


# ---- Backup Management ----


# Core replaces a failed settings request (and, from the core release after
# 0.4.116, a failed backup command) with fixed text: the exception class, the
# HTTP status when known, and a fixed 403 hint. Only that exact text may pass
# through; anything else can quote the request URL.
_CORE_SETTINGS_FAILURE = re.compile(
    r"Controller (?:settings|backup) request failed \(\w+(?:, HTTP \d{3})?\)\."
    r"(?: The Network account lacks permission for this operation; "
    r"some operations, such as backups, need the Full Admin role\.)?"
)
_FORBIDDEN_GUIDANCE = "The Network account lacks permission for this operation; backups need the Full Admin role."
_RETRY_GUIDANCE = "Check that the controller is reachable and the account may manage backups, then retry."


def _controller_failure(operation: str, error: Exception, guidance: str = _RETRY_GUIDANCE) -> Dict[str, Any]:
    """Log *operation* with the exception class only and return an error free of exception text.

    Controller errors can quote the request URL, and with it the controller's
    address, so neither the log line nor the response repeats them. Core's
    fixed settings-failure text is the one exception: it is passed on as is.
    """
    text = str(error)
    if _CORE_SETTINGS_FAILURE.fullmatch(text):
        logger.error("Failed to %s: %s", operation, type(error).__name__)
        # A 403's text already names the role; any other failure gets the caller's guidance.
        suffix = "" if "Full Admin" in text else f" {guidance}"
        return {"success": False, "error": f"Failed to {operation}: {text}{suffix}"}
    status = http_status(error)
    detail = type(error).__name__ if status is None else f"{type(error).__name__}, HTTP {status}"
    logger.error("Failed to %s: %s", operation, detail)
    hint = _FORBIDDEN_GUIDANCE if status == 403 else guidance
    return {"success": False, "error": f"Failed to {operation} ({detail}). {hint}"}


@server.tool(
    name="unifi_list_backups",
    permission_action="read",
    description="List available backups on the controller. Returns filename, datetime, size, and version for each backup.",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def list_backups() -> Dict[str, Any]:
    """List available backups."""
    logger.info("unifi_list_backups tool called")
    try:
        backups = await system_manager.list_backups()
        shaped = [backup_from_controller(b).model_dump(exclude_none=False) for b in backups]
        return {
            "success": True,
            "site": system_manager._connection.site,
            "count": len(shaped),
            "backups": shaped,
        }
    except Exception as e:
        return _controller_failure("list backups", e)


@server.tool(
    name="unifi_create_backup",
    description="Create a new backup of the controller configuration. "
    "Returns the backup metadata on success. Requires confirmation.",
    permission_category="system",
    permission_action="create",
    risk="none",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
)
async def create_backup(
    confirm: Annotated[
        bool,
        Field(description="When true, creates the backup. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Create a controller backup."""
    logger.info("unifi_create_backup tool called (confirm=%s)", confirm)
    if not confirm:
        return create_preview(
            resource_type="backup",
            resource_data={"action": "create_backup"},
            resource_name="controller_backup",
        )

    try:
        result = await system_manager.create_backup()
        if result is not None:
            return {
                "success": True,
                "message": "Backup created successfully.",
                "details": result,
            }
        return {"success": False, "error": "Failed to create backup."}
    except Exception as e:
        return _controller_failure(
            "create backup",
            e,
            "Check unifi_list_backups before retrying: the backup may have been written. " + _RETRY_GUIDANCE,
        )


@server.tool(
    name="unifi_delete_backup",
    description="Delete a backup file from the controller. Use unifi_list_backups to find filenames. "
    "Requires confirmation.",
    permission_category="system",
    permission_action="delete",
    risk="erases_data",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
)
async def delete_backup(
    filename: Annotated[str, Field(description="Backup filename to delete (from unifi_list_backups)")],
    confirm: Annotated[
        bool,
        Field(description="When true, deletes the backup. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Delete a backup file."""
    logger.info("unifi_delete_backup tool called (filename=%s, confirm=%s)", filename, confirm)
    if not confirm:
        return delete_preview(
            resource_type="backup",
            resource_id=filename,
            resource_data={"filename": filename},
            resource_name=filename,
            warnings=["This will permanently delete the backup file."],
        )

    try:
        success = await system_manager.delete_backup(filename)
        if success:
            return {"success": True, "message": f"Backup '{filename}' deleted successfully."}
        return {"success": False, "error": f"Failed to delete backup '{filename}'."}
    except Exception as e:
        return _controller_failure(
            f"delete backup '{filename}'",
            e,
            "Check unifi_list_backups before retrying: the backup may already be gone. " + _RETRY_GUIDANCE,
        )


@server.tool(
    name="unifi_get_autobackup_settings",
    permission_action="read",
    auth="either",
    description="Get auto-backup settings (enabled state, schedule, retention count, cloud backup).",
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_autobackup_settings() -> Dict[str, Any]:
    """Get auto-backup configuration."""
    logger.info("unifi_get_autobackup_settings tool called")
    try:
        settings = await system_manager.get_autobackup_settings()
        return {
            "success": True,
            "site": system_manager._connection.site,
            "autobackup_settings": settings,
        }
    except Exception as e:
        return _controller_failure("get auto-backup settings", e)


@server.tool(
    name="unifi_update_autobackup_settings",
    description="Update auto-backup settings. Pass only the fields you want to change — "
    "current values are automatically preserved. "
    "Fields: autobackup_enabled (bool), autobackup_cron_expr (str, cron format), "
    "autobackup_days (int, retention days), autobackup_max_files (int, max backup files to keep), "
    "autobackup_timezone (str), autobackup_cloud_enabled (bool). "
    "Requires confirmation.",
    permission_category="system",
    permission_action="update",
    risk="none",
    destructive_inputs=True,
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
)
async def update_autobackup_settings(
    update_data: Annotated[
        Dict[str, Any],
        Field(description="Dictionary of auto-backup fields to update. See tool description for supported fields."),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, applies the update. When false (default), returns a preview"),
    ] = False,
) -> Dict[str, Any]:
    """Update auto-backup settings."""
    logger.info("unifi_update_autobackup_settings tool called (confirm=%s)", confirm)
    if not update_data:
        return {"success": False, "error": "No settings provided to update."}

    validated_data = autobackup_to_controller_update(update_data)
    if not validated_data:
        return {"success": False, "error": "No valid fields to update after validation."}

    if not confirm:
        try:
            await system_manager.check_autobackup_retention(validated_data)
            current = await system_manager.get_autobackup_settings()
        except UniFiValidationError as e:
            return {"success": False, "error": str(e)}
        except Exception as e:
            # The retention check reads the backup list; its errors can quote the controller's URL.
            return _controller_failure(
                "prepare auto-backup settings preview",
                e,
                "It reads the current settings and, for a retention change, the backup list. " + _RETRY_GUIDANCE,
            )
        return update_preview(
            resource_type="autobackup_settings",
            resource_id="super_mgmt",
            resource_name="Auto-Backup Settings",
            current_state=current,
            updates=validated_data,
        )

    try:
        success = await system_manager.update_autobackup_settings(validated_data)
        if success:
            return {
                "success": True,
                "message": "Auto-backup settings updated successfully.",
                "autobackup_settings": validated_data,
            }
        return {"success": False, "error": "Failed to update auto-backup settings."}
    except UniFiValidationError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        return _controller_failure(
            "update auto-backup settings",
            e,
            "Nothing is known to have changed; run the preview again before retrying. " + _RETRY_GUIDANCE,
        )
