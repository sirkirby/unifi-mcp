"""The Access policy tools, driven as an MCP client against a console with real policy records."""

import asyncio

import access_policies as office
import pytest
from fake_controller import FakeController, closed_port, run_stdio_server, tool_payload


async def ask(tmp_path, store, tool, arguments, via="access_read"):
    console = FakeController("access")
    console.access_reply = store.reply
    port = closed_port()
    await console.start(port, tmp_path)
    try:
        run = await asyncio.to_thread(
            run_stdio_server,
            tmp_path,
            module="unifi_access_mcp",
            env_prefix="ACCESS",
            port=port,
            tool=via,
            arguments={"tool": tool, "arguments": arguments},
            wait_seconds=15.0,
        )
    finally:
        await console.close()
    return tool_payload(run["call"])


async def test_the_policy_list_has_the_id_and_what_the_policy_opens(tmp_path):
    [policy] = (await ask(tmp_path, office.AccessPolicies(), "access_list_policies", {}))["data"]["policies"]
    assert policy["id"] == office.POLICY
    assert policy["opens"] == [{"type": "doors_in_building", "id": office.BUILDING, "name": "Office"}]
    assert (policy["all_users"], policy["enabled"], policy["schedule_name"]) == (True, True, "Always Access")


@pytest.mark.parametrize(
    "changes, refusal, doors",
    [
        ({"door_ids": [office.FRONT]}, None, [office.FRONT]),
        ({"door_ids": [office.FRONT, "door-typo"]}, "no door with the ID door-typo", []),
        ({"doors": [office.FRONT]}, "no changeable field doors", []),
    ],
    ids=["a door", "a typo", "an unknown field"],
)
async def test_a_change_of_doors_opens_exactly_those_or_fails(tmp_path, changes, refusal, doors):
    store = office.AccessPolicies()
    arguments = {"policy_id": office.POLICY, "changes": changes, "confirm": True}
    answer = await ask(tmp_path, store, "access_update_policy", arguments, via="access_disrupt")
    assert answer["success"] is (refusal is None) and (refusal or "") in answer.get("error", ""), answer
    [area] = store.policies[office.POLICY]["resources"]
    assert [door["resource_value"] for door in area.get("sub_resources", [])] == doors
    assert refusal is None or area["resource_type"] == "doors_in_building", "a refused change leaves the policy alone"


@pytest.mark.parametrize(
    "changes, replaced",
    [
        (
            {"door_ids": [office.FRONT]},
            {"opens": [{"type": "doors_in_building", "id": office.BUILDING, "name": "Office"}]},
        ),
        ({"all_users": True}, {"user_ids": [office.PERSON]}),
    ],
    ids=["a whole building", "a single user"],
)
async def test_the_preview_names_what_the_change_replaces(tmp_path, changes, replaced):
    store = office.AccessPolicies()
    if "all_users" in changes:
        store.policies[office.POLICY]["objects"] = [{"object_type": "user", "object_value": office.PERSON}]
    arguments = {"policy_id": office.POLICY, "changes": changes}
    answer = await ask(tmp_path, store, "access_update_policy", arguments, via="access_disrupt")
    assert answer["requires_confirmation"] is True and store.sent == []
    assert answer["preview"]["proposed"] == changes
    assert replaced.items() <= answer["preview"]["current"].items()
