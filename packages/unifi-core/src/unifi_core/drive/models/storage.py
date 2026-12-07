"""Storage pools, RAID groups and disk slots from ``GET /proxy/drive/api/v2/storage``, and pool usage.

Also the input of the storage pool writes (:class:`StoragePoolCreateInput`,
:class:`PoolDiskAddInput`) and the description of the disk such a write erases (:class:`DiskToErase`).
A write names its disk by bay *and* by the serial number expected in that bay,
so a mistyped bay number is refused instead of erasing another disk.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator

from unifi_core.core_model import CoreModel
from unifi_core.drive.models._coerce import as_dict, as_list, flag, number, text

EMPTY_DISK_STATE = "empty"

#: RAID levels the Drive web app knows. Which of them a new pool may use comes from the NAS itself
#: (``modelSpecs.storage.preferRaidLevels`` in ``GET /proxy/drive/api/v1/systems/info``).
RaidLevel = Literal["raid1", "raid5", "raid6", "raid10"]


class RaidGroup(CoreModel):
    """One RAID group inside a storage pool.

    ``current_level`` differs from ``config_level`` while the pool has fewer
    disks than its configured level needs, or while a migration between levels
    runs. ``progress`` and ``estimate`` are Drive's own rebuild/expansion figures.
    """

    model_config = ConfigDict(extra="ignore")

    number: int | None = Field(default=None, description="RAID group number within the pool")
    id: str | None = Field(default=None, description="RAID group id")
    current_level: str | None = Field(default=None, description="RAID level in effect now, such as raid1")
    config_level: str | None = Field(default=None, description="RAID level the pool is configured for, such as raid5")
    current_protection: int | None = Field(default=None, description="Disk failures the group survives now")
    expected_protection: int | None = Field(
        default=None, description="Disk failures it survives at its configured level"
    )
    recommended_disk_size: int | None = Field(default=None, description="Recommended size in bytes for an added disk")
    progress: float | None = Field(default=None, description="Rebuild or expansion progress, as reported by Drive")
    estimate: float | None = Field(
        default=None, description="Estimated time remaining for that work, as reported by Drive"
    )
    is_ssd_cache: bool | None = Field(default=None, description="Whether this group is an SSD cache")
    remnant_reason: str | None = Field(default=None, description="Why the group is a remnant, if it is one")


class StoragePool(CoreModel):
    """A storage pool and its RAID groups."""

    model_config = ConfigDict(extra="ignore")

    number: int | None = Field(default=None, description="Pool number")
    id: str | None = Field(default=None, description="Storage pool id; shared drives name it as storage_pool_id")
    status: str | None = Field(default=None, description="Pool status, such as healthy or noDataProtectionYet")
    prefer_level: str | None = Field(default=None, description="RAID level chosen for the pool")
    type: str | None = Field(default=None, description="Volume type, such as lvm")
    capacity_bytes: int | None = Field(default=None, description="Usable capacity in bytes")
    used_bytes: int | None = Field(default=None, description="Used space in bytes")
    used_percent: float | None = Field(default=None, description="Used space as a percentage of capacity")
    initializing_status: str | None = Field(default=None, description="Initialization status, such as successful")
    active_raid_group_id: str | None = Field(default=None, description="RAID group currently receiving writes")
    raid_groups: list[RaidGroup] = Field(default_factory=list, description="RAID groups in the pool")


class DiskSlot(CoreModel):
    """A drive bay (HDD) or cache slot (SSD) and the disk in it, with its SMART counters."""

    model_config = ConfigDict(extra="ignore")

    slot_id: str | None = Field(default=None, description="Bay number as printed on the NAS")
    bay_type: str = Field(description="'disk' for a drive bay, 'cache' for an SSD cache slot")
    state: str | None = Field(default=None, description="Disk state, such as optimal, or 'empty' for an empty bay")
    pool_id: str | None = Field(default=None, description="Storage pool the disk belongs to")
    raid_group_id: str | None = Field(default=None, description="RAID group the disk belongs to")
    is_global_hot_spare: bool | None = Field(default=None, description="Whether the disk is a global hot spare")
    is_local_hot_spare: bool | None = Field(default=None, description="Whether the disk is a hot spare for its pool")
    type: str | None = Field(default=None, description="Disk type, such as HDD or SSD")
    model: str | None = Field(default=None, description="Disk model")
    serial: str | None = Field(default=None, description="Disk serial number")
    firmware: str | None = Field(default=None, description="Disk firmware")
    size_bytes: int | None = Field(default=None, description="Raw disk size in bytes")
    rpm: int | None = Field(default=None, description="Spindle speed; absent for SSDs")
    interface: str | None = Field(default=None, description="SATA revision, such as SATA 3.3")
    ata_standard: str | None = Field(default=None, description="ATA command set, such as ACS-4")
    nvme_version: str | None = Field(default=None, description="NVMe version, for NVMe disks")
    sector_format: str | None = Field(default=None, description="Sector format, such as 512E")
    temperature_c: float | None = Field(default=None, description="Disk temperature in degrees Celsius")
    power_on_hours: int | None = Field(default=None, description="SMART power-on hours")
    bad_sector_count: int | None = Field(default=None, description="SMART bad (reallocated) sector count")
    uncorrectable_sector_count: int | None = Field(default=None, description="SMART uncorrectable sector count")
    read_error_rate: int | None = Field(default=None, description="SMART read error rate")
    smart_read_error_count: int | None = Field(default=None, description="SMART read error count")
    risk_reasons: list[Any] = Field(default_factory=list, description="Why Drive flags the disk as at risk, if it does")
    incompatible_reasons: list[Any] = Field(
        default_factory=list, description="Why Drive considers the disk incompatible, if it does"
    )


class StoragePoolUsage(CoreModel):
    """What a storage pool's used space is used by."""

    model_config = ConfigDict(extra="ignore")

    pool_id: str | None = Field(default=None, description="Storage pool id, the same id the storage pool list reports")
    capacity_bytes: int | None = Field(default=None, description="Usable capacity in bytes")
    used_bytes: int | None = Field(default=None, description="Used space in bytes")
    available_bytes: int | None = Field(default=None, description="Free space in bytes")
    used_percent: float | None = Field(default=None, description="Used space as a percentage of capacity")
    personal_drives_bytes: int | None = Field(default=None, description="Used by personal drives")
    shared_drives_bytes: int | None = Field(default=None, description="Used by shared drives")
    snapshots_bytes: int | None = Field(default=None, description="Used by snapshots, when Drive reports it")
    m365_bytes: int | None = Field(default=None, description="Used by Microsoft 365 backups, when Drive reports it")
    system_bytes: int | None = Field(
        default=None,
        description=(
            "Used by everything else (system and other data): used space minus the parts above, as the Drive UI "
            "shows it. Absent when the pool has iSCSI or deduplication data, which Drive counts differently."
        ),
    )


