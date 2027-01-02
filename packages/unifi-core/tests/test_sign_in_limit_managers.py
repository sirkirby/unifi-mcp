"""Each product's connection against a console that takes only so many sign-ins at a time.

The console's minute and ours are both shortened, so the waits are real and the tests stay quick.
"""

import asyncio
import time
from unittest.mock import AsyncMock, patch

import pytest
from fake_controller import FAKE_PASSWORD, FAKE_USERNAME, FakeController, closed_port
from uiprotect import ProtectApiClient
from uiprotect.exceptions import NvrError
from unifi_core import sign_ins
from unifi_core.access.managers import connection_manager as access_module
from unifi_core.access.managers.connection_manager import AccessConnectionManager
from unifi_core.auth import UniFiAuth
from unifi_core.drive.managers.connection_manager import DriveConnectionManager
from unifi_core.exceptions import UniFiConnectionError, UniFiRateLimitError
from unifi_core.innerspace.managers.connection_manager import InnerSpaceConnectionManager
from unifi_core.network.managers import connection_manager as network_module
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.protect.errors import safe_protect_error
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager

LIMIT = "takes only 5 sign-ins a minute"


@pytest.fixture(autouse=True)
def _short_minute(monkeypatch):
    monkeypatch.setattr(sign_ins, "WINDOW_SECONDS", 1.2)
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "direct")


@pytest.fixture
async def console(tmp_path):
    """Starts a console for one product that takes no login right now; somebody else used them."""
    started = []

    async def start(product):
        one = FakeController(product)
        one.port = closed_port()
        one.window, one.logins_a_window = 1.0, 1
        await one.start(one.port, tmp_path)
        started.append(one)
        one.taken.append(time.monotonic())
        return one

    yield start
    for one in started:
        await one.close()


async def until(true, seconds=6.0):
    async with asyncio.timeout(seconds):
        while not true():
            await asyncio.sleep(0.02)


def network(console, key=None):
    auth = UniFiAuth(api_key=key) if key else None
    return ConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port, auth=auth, retry_delay=0)


async def test_network_waits_and_logs_in(console):
    console = await console("network")
    manager = network(console)
    try:
        assert await manager.initialize()
        assert (console.refused_as_full, len(console.taken)) == (1, 1)
        assert not manager.reconnect_blocked and manager.last_connection_error is None
    finally:
        await manager.close()


async def test_network_works_with_its_key_and_gets_the_login_back(console):
    console = await console("network")
    manager = network(console, key="fake-key")
    try:
        assert await manager.initialize()
        status = manager.authentication_status
        assert status.api_key_available and not status.session_available and manager.session_expected
        with pytest.raises(Exception, match=LIMIT) as raised:
            await manager.controller.connectivity.config.session.post(f"{manager.url_base}/api/s/default/cmd/devmgr")
        assert "Configure UNIFI" not in str(raised.value)

        await asyncio.wait_for(manager.wait_until_regained(), 6)
        status = manager.authentication_status
        assert status.session_available and not status.api_key_available
        await until(lambda: not manager.session_expected)
        assert manager.last_connection_error is None
        async with manager._aiohttp_session.post(f"{manager.url_base}/api/s/default/cmd/devmgr") as answer:
            assert answer.status == 200
    finally:
        await manager.close()


async def test_network_keeps_its_key_when_the_login_turns_out_to_be_wrong(console):
    console = await console("network")
    manager = network(console, key="fake-key")
    try:
        assert await manager.initialize()
        console.login_status = 401
        await until(lambda: not manager.session_expected)
        assert manager.authentication_status.api_key_available
        sent = console.logins
        with pytest.raises(Exception, match="configured login did not work") as raised:
            await manager.controller.connectivity.config.session.post(f"{manager.url_base}/api/s/default/cmd/devmgr")
        assert LIMIT not in str(raised.value) and "LoginRequired" in str(raised.value)
        assert manager.last_connection_error is None
        await asyncio.sleep(1.5)
        assert console.logins == sent, "a refused login must not be sent again in the background"
    finally:
        await manager.close()


async def test_a_call_during_the_wait_says_what_it_waits_for(console):
    console = await console("network")
    manager = network(console)
    manager._attempt.wait_seconds = 0.1
    connecting = asyncio.create_task(manager.initialize())
    try:
        await until(lambda: console.refused_as_full)
        await asyncio.sleep(0.05)
        assert LIMIT in manager.not_connected_message()
        assert await connecting
    finally:
        await manager.close()


