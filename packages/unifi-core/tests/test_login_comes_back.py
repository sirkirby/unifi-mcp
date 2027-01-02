"""A login that stopped working for a moment must not stay away: sessions that end, and logins refused once."""

import asyncio
from unittest.mock import patch

import aiohttp
import pytest
from aiounifi.models.api import ApiRequest
from fake_controller import FAKE_PASSWORD, FAKE_USERNAME, FakeController, closed_port
from unifi_core.access.managers.connection_manager import AccessConnectionManager, reconnects_on_demand
from unifi_core.auth import UniFiAuth
from unifi_core.drive.managers.connection_manager import DriveConnectionManager
from unifi_core.login_cookies import LoginCookieJar
from unifi_core.network.managers import connection_manager as network_module
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from yarl import URL

CONSOLE = URL("https://127.0.0.1/")


@pytest.fixture
async def console(tmp_path, monkeypatch):
    """Starts a console for one product."""
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "direct")
    started = []

    async def start(product, **options):
        one = FakeController(product, **options)
        one.port = closed_port()
        one.checks_session = product != "network-key"
        one.product = product.removesuffix("-key")
        await one.start(one.port, tmp_path)
        started.append(one)
        return one

    yield start
    for one in started:
        await one.close()


def network(console, key=None):
    auth = UniFiAuth(api_key=key) if key else None
    return ConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port, auth=auth, retry_delay=0)


def get(path):
    return ApiRequest(method="get", path=path)


BLOCK = ApiRequest(method="post", path="/cmd/stamgr", data={"cmd": "block-sta", "mac": "02:00:00:00:00:01"})


async def until(true, seconds=6.0):
    async with asyncio.timeout(seconds):
        while not true():
            await asyncio.sleep(0.02)


async def test_the_jar_keeps_a_login_until_the_next_one():
    jar = LoginCookieJar()
    held = lambda: {name: cookie.value for name, cookie in jar.filter_cookies(CONSOLE).items()}  # noqa: E731
    jar.update_cookies_from_headers(["TOKEN=first; path=/; secure; httponly"], CONSOLE)
    gone = "TOKEN=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT; samesite=none; secure; httponly"
    jar.update_cookies_from_headers([f"{gone}; partitioned", gone], CONSOLE)
    assert held() == {"TOKEN": "first"}
    jar.update_cookies({"TOKEN": ""}, CONSOLE)
    assert held() == {"TOKEN": "first"}
    jar.update_cookies_from_headers(["TOKEN=second; path=/; secure; httponly"], CONSOLE)
    assert held() == {"TOKEN": "second"}
    ordinary = aiohttp.CookieJar(unsafe=True)
    ordinary.update_cookies_from_headers(["TOKEN=first; path=/; secure", gone], CONSOLE)
    assert "first" not in str(ordinary.filter_cookies(CONSOLE)), "an ordinary jar would do by now"


@pytest.mark.parametrize("product", ["network", "access", "drive", "protect"])
async def test_a_session_that_ends_under_several_reads_costs_one_login(console, product):
    console = await console(product)
    names = ["health", "device", "sta", "sysinfo"]
    if product == "network":
        manager = network(console)
        connect, read = manager.initialize, lambda name: manager.request(get(f"/stat/{name}"))
    elif product == "protect":
        manager = ProtectConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port)
        connect, read = manager.initialize, lambda name: manager.client.api_request(name)
    elif product == "access":
        manager = AccessConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port)
        connect, read = manager.initialize, lambda name: manager.proxy_request("GET", name)
    else:
        manager = DriveConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port)
        read = lambda name: manager.get(f"/proxy/drive/api/v1/{name}")  # noqa: E731
        connect = lambda: read("health")  # noqa: E731
    try:
        await connect()
        before = console.logins
        console.end_sessions()
        console.slow_refusals = {"sysinfo"}  # Its 401 arrives after another read has logged in again.
        await asyncio.gather(*(read(name) for name in names))
        assert console.logins == before + 1
        if product == "network":
            assert not manager.reconnect_blocked and manager.authentication_status.session_available
    finally:
        await manager.close()


@pytest.mark.parametrize("reading", [True, False], ids=["under reads", "with only the live events open"])
async def test_protect_logs_in_once_each_time_a_session_ends(console, reading):
    console = await console("protect")
    manager = ProtectConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port)

    async def events_arrive():
        while not console.event_streams:
            await asyncio.sleep(0.01)

    try:
        await manager.initialize()
        await manager.client.api_request("lights")  # The events then start in a task that has sent a request.
        manager.client.subscribe_event_json(lambda _event: None)
        manager.client._get_websocket().backoff = 0.05  # Seconds between two attempts; the SDK waits ten.
        await asyncio.wait_for(events_arrive(), 2)
        for logins in (2, 3, 4):
            console.end_sessions()
            if reading:
                console.slow_refusals = {"sensors"}
                answers = await asyncio.gather(*(manager.client.api_request(name) for name in ("lights", "sensors")))
                assert answers == [[], []]
            await asyncio.sleep(0.05)  # The console closes the old stream.
            await asyncio.wait_for(events_arrive(), 2)
            assert console.logins == logins
    finally:
        await manager.close()


