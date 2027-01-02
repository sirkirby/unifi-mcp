"""The credential list as an MCP client gets it, from a console with real card and pass records."""

import asyncio

import access_credentials as office
import pytest
from fake_controller import FakeController, closed_port, run_stdio_server, tool_payload

from unifi_core.access.models.credentials import from_card as credential_from_card
from unifi_core.redaction import REDACTED

ALEXS = office.card(1, office.ALEX, "Alex")


async def ask(tmp_path, tool, arguments, via="access_read", settings=None):
    console = FakeController("access")
    store = office.AccessCredentials([ALEXS, office.card(2)], [office.wallet_pass(1)])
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
            settings=settings,
        )
    finally:
        await console.close()
    assert store.changes == []
    return tool_payload(run["call"])


async def test_the_list_says_who_has_a_card_and_hides_its_token(tmp_path):
    answer = await ask(tmp_path, "access_list_credentials", {})
    assert answer["data"]["count"] == 3, answer
    first = answer["data"]["credentials"][0]
    assert (first["user_name"], first["display_id"], first["token"]) == ("Alex", "000001", REDACTED)
    assert ALEXS["token"] not in str(answer)
    assert "PINs" in answer["data"]["not_included"]


async def test_one_card_is_shown_without_its_token(tmp_path):
    answer = await ask(tmp_path, "access_get_credential", {"credential_id": credential_from_card(ALEXS).id})
    assert answer["success"] is True and "Alex" in str(answer), answer
    assert ALEXS["token"] not in str(answer)


@pytest.mark.parametrize("confirm", [False, True], ids=["preview", "confirmed"])
@pytest.mark.parametrize(
    "tool, arguments, said",
    [
        ("access_revoke_credential", {"credential_id": "card-1"}, "Nothing was changed"),
        (
            "access_create_credential",
            {"credential_type": "pin", "credential_data": {"user_id": office.ALEX, "pin_code": "4711"}},
            "Nothing was changed",
        ),
    ],
)
async def test_nobody_is_told_that_a_credential_was_added_or_taken_away(tmp_path, tool, arguments, said, confirm):
    answer = await ask(tmp_path, tool, {**arguments, "confirm": confirm}, via="access_disrupt")
    assert answer["success"] is False and said in answer["error"] and "in UniFi Access" in answer["error"], answer
    assert "will be removed" in answer["deprecated"]


@pytest.mark.parametrize(
    "settings",
    [
        {"UNIFI_POLICY_ACCESS_CREATE": "false"},
        {"UNIFI_ACCESS_READ_ONLY": "true"},
        {"UNIFI_MAX_EFFECT": "change"},
        {"UNIFI_ACCESS_REQUIRE_PREVIEW_TOKEN": "true"},
    ],
    ids=["permission off", "read-only", "over the limit", "no preview token"],
)
async def test_a_refused_call_still_says_that_the_tool_is_on_its_way_out(tmp_path, settings):
    """Otherwise the answer only asks for a permission that changes nothing."""
    request = {
        "credential_type": "pin",
        "credential_data": {"user_id": office.ALEX, "pin_code": "4711"},
        "confirm": True,
    }
    answer = await ask(tmp_path, "access_create_credential", request, via="access_disrupt", settings=settings)
    assert answer["success"] is False and "Nothing was changed" not in answer["error"], answer
    assert "in UniFi Access" in answer["deprecated"], answer
