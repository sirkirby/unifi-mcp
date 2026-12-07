"""Storage pool writes against sanitized captured responses: refusals, the request sent and the read-back."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from unifi_core.drive.managers.connection_manager import (
    DriveConnectionManager,
    DriveWriteNotSent,
    DriveWriteOutcomeUnknown,
)
from unifi_core.drive.managers.storage_pool_manager import StoragePoolManager
from unifi_core.drive.models.storage import (
    PoolDiskAddInput,
    StoragePoolCreateInput,
    approx_capacity_bytes,
    raid_protection_disks,
)
from unifi_core.exceptions import UniFiMalformedResponseError, UniFiNotFoundError, UniFiValidationError

from tests.drive import fixtures as fx
from tests.drive.conftest import HOST, PASSWORD, USERNAME

STORAGE = "/proxy/drive/api/v2/storage"
POOLS = "/proxy/drive/api/v2/storage/pools"
SYSTEMS_INFO = "/proxy/drive/api/v1/systems/info"
USERS_ME = "/proxy/drive/api/v1/users/me"
NEW_POOL_ID = "66666666-6666-4666-8666-666666666666"


@pytest.fixture
def pools(connection):
    return StoragePoolManager(connection, readback_attempts=3, readback_interval=0)


def _script_reads(console, storage=None, *, owner=True, **spec):
    console.reply("GET", STORAGE, storage or fx.storage_with_spare(), always=True)
    console.reply("GET", SYSTEMS_INFO, fx.storage_systems_info(**spec), always=True)
    console.reply("GET", USERS_ME, fx.users_me(owner=owner), always=True)


def _create(**overrides):
    return StoragePoolCreateInput(**{"slot_id": fx.SPARE_SLOT, "serial": fx.SPARE_SERIAL, **overrides})


def _with_new_pool(status: str = "creating") -> dict:
    body = fx.storage_with_spare(poolId=NEW_POOL_ID, raidGroupId="99999999:99999999:99999999:99999999")
    body["pools"].append(
        {
            "number": 3,
            "id": NEW_POOL_ID,
            "preferLevel": "raid5",
            "type": "lvm",
            "status": status,
            "capacity": 0,
            "usage": 0,
            "raidGroups": [],
            "initializingStatus": "inProgress",
        }
    )
    return body


# --- plan ---------------------------------------------------------------------


async def test_plan_describes_the_disk_it_erases_and_sends_nothing(pools, console):
    _script_reads(console)

    plan = await pools.plan_create_pool(_create())

    assert console.writes == []
    assert plan.pool_number == 3
    assert plan.disk.model_dump() == {
        "slot_id": "8",
        "serial": fx.SPARE_SERIAL,
        "model": "WDC WD100EMAZ-00WJTA0",
        "type": "HDD",
        "size_bytes": fx.SPARE_SIZE,
        "sector_format": "512E",
    }
    assert plan.body == {
        "preferLevel": "raid5",
        "raidGroups": [{"isSSDCache": False, "slotIds": ["8"]}],
        "isForce": True,
    }
    assert plan.protection_disks == 0 and plan.approx_capacity_bytes == fx.SPARE_SIZE
    assert plan.existing_pool_ids == [fx.POOL_ID, fx.SPARE_POOL_ID]
    assert any("erased" in warning for warning in plan.warnings)
    assert any("no redundancy" in warning for warning in plan.warnings)
    assert not any("Owner" in warning for warning in plan.warnings)


async def test_plan_warns_when_the_account_is_not_the_owner(pools, console):
    _script_reads(console, owner=False)

    plan = await pools.plan_create_pool(_create())

    assert any("not the Owner" in warning for warning in plan.warnings)


async def test_plan_takes_the_first_free_pool_number(pools, console):
    storage = fx.storage_with_spare()
    storage["pools"][1]["number"] = 3
    _script_reads(console, storage)

    plan = await pools.plan_create_pool(_create())

    assert plan.pool_number == 2


async def test_bay_numbers_accept_an_integer():
    assert _create(slot_id=8).slot_id == "8"


@pytest.mark.parametrize("slot", ["0", "8a", "../8", "", "1234"])
def test_bad_bay_numbers_are_refused_before_any_request(slot):
    with pytest.raises(ValidationError):
        _create(slot_id=slot)


def test_unknown_raid_level_is_refused_before_any_request():
    with pytest.raises(ValidationError):
        _create(raid_level="raid0")


@pytest.mark.parametrize(
    ("spare", "message"),
    [
        ({"serial": "OTHERSERIAL"}, "holds the disk with serial 'OTHERSERIAL'"),
        ({"state": "empty", "serial": ""}, "is empty"),
        ({"poolId": fx.SPARE_POOL_ID, "raidGroupId": fx.SPARE_RAID_GROUP_ID}, "belongs to a storage pool"),
        ({"poolId": None}, "belongs to a storage pool"),
        ({"raidGroupId": fx.SPARE_RAID_GROUP_ID}, "belongs to a storage pool"),
        ({"metadataGroupId": "m-1"}, "belongs to a storage pool"),
        ({"isGlobalHotSpare": True}, "hot spare"),
        ({"isLocalHotSpare": True}, "hot spare"),
        ({"state": "atRisk"}, "not optimal"),
        ({"state": "uniFiDataDisk"}, "not optimal"),
        ({"riskReasons": ["DISK_RISK_REASON_TOO_MANY_BAD_SECTORS"]}, "at risk"),
    ],
)
async def test_plan_refuses_a_disk_it_must_not_touch(pools, console, spare, message):
    _script_reads(console, fx.storage_with_spare(**spare))

    with pytest.raises(UniFiValidationError, match=message):
        await pools.plan_create_pool(_create())

    assert console.writes == []


async def test_a_disk_without_its_pool_key_is_refused(pools, console):
    storage = fx.storage_with_spare()
    del storage["disks"][7]["poolId"]
    _script_reads(console, storage)

    with pytest.raises(UniFiValidationError, match="belongs to a storage pool"):
        await pools.plan_create_pool(_create())


async def test_a_disk_in_a_pool_is_refused_even_with_its_own_serial(pools, console):
    _script_reads(console)

    with pytest.raises(UniFiValidationError, match="belongs to a storage pool"):
        await pools.plan_create_pool(_create(slot_id="2", serial="FAKESERIAL2"))

    assert console.writes == []


async def test_an_unknown_bay_is_refused(pools, console):
    _script_reads(console)

    with pytest.raises(UniFiValidationError, match="no drive bay 9"):
        await pools.plan_create_pool(_create(slot_id="9"))


async def test_a_serial_reported_twice_is_refused(pools, console):
    storage = fx.storage_with_spare()
    storage["cacheSlots"][0]["serial"] = fx.SPARE_SERIAL
    _script_reads(console, storage)

    with pytest.raises(UniFiValidationError, match="more than one slot"):
        await pools.plan_create_pool(_create())


@pytest.mark.parametrize("status", ["creating", "formatting", "mounting", "removing", "updating"])
async def test_plan_refuses_while_drive_is_busy(pools, console, status):
    storage = fx.storage_with_spare()
    storage["pools"][1]["status"] = status
    _script_reads(console, storage)

    with pytest.raises(UniFiValidationError, match=f"pool 2 is {status}"):
        await pools.plan_create_pool(_create())


async def test_a_level_the_nas_does_not_offer_is_refused(pools, console):
    _script_reads(console, preferRaidLevels=["raid5"])

    with pytest.raises(UniFiValidationError, match="does not offer raid6"):
        await pools.plan_create_pool(_create(raid_level="raid6"))


async def test_raid10_needs_pairs(pools, console):
    _script_reads(console)

    with pytest.raises(UniFiValidationError, match="pairs"):
        await pools.plan_create_pool(_create(raid_level="raid10"))


async def test_a_single_pool_nas_is_refused(pools, console):
    _script_reads(console, multiplePools=False)

    with pytest.raises(UniFiValidationError, match="single storage pool"):
        await pools.plan_create_pool(_create())


async def test_a_nas_without_storage_specs_is_refused(pools, console):
    console.reply("GET", STORAGE, fx.storage_with_spare(), always=True)
    console.reply("GET", SYSTEMS_INFO, {"err": None, "type": "single", "data": {}}, always=True)

    with pytest.raises(UniFiMalformedResponseError, match="RAID levels"):
        await pools.plan_create_pool(_create())


async def test_raid6_plan_keeps_its_level(pools, console):
    _script_reads(console)

    plan = await pools.plan_create_pool(_create(raid_level="raid6"))

    assert plan.body["preferLevel"] == "raid6" and plan.protection_disks == 0


# --- confirm ------------------------------------------------------------------


async def test_create_plans_again_posts_once_and_reads_the_new_pool_back(pools, console):
    console.reply("GET", SYSTEMS_INFO, fx.storage_systems_info(), always=True)
    console.reply("GET", USERS_ME, fx.users_me(owner=True), always=True)
    console.reply("GET", STORAGE, fx.storage_with_spare())  # plan
    console.reply("GET", STORAGE, fx.storage_with_spare())  # first read-back: not there yet
    console.reply("GET", STORAGE, _with_new_pool())  # second read-back
    console.reply("POST", POOLS, {}, always=True)

    plan, result = await pools.create_pool(_create())

    (post,) = console.calls("POST", POOLS)
    assert post.body == {
        "preferLevel": "raid5",
        "raidGroups": [{"isSSDCache": False, "slotIds": ["8"]}],
        "isForce": True,
    }
    assert result.verified is True
    assert result.pool is not None and result.pool.id == NEW_POOL_ID and result.pool.status == "creating"
    assert result.disk is not None and result.disk.pool_id == NEW_POOL_ID
    assert plan.pool_number == 3
    data = result.as_data()
    assert data["pool"]["id"] == NEW_POOL_ID and data["disk"]["slot_id"] == "8" and "note" not in data


async def test_create_that_never_shows_up_is_reported_unverified(pools, console):
    _script_reads(console)
    console.reply("POST", POOLS, {}, always=True)

    _, result = await pools.create_pool(_create())

    assert result.verified is False and result.pool is None
    assert result.disk is not None and result.disk.pool_id is None
    assert len(console.calls("GET", STORAGE)) == 1 + 3
    data = result.as_data()
    assert data["verified"] is False and data["pool"] is None and "does not show in the pool yet" in data["note"]


async def test_create_refused_by_the_plan_sends_nothing(pools, console):
    _script_reads(console, fx.storage_with_spare(serial="OTHERSERIAL"))

    with pytest.raises(UniFiValidationError):
        await pools.create_pool(_create())

    assert console.writes == []


async def test_drive_rejecting_the_write_is_an_error(pools, console):
    _script_reads(console)
    console.reply("POST", POOLS, {"err": {"msg": "Smaller Size Drive"}}, status=400)

    with pytest.raises(UniFiValidationError, match="Smaller Size Drive"):
        await pools.create_pool(_create())


@pytest.fixture
async def impatient_pools(console):
    connection = DriveConnectionManager(HOST, USERNAME, PASSWORD, base_url=console.base_url, timeout_seconds=0.2)
    yield StoragePoolManager(connection, readback_attempts=1, readback_interval=0)
    await connection.close()


async def test_an_unanswered_create_has_an_unknown_outcome(impatient_pools, console):
    _script_reads(console)
    console.reply("POST", POOLS, {}, delay=1)

    with pytest.raises(DriveWriteOutcomeUnknown, match="whether it was applied is unknown"):
        await impatient_pools.create_pool(_create())

    assert len(console.calls("POST", POOLS)) == 1


async def test_a_held_write_out_of_budget_before_the_post_sends_nothing(pools, console):
    from unifi_core.operation_gate import GateSettings, OperationGate

    _script_reads(console)
    console.reply("GET", USERS_ME, fx.users_me(owner=True), delay=0.5)
    gate = OperationGate(GateSettings(hold_budget_seconds=0.2), name="drive-test")

    with pytest.raises(DriveWriteNotSent, match="nothing was changed"):
        async with gate.write():
            await pools.create_pool(_create())

    assert console.calls("POST", POOLS) == []


# --- RAID arithmetic ----------------------------------------------------------


@pytest.mark.parametrize(
    ("level", "disks", "protection"),
    [
        ("raid5", 1, 0),
        ("raid5", 2, 1),
        ("raid5", 7, 1),
        ("raid6", 1, 0),
        ("raid6", 3, 1),
        ("raid6", 4, 2),
        ("raid10", 1, 0),
        ("raid10", 4, 2),
        ("raid1", 2, 1),
        ("raid0", 2, None),
        ("raid5", 0, None),
    ],
)
def test_protection_follows_the_web_app(level, disks, protection):
    assert raid_protection_disks(level, disks) == protection


def test_capacity_counts_data_disks_at_the_smallest_size():
    assert approx_capacity_bytes("raid5", [12, 12, 10]) == 20
    assert approx_capacity_bytes("raid5", []) is None


# --- add a disk to a pool -----------------------------------------------------

POOL_2 = f"{POOLS}/{fx.SPARE_POOL_ID}"


def _add(**overrides):
    return PoolDiskAddInput(
        **{"pool_id": fx.SPARE_POOL_ID, "slot_id": fx.SPARE_SLOT, "serial": fx.SPARE_SERIAL, **overrides}
    )


def _big_spare(**spare):
    return fx.storage_with_spare(size=fx.BIG_DISK_SIZE, **spare)


async def test_add_plan_describes_the_growth_and_sends_nothing(pools, console):
    _script_reads(console, _big_spare())

    plan = await pools.plan_add_disk(_add())

    assert console.writes == []
    assert plan.path == POOL_2
    assert plan.body == {"assignDisks": [{"raidGroupId": fx.SPARE_RAID_GROUP_ID, "slotIds": ["8"]}]}
    assert (plan.pool_number, plan.raid_level, plan.disks_before, plan.disks_after) == (2, "raid5", 6, 7)
    assert (plan.protection_before, plan.protection_after) == (1, 1)
    assert plan.approx_capacity_before == 5 * fx.BIG_DISK_SIZE
    assert plan.approx_capacity_after == 6 * fx.BIG_DISK_SIZE
    assert plan.disk.serial == fx.SPARE_SERIAL
    assert any("erased" in warning for warning in plan.warnings)
    assert not any("unused" in warning or "gains protection" in warning for warning in plan.warnings)


async def test_adding_a_second_disk_to_a_one_disk_pool_gains_protection(pools, console):
    _script_reads(console, fx.storage_with_spare(size=16000900661248))

    plan = await pools.plan_add_disk(_add(pool_id=fx.POOL_ID))

    assert (plan.protection_before, plan.protection_after) == (0, 1)
    assert any("gains protection against 1 disk failure" in warning for warning in plan.warnings)


async def test_a_larger_disk_is_accepted_with_a_warning(pools, console):
    _script_reads(console, fx.storage_with_spare(size=16000900661248))

    plan = await pools.plan_add_disk(_add())

    assert any("stays unused" in warning for warning in plan.warnings)


async def test_512n_joins_512e_disks(pools, console):
    _script_reads(console, _big_spare(sectorFormat="512N"))

    plan = await pools.plan_add_disk(_add())

    assert plan.disk.sector_format == "512N"


async def test_add_warns_when_the_account_is_not_the_owner(pools, console):
    _script_reads(console, _big_spare(), owner=False)

    plan = await pools.plan_add_disk(_add())

    assert any("not the Owner" in warning for warning in plan.warnings)


def _pool_2(storage, **changes):
    storage["pools"][1].update(changes)
    return storage


def _two_groups(storage):
    second = {**storage["pools"][1]["raidGroups"][0], "id": "22222222:33333333:44444444:55555555", "number": 2}
    storage["pools"][1]["raidGroups"].append(second)
    return storage


@pytest.mark.parametrize(
    ("storage", "request_changes", "error", "message"),
    [
        (fx.storage_with_spare(), {}, UniFiValidationError, "smaller than pool 2's smallest disk"),
        (_big_spare(serial="OTHERSERIAL"), {}, UniFiValidationError, "holds the disk with serial"),
        (_big_spare(), {"slot_id": "2", "serial": "FAKESERIAL2"}, UniFiValidationError, "belongs to a storage pool"),
        (_big_spare(isGlobalHotSpare=True), {}, UniFiValidationError, "hot spare"),
        (_big_spare(state="atRisk"), {}, UniFiValidationError, "not optimal"),
        (_big_spare(type="SSD"), {}, UniFiValidationError, "is SSD; pool 2's disks are HDD"),
        (_big_spare(sectorFormat="4KN"), {}, UniFiValidationError, "sector format 4KN"),
        (
            _big_spare(incompatibleReasons=["DISK_INCOMPATIBLE_REASON_LOWER_RPM"]),
            {},
            UniFiValidationError,
            "incompatible: DISK_INCOMPATIBLE_REASON_LOWER_RPM",
        ),
        (_pool_2(_big_spare(), status="expanding"), {}, UniFiValidationError, "Pool 2 is 'expanding'"),
        (_pool_2(_big_spare(), status="syncing"), {}, UniFiValidationError, "Pool 2 is 'syncing'"),
        (_pool_2(_big_spare(), status="atRisk"), {}, UniFiValidationError, "Pool 2 is 'atRisk'"),
        (_pool_2(_big_spare(), status="updating"), {}, UniFiValidationError, "pool 2 is updating"),
        (_pool_2(_big_spare(), type="none"), {}, UniFiValidationError, "legacy pool"),
        (
            _pool_2(_big_spare(), dataScrubbing={"status": "inProgress"}),
            {},
            UniFiValidationError,
            "being scrubbed",
        ),
        (
            _big_spare(),
            {"pool_id": "77777777-7777-4777-8777-777777777777"},
            UniFiNotFoundError,
            "Storage pool",
        ),
        (_big_spare(), {"raid_group_id": "00000000:00000000:00000000:00000000"}, UniFiNotFoundError, "RAID group"),
        (_two_groups(_big_spare()), {}, UniFiValidationError, "has 2 RAID groups"),
    ],
)
async def test_add_plan_refusals(pools, console, storage, request_changes, error, message):
    _script_reads(console, storage)

    with pytest.raises(error, match=message):
        await pools.plan_add_disk(_add(**request_changes))

    assert console.writes == []


async def test_raid10_takes_disks_in_pairs(pools, console):
    storage = _pool_2(_big_spare(), preferLevel="raid10")
    storage["pools"][1]["raidGroups"][0]["configLevel"] = "raid10"
    _script_reads(console, storage)

    with pytest.raises(UniFiValidationError, match="pairs"):
        await pools.plan_add_disk(_add())


async def test_a_named_raid_group_is_used(pools, console):
    _script_reads(console, _two_groups(_big_spare()))

    plan = await pools.plan_add_disk(_add(raid_group_id=fx.SPARE_RAID_GROUP_ID))

    assert plan.raid_group_id == fx.SPARE_RAID_GROUP_ID


@pytest.mark.parametrize("pool_id", ["pool-2", "../storage", fx.SPARE_POOL_ID + "/x", ""])
def test_add_refuses_a_bad_pool_id_before_any_request(pool_id):
    with pytest.raises(ValidationError):
        _add(pool_id=pool_id)


async def test_add_plans_again_patches_once_and_reads_the_disk_back(pools, console):
    console.reply("GET", USERS_ME, fx.users_me(owner=True), always=True)
    console.reply("GET", STORAGE, _big_spare())  # plan
    console.reply("GET", STORAGE, _big_spare())  # first read-back: not in the pool yet
    joined = _pool_2(
        _big_spare(poolId=fx.SPARE_POOL_ID, raidGroupId=fx.SPARE_RAID_GROUP_ID, state="expanding"),
        status="expanding",
    )
    console.reply("GET", STORAGE, joined)
    console.reply("PATCH", POOL_2, {}, always=True)

    plan, result = await pools.add_disk(_add())

    (patch,) = console.calls("PATCH", POOL_2)
    assert patch.body == {"assignDisks": [{"raidGroupId": fx.SPARE_RAID_GROUP_ID, "slotIds": ["8"]}]}
    assert result.verified is True
    assert result.pool is not None and result.pool.status == "expanding"
    assert result.disk is not None and result.disk.pool_id == fx.SPARE_POOL_ID
    assert plan.disks_after == 7


async def test_add_that_never_shows_up_is_reported_unverified(pools, console):
    _script_reads(console, _big_spare())
    console.reply("PATCH", POOL_2, {}, always=True)

    _, result = await pools.add_disk(_add())

    assert result.verified is False and result.pool is not None and result.pool.status == "fullyOperational"
    assert len(console.calls("GET", STORAGE)) == 1 + 3


async def test_add_refused_by_the_plan_sends_nothing(pools, console):
    _script_reads(console)

    with pytest.raises(UniFiValidationError):
        await pools.add_disk(_add())

    assert console.writes == []
