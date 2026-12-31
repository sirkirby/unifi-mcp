"""Logins that are read when a connection is made, on their own and with every product's connection."""

import asyncio

import pytest
from fake_controller import FAKE_PASSWORD, FAKE_USERNAME, FakeController, closed_port
from unifi_core.access.managers import connection_manager as access_module
from unifi_core.access.managers.connection_manager import AccessConnectionManager
from unifi_core.auth import UniFiAuth
from unifi_core.drive.managers.connection_manager import DriveConnectionManager
from unifi_core.exceptions import UniFiConnectionError
from unifi_core.innerspace.managers.connection_manager import InnerSpaceConnectionManager
from unifi_core.late_secrets import LateSecrets, SecretNotReadError
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from unifi_core.sitemanager.managers.connection_manager import SiteManagerConnectionManager

REFUSED = "UNIFI_X_PASSWORD_COMMAND: helper exited with status 1."


class Kept:
    """Where the login is kept: counts how often it is read and answers what the test says."""

    def __init__(self, **values):
        self.values = values or {"password": FAKE_PASSWORD}
        self.reads = 0
        self.fails = False
        self.answer = asyncio.Event()
        self.answer.set()
        self.now = 1000.0
        self.late = LateSecrets(self.values, self.read, clock=lambda: self.now)

    async def read(self):
        self.reads += 1
        await self.answer.wait()
        if self.fails:
            raise SecretNotReadError(REFUSED)
        return dict(self.values)


async def test_nothing_to_read_reads_nothing():
    late = LateSecrets()
    await late.settle()
    late.read_again()
    await late.settle()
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
