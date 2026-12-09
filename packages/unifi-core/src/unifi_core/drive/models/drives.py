"""Shared drives from ``GET /proxy/drive/api/v2/drives``, and the input that creates one.

A shared drive's name follows the Drive web app's rules (:func:`validate_drive_name`):
at most 128 bytes, not starting with a dot, no ``..``, no whitespace and none of the
punctuation the web app refuses (letters, digits, ``_`` and ``.`` are fine). Drive also
reserves system account names (``GET /proxy/drive/api/v1/blacklist``), which only the
NAS can check.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import ConfigDict, Field, field_validator

from unifi_core.core_model import CoreModel
from unifi_core.drive.models._coerce import as_dict, flag, number, text


class SharedDrive(CoreModel):
    """A shared drive (Drive's name for a share)."""

    model_config = ConfigDict(extra="ignore")

    id: str | None = Field(
        default=None,
        description=(
            "Shared drive id. Pass it as shared_drives[].id to the drive_*_nfs_connection tools. "
            "These IDs are scoped to the UniFi Drive tool family."
        ),
    )
    name: str | None = Field(default=None, description="Shared drive name; NFS exports it as /var/nfs/shared/<name>")
    type: str | None = Field(default=None, description="Drive type, such as shared")
    status: str | None = Field(default=None, description="Drive status, such as active")
    storage_pool_id: str | None = Field(default=None, description="Storage pool the drive lives on")
    quota_bytes: int | None = Field(default=None, description="Quota in bytes; absent when unlimited")
    used_bytes: int | None = Field(default=None, description="Space used in bytes")
    role: str | None = Field(default=None, description="The logged-in account's role on the drive")
    member_count: int | None = Field(default=None, description="Number of members with access")
    encryption_status: str | None = Field(default=None, description="Encryption status, such as unencrypted")
    snapshot_enabled: bool | None = Field(default=None, description="Whether snapshots are enabled")
    remote_backup_enabled: bool | None = Field(default=None, description="Whether remote backup is enabled")


def shared_drive_from_api(raw: Any) -> SharedDrive:
    drive = as_dict(raw)
    protections = as_dict(drive.get("protections"))
    quota = number(drive.get("quota"))
    used = number(drive.get("usage"))
    members = number(drive.get("memberCount"))
    return SharedDrive(
        id=text(drive.get("id")),
        name=text(drive.get("name")),
        type=text(drive.get("type")),
        status=text(drive.get("status")),
        storage_pool_id=text(drive.get("storagePoolId")),
        # Drive reports an unlimited quota as -1.
        quota_bytes=int(quota) if quota is not None and quota >= 0 else None,
        used_bytes=int(used) if used is not None else None,
        role=text(drive.get("role")),
        member_count=int(members) if members is not None else None,
        encryption_status=text(protections.get("encryptionStatus")),
        snapshot_enabled=flag(protections.get("snapshotEnabled")),
        remote_backup_enabled=flag(protections.get("remoteBackupEnabled")),
    )


_DRIVE_NAME_MAX_BYTES = 128
_DRIVE_NAME_INVALID = re.compile(r"[`~!@#$%^&*()\-=+\[{\]}\\|;:'\",<>/?\s]")


def validate_drive_name(value: Any) -> str:
    """A shared drive name the Drive web app accepts; raises ``ValueError`` naming the rule it breaks."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("give the shared drive a name")
    if value.startswith("."):
        raise ValueError("a shared drive name cannot start with a dot")
    if len(value.encode("utf-8")) > _DRIVE_NAME_MAX_BYTES:
        raise ValueError(f"a shared drive name is at most {_DRIVE_NAME_MAX_BYTES} bytes")
    if ".." in value:
        raise ValueError("a shared drive name cannot contain two dots in a row")
    invalid = _DRIVE_NAME_INVALID.search(value)
    if invalid:
        found = "a space" if invalid.group(0).isspace() else repr(invalid.group(0))
        raise ValueError(f"a shared drive name cannot contain {found}")
    return value


class SharedDriveCreateInput(CoreModel):
    """Input: a new shared drive on a storage pool."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Shared drive name; SMB shares and NFS exports use it as is")
    storage_pool_id: str = Field(
        pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
        description="Storage pool the drive lives on (drive_list_storage_pools)",
    )
    quota_gb: int | None = Field(
        default=None, ge=1, description="Quota in GB (10^9 bytes); leave out for no quota, as the web app's default"
    )
    smb_trash: bool = Field(
        default=False, description="Keep files deleted over SMB in the drive's Trash instead of deleting them"
    )

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, value: Any) -> str:
        return validate_drive_name(value)
