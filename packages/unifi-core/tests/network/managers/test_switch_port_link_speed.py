"""A link-speed pin on a port with a profile, and the read-back of every port-override write."""

from copy import deepcopy
from typing import Any, Callable, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.network.managers.switch_manager import LINK_SETTLE_DELAYS_SECONDS, SwitchManager
from unifi_core.write_verification import WriteVerificationResult

SWITCH_MAC = "aa:bb:cc:dd:ee:ff"
TRUNK = {
    "_id": "trunk",
    "site_id": "site",
    "name": "Trunk",
    "attr_no_delete": False,
    "forward": "all",
    "native_networkconf_id": "lan",
    "tagged_vlan_mgmt": "auto",
    "op_mode": "switch",
    "poe_mode": "auto",
    "setting_preference": "manual",
    "autoneg": True,
    "stp_port_mode": True,
}
CURRENT = [
    {"port_idx": 1, "name": "uplink", "portconf_id": "trunk"},
    {"port_idx": 2, "name": "AP", "portconf_id": "trunk"},
]
PIN = {"setting_preference": "manual", "autoneg": False, "speed": 1000, "full_duplex": True}


def _controller(
    stored_from: Optional[Callable[[dict], dict]] = None,
    link: Optional[dict] = None,
    profile: dict = TRUNK,
    applied_at_once: bool = True,
):
    """A fake controller holding one switch. ``stored_from`` turns a written override into what it stores."""
    device: dict[str, Any] = {
        "_id": "dev1",
        "mac": SWITCH_MAC,
        "state": 1,
        "cfgversion": "v1",
        "known_cfgversion": "v1",
        "port_overrides": deepcopy(CURRENT),
        "port_table": [
            {"port_idx": 1, "is_uplink": True, "up": True, "speed": 2500},
            {"port_idx": 2, "up": True, "speed": 2500, "autoneg": True, **(link or {})},
        ],
    }
    puts: list[dict] = []
    conn = MagicMock()
    conn.ensure_connected = AsyncMock(return_value=True)

    async def request(api_request):
        if api_request.method == "get" and api_request.path == "/rest/portconf":
            return [deepcopy(profile)]
        if api_request.method == "get":
            return [deepcopy(device)]
        puts.append(deepcopy(api_request.data))
        written = deepcopy(api_request.data["port_overrides"])
        device["port_overrides"] = [stored_from(e) for e in written] if stored_from else written
        # ``applied_at_once``: the switch has taken the change by the first read.
        device["cfgversion"] = "v2"
        if applied_at_once:
            device["known_cfgversion"] = "v2"
        return {}

    conn.request = AsyncMock(side_effect=request)
    sleep = AsyncMock()
    return SwitchManager(conn, readback_sleep=sleep), puts, device, sleep


def _drop_link_keys(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k not in ("autoneg", "speed", "full_duplex")}


# --- profile expansion ------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_speed_pin_on_a_profiled_port_writes_the_profile_out_into_the_override():
    manager, puts, _, _ = _controller()

    await manager.set_port_overrides(SWITCH_MAC, [{"port_idx": 2, "name": "AP", "portconf_id": "trunk", **PIN}])

    written = {e["port_idx"]: e for e in puts[0]["port_overrides"]}
    assert written[2] == {
        "port_idx": 2,
        "forward": "all",
        "native_networkconf_id": "lan",
        "tagged_vlan_mgmt": "auto",
        "op_mode": "switch",
        "poe_mode": "auto",
        "stp_port_mode": True,
        "name": "AP",
        **PIN,
    }
    assert written[1] == CURRENT[0]


@pytest.mark.asyncio
async def test_the_plan_says_which_ports_had_their_profile_written_out():
    manager, puts, _, _ = _controller()

    plan = await manager.plan_port_overrides(SWITCH_MAC, [{"port_idx": 2, "name": "AP", "portconf_id": "trunk", **PIN}])

    assert plan["profile_expanded_ports"] == {2: "Trunk"}
    assert "portconf_id" not in plan["merged"][1]
    assert puts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entry",
    [
        {"port_idx": 2, "name": "AP", "portconf_id": "trunk"},
        {"port_idx": 2, "name": "AP", "portconf_id": "trunk", "autoneg": True},
    ],
    ids=["no-link-keys", "link-as-profile"],
)
async def test_a_port_whose_link_matches_its_profile_keeps_the_profile(entry):
    manager, _, _, _ = _controller()

    plan = await manager.plan_port_overrides(SWITCH_MAC, [entry])

    assert plan["merged"][1] == entry
    assert plan["profile_expanded_ports"] == {}