def _int(value: Any) -> int | None:
    found = number(value)
    return int(found) if found is not None else None


def raid_group_from_api(raw: Any) -> RaidGroup:
    group = as_dict(raw)
    return RaidGroup(
        number=_int(group.get("number")),
        id=text(group.get("id")),
        current_level=text(group.get("currentLevel")),
        config_level=text(group.get("configLevel")),
        current_protection=_int(group.get("currentProtection")),
        expected_protection=_int(group.get("expectedProtection")),
        recommended_disk_size=_int(group.get("recommendedDiskSize")),
        progress=number(group.get("progress")),
        estimate=number(group.get("estimate")),
        is_ssd_cache=flag(group.get("isSSDCache")),
        remnant_reason=text(group.get("remnantReason")),
    )


def storage_pool_from_api(raw: Any) -> StoragePool:
    pool = as_dict(raw)
    capacity = _int(pool.get("capacity"))
    used = _int(pool.get("usage"))
    used_percent = round(used * 100 / capacity, 2) if capacity and used is not None else None
    return StoragePool(
        number=_int(pool.get("number")),
        id=text(pool.get("id")),
        status=text(pool.get("status")),
        prefer_level=text(pool.get("preferLevel")),
        type=text(pool.get("type")),
        capacity_bytes=capacity,
        used_bytes=used,
        used_percent=used_percent,
        initializing_status=text(pool.get("initializingStatus")),
        active_raid_group_id=text(pool.get("activeRaidGroupId")),
        raid_groups=[
            raid_group_from_api(group) for group in as_list(pool.get("raidGroups")) if isinstance(group, dict)
        ],
    )


