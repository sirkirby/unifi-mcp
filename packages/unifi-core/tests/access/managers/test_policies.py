"""What a person gets when they read or change an Access policy, on a console that answers every change with success."""

import access_policies as office
import pytest
from fake_controller import FAKE_PASSWORD, FAKE_USERNAME, FakeController, closed_port
from unifi_core.access.managers.connection_manager import AccessConnectionManager
from unifi_core.access.managers.policy_manager import PolicyManager
from unifi_core.access.models.policies import from_controller
from unifi_core.access.models.schedules import from_controller as schedule_from_controller
from unifi_core.exceptions import UniFiOperationError, UniFiValidationError


@pytest.fixture
async def console(tmp_path):
    """The console's policies, and our manager connected to it."""
    server, store = FakeController("access"), office.AccessPolicies()
    server.access_reply = store.reply
    port = closed_port()
    await server.start(port, tmp_path)
    connection = AccessConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=port)
    await connection.initialize()
    yield store, PolicyManager(connection)
    await connection.close()
    await server.close()


async def read(manager):
    return from_controller(await manager.get_policy(office.POLICY))


async def test_a_policy_for_a_building_says_so(console):
    _, manager = console
    [policy] = [from_controller(raw) for raw in await manager.list_policies()]
    assert (policy.id, policy.name, policy.enabled) == (office.POLICY, "Everyone", True)
    assert [(one.type, one.id, one.name) for one in policy.opens] == [("doors_in_building", office.BUILDING, "Office")]
    assert (policy.all_users, policy.schedule_id, policy.schedule_name) == (True, office.ALWAYS, "Always Access")
    places = await manager.door_places()
    assert all(policy.opens_door(door, places[door]) for door in (office.FRONT, office.ROOF))


GROUP_DOORS = {"resource_type": "door", "resource_value": office.ROOF, "resource_name": "Roof"}


@pytest.mark.parametrize("listed", [[], [GROUP_DOORS]], ids=["group alone", "group with its doors"])
async def test_a_policy_for_a_door_group_opens_the_doors_of_that_group(console, listed):
    store, manager = console
    store.door_groups = {"group-upstairs": [office.ROOF]}
    group = {"resource_type": "access_group", "resource_value": "group-upstairs", "resource_name": "Upstairs"}
    store.policies[office.POLICY]["resources"] = [{**group, "sub_resources": listed}]
    policy, places = await read(manager), await manager.door_places()
    assert [(one.type, one.name) for one in policy.opens] == [("access_group", "Upstairs")]
    assert policy.door_ids == [], "the group opens them, also those that join it later"
    opened = {door for door in (office.FRONT, office.BACK, office.ROOF) if policy.opens_door(door, places[door])}
    assert opened == {office.ROOF}


async def test_a_schedule_has_its_id_and_times(console):
    _, manager = console
    schedules = [schedule_from_controller(raw) for raw in await manager.list_schedules()]
    assert [(one.id, one.name) for one in schedules] == [
        (office.ALWAYS, "Always Access"),
        (office.WEEKDAYS, "Weekdays"),
    ]
    assert schedules[1].weekly_pattern["1"] == [{"start_time": "08:00:00", "end_time": "18:00:00"}]


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "Team"},
        {"enabled": False},
        {"schedule_id": office.WEEKDAYS},
        {"door_ids": [office.FRONT]},
        {"door_ids": [office.ROOF, office.FRONT, office.BACK]},
        {"door_ids": []},
        {"all_users": False, "user_group_ids": [office.STAFF, office.CLEANERS]},
        {"all_users": False},
    ],
    ids=lambda changes: "+".join(f"{key}={value}" for key, value in changes.items()),
)
async def test_a_change_does_what_it_says_and_nothing_else(console, changes):
    _, manager = console
    before = (await read(manager)).model_dump()
    result = await manager.apply_update_policy(office.POLICY, changes)
    after = (await read(manager)).model_dump()
    assert result["result"] == "success"
    for key, value in changes.items():
        assert after[key] == value if not isinstance(value, list) else sorted(after[key]) == sorted(value)
    follows = {"door_ids": {"opens"}, "schedule_id": {"schedule_name"}}
    touched = set(changes).union(*(follows.get(key, set()) for key in changes))
    assert {key: after[key] for key in before if key not in touched} == {
        key: before[key] for key in before if key not in touched
    }


async def test_switching_a_policy_off_keeps_its_other_switches(console):
    store, manager = console
    before = dict(store.policies[office.POLICY]["configs"])
    await manager.apply_update_policy(office.POLICY, {"enabled": False})
    assert store.policies[office.POLICY]["configs"] == {**before, "is_active": False}


async def test_single_users_stay_when_the_groups_change(console):
    store, manager = console
    store.policies[office.POLICY]["objects"] = [
        {"object_type": "user", "object_value": office.PERSON},
        {"object_type": "users_in_group", "object_value": office.STAFF},
    ]
    await manager.apply_update_policy(office.POLICY, {"user_group_ids": [office.CLEANERS]})
    policy = await read(manager)
    assert (policy.user_ids, policy.user_group_ids, policy.all_users) == ([office.PERSON], [office.CLEANERS], False)


@pytest.mark.parametrize(
    "changes, said",
    [
        ({"door_ids": [office.FRONT, "door-typo"]}, "no door with the ID door-typo"),
        ({"schedule_id": "gone"}, "no schedule with the ID gone"),
        ({"all_users": False, "user_group_ids": ["gone"]}, "no user group with the ID gone"),
        ({"user_group_ids": [office.STAFF]}, "Send all_users=false"),
        ({"doors": [office.FRONT]}, "no changeable field doors"),
        ({"name": "Team", "opens": []}, "no changeable field opens"),
        ({"door_ids": office.FRONT}, "door_ids must be a list of IDs"),
        ({"enabled": "no"}, "enabled must be true or false"),
        ({"schedule_id": None}, "schedule_id must be text"),
    ],
)
@pytest.mark.parametrize("step", ["update_policy", "apply_update_policy"])
async def test_a_change_the_console_would_take_wrongly_is_refused_before_it_is_sent(console, step, changes, said):
    store, manager = console
    with pytest.raises(UniFiValidationError, match=said):
        await getattr(manager, step)(office.POLICY, changes)
    assert store.sent == []


async def test_success_is_reported_only_when_the_console_shows_the_change(console):
    store, manager = console
    store.keeps_writes = False
    with pytest.raises(UniFiOperationError, match="does not have the requested door_ids, opens"):
        await manager.apply_update_policy(office.POLICY, {"door_ids": [office.FRONT]})


async def test_the_preview_shows_what_a_change_replaces(console):
    store, manager = console
    preview = await manager.update_policy(office.POLICY, {"door_ids": [office.FRONT]})
    assert preview["current_state"]["opens"][0]["type"] == "doors_in_building"
    preview = await manager.update_policy(office.POLICY, {"all_users": False, "user_group_ids": [office.STAFF]})
    assert preview["current_state"] == {"all_users": True, "user_group_ids": [], "user_ids": []}
    assert store.sent == []
