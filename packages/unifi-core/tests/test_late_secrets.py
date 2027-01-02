"""Logins that are read when a connection is made, on their own and with every product's connection."""

import asyncio

import pytest
from fake_controller import FAKE_PASSWORD, FAKE_USERNAME, FakeController, closed_port
from uiprotect.exceptions import NotAuthorized
from unifi_core.access.managers import connection_manager as access_module
from unifi_core.access.managers.connection_manager import AccessConnectionManager
from unifi_core.auth import UniFiAuth
from unifi_core.drive.managers.connection_manager import DriveConnectionManager
from unifi_core.exceptions import UniFiConnectionError
from unifi_core.innerspace.managers.connection_manager import InnerSpaceConnectionManager
from unifi_core.late_secrets import LateSecrets, SecretNotReadError
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.network.managers.event_manager import EventManager as NetworkEventManager
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from unifi_core.protect.managers.event_manager import EventManager as ProtectEventManager
from unifi_core.sitemanager.managers.connection_manager import SiteManagerConnectionManager

REFUSED = "UNIFI_X_PASSWORD_COMMAND: helper exited with status 1."


class Kept:
    """Where the login is kept: counts how often it is read and answers what the test says."""

    def __init__(self, asks=False, **values):
        self.values = values or {"password": FAKE_PASSWORD}
        self.reads = 0
        self.fails = False
        self.answer = asyncio.Event()
        self.answer.set()
        self.now = 1000.0
        self.late = LateSecrets(self.values, self.read, asks=asks, clock=lambda: self.now)

    async def read(self):
        self.reads += 1
        await self.answer.wait()
        if self.fails:
            raise SecretNotReadError(REFUSED)
        return dict(self.values)


async def test_nothing_to_read_reads_nothing():
    late = LateSecrets()
    await late.settle()
    late.refused("password")
    await late.settle("password")
    assert "password" not in late and late.get("password", "typed") == "typed"


async def test_callers_share_one_read_and_it_happens_once():
    kept = Kept()
    assert "password" in kept.late and kept.late.get("password") is None
    await asyncio.gather(*(kept.late.settle() for _ in range(5)))
    await kept.late.settle()
    assert kept.reads == 1 and kept.late.get("password") == FAKE_PASSWORD


async def test_the_read_goes_on_when_the_call_that_started_it_is_cancelled():
    kept = Kept()
    kept.answer.clear()
    first = asyncio.create_task(kept.late.settle())
    await asyncio.sleep(0.01)
    assert kept.late.reading
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    kept.answer.set()
    await kept.late.settle()
    assert kept.reads == 1 and not kept.late.reading


async def test_a_failed_read_is_not_repeated_by_every_call():
    kept = Kept()
    kept.fails = True
    for _ in range(3):
        with pytest.raises(SecretNotReadError, match="status 1"):
            await kept.late.settle()
    assert kept.reads == 1
    kept.now += 15
    kept.fails = False
    await kept.late.settle()
    assert kept.reads == 2


async def test_reads_that_bring_nothing_new_come_further_and_further_apart():
    kept = Kept()
    await kept.late.settle("password")
    for wait in (0, 15, 60, 240, 900, 900):
        kept.late.refused("password")
        reads = kept.reads
        if wait:
            kept.now += wait - 1
            await kept.late.settle("password")
            assert kept.reads == reads, "too early, so the value it has is used"
            kept.now += 1
        await kept.late.settle("password")
        assert kept.reads == reads + 1
    kept.values["password"] = "new-password"
    kept.now += 900
    kept.late.refused("password")
    await kept.late.settle("password")
    kept.late.refused("password")
    reads = kept.reads
    await kept.late.settle("password")
    assert kept.reads == reads + 1, "something new was read, so the pauses start over"


async def test_a_vault_that_stays_shut_is_asked_about_a_hundred_times_a_day_and_the_answer_says_when():
    kept = Kept()
    kept.fails = True
    for _ in range(24 * 60):
        with pytest.raises(SecretNotReadError) as caught:
            await kept.late.settle("password")
        kept.now += 60
    assert kept.reads < 105
    assert "The next try is in" in str(caught.value) and "restart" in str(caught.value)