def disk_slot_from_api(raw: Any, *, bay_type: str = "disk") -> DiskSlot:
    disk = as_dict(raw)
    slot = disk.get("slotId")
    empty = disk.get("state") == EMPTY_DISK_STATE

    def present(value: Any) -> Any:
        # An empty bay reports zeros and empty strings for every field.
        return None if empty else value

    return DiskSlot(
        slot_id=str(slot) if isinstance(slot, (str, int)) and not isinstance(slot, bool) and str(slot) else None,
        bay_type=bay_type,
        state=text(disk.get("state")),
        pool_id=text(disk.get("poolId")),
        raid_group_id=text(disk.get("raidGroupId")),
        is_global_hot_spare=present(flag(disk.get("isGlobalHotSpare"))),
        is_local_hot_spare=present(flag(disk.get("isLocalHotSpare"))),
        type=text(disk.get("type")),
        model=text(disk.get("model")),
        serial=text(disk.get("serial")),
        firmware=text(disk.get("firmware")),
        size_bytes=present(_int(disk.get("size"))),
        rpm=_int(disk.get("rpm")) or None,
        interface=text(disk.get("sata")),
        ata_standard=text(disk.get("ata")),
        nvme_version=text(disk.get("nvmeVersion")),
        sector_format=text(disk.get("sectorFormat")),
        temperature_c=present(number(disk.get("temperature"))),
        power_on_hours=present(_int(disk.get("powerOnHours"))),
        bad_sector_count=present(_int(disk.get("badSectorCount"))),
        uncorrectable_sector_count=present(_int(disk.get("uncorrectableSectorCount"))),
        read_error_rate=present(_int(disk.get("readErrorRate"))),
        smart_read_error_count=present(_int(disk.get("smartReadErrorCount"))),
        risk_reasons=as_list(disk.get("riskReasons")),
        incompatible_reasons=as_list(disk.get("incompatibleReasons")),
    )


def storage_pool_usage_from_api(raw: Any, *, pool_id: str | None = None) -> StoragePoolUsage:
    """One pool's entry from ``storage/usage``, which is keyed by pool id; ``pool_id`` is that key."""
    usage = as_dict(raw)
    capacity = _int(usage.get("capacity"))
    used = _int(usage.get("used"))
    personal = _int(usage.get("usedByPersonalDrives"))
    shared = _int(usage.get("usedBySharedDrives"))
    snapshots = _int(usage.get("usedBySnapshots"))
    m365 = _int(usage.get("usedByM365"))
    system = None
    if used is not None and personal is not None and shared is not None:
        # The Drive UI moves iSCSI and deduplicated data around before splitting; leave those pools alone.
        if usage.get("iscsiInfo") is None and not usage.get("deduplicationEverEnabled"):
            remainder = used - personal - shared - (snapshots or 0) - (m365 or 0)
            system = remainder if remainder >= 0 else None
    return StoragePoolUsage(
        pool_id=text(usage.get("poolId")) or pool_id,
        capacity_bytes=capacity,
        used_bytes=used,
        available_bytes=_int(usage.get("available")),
        used_percent=round(used * 100 / capacity, 2) if capacity and used is not None else None,
        personal_drives_bytes=personal,
        shared_drives_bytes=shared,
        snapshots_bytes=snapshots,
        m365_bytes=m365,
        system_bytes=system,
    )


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def _slot(value: Any) -> Any:
    # Bays are numbered as printed on the NAS; Drive reports them as strings.
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