@pytest.mark.asyncio
async def test_negotiating_is_not_a_pin_when_the_profile_does_not_say():
    manager, _, _, _ = _controller(profile={k: v for k, v in TRUNK.items() if k != "autoneg"})
    entry = {"port_idx": 2, "name": "AP", "portconf_id": "trunk", "autoneg": True, "speed": 1000}

    plan = await manager.plan_port_overrides(SWITCH_MAC, [entry])

    assert plan["merged"][1] == entry


@pytest.mark.asyncio
async def test_letting_a_link_negotiate_against_a_profile_that_pins_it_writes_the_profile_out():
    manager, _, _, _ = _controller(profile={**TRUNK, "autoneg": False, "speed": 100})

    plan = await manager.plan_port_overrides(SWITCH_MAC, [{"port_idx": 2, "portconf_id": "trunk", "autoneg": True}])

    assert plan["merged"][1]["autoneg"] is True
    assert plan["profile_expanded_ports"] == {2: "Trunk"}


@pytest.mark.asyncio
async def test_expansion_sets_the_manual_preference_and_leaves_unsent_ports_alone():
    kept = {"port_idx": 1, "portconf_id": "trunk", "autoneg": False, "speed": 100}
    manager, _, device, _ = _controller(profile={**TRUNK, "setting_preference": "auto"})
    device["port_overrides"][0] = kept
    pin = {"port_idx": 2, "portconf_id": "trunk", "autoneg": False, "speed": 1000}

    plan = await manager.plan_port_overrides(SWITCH_MAC, [pin])

    assert plan["merged"][0] == kept
    assert plan["merged"][1]["setting_preference"] == "manual"


REAL_QOS = {"qos_profile_mode": "custom", "qos_policies": [{"qos_marking": {"queue": 5}}]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("qos", "written_out"),
    [
        ({"qos_profile_mode": "custom", "qos_policies": []}, False),
        ({"qos_profile_mode": "dante_audio", "qos_policies": []}, True),
        (REAL_QOS, True),
    ],
    ids=["nothing-set", "preset", "policies"],
)
async def test_only_a_qos_profile_that_sets_something_is_written_out(qos: dict, written_out: bool):
    """A switch without QoS support rejects even an empty ``qos_profile`` in an override (NotSupportQosConfig)."""
    manager, _, _, _ = _controller(profile={**TRUNK, "qos_profile": qos})

    plan = await manager.plan_port_overrides(SWITCH_MAC, [{"port_idx": 2, "portconf_id": "trunk", **PIN}])

    assert plan["profile_expanded_ports"] == {2: "Trunk"}
    assert plan["merged"][1].get("qos_profile") == (qos if written_out else None)


# --- read-back --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_write_the_controller_stores_is_reported_applied():
    manager, _, _, _ = _controller(link={"speed": 1000, "autoneg": False})

    result = await manager.set_port_overrides(
        SWITCH_MAC, [{"port_idx": 2, "name": "AP", "portconf_id": "trunk", **PIN}]
    )

    assert isinstance(result, WriteVerificationResult)
    assert result.success is True
    assert result.mutation_applied is True
    assert "port_overrides[2].speed" in result.persisted_fields
    assert result.metadata["profile_expanded_ports"] == {2: "Trunk"}
    assert [e["port_idx"] for e in result.resource["port_overrides"]] == [2]
    assert result.resource["links"] == [{"port_idx": 2, "up": True, "speed": 1000, "autoneg": False}]