async def test_only_what_was_refused_is_read_again_and_only_when_it_is_sent():
    kept = Kept(password="a", api_key="b")
    await kept.late.settle("password")
    kept.late.refused("password")
    await kept.late.settle("api_key")
    assert kept.reads == 1
    await kept.late.settle("password")
    assert kept.reads == 2


async def test_an_old_problem_does_not_slow_down_the_next_password_change():
    kept = Kept()
    await kept.late.settle("password")
    for _ in range(6):
        kept.late.refused("password")
        await kept.late.settle("password")
        kept.now += 900
    # It worked again, and a month later the password changes, in the vault a little after the console.
    kept.now += 30 * 24 * 3600
    kept.late.refused("password")
    await kept.late.settle("password")
    kept.values["password"] = "new-password"
    kept.now += 15
    kept.late.refused("password")
    await kept.late.settle("password")
    assert kept.late.get("password") == "new-password"


async def test_a_refused_api_key_does_not_hold_back_a_login_that_works():
    kept = Kept(asks=True, password="a", api_key="b")
    await kept.late.settle("password")
    kept.late.refused("api_key")
    assert kept.late.waits_for_a_call("api_key") and not kept.late.waits_for_a_call("password")


async def test_a_read_that_can_ask_a_person_waits_for_a_call():
    kept, silent = Kept(asks=True), Kept()
    assert kept.late.waits_for_a_call("password") and not silent.late.waits_for_a_call("password")
    await kept.late.settle("password")
    assert not kept.late.waits_for_a_call("password")
    kept.late.refused("password")
    assert kept.late.waits_for_a_call("password")


async def test_an_api_key_is_read_when_it_is_first_used():
    kept = Kept(api_key="late-key")
    auth = UniFiAuth(late_secrets=kept.late)
    assert auth.has_api_key and not kept.reads
    async with await auth.get_api_key_session("https://console.example"):
        assert kept.reads == 1


PRODUCTS = {
    "network": lambda port, late: ConnectionManager(
        "127.0.0.1", FAKE_USERNAME, "", port=port, retry_delay=0, late_secrets=late
    ),
    "protect": lambda port, late: ProtectConnectionManager(
        "127.0.0.1", FAKE_USERNAME, "", port=port, late_secrets=late
    ),
    "access": lambda port, late: AccessConnectionManager("127.0.0.1", FAKE_USERNAME, "", port=port, late_secrets=late),
    "innerspace": lambda port, late: InnerSpaceConnectionManager(
        "127.0.0.1", FAKE_USERNAME, "", port=port, late_secrets=late
    ),
    "drive": lambda port, late: DriveConnectionManager("127.0.0.1", FAKE_USERNAME, "", port=port, late_secrets=late),
}


@pytest.fixture(params=PRODUCTS)
def product(request, monkeypatch):
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "direct")
    return request.param


@pytest.fixture
async def console(product, tmp_path):
    one = FakeController(product if product in ("network", "protect") else "access")
    one.password = FAKE_PASSWORD
    one.port = closed_port()
    await one.start(one.port, tmp_path)
    yield one
    await one.close()


async def connect(product, manager):
    """Whether a connection was made, the way the product's first call makes one."""
    if product != "drive":
        return await manager.initialize()
    try:
        await manager.get("/proxy/drive/api/v1/services/smb/settings")
    except UniFiConnectionError:
        return False
    return True


def configured(product, manager):
    return manager.configured if product == "drive" else manager.authentication_status.session_configured


async def test_the_login_is_read_when_connecting(product, console):
    kept = Kept()
    manager = PRODUCTS[product](console.port, kept.late)
    try:
        assert configured(product, manager) and not kept.reads
        assert await connect(product, manager)
        assert (kept.reads, console.logins) == (1, 1)
    finally:
        await manager.close()


async def test_a_login_that_cannot_be_read_is_not_sent_and_says_why(product, console):
    kept = Kept()
    kept.fails = True
    manager = PRODUCTS[product](console.port, kept.late)
    try:
        assert not await connect(product, manager)
        assert REFUSED in manager.last_connection_error
        assert not console.seen, "nothing may be sent, not even an empty login"
        assert configured(product, manager)
        kept.fails = False
        kept.now += 15
        assert await connect(product, manager), "a later try reads again"
        assert manager.last_connection_error is None
    finally:
        await manager.close()