async def test_protect_waits_and_logs_in(console):
    console = await console("protect")
    manager = ProtectConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port)
    try:
        assert await manager.initialize()
        assert (console.refused_as_full, len(console.taken)) == (1, 1)
        assert not manager.reconnect_cooldown_active
    finally:
        await manager.close()


async def test_protect_says_what_it_waits_for_and_is_not_paused(console, monkeypatch):
    monkeypatch.setattr(sign_ins, "WHILE_CONNECTING", 0.0)
    console = await console("protect")
    manager = ProtectConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port)
    try:
        assert not await manager.initialize()
        assert LIMIT in manager.last_connection_error and "rejected" not in manager.last_connection_error
        assert not manager.reconnect_cooldown_active
    finally:
        await manager.close()


async def test_network_waits_for_its_login_when_the_key_does_not_work(console):
    console = await console("network")
    manager = network(console, key="fake-key")
    try:
        with patch.object(manager, "_initialize_key", AsyncMock(return_value=False)):
            assert await manager.initialize()
        assert manager.authentication_status.session_available
    finally:
        await manager.close()


async def test_network_keeps_serving_with_its_key_when_a_login_hangs(console, monkeypatch):
    monkeypatch.setattr(network_module, "_REGAIN_TIMEOUT_SECONDS", 0.3)
    console = await console("network")
    manager = network(console, key="fake-key")
    try:
        assert await manager.initialize()
        served_by = manager.controller
        console.release.clear()
        console.login_started.clear()
        await asyncio.wait_for(console.login_started.wait(), 6)
        assert await manager.ensure_connected(), "a call during the try waits for it and then uses the key"
        assert manager.controller is served_by and manager.authentication_status.api_key_available
        assert manager.last_connection_error is None and manager.session_expected
    finally:
        await manager.close()


async def test_a_network_call_that_needs_the_login_does_not_wait_long(console, monkeypatch):
    monkeypatch.setattr(sign_ins, "DURING_A_CALL", 0.1)
    console = await console("network")
    manager = network(console)
    try:
        async with asyncio.timeout(1):
            assert not await manager.ensure_session_connected()
        assert LIMIT in manager.last_connection_error
    finally:
        await manager.close()


async def test_protect_calls_whose_session_ended_together_log_in_once(console):
    console = await console("protect")
    console.taken.clear()
    console.logins_a_window = None
    manager = ProtectConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port)
    try:
        assert await manager.initialize()
        before = console.logins
        sign_ins._sign_ins.full(sign_ins._named("127.0.0.1", console.port))
        await asyncio.gather(*(manager.client.authenticate() for _ in range(5)))
        assert console.logins == before + 1
    finally:
        await manager.close()


async def test_protect_does_not_log_in_again_and_again_when_its_reads_are_limited(console):
    console = await console("protect")
    console.taken.clear()
    console.logins_a_window = None
    manager = ProtectConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port)
    limited = NvrError("Request failed: /proxy/protect/api/bootstrap - Status: 429 - Reason: Too Many Requests")
    try:
        with patch.object(ProtectApiClient, "get_bootstrap", AsyncMock(side_effect=limited)):
            assert not await manager.initialize()
        assert console.logins <= 1 and manager.reconnect_cooldown_active
    finally:
        await manager.close()


async def test_protect_reports_a_full_console_as_a_rate_limit(console, monkeypatch):
    monkeypatch.setattr(sign_ins, "WHILE_CONNECTING", 0.0)
    console = await console("protect")
    manager = ProtectConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port)
    try:
        assert not await manager.initialize()
        attempt = manager.support_status()["last_attempt"]
        assert (attempt["error_category"], attempt["http_status"]) == ("rate_limited", 429)
        shown = safe_protect_error("Protect events read", sign_ins.SignInLimitReached(40))
        assert isinstance(shown, UniFiRateLimitError) and shown.status == 429 and "40 seconds" in str(shown)
    finally:
        await manager.close()