@pytest.mark.asyncio
async def test_a_speed_pin_the_controller_drops_is_reported_not_applied():
    manager, _, _, sleep = _controller(stored_from=_drop_link_keys)

    result = await manager.set_port_overrides(
        SWITCH_MAC, [{"port_idx": 2, "name": "AP", "portconf_id": "trunk", **PIN}]
    )

    assert result.success is False
    assert result.partial_success is True  # setting_preference stored, the pin itself not
    assert result.mutation_applied is True
    assert set(result.dropped_fields) >= {
        "port_overrides[2].autoneg",
        "port_overrides[2].speed",
        "port_overrides[2].full_duplex",
    }
    assert "port_overrides[2].speed" in result.error
    # It waited for the write to settle before saying so.
    assert [c.args[0] for c in sleep.await_args_list] == list(LINK_SETTLE_DELAYS_SECONDS)


@pytest.mark.asyncio
async def test_a_link_that_takes_seconds_to_re_train_is_waited_for():
    manager, _, device, sleep = _controller()

    async def wait(_delay):
        if sleep.await_count == len(LINK_SETTLE_DELAYS_SECONDS):
            device["port_table"][1]["speed"] = 1000

    sleep.side_effect = wait

    result = await manager.set_port_overrides(
        SWITCH_MAC, [{"port_idx": 2, "name": "AP", "portconf_id": "trunk", **PIN}]
    )

    assert result.success is True


@pytest.mark.asyncio
async def test_a_link_still_reported_at_another_speed_is_unconfirmed_not_failed():
    """A switch that applied the change was seen reporting the old speed for another minute."""
    manager, _, _, _ = _controller(link={"speed": 2500, "autoneg": True})

    result = await manager.set_port_overrides(
        SWITCH_MAC, [{"port_idx": 2, "name": "AP", "portconf_id": "trunk", **PIN}]
    )

    assert result.success is True
    assert "port_table[2].speed" in result.unverifiable_fields
    assert "last reported 2500 Mbps" in result.metadata["unconfirmed_links"]["2"]


@pytest.mark.asyncio
async def test_a_speed_the_controller_only_echoes_does_not_confirm_the_link():
    """The controller shows the pinned speed at once, before the switch has taken the change."""
    manager, _, device, sleep = _controller(applied_at_once=False)
    original_request = manager._connection.request.side_effect

    async def echo(api_request):
        response = await original_request(api_request)
        if api_request.method == "put":
            device["port_table"][1] |= {"speed": 1000, "autoneg": False}
        return response

    manager._connection.request.side_effect = echo

    result = await manager.set_port_overrides(
        SWITCH_MAC, [{"port_idx": 2, "name": "AP", "portconf_id": "trunk", **PIN}]
    )

    assert [c.args[0] for c in sleep.await_args_list] == list(LINK_SETTLE_DELAYS_SECONDS)
    assert result.success is True  # the override itself is stored
    assert "port_table[2].speed" in result.unverifiable_fields
    assert "has not reported back yet" in result.metadata["unconfirmed_links"]["2"]
    assert result.resource["links"] == []


@pytest.mark.asyncio
async def test_a_link_is_confirmed_once_the_switch_has_applied_the_change():
    manager, _, device, sleep = _controller(link={"speed": 1000, "autoneg": False}, applied_at_once=False)

    async def wait(_delay):
        # Versions match before the switch has reconnected; only its own report counts.
        device["state"] = 5 if sleep.await_count < 7 else 1
        if sleep.await_count >= 6:
            device["known_cfgversion"] = "v2"

    sleep.side_effect = wait

    result = await manager.set_port_overrides(
        SWITCH_MAC, [{"port_idx": 2, "name": "AP", "portconf_id": "trunk", **PIN}]
    )

    assert sleep.await_count == 7
    assert result.success is True
    assert "port_table[2].speed" in {*result.persisted_fields, *result.unchanged_fields}
    assert "unconfirmed_links" not in result.metadata
    assert result.resource["links"] == [{"port_idx": 2, "up": True, "speed": 1000, "autoneg": False}]


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [False, True], ids=["settled", "still-applying-an-earlier-pin"])
async def test_sending_back_a_stored_pin_is_confirmed_only_when_the_switch_is_in_step(pending):
    manager, _, device, sleep = _controller(link={"speed": 1000, "autoneg": False})
    stored = {"port_idx": 2, "name": "AP", **PIN}
    device["port_overrides"][1] = dict(stored)
    original_request = manager._connection.request.side_effect

    async def version_unmoved(api_request):
        response = await original_request(api_request)
        device["cfgversion"], device["known_cfgversion"] = "v1", "v0" if pending else "v1"
        return response

    manager._connection.request.side_effect = version_unmoved
    device["known_cfgversion"] = "v0" if pending else "v1"

    result = await manager.set_port_overrides(SWITCH_MAC, [stored])

    assert result.success is True
    assert (sleep.await_count > 0) is pending
    assert ("unconfirmed_links" in result.metadata) is pending


