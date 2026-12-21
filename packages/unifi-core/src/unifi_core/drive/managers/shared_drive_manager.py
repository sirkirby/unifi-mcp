"""Shared drives: reading them, and creating one.

Creating sends what the Drive web app's "Create Shared Drive" form sends:
``POST /proxy/drive/api/v1/shared`` with the name, the storage pool, the quota
in GB (``-1`` for none), no members or groups, ``security: "none"`` and the
SMB Trash switch. ``dataSync``, ``recordSize`` and ``compressionLevel`` are
sent with the web app's defaults only when the NAS reports the feature (in
``GET /proxy/drive/api/v1/systems/info``), as the form does. Encrypted drives,
members and groups are not set here; the web app does that.

The plan reads the NAS and refuses, before anything is sent, a name that is
taken (case-insensitively, as the web app checks it) or reserved, a pool that
does not exist or cannot take a new drive yet, or a quota larger than the
pool. The confirmed call plans again from fresh state, posts once and reads
the drive list back. Confirmed writes run one at a time through the caller's
operation gate; nothing here takes a lock.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from unifi_core.drive.managers.connection_manager import DriveConnectionManager, drive_path, reads_before_a_change
from unifi_core.drive.models._coerce import as_dict, as_list, strings
from unifi_core.drive.models.drives import SharedDrive, SharedDriveCreateInput, shared_drive_from_api
from unifi_core.exceptions import UniFiMalformedResponseError, UniFiNotFoundError, UniFiValidationError
from unifi_core.request_paths import InvalidRequestPathError, object_id

logger = logging.getLogger(__name__)

# Drive gives every shared drive a UUID. Asked for any other id, it answers 500
# rather than 404, so a value that can't be one is reported as not found here.
_DRIVE_ID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")

#: Pool statuses the web app offers for a new shared drive (with initialization finished).
_POOL_STATUSES_FOR_NEW_DRIVES = frozenset(
    {
        "updating",
        "syncing",
        "replacing",
        "scrubbing",
        "expanding",
        "fullyOperational",
        "noDataProtectionYet",
        "atRisk",
        "repairing",
        "raidGroupCreationFailed",
    }
)

#: Pool statuses with no redundancy left: one more disk failure loses data.
_POOL_STATUSES_AT_RISK = frozenset({"noDataProtectionYet", "atRisk"})

#: Pool statuses the web app still offers whose redundancy is being rebuilt or never finished.
_POOL_STATUSES_DEGRADED = frozenset({"repairing", "replacing", "raidGroupCreationFailed"})

#: Optional drive features and the value the web app's form starts them at.
_FEATURE_DEFAULTS = {"dataSync": "standard", "recordSize": "128K", "compressionLevel": "default"}

_BYTES_PER_GB = 10**9


@dataclass(frozen=True)
class SharedDriveCreatePlan:
    """A planned shared drive and the exact request that creates it."""

    name: str
    storage_pool_id: str
    pool_number: int | None
    quota_gb: int | None
    smb_trash: bool
    body: dict[str, Any]
    warnings: list[str] = field(default_factory=list)

    @property
    def path(self) -> str:
        return drive_path(1, "shared")


def created_drive_data(drive: SharedDrive | None) -> dict[str, Any]:
    """A confirmed create's answer, as the MCP tool and the API return it."""
    data: dict[str, Any] = {
        "verified": drive is not None,
        "drive": drive.model_dump(exclude_none=True) if drive else None,
    }
    if drive is None:
        data["note"] = (
            "UniFi Drive accepted the request, but the new shared drive is not listed yet. "
            "Check drive_list_shared_drives again in a minute."
        )
    return data


def _same_name(a: Any, b: str) -> bool:
    return isinstance(a, str) and a.casefold() == b.casefold()