async def test_network_sends_a_refused_login_again_for_a_call_that_needs_it(console):
    console = await console("network-key", login_status=403)
    manager = network(console, key="fake-key")
    try:
        assert await manager.initialize()
        assert manager.authentication_status.api_key_available and not manager.session_expected
        console.login_status = 200
        sent = console.logins
        with pytest.raises(Exception, match=r"login did not work.*tries it again in \d+s"):
            await manager.request(BLOCK)
        assert console.logins == sent, "the pause after the refusal is not over"

        manager._reconnect_block_until = 0.0
        await manager.request(get("/stat/sta"))
        assert console.logins == sent and manager.authentication_status.api_key_available, "the key is enough"
        listener = asyncio.create_task(manager.wait_until_regained())
        await asyncio.sleep(0)
        assert not listener.done()

        await manager.request(BLOCK)
        assert console.logins == sent + 1
        assert manager.authentication_status.session_available and not manager.reconnect_blocked
        await asyncio.wait_for(listener, 1)
    finally:
        await manager.close()


async def test_network_waits_longer_after_each_refusal_and_keeps_its_key(console):
    console = await console("network-key", login_status=403)
    manager = network(console, key="fake-key")
    try:
        assert await manager.initialize()
        for refusals in (2, 3):
            manager._reconnect_block_until = 0.0
            sent = console.logins
            with pytest.raises(Exception, match="configured login did not work"):
                await manager.request(BLOCK)
            assert console.logins == sent + 1 and manager._reconnect_block_count == refusals
            await manager.request(get("/stat/sta"))
            assert manager.authentication_status.api_key_available
    finally:
        await manager.close()


async def test_network_pauses_too_when_the_try_after_a_refusal_gets_no_answer(console):
    console = await console("network-key", login_status=403)
    manager = network(console, key="fake-key")
    try:
        assert await manager.initialize()
        console.login_status = 503
        manager._reconnect_block_until = 0.0
        sent = console.logins
        for _ in range(3):
            with pytest.raises(Exception, match="configured login did not work"):
                await manager.request(BLOCK)
        assert console.logins == sent + 1 and manager._reconnect_block_count == 1
    finally:
        await manager.close()


async def test_network_logs_in_for_session_only_reads_too(console):
    console = await console("network-key", login_status=403)
    manager = network(console, key="fake-key")
    try:
        assert await manager.initialize()
        console.login_status = 200
        assert not await manager.ensure_session_connected()
        manager._reconnect_block_until = 0.0
        assert await manager.ensure_session_connected()
    finally:
        await manager.close()


async def test_network_gets_a_login_back_that_was_not_answered_at_the_start(console, monkeypatch):
    monkeypatch.setattr(network_module, "_RECONNECT_MIN_INTERVAL_SECONDS", 0.1)
    console = await console("network-key", login_status=503)
    manager = network(console, key="fake-key")
    try:
        assert await manager.initialize()
        assert manager.authentication_status.api_key_available and manager.session_expected
        console.login_status = 200
        await asyncio.wait_for(manager.wait_until_regained(), 6)
        assert manager.authentication_status.session_available
    finally:
        await manager.close()


@reconnects_on_demand
class Doors:
    def __init__(self, cm):
        self._cm = cm

    async def groups(self):
        return (await self._cm.proxy_request("GET", "door_groups"))["msg"]

    async def names(self):
        assert self._cm.has_api_client
        return ["Front door"]


async def test_access_sends_a_refused_login_again_for_a_call(console):
    async def connected(self):
        self._api_client, self._api_client_available = object(), True

    console = await console("access", login_status=401)
    manager = AccessConnectionManager("127.0.0.1", FAKE_USERNAME, FAKE_PASSWORD, port=console.port, api_key="fake-key")
    doors = Doors(manager)
    try:
        with patch.object(AccessConnectionManager, "_try_api_client", connected):
            assert await manager.initialize() and not manager.has_proxy and not manager.session_expected
        sent = console.logins
        for count in (1, 2):
            with pytest.raises(Exception, match="rejected the configured username"):
                await doors.groups()
            assert console.logins == sent, "the pause after the refusal is not over"
            assert manager._login_failures == count
            manager._login_again_at = 0.0
            assert await doors.names() and console.logins == sent, "the key is enough"
            with pytest.raises(Exception, match="rejected the configured username"):
                await asyncio.gather(doors.groups(), doors.groups())
            sent += 1
            assert console.logins == sent

        console.login_status = 200
        manager._login_again_at = 0.0
        assert await doors.groups() == "success"
        assert manager.has_proxy and manager.last_connection_error is None and not manager.login_due
    finally:
        manager._api_client = None
        await manager.close()
