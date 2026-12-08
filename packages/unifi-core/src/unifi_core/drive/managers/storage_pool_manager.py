"""Storage pool writes: building a pool from an unassigned disk, or adding one to a pool. Drive erases the disk.

The requests are the ones the Drive web app's pool editor sends:

* create: ``POST /proxy/drive/api/v2/storage/pools`` with
  ``{"preferLevel": <level>, "raidGroups": [{"isSSDCache": false,
  "slotIds": [<bay>]}], "isForce": true}``;
* add a disk: ``PATCH /proxy/drive/api/v2/storage/pools/<pool id>`` with
  ``{"assignDisks": [{"raidGroupId": <group id>, "slotIds": [<bay>]}]}``.

Drive answers before the work is done; it then shows the pool as
``creating``/``formatting`` or ``expanding``/``syncing`` until it is.

Writes follow the preview-then-confirm split: ``plan_*`` only reads and
returns what would happen; the confirmed method plans again from fresh state
and sends the write, so nothing from a preview is reused. A plan refuses,
before anything is sent, when:

* the bay is empty, or holds a disk whose serial is not the one given;
* the disk belongs to a pool or RAID group, or is a hot spare;
* the disk is not ``optimal``, or Drive flags it at risk;
* any pool is creating, formatting, mounting, removing or updating (the
  web app blocks every storage change then);
* create: the NAS does not offer the RAID level for new pools, or does not
  allow more than one pool;
* add a disk: the pool is not idle (``fullyOperational`` or
  ``noDataProtectionYet``), the disk is smaller than the RAID group's
  smallest disk, of another type or sector format, or Drive lists a reason
  it is incompatible.

The account needs to be allowed to change storage. The web app offers these
changes to the console Owner only; a plan says so in a warning when the
account is not the Owner, since whether Drive itself refuses it is not known.

Confirmed writes run one at a time through the caller's operation gate; this
module takes no lock of its own. Nothing closes the gap between the last read
and the write, so a change made in the web UI in that moment is not seen.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from unifi_core.drive.managers.connection_manager import (
    DriveConnectionManager,
    drive_path,
    reads_before_a_change,
)
from unifi_core.drive.models._coerce import as_dict, as_list, flag, strings, text
from unifi_core.drive.models.storage import (
    DiskSlot,
    DiskToErase,
    PoolDiskAddInput,
    StoragePool,
    StoragePoolCreateInput,
    approx_capacity_bytes,
    disk_slot_from_api,
    disk_to_erase_from_api,
    raid_protection_disks,
    storage_pool_from_api,
)
from unifi_core.exceptions import UniFiMalformedResponseError, UniFiNotFoundError, UniFiValidationError
from unifi_core.request_paths import object_id

logger = logging.getLogger(__name__)

#: While any pool is in one of these, the Drive web app blocks every storage change.
BUSY_POOL_STATUSES = frozenset({"creating", "formatting", "mounting", "removing", "updating"})
#: Pool statuses in which Drive takes another disk.
EXPANDABLE_POOL_STATUSES = frozenset({"fullyOperational", "noDataProtectionYet"})

_OWNER_WARNING = (
    "The Drive web app offers storage pool changes to the console Owner only, and this account is not the Owner. "
    "UniFi Drive may refuse the change."
)


@dataclass(frozen=True)
class StorageSpecs:
    """What the NAS model allows, from ``GET /proxy/drive/api/v1/systems/info``."""

    new_pool_raid_levels: list[str]
    multiple_pools: bool | None
    pools_supported: bool | None


@dataclass(frozen=True)
class PoolCreatePlan:
    """A planned storage pool and the exact request that creates it."""

    pool_number: int
    raid_level: str
    disk: DiskToErase
    protection_disks: int | None
    approx_capacity_bytes: int | None
    existing_pool_ids: list[str]
    body: dict[str, Any]
    warnings: list[str] = field(default_factory=list)

    @property
    def path(self) -> str:
        return drive_path(2, "storage", "pools")


@dataclass(frozen=True)
class PoolWriteResult:
    """What reading the NAS back after the write shows."""

    pool: StoragePool | None
    disk: DiskSlot | None
    verified: bool

    def as_data(self) -> dict[str, Any]:
        """The confirmed write's answer, as the MCP tools and the API return it."""
        data: dict[str, Any] = {
            "verified": self.verified,
            "pool": self.pool.model_dump(exclude_none=True) if self.pool else None,
            "disk": self.disk.model_dump(exclude_none=True) if self.disk else None,
        }
        if not self.verified:
            data["note"] = (
                "UniFi Drive accepted the change, but the disk does not show in the pool yet. "
                "Check drive_list_storage_pools and drive_list_disks again in a minute."
            )
        return data