async def test_a_refused_login_is_read_again_before_it_is_sent_again(product, console):
    kept = Kept(password="old-password")
    manager = PRODUCTS[product](console.port, kept.late)
    try:
        try:
            assert not await connect(product, manager)
        except Exception as error:  # Drive raises it to the caller
            assert product == "drive" and "rejected" in str(error)
        assert (kept.reads, console.logins) == (1, 1)
        kept.values["password"] = FAKE_PASSWORD
        # The pause after a refused login is over.
        if hasattr(manager, "_login_block_until"):
            manager._login_block_until = 0.0
        else:
            manager._reconnect_block_until = 0.0
        assert await connect(product, manager)
        assert (kept.reads, console.logins) == (2, 2)
    finally:
        await manager.close()


async def test_a_call_that_waits_says_the_login_is_still_being_read(product, console):
    if product == "drive":
        pytest.skip("Drive's calls wait for the read themselves")
    kept = Kept()
    kept.answer.clear()
    manager = PRODUCTS[product](console.port, kept.late)
    connecting = asyncio.create_task(manager.initialize())
    try:
        await asyncio.sleep(0.05)
        said = {
            "network": lambda: manager.not_connected_message(),
            "protect": lambda: manager._not_connected_message(),
            "access": lambda: str(manager.unavailable_error("Doors")),
            "innerspace": lambda: str(manager._unavailable("Plans")),
        }[product]()
        assert "asks for your approval" in said
        kept.answer.set()
        assert await connecting
    finally:
        await manager.close()


@pytest.mark.parametrize("product", ["access", "innerspace"], indirect=True)
async def test_the_first_call_connects_when_nothing_connected_at_startup(product, console):
    kept = Kept()
    manager = PRODUCTS[product](console.port, kept.late)
    try:
        assert not await manager.reconnect(), "nobody asked for a connection yet"
        manager.connect_on_demand()
        assert not kept.reads
        assert await manager.reconnect() and kept.reads == 1
    finally:
        await manager.close()


@pytest.mark.parametrize("product", ["network"], indirect=True)
async def test_the_network_event_listener_reads_the_login_too(product, console):
    kept = Kept()
    manager = PRODUCTS[product](console.port, kept.late)
    try:
        assert await manager.ensure_session_connected() and kept.reads == 1
    finally:
        await manager.close()


async def test_access_reads_its_api_key_too(monkeypatch, tmp_path):
    used = []

    async def api_client(self):
        used.append(self._api_key)
        self._api_client, self._api_client_available = object(), True

    monkeypatch.setattr(access_module.AccessConnectionManager, "_try_api_client", api_client)
    kept = Kept(api_key="late-key")
    manager = AccessConnectionManager("127.0.0.1", "", "", port=closed_port(), late_secrets=kept.late)
    assert manager.has_api_key
    try:
        assert await manager.initialize() and used == ["late-key"]
    finally:
        manager._api_client = None
        await manager.close()


async def test_site_manager_reads_its_key_with_the_first_request(monkeypatch):
    kept = Kept(api_key="old-key")
    manager = SiteManagerConnectionManager(None, late_secrets=kept.late)
    sent = []

    async def send(_method, _path, _url, headers, _body):
        sent.append(headers["X-API-Key"])
        return (200, None, {"data": []}) if sent[-1] == "new-key" else (401, None, None)

    monkeypatch.setattr(manager, "_send", send)
    assert manager.configured and await manager.initialize() and not kept.reads
    with pytest.raises(Exception, match="rejected the API key"):
        await manager.get("/v1/sites")
    kept.values["api_key"] = "new-key"
    await manager.get("/v1/sites")
    await manager.get("/v1/sites")
    assert sent == ["old-key", "new-key", "new-key"] and kept.reads == 2


@pytest.fixture
async def network(monkeypatch, tmp_path):
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "direct")
    one = FakeController("network")
    one.password = FAKE_PASSWORD
    one.port = closed_port()
    await one.start(one.port, tmp_path)
    yield one
    await one.close()


