"""Creating a shared drive against sanitized captured responses: refusals, the request sent and the read-back."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from unifi_core.drive.managers.shared_drive_manager import SharedDriveManager, created_drive_data
from unifi_core.drive.models.drives import SharedDriveCreateInput
from unifi_core.exceptions import (
    UniFiMalformedResponseError,
    UniFiNotFoundError,
    UniFiOperationError,
    UniFiValidationError,
)

from tests.drive import fixtures as fx

DRIVES = "/proxy/drive/api/v2/drives"
STORAGE = "/proxy/drive/api/v2/storage"
BLACKLIST = "/proxy/drive/api/v1/blacklist"
SYSTEMS_INFO = "/proxy/drive/api/v1/systems/info"
SHARED = "/proxy/drive/api/v1/shared"
NEW_DRIVE_ID = "77777777-7777-4777-8777-777777777777"


@pytest.fixture
def shared(connection):
    return SharedDriveManager(connection, readback_attempts=3, readback_interval=0)


def _script_reads(console, *, drives=None, storage=None, info=None):
    console.reply("GET", DRIVES, drives or fx.drives(), always=True)
    console.reply("GET", STORAGE, storage or fx.storage_with_spare(), always=True)
    console.reply("GET", BLACKLIST, fx.reserved_names(), always=True)
    console.reply("GET", SYSTEMS_INFO, info or fx.storage_systems_info(), always=True)


def _create(**overrides):
    return SharedDriveCreateInput(**{"name": "Media10", "storage_pool_id": fx.SPARE_POOL_ID, **overrides})


def _new_drive(name="Media10", pool=fx.SPARE_POOL_ID):
    return {
        "id": NEW_DRIVE_ID,
        "type": "shared",
        "name": name,
        "status": "active",
        "storagePoolId": pool,
        "quota": -1,
        "usage": 0,
        "role": "admin",
        "protections": {"encryptionStatus": "unencrypted", "remoteBackupEnabled": False, "snapshotEnabled": False},
        "memberCount": 2,
    }


async def test_plan_builds_the_web_app_request_and_sends_nothing(shared, console):
    _script_reads(console)

    plan = await shared.plan_create_shared_drive(_create())

    assert console.writes == []
    assert plan.path == SHARED
    assert plan.body == {
        "name": "Media10",
        "storagePoolId": fx.SPARE_POOL_ID,
        "quota": -1,
        "members": [],
        "groups": [],
        "security": "none",
        "sambaRecycleEnabled": False,
    }
    assert plan.pool_number == 2
    assert not any("disk failure" in warning for warning in plan.warnings)


async def test_plan_sends_a_quota_in_gb_and_the_trash_switch(shared, console):
    _script_reads(console)

    plan = await shared.plan_create_shared_drive(_create(quota_gb=500, smb_trash=True))

    assert plan.body["quota"] == 500 and plan.body["sambaRecycleEnabled"] is True


async def test_optional_features_get_the_web_app_defaults_when_the_nas_has_them(shared, console):
    info = fx.storage_systems_info()
    info["data"]["features"]["drive"]["dataSync"]["supported"] = True
    info["data"]["features"]["drive"]["compressionLevel"]["supported"] = True
    _script_reads(console, info=info)

    plan = await shared.plan_create_shared_drive(_create())

    assert plan.body["dataSync"] == "standard" and plan.body["compressionLevel"] == "default"
    assert "recordSize" not in plan.body and "deduplication" not in plan.body


async def test_a_pool_without_redundancy_is_warned_about(shared, console):
    _script_reads(console)

    plan = await shared.plan_create_shared_drive(_create(storage_pool_id=fx.POOL_ID))

    assert any("noDataProtectionYet" in warning for warning in plan.warnings)


@pytest.mark.parametrize("status", ["repairing", "replacing", "raidGroupCreationFailed"])
async def test_a_pool_still_rebuilding_redundancy_is_warned_about(shared, console, status):
    storage = fx.storage_with_spare()
    next(pool for pool in storage["pools"] if pool["id"] == fx.SPARE_POOL_ID)["status"] = status
    _script_reads(console, storage=storage)

    plan = await shared.plan_create_shared_drive(_create())

    assert any(status in warning and "redundancy" in warning for warning in plan.warnings)


@pytest.mark.parametrize("name", ["media", "MEDIA", "Shared_Drive"])
async def test_a_taken_name_is_refused_ignoring_case(shared, console, name):
    _script_reads(console)

    with pytest.raises(UniFiValidationError, match="already exists"):
        await shared.plan_create_shared_drive(_create(name=name))


async def test_a_personal_drive_name_does_not_block_a_shared_one(shared, console):
    _script_reads(console, drives=fx.drives_with({**_new_drive(), "type": "personal", "id": "x"}))

    plan = await shared.plan_create_shared_drive(_create())

    assert plan.name == "Media10"


@pytest.mark.parametrize("name", ["root", "Homes", "USERS"])
async def test_a_reserved_name_is_refused(shared, console, name):
    _script_reads(console)

    with pytest.raises(UniFiValidationError, match="reserves the name"):
        await shared.plan_create_shared_drive(_create(name=name))


@pytest.mark.parametrize("name", ["public", "PUBLIC", "Public"])
async def test_a_reserved_name_in_mixed_case_is_refused(shared, console, name):
    _script_reads(console)
    console.reply("GET", BLACKLIST, {"err": None, "type": "single", "data": ["Public"]}, always=True)

    with pytest.raises(UniFiValidationError, match="reserves the name"):
        await shared.plan_create_shared_drive(_create(name=name))


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("", "give the shared drive a name"),
        ("  ", "give the shared drive a name"),
        (".hidden", "start with a dot"),
        ("a..b", "two dots"),
        ("Media 10", "a space"),
        ("Media-10", "'-'"),
        ("Media/10", "'/'"),
        ("x" * 129, "at most 128 bytes"),
    ],
)
def test_names_the_web_app_refuses_are_refused_before_any_request(name, message):
    with pytest.raises(ValidationError, match=message):
        _create(name=name)


@pytest.mark.parametrize("name", ["Media10", "Media_10", "media.10", "x" * 128])
def test_names_the_web_app_accepts(name):
    assert _create(name=name).name == name


@pytest.mark.parametrize("quota", [0, -1])
def test_a_quota_below_one_gb_is_refused(quota):
    with pytest.raises(ValidationError):
        _create(quota_gb=quota)


async def test_a_quota_larger_than_the_pool_is_refused(shared, console):
    _script_reads(console)

    with pytest.raises(UniFiValidationError, match="larger than pool 2"):
        await shared.plan_create_shared_drive(_create(quota_gb=60_000))


async def test_an_unknown_pool_is_not_found(shared, console):
    _script_reads(console)

    with pytest.raises(UniFiNotFoundError, match="Storage pool"):
        await shared.plan_create_shared_drive(_create(storage_pool_id="77777777-7777-4777-8777-777777777777"))


@pytest.mark.parametrize(
    ("status", "initializing"),
    [
        ("creating", "inProgress"),
        ("formatting", "inProgress"),
        ("fullyOperational", "inProgress"),
        ("failed", "successful"),
    ],
)
async def test_a_pool_that_cannot_take_a_drive_yet_is_refused(shared, console, status, initializing):
    storage = fx.storage_with_spare()
    storage["pools"][1].update(status=status, initializingStatus=initializing)
    _script_reads(console, storage=storage)

    with pytest.raises(UniFiValidationError, match="cannot take a new shared drive yet"):
        await shared.plan_create_shared_drive(_create())

    assert console.writes == []


async def test_an_unreadable_reserved_name_list_is_an_error(shared, console):
    _script_reads(console)
    console.reply("GET", BLACKLIST, {"err": None, "type": "single", "data": {}})

    with pytest.raises(UniFiMalformedResponseError, match="reserved names"):
        await shared.plan_create_shared_drive(_create())


async def test_create_plans_again_posts_once_and_reads_the_drive_back(shared, console):
    console.reply("GET", STORAGE, fx.storage_with_spare(), always=True)
    console.reply("GET", BLACKLIST, fx.reserved_names(), always=True)
    console.reply("GET", SYSTEMS_INFO, fx.storage_systems_info(), always=True)
    console.reply("GET", DRIVES, fx.drives())  # plan
    console.reply("GET", DRIVES, fx.drives())  # first read-back: not listed yet
    console.reply("GET", DRIVES, fx.drives_with(_new_drive()))
    console.reply("POST", SHARED, {"err": None, "type": "single", "data": {}}, always=True)

    plan, drive = await shared.create_shared_drive(_create())

    (post,) = console.calls("POST", SHARED)
    assert post.body == plan.body and post.body["name"] == "Media10"
    assert drive is not None and drive.id == NEW_DRIVE_ID and drive.storage_pool_id == fx.SPARE_POOL_ID
    data = created_drive_data(drive)
    assert data["verified"] is True and data["drive"]["name"] == "Media10" and "note" not in data


async def test_create_that_is_not_listed_yet_returns_none(shared, console):
    _script_reads(console)
    console.reply("POST", SHARED, {"err": None, "type": "single", "data": {}}, always=True)

    _, drive = await shared.create_shared_drive(_create())

    assert drive is None
    assert len(console.calls("GET", DRIVES)) == 1 + 3
    data = created_drive_data(drive)
    assert data["verified"] is False and data["drive"] is None and "not listed yet" in data["note"]


async def test_create_refused_by_the_plan_sends_nothing(shared, console):
    _script_reads(console)

    with pytest.raises(UniFiValidationError):
        await shared.create_shared_drive(_create(name="media"))

    assert console.writes == []


async def test_drive_reporting_an_error_is_an_error(shared, console):
    _script_reads(console)
    console.reply("POST", SHARED, {"err": {"msg": "E_DRIVE_NAME_DUPLICATED"}, "type": "single", "data": None})

    with pytest.raises(UniFiOperationError, match="E_DRIVE_NAME_DUPLICATED"):
        await shared.create_shared_drive(_create())