def _serial(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


class StoragePoolCreateInput(CoreModel):
    """Input: a new storage pool built from one unassigned disk, which Drive erases."""

    model_config = ConfigDict(extra="forbid")

    slot_id: str = Field(
        pattern=r"^[1-9][0-9]{0,2}$", description="Bay number of the disk, as printed on the NAS (drive_list_disks)"
    )
    serial: str = Field(
        min_length=1,
        max_length=64,
        description="Serial number of the disk expected in that bay; the write is refused if the bay holds another",
    )
    raid_level: RaidLevel = Field(
        default="raid5",
        description=(
            "RAID level the pool is configured for. A pool smaller than the level needs runs without it until "
            "disks are added (one disk: no redundancy)."
        ),
    )

    _slot_id = field_validator("slot_id", mode="before")(_slot)
    _serial_value = field_validator("serial", mode="before")(_serial)


class PoolDiskAddInput(CoreModel):
    """Input: an unassigned disk to add to an existing storage pool's RAID group, which Drive erases."""

    model_config = ConfigDict(extra="forbid")

    pool_id: str = Field(
        pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
        description="Storage pool id (drive_list_storage_pools)",
    )
    slot_id: str = Field(
        pattern=r"^[1-9][0-9]{0,2}$", description="Bay number of the disk, as printed on the NAS (drive_list_disks)"
    )
    serial: str = Field(
        min_length=1,
        max_length=64,
        description="Serial number of the disk expected in that bay; the write is refused if the bay holds another",
    )
    raid_group_id: str | None = Field(
        default=None,
        pattern=r"^[0-9A-Za-z:_-]{1,64}$",
        description="RAID group to add the disk to; may be left out when the pool has one RAID group",
    )

    _slot_id = field_validator("slot_id", mode="before")(_slot)
    _serial_value = field_validator("serial", mode="before")(_serial)


class DiskToErase(CoreModel):
    """The disk a storage write erases, as read from the NAS just before the write."""

    model_config = ConfigDict(extra="ignore")

    slot_id: str = Field(description="Bay number")
    serial: str = Field(description="Disk serial number")
    model: str | None = Field(default=None, description="Disk model")
    type: str | None = Field(default=None, description="HDD or SSD")
    size_bytes: int = Field(description="Raw disk size in bytes")
    sector_format: str | None = Field(default=None, description="Sector format, such as 512E")


def disk_to_erase_from_api(raw: Any) -> DiskToErase:
    disk = as_dict(raw)
    return DiskToErase(
        slot_id=str(disk.get("slotId")),
        serial=str(disk.get("serial")),
        model=text(disk.get("model")),
        type=text(disk.get("type")),
        size_bytes=_int(disk.get("size")) or 0,
        sector_format=text(disk.get("sectorFormat")),
    )


def raid_protection_disks(level: str, disks: int) -> int | None:
    """Disks' worth of space a RAID group of ``disks`` disks gives to protection, as the Drive web app counts it.

    ``None`` for a level the web app has no rule for. A group smaller than its
    level needs runs at a lower level: one disk has no protection at all.
    """
    if disks < 1:
        return None
    if level == "raid5":
        return 1 if disks > 1 else 0
    if level == "raid6":
        return 2 if disks >= 4 else disks // 2
    if level == "raid10":
        return 0 if disks == 1 else disks // 2
    if level == "raid1":
        return disks - 1
    return None


def approx_capacity_bytes(level: str, disk_sizes: list[int]) -> int | None:
    """Usable space of a RAID group before filesystem overhead: data disks times the smallest disk."""
    protection = raid_protection_disks(level, len(disk_sizes))
    if protection is None or not disk_sizes:
        return None
    return (len(disk_sizes) - protection) * min(disk_sizes)