@dataclass(frozen=True)
class PoolDiskAddPlan:
    """A planned disk addition to one RAID group of a pool, and the exact request that makes it."""

    pool_id: str
    pool_number: int | None
    pool_status: str | None
    raid_group_id: str
    raid_level: str | None
    disk: DiskToErase
    disks_before: int
    disks_after: int
    protection_before: int | None
    protection_after: int | None
    approx_capacity_before: int | None
    approx_capacity_after: int | None
    body: dict[str, Any]
    warnings: list[str] = field(default_factory=list)

    @property
    def path(self) -> str:
        return drive_path(2, "storage", "pools", object_id(self.pool_id, "storage pool"))


def _serials_match(found: Any, expected: str) -> bool:
    return isinstance(found, str) and found.strip() == expected


def _sector_format(value: Any) -> str | None:
    # The web app treats 512N and 512E as one format.
    if not isinstance(value, str) or not value.strip():
        return None
    upper = value.strip().upper()
    return "512" if upper in ("512N", "512E") else upper


def find_bay(raw_storage: dict[str, Any], slot_id: str) -> dict[str, Any]:
    """The drive bay ``slot_id`` (not a cache slot or an expansion's bay), refusing an unknown or ambiguous one."""
    bays = [disk for disk in as_list(raw_storage.get("disks")) if isinstance(disk, dict)]
    matches = [disk for disk in bays if str(disk.get("slotId")) == slot_id]
    if not matches:
        known = ", ".join(str(disk.get("slotId")) for disk in bays) or "none"
        raise UniFiValidationError(f"The NAS has no drive bay {slot_id} (bays: {known}).")
    if len(matches) > 1:
        raise UniFiValidationError(f"UniFi Drive lists drive bay {slot_id} more than once; nothing was changed.")
    return matches[0]


def check_unassigned_disk(raw_storage: dict[str, Any], slot_id: str, serial: str) -> dict[str, Any]:
    """The disk in bay ``slot_id``, refusing anything but an unassigned, healthy disk with serial ``serial``.

    Membership is read strictly: a disk counts as unassigned only when Drive
    reports its pool and RAID group as empty strings. Any other value, or a
    missing key, is refused.
    """
    disk = find_bay(raw_storage, slot_id)
    if disk.get("state") == "empty":
        raise UniFiValidationError(f"Drive bay {slot_id} is empty.")
    if not _serials_match(disk.get("serial"), serial):
        raise UniFiValidationError(
            f"Drive bay {slot_id} holds the disk with serial {disk.get('serial')!r}, not {serial!r}. "
            "Nothing was changed; check the bay with drive_list_disks."
        )
    if disk.get("poolId") != "" or disk.get("raidGroupId") != "" or disk.get("metadataGroupId", "") != "":
        raise UniFiValidationError(
            f"The disk in drive bay {slot_id} (serial {serial}) belongs to a storage pool. "
            "A disk in a pool is never used for this."
        )
    if disk.get("isGlobalHotSpare") is True or disk.get("isLocalHotSpare") is True:
        raise UniFiValidationError(
            f"The disk in drive bay {slot_id} is a hot spare. Remove it as a hot spare in the Drive web app first."
        )
    if disk.get("state") != "optimal":
        raise UniFiValidationError(
            f"The disk in drive bay {slot_id} is {disk.get('state')!r}, not optimal; "
            "Drive only builds on a healthy disk."
        )
    risks = strings(disk.get("riskReasons"))
    if risks:
        raise UniFiValidationError(f"UniFi Drive flags the disk in drive bay {slot_id} at risk: {', '.join(risks)}.")
    size = disk.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise UniFiMalformedResponseError(f"UniFi Drive reported no size for the disk in drive bay {slot_id}.")
    elsewhere = [
        str(other.get("slotId"))
        for key in ("disks", "cacheSlots")
        for other in as_list(raw_storage.get(key))
        if isinstance(other, dict) and other is not disk and _serials_match(other.get("serial"), serial)
    ]
    if elsewhere:
        raise UniFiValidationError(
            f"Serial {serial} is reported in more than one slot ({slot_id}, {', '.join(elsewhere)}); "
            "nothing was changed."
        )
    return disk


def check_storage_idle(raw_storage: dict[str, Any]) -> None:
    busy = [
        f"pool {pool.get('number')} is {pool.get('status')}"
        for pool in as_list(raw_storage.get("pools"))
        if isinstance(pool, dict) and pool.get("status") in BUSY_POOL_STATUSES
    ]
    if busy:
        raise UniFiValidationError(
            f"UniFi Drive is busy ({'; '.join(busy)}); it accepts no storage change until that finishes."
        )


