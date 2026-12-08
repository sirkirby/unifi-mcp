"""Storage tools for the UniFi Drive MCP server: pools, RAID groups, disks and pool usage.

The reads change nothing. ``drive_create_storage_pool`` and
``drive_add_disk_to_storage_pool`` erase a disk: they name it by bay and by the
serial expected in that bay, preview by default and refuse any disk that
belongs to a pool (see :mod:`unifi_core.drive.managers.storage_pool_manager`).
"""

import logging
from typing import Annotated, Any, Dict, Optional

from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from unifi_core.confirmation import create_preview, update_preview
from unifi_core.drive.models.storage import PoolDiskAddInput, RaidLevel, StoragePoolCreateInput
from unifi_core.exceptions import UniFiNotFoundError, UniFiValidationError
from unifi_drive_mcp.runtime import server, storage_manager, storage_pool_manager, tool_failure, tool_success

logger = logging.getLogger(__name__)


@server.tool(
    name="drive_list_storage_pools",
    description=(
        "Lists storage pools with capacity, usage and status, and each pool's RAID groups: the RAID level in "
        "effect (current_level) versus the configured one (config_level), current and expected disk-failure "
        "protection, and rebuild or expansion progress. A pool with status noDataProtectionYet has no "
        "redundancy yet. Storage pool IDs are scoped to the UniFi Drive tool family; do not pass them to "
        "other products' storage tools."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="storage",
    permission_action="read",
)
async def drive_list_storage_pools() -> Dict[str, Any]:
    """List storage pools and their RAID groups."""
    try:
        pools = await storage_manager.list_pools()
        return tool_success({"pools": [pool.model_dump(exclude_none=True) for pool in pools], "count": len(pools)})
    except Exception as exc:
        return tool_failure("list storage pools", exc)


@server.tool(
    name="drive_list_disks",
    description=(
        "Lists the NAS's drive bays and SSD cache slots with the disk in each, its pool membership and "
        "SMART health. Empty bays are left out unless include_empty is true."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="storage",
    permission_action="read",
)
async def drive_list_disks(
    include_empty: Annotated[bool, Field(description="Also list empty bays and slots (default false)")] = False,
    include_cache: Annotated[bool, Field(description="Include SSD cache slots (default true)")] = True,
) -> Dict[str, Any]:
    """List disks and their SMART health."""
    try:
        disks = await storage_manager.list_disks(include_empty=include_empty, include_cache=include_cache)
        return tool_success({"disks": [disk.model_dump(exclude_none=True) for disk in disks], "count": len(disks)})
    except Exception as exc:
        return tool_failure("list disks", exc)


@server.tool(
    name="drive_get_storage_usage",
    description=(
        "Returns each storage pool's capacity, used and free space, and what the used space is used by: "
        "personal drives, shared drives, Microsoft 365 backups, snapshots and the rest (system and other data). "
        "pool_id is the id drive_list_storage_pools returns. Storage pool IDs are scoped to the UniFi Drive tool "
        "family; do not pass them to other products' storage tools."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    permission_category="storage",
    permission_action="read",
)
async def drive_get_storage_usage() -> Dict[str, Any]:
    """Get per-pool storage usage."""
    try:
        pools = await storage_manager.get_usage()
        return tool_success({"pools": [pool.model_dump(exclude_none=True) for pool in pools], "count": len(pools)})
    except Exception as exc:
        return tool_failure("get storage usage", exc)


def _invalid(exc: ValidationError) -> Dict[str, Any]:
    first = exc.errors()[0]
    where = ".".join(str(part) for part in first.get("loc", ()))
    return {"success": False, "error": f"Invalid input{f' ({where})' if where else ''}: {first['msg']}"}


@server.tool(
    name="drive_create_storage_pool",
    description=(
        "Creates a storage pool from one unassigned disk. UniFi Drive ERASES the disk. Name it by bay (slot_id) "
        "and by the serial number expected in that bay, both from drive_list_disks; the call is refused if the "
        "bay holds another disk, if the disk belongs to a pool or is a hot spare, if it is not optimal or is at "
        "risk, or while another pool is being created, formatted, mounted, removed or updated. raid_level is the "
        "level the pool is configured for and must be one the NAS offers for new pools; a pool of one disk has "
        "no redundancy until disks are added (drive_add_disk_to_storage_pool). Drive builds the pool in the background, so it shows as creating "
        "or formatting at first. Storage pool IDs are scoped to the UniFi Drive tool family. "
        "Requires confirm=true to execute; without it, returns a preview."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False),
    permission_category="storage",
    permission_action="create",
)
async def drive_create_storage_pool(
    slot_id: Annotated[str, Field(description='Bay number of the disk as printed on the NAS, e.g. "8"')],
    serial: Annotated[str, Field(description="Serial number of the disk in that bay (drive_list_disks)")],
    raid_level: Annotated[
        RaidLevel, Field(description="RAID level the pool is configured for (default raid5)")
    ] = "raid5",
    confirm: Annotated[
        bool,
        Field(description="When true, erases the disk and creates the pool. When false (default), returns a preview."),
    ] = False,
) -> Dict[str, Any]:
    """Create a storage pool from an unassigned disk, with preview/confirm."""
    try:
        request = StoragePoolCreateInput(slot_id=slot_id, serial=serial, raid_level=raid_level)
    except ValidationError as exc:
        return _invalid(exc)
    try:
        if confirm:
            _, result = await storage_pool_manager.create_pool(request)
            return tool_success(result.as_data())
        plan = await storage_pool_manager.plan_create_pool(request)
        return create_preview(
            resource_type="storage_pool",
            resource_name=f"Pool {plan.pool_number}",
            resource_data={
                "pool_number": plan.pool_number,
                "raid_level": plan.raid_level,
                "erases": plan.disk.model_dump(exclude_none=True),
                "disks": 1,
                "protection_disks": plan.protection_disks,
                "approx_capacity_bytes": plan.approx_capacity_bytes,
                "request": {"method": "POST", "path": plan.path, "body": plan.body},
            },
            warnings=plan.warnings,
        )
    except (UniFiNotFoundError, UniFiValidationError) as exc:
        return {"success": False, "error": f"Failed to create storage pool: {exc}"}
    except Exception as exc:
        return tool_failure("create storage pool", exc)


@server.tool(
    name="drive_add_disk_to_storage_pool",
    description=(
        "Adds one unassigned disk to an existing storage pool's RAID group, growing the pool or giving a one-disk "
        "pool redundancy. UniFi Drive ERASES the disk. Name it by bay (slot_id) and by the serial number expected "
        "in that bay, both from drive_list_disks, and the pool by pool_id from drive_list_storage_pools; "
        "raid_group_id is needed only when the pool has more than one RAID group. The call is refused if the bay "
        "holds another disk, if the disk belongs to a pool, is a hot spare, is not optimal or is at risk, if it is "
        "smaller than the RAID group's smallest disk or of another type or sector format, if the pool is not idle "
        "(fullyOperational or noDataProtectionYet), or while another pool is busy. Drive rebuilds the pool in the "
        "background, which can take many hours. Storage pool IDs are scoped to the UniFi Drive tool family. "
        "Requires confirm=true to execute; without it, returns a preview."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False),
    permission_category="storage",
    permission_action="update",
)
async def drive_add_disk_to_storage_pool(
    pool_id: Annotated[str, Field(description="Storage pool id (drive_list_storage_pools)")],
    slot_id: Annotated[str, Field(description='Bay number of the disk as printed on the NAS, e.g. "8"')],
    serial: Annotated[str, Field(description="Serial number of the disk in that bay (drive_list_disks)")],
    raid_group_id: Annotated[
        Optional[str], Field(description="RAID group to add the disk to; only needed when the pool has several")
    ] = None,
    confirm: Annotated[
        bool,
        Field(
            description="When true, erases the disk and adds it to the pool. When false (default), returns a preview."
        ),
    ] = False,
) -> Dict[str, Any]:
    """Add an unassigned disk to a storage pool, with preview/confirm."""
    try:
        request = PoolDiskAddInput(pool_id=pool_id, slot_id=slot_id, serial=serial, raid_group_id=raid_group_id)
    except ValidationError as exc:
        return _invalid(exc)
    try:
        if confirm:
            _, result = await storage_pool_manager.add_disk(request)
            return tool_success(result.as_data())
        plan = await storage_pool_manager.plan_add_disk(request)
        response = update_preview(
            resource_type="storage_pool",
            resource_id=plan.pool_id,
            resource_name=f"Pool {plan.pool_number}" if plan.pool_number is not None else None,
            current_state={
                "disks": plan.disks_before,
                "protection_disks": plan.protection_before,
                "approx_capacity_bytes": plan.approx_capacity_before,
            },
            updates={
                "disks": plan.disks_after,
                "protection_disks": plan.protection_after,
                "approx_capacity_bytes": plan.approx_capacity_after,
            },
            warnings=plan.warnings,
        )
        response["preview"].update(
            pool_status=plan.pool_status,
            raid_level=plan.raid_level,
            raid_group_id=plan.raid_group_id,
            erases=plan.disk.model_dump(exclude_none=True),
            request={"method": "PATCH", "path": plan.path, "body": plan.body},
        )
        return response
    except (UniFiNotFoundError, UniFiValidationError) as exc:
        return {"success": False, "error": f"Failed to add disk to storage pool: {exc}"}
    except Exception as exc:
        return tool_failure("add disk to storage pool", exc)