class SharedDriveManager:
    """Reads ``/proxy/drive/api/v2/drives``; creates shared drives through ``/proxy/drive/api/v1/shared``.

    ``readback_attempts`` reads of the drive list, ``readback_interval`` seconds
    apart, look for a new drive after it is created.
    """

    def __init__(
        self,
        connection: DriveConnectionManager,
        *,
        readback_attempts: int = 3,
        readback_interval: float = 1.0,
    ) -> None:
        self._connection = connection
        self._readback_attempts = max(1, readback_attempts)
        self._readback_interval = max(0.0, readback_interval)

    async def list_shared_drives(self) -> list[SharedDrive]:
        raw = await self._connection.get(drive_path(2, "drives"))
        if not isinstance(raw, dict) or not isinstance(raw.get("drives"), list):
            raise UniFiMalformedResponseError("UniFi Drive returned an unreadable shared drive list.")
        return [shared_drive_from_api(drive) for drive in as_list(raw.get("drives")) if isinstance(drive, dict)]

    async def get_shared_drive(self, drive_id: str) -> SharedDrive:
        """One shared drive. The single-drive endpoint omits protections and member count."""
        try:
            segment = object_id(drive_id, "shared drive")
        except InvalidRequestPathError as exc:
            raise UniFiValidationError(str(exc)) from None
        if not _DRIVE_ID.fullmatch(segment):
            raise UniFiNotFoundError("Shared drive", segment)
        raw = await self._connection.get(drive_path(2, "drives", segment), resource=("Shared drive", segment))
        if not isinstance(raw, dict):
            raise UniFiMalformedResponseError("UniFi Drive returned an unreadable shared drive.")
        return shared_drive_from_api(raw)

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    async def plan_create_shared_drive(self, request: SharedDriveCreateInput) -> SharedDriveCreatePlan:
        """Read the NAS and return the drive the write would create, or refuse. Sends nothing."""
        drives, storage, reserved, info = await asyncio.gather(
            self.list_shared_drives(),
            self._connection.get(drive_path(2, "storage")),
            self._connection.get(drive_path(1, "blacklist")),
            self._connection.get(drive_path(1, "systems", "info")),
        )
        taken = next(
            (drive for drive in drives if drive.type == "shared" and _same_name(drive.name, request.name)), None
        )
        if taken is not None:
            raise UniFiValidationError(
                f"A shared drive named {taken.name!r} already exists; names are compared ignoring case."
            )
        if not isinstance(reserved, list):
            raise UniFiMalformedResponseError("UniFi Drive returned an unreadable list of reserved names.")
        if request.name.casefold() in {name.casefold() for name in strings(reserved)}:
            raise UniFiValidationError(f"UniFi Drive reserves the name {request.name!r}; pick another.")

        pools = [pool for pool in as_list(as_dict(storage).get("pools")) if isinstance(pool, dict)]
        pool = next((pool for pool in pools if pool.get("id") == request.storage_pool_id), None)
        if pool is None:
            raise UniFiNotFoundError("Storage pool", request.storage_pool_id)
        number = pool.get("number")
        label = f"Pool {number}" if number is not None else "The pool"
        if pool.get("initializingStatus") != "successful" or pool.get("status") not in _POOL_STATUSES_FOR_NEW_DRIVES:
            raise UniFiValidationError(
                f"{label} cannot take a new shared drive yet (status {pool.get('status')!r}, initialization "
                f"{pool.get('initializingStatus')!r}). A new pool can while it finishes creating; try again later."
            )
        capacity = pool.get("capacity")
        if request.quota_gb is not None and isinstance(capacity, int) and request.quota_gb * _BYTES_PER_GB > capacity:
            raise UniFiValidationError(
                f"A {request.quota_gb} GB quota is larger than {label.lower()} ({capacity // _BYTES_PER_GB} GB)."
            )

        features = as_dict(as_dict(as_dict(info).get("features")).get("drive"))
        body: dict[str, Any] = {
            "name": request.name,
            "storagePoolId": request.storage_pool_id,
            "quota": request.quota_gb if request.quota_gb is not None else -1,
            "members": [],
            "groups": [],
            "security": "none",
            "sambaRecycleEnabled": request.smb_trash,
        }
        for feature, default in _FEATURE_DEFAULTS.items():
            if as_dict(features.get(feature)).get("supported") is True:
                body[feature] = default

        warnings = [
            "The drive starts with no members; Drive administrators can reach it. Add members in the Drive web app."
        ]
        status = pool.get("status")
        if status in _POOL_STATUSES_AT_RISK:
            warnings.append(f"{label} is {status}: a disk failure can lose what is stored on this drive.")
        elif status in _POOL_STATUSES_DEGRADED:
            warnings.append(
                f"{label} is {status}: its redundancy is not complete yet, "
                "so a disk failure before it finishes can lose what is stored on this drive."
            )
        return SharedDriveCreatePlan(
            name=request.name,
            storage_pool_id=request.storage_pool_id,
            pool_number=number if isinstance(number, int) else None,
            quota_gb=request.quota_gb,
            smb_trash=request.smb_trash,
            body=body,
            warnings=warnings,
        )

    async def create_shared_drive(
        self, request: SharedDriveCreateInput
    ) -> tuple[SharedDriveCreatePlan, SharedDrive | None]:
        """Plan from fresh state, send the write and read the drive back (``None`` if it is not listed yet)."""
        async with reads_before_a_change("Create shared drive"):
            plan = await self.plan_create_shared_drive(request)
        return plan, await self.apply_create_shared_drive(plan)

    async def apply_create_shared_drive(self, plan: SharedDriveCreatePlan) -> SharedDrive | None:
        logger.info("[drive-shared] Creating a shared drive on storage pool %s.", plan.pool_number)
        await self._connection.post(plan.path, plan.body)
        for attempt in range(self._readback_attempts):
            if attempt:
                await asyncio.sleep(self._readback_interval)
            found = next(
                (
                    drive
                    for drive in await self.list_shared_drives()
                    if drive.type == "shared"
                    and _same_name(drive.name, plan.name)
                    and drive.storage_pool_id == plan.storage_pool_id
                ),
                None,
            )
            if found is not None:
                return found
        return None