@pytest.mark.asyncio
@pytest.mark.parametrize("was_up", [True, False])
async def test_a_link_down_after_the_pin_fails_only_when_the_pin_took_it_down(was_up):
    manager, _, device, sleep = _controller(link={"up": was_up})

    async def wait(_delay):
        device["port_table"][1]["up"] = False

    sleep.side_effect = wait

    result = await manager.set_port_overrides(
        SWITCH_MAC, [{"port_idx": 2, "name": "AP", "portconf_id": "trunk", **PIN}]
    )

    assert result.success is not was_up
    assert "port_table[2].speed" in result.unverifiable_fields
    assert ("Port 2's link was up before the write and is down" in (result.error or "")) is was_up


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{"autoneg": "false"}, {"full_duplex": 1}, {"speed": "1000"}, {"speed": True}])
async def test_a_link_setting_of_the_wrong_type_is_refused_before_any_write(bad):
    manager, puts, _, _ = _controller()

    with pytest.raises(ValueError, match=next(iter(bad))):
        await manager.set_port_overrides(SWITCH_MAC, [{"port_idx": 2, "portconf_id": "trunk", **PIN, **bad}])
    assert puts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("link", "reason"),
    [
        ({"autoneg": False, "speed": 0}, "speed must be one of"),
        ({"autoneg": False, "speed": -5}, "speed must be one of"),
        ({"autoneg": False, "speed": 3}, "speed must be one of"),
        ({"autoneg": False}, "needs a speed"),
    ],
)
async def test_a_pin_no_link_can_run_is_refused_in_preview_and_write(link, reason):
    manager, puts, _, _ = _controller()
    entry = {"port_idx": 2, "portconf_id": "trunk", **link}

    with pytest.raises(ValueError, match=reason):
        await manager.plan_port_overrides(SWITCH_MAC, [entry])
    with pytest.raises(ValueError, match=reason):
        await manager.set_port_overrides(SWITCH_MAC, [entry])
    assert puts == []


@pytest.mark.asyncio
async def test_a_stored_link_setting_can_be_sent_back_whatever_it_says():
    manager, _, device, _ = _controller()
    odd = {"port_idx": 2, "name": "AP", "autoneg": False}
    device["port_overrides"][1] = odd

    plan = await manager.plan_port_overrides(SWITCH_MAC, [{**odd, "name": "Porch AP"}])

    assert plan["merged"][1]["name"] == "Porch AP"


@pytest.mark.asyncio
async def test_a_write_that_only_clears_a_setting_is_not_reported_as_changing_nothing():
    """The one key sent is dropped, but the setting left out of the entry is gone from the switch."""
    manager, _, device, _ = _controller(stored_from=lambda e: {k: v for k, v in e.items() if k != "bogus"})
    device["port_overrides"][1] = {"port_idx": 2, "poe_mode": "off"}

    result = await manager.set_port_overrides(SWITCH_MAC, [{"port_idx": 2, "bogus": 1}])

    assert result.success is False
    assert "bogus" in result.error
    assert "applied none of it" not in result.error
    assert result.mutation_applied is not False


def _stale_reads(manager, device: dict, count: int) -> None:
    """Answer the first ``count`` switch reads after the write with the record from before it."""
    original_request = manager._connection.request.side_effect
    state = {"before": None, "stale": 0}

    async def request(api_request):
        if api_request.method == "put":
            state["before"] = deepcopy(device)
        elif state["before"] is not None and api_request.path.startswith("/stat/device/") and state["stale"] < count:
            state["stale"] += 1
            return [deepcopy(state["before"])]
        return await original_request(api_request)

    manager._connection.request.side_effect = request


