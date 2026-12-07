"""drive_create_storage_pool and drive_add_disk_to_storage_pool: input validation, preview, confirm, errors."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from unifi_core.drive.managers.connection_manager import DriveWriteNotSent, DriveWriteOutcomeUnknown
from unifi_core.drive.managers.storage_pool_manager import PoolCreatePlan, PoolDiskAddPlan, PoolWriteResult
from unifi_core.drive.models.storage import (
    DiskToErase,
    PoolDiskAddInput,
    StoragePoolCreateInput,
    disk_slot_from_api,
    storage_pool_from_api,
)
from unifi_core.exceptions import UniFiValidationError
from unifi_drive_mcp.tools import storage

NEW_POOL_ID = "66666666-6666-4666-8666-666666666666"
DISK = DiskToErase(
    slot_id="8", serial="FAKESERIAL8", model="WDC WD100EMAZ-00WJTA0", type="HDD", size_bytes=10000831348736
)
PLAN = PoolCreatePlan(
    pool_number=3,
    raid_level="raid5",
    disk=DISK,
    protection_disks=0,
    approx_capacity_bytes=10000831348736,
    existing_pool_ids=["11111111-1111-4111-8111-111111111111"],
    body={"preferLevel": "raid5", "raidGroups": [{"isSSDCache": False, "slotIds": ["8"]}], "isForce": True},
    warnings=["Every byte on the disk in drive bay 8 (serial FAKESERIAL8) is erased."],
)


@pytest.fixture
def pools(monkeypatch):
    manager = AsyncMock()
    monkeypatch.setattr(storage, "storage_pool_manager", manager)
    return manager


async def test_preview_shows_the_disk_it_erases_and_the_request(pools):
    pools.plan_create_pool.return_value = PLAN

    result = await storage.drive_create_storage_pool(slot_id="8", serial="FAKESERIAL8")

    assert result["success"] is True and result["requires_confirmation"] is True
    assert result["resource_name"] == "Pool 3"
    created = result["preview"]["will_create"]
    assert created["erases"]["serial"] == "FAKESERIAL8" and created["erases"]["slot_id"] == "8"
    assert created["request"] == {
        "method": "POST",
        "path": "/proxy/drive/api/v2/storage/pools",
        "body": {"preferLevel": "raid5", "raidGroups": [{"isSSDCache": False, "slotIds": ["8"]}], "isForce": True},
    }
    assert created["protection_disks"] == 0
    assert result["warnings"] == PLAN.warnings
    (request,) = pools.plan_create_pool.await_args.args
    assert request == StoragePoolCreateInput(slot_id="8", serial="FAKESERIAL8", raid_level="raid5")
    pools.create_pool.assert_not_awaited()


async def test_confirm_creates_and_returns_the_pool_read_back(pools):
    pool = storage_pool_from_api({"number": 3, "id": NEW_POOL_ID, "status": "creating", "preferLevel": "raid5"})
    disk = disk_slot_from_api({"slotId": "8", "serial": "FAKESERIAL8", "state": "initializing", "poolId": NEW_POOL_ID})
    pools.create_pool.return_value = (PLAN, PoolWriteResult(pool=pool, disk=disk, verified=True))

    result = await storage.drive_create_storage_pool(
        slot_id="8", serial="FAKESERIAL8", raid_level="raid6", confirm=True
    )

    assert result["success"] is True
    assert result["data"]["verified"] is True and result["data"]["pool"]["id"] == NEW_POOL_ID
    assert "note" not in result["data"]
    (request,) = pools.create_pool.await_args.args
    assert request.raid_level == "raid6"
    pools.plan_create_pool.assert_not_awaited()


async def test_confirm_that_is_not_listed_yet_says_so(pools):
    pools.create_pool.return_value = (PLAN, PoolWriteResult(pool=None, disk=None, verified=False))

    result = await storage.drive_create_storage_pool(slot_id="8", serial="FAKESERIAL8", confirm=True)

    assert result["success"] is True and result["data"]["verified"] is False
    assert "does not show in the pool yet" in result["data"]["note"]


@pytest.mark.parametrize(
    ("kwargs", "where"),
    [
        ({"slot_id": "../8"}, "slot_id"),
        ({"slot_id": "0"}, "slot_id"),
        ({"serial": ""}, "serial"),
        ({"raid_level": "raid0"}, "raid_level"),
    ],
)
async def test_bad_input_is_refused_before_any_request(pools, kwargs, where):
    result = await storage.drive_create_storage_pool(**{"slot_id": "8", "serial": "FAKESERIAL8", **kwargs})

    assert result["success"] is False and result["error"].startswith(f"Invalid input ({where})")
    pools.plan_create_pool.assert_not_awaited()
    pools.create_pool.assert_not_awaited()


async def test_a_refusal_names_the_operation(pools):
    pools.plan_create_pool.side_effect = UniFiValidationError("The disk in drive bay 8 belongs to a storage pool.")

    result = await storage.drive_create_storage_pool(slot_id="8", serial="FAKESERIAL8")

    assert result == {
        "success": False,
        "error": "Failed to create storage pool: The disk in drive bay 8 belongs to a storage pool.",
    }


async def test_a_change_stopped_before_it_was_sent_reports_nothing_applied(pools):
    pools.create_pool.side_effect = DriveWriteNotSent("Create storage pool: nothing was changed")

    result = await storage.drive_create_storage_pool(slot_id="8", serial="FAKESERIAL8", confirm=True)

    assert result["success"] is False and result["mutation_applied"] is False


async def test_a_change_sent_and_never_answered_reports_an_unknown_outcome(pools):
    pools.create_pool.side_effect = DriveWriteOutcomeUnknown("whether it was applied is unknown")

    result = await storage.drive_create_storage_pool(slot_id="8", serial="FAKESERIAL8", confirm=True)

    assert result["success"] is False and result["mutation_applied"] is None


async def test_unexpected_exception_returns_only_its_class(pools):
    pools.plan_create_pool.side_effect = RuntimeError("https://192.0.2.10/secret detail")

    result = await storage.drive_create_storage_pool(slot_id="8", serial="FAKESERIAL8")

    assert result == {"success": False, "error": "Failed to create storage pool: unexpected RuntimeError"}


# --- drive_add_disk_to_storage_pool -------------------------------------------

POOL_ID = "44444444-4444-4444-8444-444444444444"
GROUP_ID = "eeeeeeee:ffffffff:00000000:11111111"
ADD_PLAN = PoolDiskAddPlan(
    pool_id=POOL_ID,
    pool_number=2,
    pool_status="fullyOperational",
    raid_group_id=GROUP_ID,
    raid_level="raid5",
    disk=DISK.model_copy(update={"size_bytes": 12000138625024}),
    disks_before=6,
    disks_after=7,
    protection_before=1,
    protection_after=1,
    approx_capacity_before=5 * 12000138625024,
    approx_capacity_after=6 * 12000138625024,
    body={"assignDisks": [{"raidGroupId": GROUP_ID, "slotIds": ["8"]}]},
    warnings=["Every byte on the disk in drive bay 8 (serial FAKESERIAL8) is erased."],
)


async def test_add_preview_shows_the_growth_the_disk_and_the_request(pools):
    pools.plan_add_disk.return_value = ADD_PLAN

    result = await storage.drive_add_disk_to_storage_pool(pool_id=POOL_ID, slot_id="8", serial="FAKESERIAL8")

    assert result["success"] is True and result["requires_confirmation"] is True
    assert (result["resource_id"], result["resource_name"]) == (POOL_ID, "Pool 2")
    preview = result["preview"]
    assert preview["current"] == {"disks": 6, "protection_disks": 1, "approx_capacity_bytes": 5 * 12000138625024}
    assert preview["proposed"] == {"disks": 7, "protection_disks": 1, "approx_capacity_bytes": 6 * 12000138625024}
    assert (preview["pool_status"], preview["raid_level"], preview["raid_group_id"]) == (
        "fullyOperational",
        "raid5",
        GROUP_ID,
    )
    assert preview["erases"]["serial"] == "FAKESERIAL8"
    assert preview["request"] == {
        "method": "PATCH",
        "path": f"/proxy/drive/api/v2/storage/pools/{POOL_ID}",
        "body": {"assignDisks": [{"raidGroupId": GROUP_ID, "slotIds": ["8"]}]},
    }
    assert result["warnings"] == ADD_PLAN.warnings
    (request,) = pools.plan_add_disk.await_args.args
    assert request == PoolDiskAddInput(pool_id=POOL_ID, slot_id="8", serial="FAKESERIAL8")
    pools.add_disk.assert_not_awaited()


async def test_add_confirm_returns_the_pool_read_back(pools):
    pool = storage_pool_from_api({"number": 2, "id": POOL_ID, "status": "expanding"})
    disk = disk_slot_from_api({"slotId": "8", "serial": "FAKESERIAL8", "state": "expanding", "poolId": POOL_ID})
    pools.add_disk.return_value = (ADD_PLAN, PoolWriteResult(pool=pool, disk=disk, verified=True))

    result = await storage.drive_add_disk_to_storage_pool(
        pool_id=POOL_ID, slot_id="8", serial="FAKESERIAL8", raid_group_id=GROUP_ID, confirm=True
    )

    assert result["success"] is True and result["data"]["pool"]["status"] == "expanding"
    (request,) = pools.add_disk.await_args.args
    assert request.raid_group_id == GROUP_ID
    pools.plan_add_disk.assert_not_awaited()


@pytest.mark.parametrize(
    ("kwargs", "where"),
    [
        ({"pool_id": "pool-2"}, "pool_id"),
        ({"pool_id": f"{POOL_ID}/../x"}, "pool_id"),
        ({"slot_id": "eight"}, "slot_id"),
        ({"raid_group_id": "a/b"}, "raid_group_id"),
    ],
)
async def test_add_bad_input_is_refused_before_any_request(pools, kwargs, where):
    args = {"pool_id": POOL_ID, "slot_id": "8", "serial": "FAKESERIAL8", **kwargs}

    result = await storage.drive_add_disk_to_storage_pool(**args)

    assert result["success"] is False and result["error"].startswith(f"Invalid input ({where})")
    pools.plan_add_disk.assert_not_awaited()


async def test_add_refusal_names_the_operation(pools):
    pools.plan_add_disk.side_effect = UniFiValidationError("The disk in drive bay 8 is smaller than pool 2's disks.")

    result = await storage.drive_add_disk_to_storage_pool(pool_id=POOL_ID, slot_id="8", serial="FAKESERIAL8")

    assert result == {
        "success": False,
        "error": "Failed to add disk to storage pool: The disk in drive bay 8 is smaller than pool 2's disks.",
    }


async def test_add_sent_and_never_answered_reports_an_unknown_outcome(pools):
    pools.add_disk.side_effect = DriveWriteOutcomeUnknown("whether it was applied is unknown")

    result = await storage.drive_add_disk_to_storage_pool(
        pool_id=POOL_ID, slot_id="8", serial="FAKESERIAL8", confirm=True
    )

    assert result["success"] is False and result["mutation_applied"] is None
