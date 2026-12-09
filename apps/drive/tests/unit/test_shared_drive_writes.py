"""drive_create_shared_drive: input validation, preview, confirm and error reporting."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from unifi_core.drive.managers.connection_manager import DriveWriteNotSent
from unifi_core.drive.managers.shared_drive_manager import SharedDriveCreatePlan
from unifi_core.drive.models.drives import SharedDriveCreateInput, shared_drive_from_api
from unifi_core.exceptions import UniFiValidationError
from unifi_drive_mcp.tools import shared_drives

POOL_ID = "44444444-4444-4444-8444-444444444444"
DRIVE_ID = "77777777-7777-4777-8777-777777777777"
BODY = {
    "name": "Media10",
    "storagePoolId": POOL_ID,
    "quota": -1,
    "members": [],
    "groups": [],
    "security": "none",
    "sambaRecycleEnabled": False,
}
PLAN = SharedDriveCreatePlan(
    name="Media10",
    storage_pool_id=POOL_ID,
    pool_number=3,
    quota_gb=None,
    smb_trash=False,
    body=BODY,
    warnings=["The drive starts with no members; Drive administrators can reach it."],
)


@pytest.fixture
def drives(monkeypatch):
    manager = AsyncMock()
    monkeypatch.setattr(shared_drives, "shared_drive_manager", manager)
    return manager


async def test_preview_shows_the_drive_and_the_request(drives):
    drives.plan_create_shared_drive.return_value = PLAN

    result = await shared_drives.drive_create_shared_drive(name="Media10", storage_pool_id=POOL_ID)

    assert result["success"] is True and result["requires_confirmation"] is True
    assert result["resource_name"] == "Media10"
    created = result["preview"]["will_create"]
    assert (created["pool_number"], created["quota_gb"], created["smb_trash"]) == (3, None, False)
    assert created["request"] == {"method": "POST", "path": "/proxy/drive/api/v1/shared", "body": BODY}
    assert result["warnings"] == PLAN.warnings
    (request,) = drives.plan_create_shared_drive.await_args.args
    assert request == SharedDriveCreateInput(name="Media10", storage_pool_id=POOL_ID)
    drives.create_shared_drive.assert_not_awaited()


async def test_confirm_creates_and_returns_the_drive_read_back(drives):
    drive = shared_drive_from_api({"id": DRIVE_ID, "type": "shared", "name": "Media10", "storagePoolId": POOL_ID})
    drives.create_shared_drive.return_value = (PLAN, drive)

    result = await shared_drives.drive_create_shared_drive(
        name="Media10", storage_pool_id=POOL_ID, quota_gb=500, smb_trash=True, confirm=True
    )

    assert result["success"] is True
    assert result["data"]["verified"] is True and result["data"]["drive"]["id"] == DRIVE_ID
    (request,) = drives.create_shared_drive.await_args.args
    assert (request.quota_gb, request.smb_trash) == (500, True)
    drives.plan_create_shared_drive.assert_not_awaited()


async def test_confirm_that_is_not_listed_yet_says_so(drives):
    drives.create_shared_drive.return_value = (PLAN, None)

    result = await shared_drives.drive_create_shared_drive(name="Media10", storage_pool_id=POOL_ID, confirm=True)

    assert result["success"] is True and result["data"]["verified"] is False
    assert "not listed yet" in result["data"]["note"]


@pytest.mark.parametrize(
    ("kwargs", "where", "message"),
    [
        ({"name": "Media 10"}, "name", "a shared drive name cannot contain a space"),
        ({"name": ".hidden"}, "name", "a shared drive name cannot start with a dot"),
        ({"storage_pool_id": "pool-3"}, "storage_pool_id", ""),
        ({"quota_gb": 0}, "quota_gb", ""),
    ],
)
async def test_bad_input_is_refused_before_any_request(drives, kwargs, where, message):
    result = await shared_drives.drive_create_shared_drive(**{"name": "Media10", "storage_pool_id": POOL_ID, **kwargs})

    assert result["success"] is False and result["error"].startswith(f"Invalid input ({where}): {message}")
    drives.plan_create_shared_drive.assert_not_awaited()
    drives.create_shared_drive.assert_not_awaited()


async def test_a_refusal_names_the_operation(drives):
    drives.plan_create_shared_drive.side_effect = UniFiValidationError("A shared drive named 'Media' already exists.")

    result = await shared_drives.drive_create_shared_drive(name="media", storage_pool_id=POOL_ID)

    assert result == {
        "success": False,
        "error": "Failed to create shared drive: A shared drive named 'Media' already exists.",
    }


async def test_a_change_stopped_before_it_was_sent_reports_nothing_applied(drives):
    drives.create_shared_drive.side_effect = DriveWriteNotSent("Create shared drive: nothing was changed")

    result = await shared_drives.drive_create_shared_drive(name="Media10", storage_pool_id=POOL_ID, confirm=True)

    assert result["success"] is False and result["mutation_applied"] is False