class StoragePoolManager:
    """Creates storage pools through ``/proxy/drive/api/v2/storage/pools``.

    ``readback_attempts`` reads of the storage list, ``readback_interval``
    seconds apart, look for the new pool after the write.
    """

    def __init__(
        self,
        connection: DriveConnectionManager,
        *,
        readback_attempts: int = 5,
        readback_interval: float = 2.0,
    ) -> None:
        self._connection = connection
        self._readback_attempts = max(1, readback_attempts)
        self._readback_interval = max(0.0, readback_interval)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def _read_storage(self) -> dict[str, Any]:
        raw = await self._connection.get(drive_path(2, "storage"))
        if not isinstance(raw, dict) or not all(isinstance(raw.get(key), list) for key in ("pools", "disks")):
            raise UniFiMalformedResponseError("UniFi Drive returned an unreadable storage description.")
        return raw

    async def _read_specs(self) -> StorageSpecs:
        raw = await self._connection.get(drive_path(1, "systems", "info"))
        info = as_dict(raw)
        storage = as_dict(as_dict(info.get("modelSpecs")).get("storage"))
        if not storage:
            raise UniFiMalformedResponseError(
                "UniFi Drive did not report which RAID levels this NAS offers (modelSpecs.storage)."
            )
        pool_feature = as_dict(as_dict(as_dict(info.get("features")).get("storage")).get("pool"))
        return StorageSpecs(
            new_pool_raid_levels=strings(storage.get("preferRaidLevels")),
            multiple_pools=flag(storage.get("multiplePools")),
            pools_supported=flag(pool_feature.get("supported")),
        )

    async def _owner_warning(self) -> list[str]:
        me = as_dict(await self._connection.get(drive_path(1, "users", "me")))
        return [] if me.get("isOwner") is True else [_OWNER_WARNING]

    # ------------------------------------------------------------------
    # Create a pool
    # ------------------------------------------------------------------

    async def plan_create_pool(self, request: StoragePoolCreateInput) -> PoolCreatePlan:
        """Read the NAS and return the pool the write would create, or refuse. Sends nothing."""
        raw, specs = await asyncio.gather(self._read_storage(), self._read_specs())
        pools = [pool for pool in as_list(raw.get("pools")) if isinstance(pool, dict)]
        if specs.pools_supported is False:
            raise UniFiValidationError("This NAS does not support creating storage pools.")
        if pools and specs.multiple_pools is not True:
            raise UniFiValidationError("This NAS supports a single storage pool, and it already has one.")
        if request.raid_level not in specs.new_pool_raid_levels:
            offered = ", ".join(specs.new_pool_raid_levels) or "none"
            raise UniFiValidationError(
                f"This NAS does not offer {request.raid_level} for a new pool (it offers: {offered})."
            )
        if request.raid_level == "raid10":
            raise UniFiValidationError("raid10 needs disks in pairs; a pool built from one disk cannot use it.")
        check_storage_idle(raw)
        disk = disk_to_erase_from_api(check_unassigned_disk(raw, request.slot_id, request.serial))

        numbers = {pool.get("number") for pool in pools}
        number = 1
        while number in numbers:
            number += 1
        warnings = [
            f"Every byte on the disk in drive bay {disk.slot_id} (serial {disk.serial}) is erased.",
            "Drive creates the pool in the background; it shows as creating or formatting until it is ready.",
        ]
        protection = raid_protection_disks(request.raid_level, 1)
        if protection == 0:
            warnings.append(
                "A pool of one disk has no redundancy: if the disk fails, everything on the pool is lost. "
                "Drive shows such a pool as noDataProtectionYet."
            )
        warnings += await self._owner_warning()
        return PoolCreatePlan(
            pool_number=number,
            raid_level=request.raid_level,
            disk=disk,
            protection_disks=protection,
            approx_capacity_bytes=approx_capacity_bytes(request.raid_level, [disk.size_bytes]),
            existing_pool_ids=[str(pool.get("id")) for pool in pools],
            body={
                "preferLevel": request.raid_level,
                "raidGroups": [{"isSSDCache": False, "slotIds": [disk.slot_id]}],
                "isForce": True,
            },
            warnings=warnings,
        )

    async def create_pool(self, request: StoragePoolCreateInput) -> tuple[PoolCreatePlan, PoolWriteResult]:
        """Plan from fresh state, send the write and read the NAS back."""
        async with reads_before_a_change("Create storage pool"):
            plan = await self.plan_create_pool(request)
        return plan, await self.apply_create_pool(plan)

    async def apply_create_pool(self, plan: PoolCreatePlan) -> PoolWriteResult:
        """Send the planned write, then read the storage list back until the disk shows up in a pool.

        Drive may still be preparing the pool when the reads run out; the
        result then has ``verified`` false and whatever the last read showed.
        """
        logger.info("[drive-storage] Creating storage pool %s.", plan.pool_number)
        await self._connection.post(plan.path, plan.body)
        return await self._read_back(plan)

    async def _read_back(self, plan: PoolCreatePlan) -> PoolWriteResult:
        pools, disk, found = await self._poll_disk(
            plan.disk, lambda pool_id: bool(pool_id) and pool_id not in plan.existing_pool_ids
        )
        if found:
            pool = next((pool for pool in pools if pool.get("id") == disk.get("poolId")), None)
            return PoolWriteResult(
                pool=storage_pool_from_api(pool) if pool else None, disk=disk_slot_from_api(disk), verified=True
            )
        new_pools = [pool for pool in pools if str(pool.get("id")) not in plan.existing_pool_ids]
        return PoolWriteResult(
            pool=storage_pool_from_api(new_pools[0]) if len(new_pools) == 1 else None,
            disk=disk_slot_from_api(disk) if disk else None,
            verified=False,
        )

    async def _poll_disk(
        self, target: DiskToErase, joined: Callable[[str | None], bool]
    ) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
        """Read the storage list until the written disk's pool id satisfies ``joined``, or the reads run out.

        Returns the last read's pools, the disk as last read (``{}`` when its
        bay no longer holds it) and whether ``joined`` was met.
        """
        pools: list[dict[str, Any]] = []
        disk: dict[str, Any] = {}
        for attempt in range(self._readback_attempts):
            if attempt:
                await asyncio.sleep(self._readback_interval)
            raw = await self._read_storage()
            pools = [pool for pool in as_list(raw.get("pools")) if isinstance(pool, dict)]
            disk = next(
                (
                    bay
                    for bay in as_list(raw.get("disks"))
                    if isinstance(bay, dict)
                    and str(bay.get("slotId")) == target.slot_id
                    and _serials_match(bay.get("serial"), target.serial)
                ),
                {},
            )
            if joined(text(disk.get("poolId"))):
                return pools, disk, True
        return pools, disk, False

    # ------------------------------------------------------------------
    # Add a disk to a pool
    # ------------------------------------------------------------------

    async def plan_add_disk(self, request: PoolDiskAddInput) -> PoolDiskAddPlan:
        """Read the NAS and return the disk addition the write would make, or refuse. Sends nothing."""
        raw = await self._read_storage()
        check_storage_idle(raw)
        pools = [pool for pool in as_list(raw.get("pools")) if isinstance(pool, dict)]
        pool = next((pool for pool in pools if pool.get("id") == request.pool_id), None)
        if pool is None:
            raise UniFiNotFoundError("Storage pool", request.pool_id)
        number = pool.get("number")
        label = f"Pool {number}" if number is not None else "The pool"
        status = pool.get("status")
        if status not in EXPANDABLE_POOL_STATUSES:
            raise UniFiValidationError(
                f"{label} is {status!r}. UniFi Drive adds a disk only to an idle pool "
                "(fullyOperational or noDataProtectionYet)."
            )
        if pool.get("type") == "none":
            raise UniFiValidationError(f"{label} is a legacy pool; UniFi Drive adds no disks to it.")
        if pool.get("initializingStatus") not in (None, "successful"):
            raise UniFiValidationError(f"{label} has not finished initializing.")
        scrubbing = as_dict(pool.get("dataScrubbing")).get("status")
        if scrubbing not in (None, "idle"):
            raise UniFiValidationError(f"{label} is being scrubbed ({scrubbing}); wait for it to finish.")
        groups = [
            group
            for group in as_list(pool.get("raidGroups"))
            if isinstance(group, dict) and group.get("isSSDCache") is not True
        ]
        if request.raid_group_id is not None:
            group = next((group for group in groups if group.get("id") == request.raid_group_id), None)
            if group is None:
                raise UniFiNotFoundError("RAID group", request.raid_group_id)
        elif len(groups) == 1:
            group = groups[0]
        else:
            ids = ", ".join(str(group.get("id")) for group in groups) or "none"
            raise UniFiValidationError(f"{label} has {len(groups)} RAID groups ({ids}); pass raid_group_id.")
        if group.get("remnantReason"):
            raise UniFiValidationError(
                f"The RAID group is a leftover of a failed {group.get('remnantReason')}; "
                "remove it in the Drive web app."
            )
        group_id = str(group.get("id"))

        disk_raw = check_unassigned_disk(raw, request.slot_id, request.serial)
        disk = disk_to_erase_from_api(disk_raw)
        members = [
            bay
            for bay in as_list(raw.get("disks"))
            if isinstance(bay, dict) and bay.get("poolId") == request.pool_id and bay.get("raidGroupId") == group_id
        ]
        sizes = [bay.get("size") for bay in members]
        if not members or not all(isinstance(size, int) and size > 0 for size in sizes):
            raise UniFiMalformedResponseError(f"UniFi Drive lists no readable disks in {label.lower()}'s RAID group.")
        smallest = min(sizes)
        types = {bay.get("type") for bay in members}
        if types != {disk.type}:
            raise UniFiValidationError(
                f"The disk in drive bay {disk.slot_id} is {disk.type}; {label.lower()}'s disks are "
                f"{', '.join(sorted(str(kind) for kind in types))}."
            )
        formats = {_sector_format(bay.get("sectorFormat")) for bay in members} - {None}
        if formats and _sector_format(disk.sector_format) not in formats:
            raise UniFiValidationError(
                f"The disk in drive bay {disk.slot_id} uses sector format {disk.sector_format}, which does not match "
                f"{label.lower()}'s disks."
            )
        if disk.size_bytes < smallest:
            raise UniFiValidationError(
                f"The disk in drive bay {disk.slot_id} ({disk.size_bytes} bytes) is smaller than {label.lower()}'s "
                f"smallest disk ({smallest} bytes). UniFi Drive refuses a smaller drive."
            )
        reasons = strings(disk_raw.get("incompatibleReasons"))
        if reasons:
            raise UniFiValidationError(
                f"UniFi Drive lists the disk in drive bay {disk.slot_id} as incompatible: {', '.join(reasons)}."
            )
        level = text(group.get("configLevel")) or text(pool.get("preferLevel"))
        before, after = len(members), len(members) + 1
        if level == "raid10" and after % 2:
            raise UniFiValidationError("raid10 takes disks in pairs; adding one disk would leave an odd count.")

        protection_before = raid_protection_disks(level or "", before)
        protection_after = raid_protection_disks(level or "", after)
        warnings = [
            f"Every byte on the disk in drive bay {disk.slot_id} (serial {disk.serial}) is erased.",
            f"Drive rebuilds {label.lower()} in the background, which can take many hours; the pool stays usable "
            "and shows as expanding or syncing until it finishes.",
        ]
        if disk.size_bytes > smallest:
            warnings.append(
                f"The RAID group uses {smallest} bytes of each disk, so part of the new disk ({disk.size_bytes} "
                "bytes) stays unused."
            )
        if protection_before == 0 and protection_after:
            warnings.append(f"{label} gains protection against {protection_after} disk failure(s).")
        warnings += await self._owner_warning()
        return PoolDiskAddPlan(
            pool_id=request.pool_id,
            pool_number=number if isinstance(number, int) else None,
            pool_status=text(status),
            raid_group_id=group_id,
            raid_level=level,
            disk=disk,
            disks_before=before,
            disks_after=after,
            protection_before=protection_before,
            protection_after=protection_after,
            approx_capacity_before=approx_capacity_bytes(level or "", sizes),
            approx_capacity_after=approx_capacity_bytes(level or "", [*sizes, disk.size_bytes]),
            body={"assignDisks": [{"raidGroupId": group_id, "slotIds": [disk.slot_id]}]},
            warnings=warnings,
        )

    async def add_disk(self, request: PoolDiskAddInput) -> tuple[PoolDiskAddPlan, PoolWriteResult]:
        """Plan from fresh state, send the write and read the NAS back."""
        async with reads_before_a_change("Add disk to storage pool"):
            plan = await self.plan_add_disk(request)
        return plan, await self.apply_add_disk(plan)

    async def apply_add_disk(self, plan: PoolDiskAddPlan) -> PoolWriteResult:
        """Send the planned write, then read the storage list back until the disk shows up in the pool."""
        logger.info("[drive-storage] Adding a disk to storage pool %s.", plan.pool_number)
        await self._connection.patch(plan.path, plan.body)
        pools, disk, found = await self._poll_disk(plan.disk, lambda pool_id: pool_id == plan.pool_id)
        pool = next((pool for pool in pools if pool.get("id") == plan.pool_id), None)
        return PoolWriteResult(
            pool=storage_pool_from_api(pool) if pool else None,
            disk=disk_slot_from_api(disk) if disk else None,
            verified=found,
        )