async def test_nothing_is_read_during_the_pause_after_a_refused_login(network):
    kept = Kept(password="old-password")
    manager = PRODUCTS["network"](network.port, kept.late)
    try:
        assert not await manager.initialize()
        assert not await manager.initialize() and not await manager.ensure_session_connected()
        assert (kept.reads, network.logins) == (1, 1)
        # Corrected during the pause: the next login has to be the new one.
        kept.values["password"] = FAKE_PASSWORD
        manager._reconnect_block_until = 0.0
        assert await manager.initialize()
        assert (kept.reads, network.logins) == (2, 2)
    finally:
        await manager.close()


async def test_a_refused_login_does_not_read_again_for_the_api_key_that_serves_instead(network):
    kept = Kept(password="old-password", api_key="key")
    auth = UniFiAuth(late_secrets=kept.late)
    manager = ConnectionManager(
        "127.0.0.1", FAKE_USERNAME, "", port=network.port, retry_delay=0, auth=auth, late_secrets=kept.late
    )
    manager._key_inventory_enabled = True
    try:
        await manager.initialize()
        assert network.logins == 1 and kept.reads == 1
        assert "/api/self/sites" in network.seen, "the key was tried"
    finally:
        await manager.close()


async def test_a_new_api_key_is_used_on_a_session_that_is_already_open():
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    sent = []

    async def answer(request):
        sent.append(request.headers["X-API-Key"])
        return web.Response(status=200 if sent[-1] == "new-key" else 401)

    app = web.Application()
    app.router.add_get("/", answer)
    kept = Kept(api_key="old-key")
    async with TestServer(app) as server:
        async with await UniFiAuth(late_secrets=kept.late).get_api_key_session(str(server.make_url("/"))) as session:
            await session.get(server.make_url("/"))
            kept.values["api_key"] = "new-key"
            await session.get(server.make_url("/"))
            await session.get(server.make_url("/"))
    assert sent == ["old-key", "new-key", "new-key"] and kept.reads == 2


async def test_the_network_listener_leaves_a_question_to_the_next_call(network):
    kept = Kept(asks=True)
    manager = PRODUCTS["network"](network.port, kept.late)
    events = NetworkEventManager(manager)
    events._BACKOFF_INITIAL = 0.01
    try:
        await events.start_listening()
        await asyncio.sleep(0.1)
        assert not kept.reads and not network.seen
    finally:
        await events.stop_listening()
        await manager.close()


async def test_protect_reads_a_password_that_changed_while_it_was_connected(tmp_path):
    console = FakeController("protect")
    console.password = FAKE_PASSWORD
    console.port = closed_port()
    await console.start(console.port, tmp_path)
    kept = Kept()
    manager = PRODUCTS["protect"](console.port, kept.late)
    events = ProtectEventManager(manager, {})
    try:
        assert await manager.initialize()
        await events.start_listening()
        first = manager.client
        console.password = kept.values["password"] = "new-password"
        console._issued_tokens.clear()
        for _ in range(4):
            with pytest.raises(Exception):
                await first.api_request("nvr")
        assert console.logins == 2 and kept.reads == 1, "one refused login, and then the pause"
        assert not await manager.ensure_connected()
        manager._reconnect_block_until = 0.0
        manager._last_connect_attempt_at = None
        assert await manager.ensure_connected()
        assert (kept.reads, console.logins) == (2, 3)
        assert events._ws_client is manager.client is not first, "events come through the new connection"
    finally:
        await events.stop_listening()
        await manager.close()
        await console.close()


async def test_site_manager_does_not_read_with_every_call_while_its_key_is_wrong(monkeypatch):
    kept = Kept(api_key="wrong-key")
    manager = SiteManagerConnectionManager(None, late_secrets=kept.late)

    async def send(*_args):
        return 401, None, None

    monkeypatch.setattr(manager, "_send", send)
    for _ in range(6):
        with pytest.raises(Exception, match="rejected the API key"):
            await manager.get("/v1/sites")
    assert kept.reads == 2