@pytest.mark.asyncio
async def test_resending_a_stored_profile_waits_until_the_keys_it_leaves_out_are_gone():
    """The sent value already matches, so only the left-out key tells the stale read from the applied one."""
    manager, puts, device, sleep = _controller()
    _stale_reads(manager, device, count=2)

    result = await manager.set_port_overrides(SWITCH_MAC, [{"port_idx": 2, "portconf_id": "trunk"}])

    assert puts[0]["port_overrides"][1] == {"port_idx": 2, "portconf_id": "trunk"}
    assert result.success is True
    assert sleep.await_count == 2
    assert result.unchanged_fields == ("port_overrides[2].portconf_id",)
    assert result.persisted_fields == ("port_overrides[2].name",)
    assert result.metadata["removed_override_keys"] == {"2": ["name"]}
    assert result.resource["port_overrides"] == [{"port_idx": 2, "portconf_id": "trunk"}]


@pytest.mark.asyncio
async def test_a_left_out_key_the_switch_still_stores_is_named():
    manager, _, _, _ = _controller(stored_from=lambda e: {**e, "name": "AP"} if e["port_idx"] == 2 else e)

    result = await manager.set_port_overrides(SWITCH_MAC, [{"port_idx": 2, "portconf_id": "trunk"}])

    assert result.success is False
    assert result.dropped_fields == ("port_overrides[2].name",)
    assert "port_overrides[2].name" in result.error
    assert "removed_override_keys" not in result.metadata


@pytest.mark.asyncio
async def test_a_read_back_with_no_switch_record_is_retried_then_left_unknown():
    """Clearing a port to only its index would otherwise read as every stored key removed."""
    manager, _, _, sleep = _controller()
    original_request = manager._connection.request.side_effect
    calls = {"put": False}

    async def empty_after_put(api_request):
        if api_request.method == "put":
            calls["put"] = True
            return {}
        if calls["put"] and api_request.path.startswith("/stat/device/"):
            return []
        return await original_request(api_request)

    manager._connection.request.side_effect = empty_after_put

    result = await manager.set_port_overrides(SWITCH_MAC, [{"port_idx": 2}])

    assert result.success is False
    assert result.mutation_applied is None
    assert "no record" in result.error
    assert "removed_override_keys" not in result.metadata
    assert sleep.await_count > 0


@pytest.mark.asyncio
async def test_resending_a_whole_stored_entry_expects_nothing_removed():
    manager, _, _, sleep = _controller()

    result = await manager.set_port_overrides(SWITCH_MAC, [deepcopy(CURRENT[1])])

    assert result.success is True
    assert sleep.await_count == 0
    assert "removed_override_keys" not in result.metadata


@pytest.mark.asyncio
async def test_a_removed_override_still_stored_is_reported():
    manager, _, _, _ = _controller(stored_from=lambda e: e)
    original_request = manager._connection.request.side_effect

    async def keep_everything(api_request):
        if api_request.method == "put":
            return {}  # rc ok, nothing stored
        return await original_request(api_request)

    manager._connection.request.side_effect = keep_everything

    result = await manager.set_port_overrides(SWITCH_MAC, [], remove_port_idxs=[2])

    assert result.success is False
    assert result.mutation_applied is False
    assert "port_overrides[2]" in result.dropped_fields


@pytest.mark.asyncio
async def test_a_read_back_that_fails_leaves_the_outcome_unknown():
    manager, _, _, _ = _controller()
    original_request = manager._connection.request.side_effect
    calls = {"put": False}

    async def fail_after_put(api_request):
        if api_request.method == "put":
            calls["put"] = True
            return {}
        if calls["put"] and api_request.path.startswith("/stat/device/"):
            raise RuntimeError("read failed")
        return await original_request(api_request)

    manager._connection.request.side_effect = fail_after_put

    result = await manager.set_port_overrides(SWITCH_MAC, [{"port_idx": 2, "name": "AP", "portconf_id": "x"}])

    assert result.success is False
    assert result.mutation_applied is None
