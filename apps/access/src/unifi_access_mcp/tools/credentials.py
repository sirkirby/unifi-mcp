"""Credential tools for UniFi Access MCP server.

Provides tools for listing, inspecting, creating, and revoking access
credentials (NFC cards, PINs, mobile credentials).
"""

import logging
from typing import Annotated, Any, Dict

from mcp.types import ToolAnnotations
from pydantic import Field

from unifi_access_mcp.runtime import credential_manager, server, should_redact_sensitive_fields
from unifi_core.access.models.credentials import (
    from_controller as credential_from_controller,
)
from unifi_core.exceptions import UniFiNotFoundError, UniFiOperationError, UniFiValidationError
from unifi_core.redaction import redact_sensitive_fields

logger = logging.getLogger(__name__)

_DEPRECATED = "This tool will be removed. Add and take away credentials in UniFi Access."


@server.tool(
    name="access_list_credentials",
    description=(
        "Lists all NFC cards and mobile wallet passes with their type, status, last use and assigned user. "
        "PINs, faces and license plates are not included."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="credential",
    permission_action="read",
    auth="local_only",
)
async def access_list_credentials() -> Dict[str, Any]:
    """List all credentials."""
    logger.info("access_list_credentials tool called")
    redact_sensitive = should_redact_sensitive_fields()
    try:
        raw_list = await credential_manager.list_credentials()
        credentials = [credential_from_controller(raw).model_dump(exclude_none=True) for raw in raw_list]
        return redact_sensitive_fields(
            {
                "success": True,
                "data": {
                    "credentials": credentials,
                    "count": len(credentials),
                    "not_included": "PINs, faces and license plates. UniFi Access shows them with each user.",
                },
            },
            redact_sensitive=redact_sensitive,
        )
    except Exception as e:
        logger.error("Error listing credentials: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to list credentials: {e}"}


@server.tool(
    name="access_get_credential",
    description=("Returns one NFC card or mobile wallet pass: its type, status, last use, expiry and assigned user."),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="credential",
    permission_action="read",
    auth="local_only",
)
async def access_get_credential(
    credential_id: Annotated[str, Field(description="Credential ID (from access_list_credentials)")],
) -> Dict[str, Any]:
    """Get detailed credential information by ID."""
    logger.info("access_get_credential tool called for %s", credential_id)
    redact_sensitive = should_redact_sensitive_fields()
    try:
        raw = await credential_manager.get_credential(credential_id)
        shaped = credential_from_controller(raw).model_dump(exclude_none=True)
        return redact_sensitive_fields(
            {"success": True, "data": shaped},
            redact_sensitive=redact_sensitive,
        )
    except (UniFiNotFoundError, UniFiOperationError, ValueError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error getting credential %s: %s", credential_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to get credential: {e}"}


@server.tool(
    name="access_create_credential",
    description=(
        "Deprecated: no replacement. Add cards, PINs and wallet passes in UniFi Access. "
        "This never worked; it always answers with an error and changes nothing."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False),
    permission_category="credential",
    permission_action="create",
    risk="none",
    auth="local_only",
)
async def access_create_credential(
    credential_type: Annotated[
        str,
        Field(description="Type of credential to create: nfc, pin, or mobile."),
    ],
    credential_data: Annotated[
        dict,
        Field(
            description=(
                "Credential payload. Required fields depend on type: "
                "nfc: {user_id, token}, "
                "pin: {user_id, pin_code}, "
                "mobile: {user_id}."
            )
        ),
    ],
    confirm: Annotated[
        bool,
        Field(description="When true, creates the credential. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Pass the request on; the manager refuses it."""
    logger.info("access_create_credential tool called (type=%s, confirm=%s)", credential_type, confirm)
    try:
        ask = credential_manager.apply_create_credential if confirm else credential_manager.create_credential
        result = await ask(credential_type, credential_data)
        return redact_sensitive_fields(
            {"success": True, "data": result, "deprecated": _DEPRECATED},
            redact_sensitive=should_redact_sensitive_fields(),
        )
    except (UniFiValidationError, ValueError) as e:
        return {"success": False, "error": str(e), "deprecated": _DEPRECATED}
    except Exception as e:
        logger.error("Error creating credential: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to create credential: {e}", "deprecated": _DEPRECATED}


@server.tool(
    name="access_revoke_credential",
    description=(
        "Deprecated: no replacement. Take a card or wallet pass away from a user in UniFi Access. "
        "This never worked; it always answers with an error and changes nothing."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="credential",
    permission_action="delete",
    risk="none",
    auth="local_only",
)
async def access_revoke_credential(
    credential_id: Annotated[str, Field(description="Credential UUID (from access_list_credentials)")],
    confirm: Annotated[
        bool,
        Field(description="When true, revokes the credential. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Pass the request on; the manager refuses it."""
    logger.info("access_revoke_credential tool called for %s (confirm=%s)", credential_id, confirm)
    try:
        ask = credential_manager.apply_revoke_credential if confirm else credential_manager.revoke_credential
        result = await ask(credential_id)
        return redact_sensitive_fields(
            {"success": True, "data": result, "deprecated": _DEPRECATED},
            redact_sensitive=should_redact_sensitive_fields(),
        )
    except (UniFiValidationError, ValueError) as e:
        return {"success": False, "error": str(e), "deprecated": _DEPRECATED}
    except Exception as e:
        logger.error("Error revoking credential %s: %s", credential_id, e, exc_info=True)
        return {"success": False, "error": f"Failed to revoke credential: {e}", "deprecated": _DEPRECATED}


logger.info(
    "Credential tools registered: access_list_credentials, access_get_credential, "
    "access_create_credential, access_revoke_credential"
)
