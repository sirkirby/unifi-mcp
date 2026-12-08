"""Shared drive tools for the UniFi Drive MCP server: list, read and create shared drives."""

import logging
from typing import Annotated, Any, Dict, Optional

from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from unifi_core.confirmation import create_preview
from unifi_core.drive.managers.shared_drive_manager import created_drive_data
from unifi_core.drive.models.drives import SharedDriveCreateInput
from unifi_core.exceptions import UniFiNotFoundError, UniFiValidationError
from unifi_drive_mcp.runtime import server, shared_drive_manager, tool_failure, tool_success

logger = logging.getLogger(__name__)


@server.tool(
    name="drive_list_shared_drives",
    description=(
        "Lists shared drives with their storage pool, usage, quota, status, encryption, snapshot and "
        "remote-backup flags. These IDs are scoped to the UniFi Drive tool family; pass them as "
        "shared_drives[].id to the drive_*_nfs_connection tools, not to other products' tools."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="shared_drive",
    permission_action="read",
)
async def drive_list_shared_drives() -> Dict[str, Any]:
    """List shared drives."""
    try:
        drives = await shared_drive_manager.list_shared_drives()
        return tool_success({"drives": [drive.model_dump(exclude_none=True) for drive in drives], "count": len(drives)})
    except Exception as exc:
        return tool_failure("list shared drives", exc)


@server.tool(
    name="drive_get_shared_drive",
    description=(
        "Returns one shared drive by ID (from drive_list_shared_drives). This endpoint omits the "
        "protection flags and member count that the list includes."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="shared_drive",
    permission_action="read",
)
async def drive_get_shared_drive(
    drive_id: Annotated[str, Field(description="Shared drive ID (from drive_list_shared_drives)")],
) -> Dict[str, Any]:
    """Get one shared drive."""
    try:
        drive = await shared_drive_manager.get_shared_drive(drive_id)
        return tool_success(drive.model_dump(exclude_none=True))
    except UniFiNotFoundError as exc:
        return {"success": False, "error": f"Failed to get shared drive: {exc}"}
    except Exception as exc:
        return tool_failure("get shared drive", exc)


def _invalid(exc: ValidationError) -> Dict[str, Any]:
    first = exc.errors()[0]
    where = ".".join(str(part) for part in first.get("loc", ()))
    message = str(first["msg"]).removeprefix("Value error, ")
    return {"success": False, "error": f"Invalid input{f' ({where})' if where else ''}: {message}"}


@server.tool(
    name="drive_create_shared_drive",
    description=(
        "Creates a shared drive on a storage pool, as the Drive web app's Create Shared Drive form does: no "
        "members or groups (Drive administrators can reach it; add members in the web app), not encrypted, no "
        "quota unless quota_gb is given. The name must be unused by any shared drive (ignoring case), at most "
        "128 bytes, not start with a dot, and contain no whitespace or punctuation other than _ and . ; Drive "
        "also reserves some system names. storage_pool_id comes from drive_list_storage_pools; a pool that is "
        "still being created cannot take a drive yet. These IDs are scoped to the UniFi Drive tool family. "
        "Requires confirm=true to execute; without it, returns a preview."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
    permission_category="shared_drive",
    permission_action="create",
    risk="none",
)
async def drive_create_shared_drive(
    name: Annotated[str, Field(description="Shared drive name; SMB and NFS (/var/nfs/shared/<name>) use it as is")],
    storage_pool_id: Annotated[str, Field(description="Storage pool to put the drive on (drive_list_storage_pools)")],
    quota_gb: Annotated[
        Optional[int], Field(description="Quota in GB (10^9 bytes); leave out for no quota (the default)")
    ] = None,
    smb_trash: Annotated[
        bool, Field(description="Keep files deleted over SMB in the drive's Trash (default false)")
    ] = False,
    confirm: Annotated[
        bool, Field(description="When true, creates the shared drive. When false (default), returns a preview.")
    ] = False,
) -> Dict[str, Any]:
    """Create a shared drive, with preview/confirm."""
    try:
        request = SharedDriveCreateInput(
            name=name, storage_pool_id=storage_pool_id, quota_gb=quota_gb, smb_trash=smb_trash
        )
    except ValidationError as exc:
        return _invalid(exc)
    try:
        if confirm:
            _, drive = await shared_drive_manager.create_shared_drive(request)
            return tool_success(created_drive_data(drive))
        plan = await shared_drive_manager.plan_create_shared_drive(request)
        return create_preview(
            resource_type="shared_drive",
            resource_name=plan.name,
            resource_data={
                "name": plan.name,
                "storage_pool_id": plan.storage_pool_id,
                "pool_number": plan.pool_number,
                "quota_gb": plan.quota_gb,
                "smb_trash": plan.smb_trash,
                "request": {"method": "POST", "path": plan.path, "body": plan.body},
            },
            warnings=plan.warnings,
        )
    except (UniFiNotFoundError, UniFiValidationError) as exc:
        return {"success": False, "error": f"Failed to create shared drive: {exc}"}
    except Exception as exc:
        return tool_failure("create shared drive", exc)
