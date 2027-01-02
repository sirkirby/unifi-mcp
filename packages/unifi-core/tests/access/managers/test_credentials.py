"""Who has a card or a wallet pass, on a console that keeps both in pages."""

import access_credentials as office
import pytest
from fake_controller import FAKE_PASSWORD, FAKE_USERNAME, FakeController, closed_port
from unifi_core.access.managers.connection_manager import AccessConnectionManager
from unifi_core.access.managers.credential_manager import CredentialManager
from unifi_core.exceptions import UniFiConnectionError, UniFiNotFoundError, UniFiOperationError

CARDS = [office.card(1, office.ALEX, "Alex"), office.card(2, office.SAM, "Sam"), office.card(3)]
PASSES = [office.wallet_pass(1, office.ALEX, "Alex"), office.wallet_pass(2)]


@pytest.fixture
async def credentials(tmp_path):
    """A credential manager connected to a console with the given cards and passes."""
    opened = []

    async def connect(cards=CARDS, passes=PASSES):
        server, store = FakeController("access"), office.AccessCredentials(cards, passes)
        server.access_reply = store.reply
        port = closed_port()
        await server.start(port, tmp_path)
        connection = AccessConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=port)
        await connection.initialize()
        opened.append((connection, server))
        return store, CredentialManager(connection)

    yield connect
    for connection, server in opened:
        await connection.close()
        await server.close()


async def test_every_card_and_pass_is_listed_with_who_has_it(credentials):
    _, manager = await credentials()
    listed = await manager.list_credentials()
    assert [(one["type"], one["display_id"], one["user_id"], one["user_name"], one["status"]) for one in listed] == [
        ("nfc", "000001", office.ALEX, "Alex", "assigned"),
        ("nfc", "000002", office.SAM, "Sam", "assigned"),
        ("nfc", "000003", None, None, "pending"),
        ("mobile", "0000-0000-0000-0001", office.ALEX, "Alex", "ACTIVE"),
        ("mobile", "0000-0000-0000-0002", None, None, "INACTIVE"),
    ]
    assert [one["last_used"] for one in listed] == ["2025-12-31T16:53:20Z"] * 2 + [None, "2027-01-01T08:00:00Z", None]
    assert [one["expiry"] for one in listed] == [None] * 3 + ["2027-06-01T00:00:00Z", None]


@pytest.mark.parametrize("count", [0, 99, 100, 101, 250])
async def test_a_list_of_several_pages_is_complete(credentials, count):
    _, manager = await credentials(
        [office.card(n) for n in range(count)], [office.wallet_pass(n) for n in range(count)]
    )
    listed = await manager.list_credentials()
    assert len({one["id"] for one in listed}) == len(listed) == 2 * count


@pytest.mark.parametrize("missing", ["nfcs/by_page", "wallet_nfc"])
async def test_an_address_the_console_does_not_have_is_an_error_and_not_an_empty_list(credentials, missing):
    store, manager = await credentials()
    del store.lists[missing]
    with pytest.raises(UniFiConnectionError, match=missing):
        await manager.list_credentials()


@pytest.mark.parametrize("answer", [None, {}, [office.card(1)]], ids=["nothing", "no list", "no total"])
async def test_an_answer_that_is_not_the_list_is_an_error(credentials, answer):
    store, manager = await credentials()
    store.lists["nfcs/by_page"] = answer
    with pytest.raises(UniFiOperationError, match="did not answer nfcs/by_page with a list"):
        await manager.list_credentials()


async def test_nothing_is_read_or_refused_as_a_change_without_a_login():
    manager = CredentialManager(AccessConnectionManager("192.0.2.1", "", ""))
    for read in (manager.list_credentials(), manager.get_credential("card-1")):
        with pytest.raises(UniFiConnectionError, match="No proxy session"):
            await read


@pytest.mark.parametrize("step", ["create_credential", "apply_create_credential"])
@pytest.mark.parametrize(
    "arguments, said",
    [(("", {"user_id": "u"}), "credential_type is required"), (("nfc", {}), "credential data must not be empty")],
)
async def test_an_incomplete_request_names_what_is_missing(credentials, step, arguments, said):
    _, manager = await credentials()
    with pytest.raises(ValueError, match=said):
        await getattr(manager, step)(*arguments)


async def test_one_credential_is_found_by_the_id_from_the_list(credentials):
    _, manager = await credentials()
    everything = await manager.list_credentials()
    assert len(everything) == len(CARDS) + len(PASSES)
    for listed in everything:
        assert await manager.get_credential(listed["id"]) == listed
    with pytest.raises(UniFiNotFoundError):
        await manager.get_credential("gone")


async def test_an_id_does_not_give_away_the_token_or_the_chip_number(credentials):
    _, manager = await credentials()
    shown = str([{**one, "token": None} for one in await manager.list_credentials()])
    secrets = [*(card[key] for card in CARDS for key in ("token", "nfc_id")), "pass-secret"]
    assert not any(secret in shown for secret in secrets)