async def test_a_connection_that_closes_while_it_waits_sends_no_login(console):
    console = await console("access")
    console.logins_a_window = None
    drive = DriveConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port)
    sign_ins._sign_ins.full(sign_ins._named("127.0.0.1", console.port))
    waiting = asyncio.create_task(drive.get("/proxy/drive/api/v1/services/smb/settings"))
    await asyncio.sleep(0.1)
    await drive.close()
    with pytest.raises(UniFiConnectionError, match="closed"):
        await waiting
    assert console.logins == 0
    await drive.close()


def access(console, key=None):
    return AccessConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port, api_key=key)


async def test_access_waits_and_logs_in(console):
    console = await console("access")
    manager = access(console)
    try:
        assert await manager.initialize()
        assert (console.refused_as_full, len(console.taken)) == (1, 1) and manager.has_proxy
    finally:
        await manager.close()


@pytest.fixture
def key_works():
    async def connected(self):
        self._api_client, self._api_client_available = object(), True

    with patch.object(AccessConnectionManager, "_try_api_client", connected):
        yield


async def test_access_works_with_its_key_and_gets_the_login_back(console, key_works):
    console = await console("access")
    manager = access(console, key="fake-key")
    try:
        assert await manager.initialize() and not manager.has_proxy
        assert manager.session_expected
        assert LIMIT in str(manager.unavailable_error("No auth path available for list_door_groups"))
        await until(lambda: manager.has_proxy)
        assert (await manager.proxy_request("GET", "door_groups"))["msg"] == "success"
        await until(lambda: not manager.session_expected)
    finally:
        manager._api_client = None
        await manager.close()


async def test_access_does_not_repeat_a_wrong_login_beside_its_key(console, key_works):
    console = await console("access")
    manager = access(console, key="fake-key")
    try:
        assert await manager.initialize()
        console.login_status = 401
        await until(lambda: not manager.session_expected)
        sent = console.logins
        assert "rejected the configured username" in str(manager.unavailable_error("No auth path"))
        await asyncio.sleep(1.5)
        assert console.logins == sent
    finally:
        manager._api_client = None
        await manager.close()


async def test_access_session_that_expires_on_a_full_console_is_logged_in_again(console, key_works, monkeypatch):
    monkeypatch.setattr(sign_ins, "DURING_A_CALL", 0.0)
    console = await console("access")
    console.taken.clear()
    manager = access(console, key="fake-key")
    try:
        assert await manager.initialize() and manager.has_proxy
        assert not manager._is_rejected_login(UniFiRateLimitError("429"))
        await manager._drop_limited_proxy_session(sign_ins.SignInLimitReached(1))
        assert manager.is_connected and not manager.has_proxy and manager.session_expected
        monkeypatch.setattr(access_module, "_RECONNECT_MIN_INTERVAL_SECONDS", 0.1)
        with pytest.raises(UniFiConnectionError):
            await manager.proxy_request("GET", "door_groups")
    finally:
        manager._api_client = None
        await manager.close()


@pytest.mark.parametrize("product", ["network", "protect", "access", "drive", "innerspace"])
async def test_a_console_that_is_switched_off_is_never_called_full(tmp_path, monkeypatch, product):
    monkeypatch.setattr(sign_ins, "WINDOW_SECONDS", 60)
    sign_ins.share_turns(tmp_path / "sign-ins.db")
    login = ("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD)
    port = closed_port()
    manager = {
        "network": lambda: ConnectionManager(*login, port=port, retry_delay=0),
        "protect": lambda: ProtectConnectionManager(*login, port=port),
        "access": lambda: AccessConnectionManager(*login, port=port),
        "drive": lambda: DriveConnectionManager(*login, port=port),
        "innerspace": lambda: InnerSpaceConnectionManager(*login, port=port),
    }[product]()
    # Not the pauses between its tries.
    pause = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _seconds: pause(0))
    connect = manager.initialize if product != "drive" else lambda: manager.get("/proxy/drive/api/v1/any")
    try:
        for _ in range(3):
            try:
                assert not await connect()
            except UniFiConnectionError as error:
                assert LIMIT not in str(error)
        assert LIMIT not in str(getattr(manager, "last_connection_error", None))
        assert sign_ins.seconds_until_free("127.0.0.1", port) == 0
        assert not sign_ins._sign_ins._db.execute("SELECT * FROM sign_ins").fetchall()
    finally:
        await manager.close()