@pytest.fixture
async def protect(tmp_path):
    one = FakeController("protect")
    one.password = FAKE_PASSWORD
    one.port = closed_port()
    await one.start(one.port, tmp_path)
    yield one
    await one.close()


async def _give_up_while_a_write_runs(console, manager):
    """A write the console has taken but not answered, on a client whose login is refused meanwhile."""
    assert await manager.initialize()
    client = manager.client
    write = asyncio.create_task(client.api_request("slow", method="patch"))
    await asyncio.wait_for(console.slow_taken.wait(), 5)
    console.password = "new-password"
    console._issued_tokens.clear()
    with pytest.raises(NotAuthorized):
        await client.api_request("nvr")
    assert manager._client is None
    return client, write


async def test_giving_up_a_protect_connection_lets_its_running_requests_finish(protect):
    manager = PRODUCTS["protect"](protect.port, Kept().late)
    try:
        client, write = await _give_up_while_a_write_runs(protect, manager)
        await asyncio.sleep(0.2)
        requests = len(protect.seen)
        with pytest.raises(NotAuthorized):
            await client.api_request("nvr")
        assert len(protect.seen) == requests, "nothing new is sent on it"
        protect.slow_answer.set()
        assert await asyncio.wait_for(write, 5) == {"ok": 1}
        await asyncio.wait_for(asyncio.gather(*manager._disposing), 5)
        assert client._session is None
    finally:
        await manager.close()


async def test_closing_does_not_wait_for_what_runs_on_a_connection_given_up(protect):
    manager = PRODUCTS["protect"](protect.port, Kept().late)
    client, write = await _give_up_while_a_write_runs(protect, manager)
    await asyncio.wait_for(manager.close(), 5)
    assert client._session is None and not manager._disposing
    with pytest.raises(Exception):
        await asyncio.wait_for(write, 5)


@pytest.mark.parametrize("product", ["network", "protect", "access", "innerspace", "drive"], indirect=True)
async def test_every_connection_says_that_its_login_was_refused(product, console):
    """The API server replaces such a connection as soon as a connection test succeeds."""
    console.password = "new-password"
    manager = PRODUCTS[product](console.port, Kept().late)
    try:
        assert not manager.reconnect_blocked
        try:
            await connect(product, manager)
        except Exception:
            pass
        assert console.logins and manager.reconnect_blocked
    finally:
        await manager.close()


async def test_an_answer_that_repeats_the_key_it_was_sent_is_cleaned_of_that_key(monkeypatch):
    kept = Kept(api_key="old-key")
    manager = SiteManagerConnectionManager(None, late_secrets=kept.late)
    sent, answer = asyncio.Event(), asyncio.Event()

    async def send(_method, path, _url, headers, _body):
        key = headers["X-API-Key"]
        if path == "/slow":
            sent.set()
            await answer.wait()
            return 400, None, {"message": f"no such thing for {key}", "traceId": key}
        return (200, None, {"data": []}) if key == "new-key" else (401, None, None)

    monkeypatch.setattr(manager, "_send", send)
    slow = asyncio.create_task(manager.get("/slow"))
    await asyncio.wait_for(sent.wait(), 5)
    with pytest.raises(Exception, match="rejected the API key"):
        await manager.get("/v1/sites")
    kept.values["api_key"] = "new-key"
    await manager.get("/v1/sites")
    answer.set()
    with pytest.raises(Exception, match="no such thing") as caught:
        await slow
    assert "old-key" not in str(caught.value)


async def test_access_keeps_a_connection_whose_api_key_works_after_a_refused_login(monkeypatch, tmp_path):
    async def api_client(self):
        self._api_client, self._api_client_available = object(), True

    monkeypatch.setattr(access_module.AccessConnectionManager, "_try_api_client", api_client)
    console = FakeController("access")
    console.password = "new-password"
    console.port = closed_port()
    await console.start(console.port, tmp_path)
    manager = PRODUCTS["access"](console.port, Kept(password=FAKE_PASSWORD, api_key="key").late)
    try:
        assert await manager.initialize() and console.logins
        manager._block_automatic_reconnect()
        assert manager.is_connected and not manager.reconnect_blocked
    finally:
        manager._api_client = None
        await manager.close()
        await console.close()
