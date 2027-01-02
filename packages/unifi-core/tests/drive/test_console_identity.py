"""The Drive connection manager confirms the console's identity before it sends credentials."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, patch

import pytest
from unifi_core.drive.managers.connection_manager import DriveConnectionManager
from unifi_core.exceptions import UniFiConnectionError
from unifi_core.targeting import (
    ConsoleIdentity,
    ConsoleIdentityMismatch,
    ConsoleIdentityUnreachable,
)
from unifi_core.targeting import identity as identity_module

from tests.drive.conftest import HOST, PASSWORD, USERNAME

RECORDED = ConsoleIdentity(kind="mac", value="02:00:00:00:00:61")
VERIFY = "unifi_core.targeting.identity.verify_console_identity"
MISMATCH = ConsoleIdentityMismatch("Console 'console' now answers as a different console.")
STALL = ConsoleIdentityUnreachable("The console did not answer in time to read its identity.")
SYSTEM = "/api/system"
LOGIN = "/api/auth/login"


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch):
    monkeypatch.setattr(identity_module, "IDENTITY_RETRY_DELAY_SECONDS", 0)


@pytest.fixture
async def make_manager(console):
    managers = []

    def _make(**kwargs) -> DriveConnectionManager:
        kwargs.setdefault("console_identity", RECORDED)
        manager = DriveConnectionManager(HOST, USERNAME, PASSWORD, base_url=console.base_url, **kwargs)
        managers.append(manager)
        return manager

    yield _make
    for manager in managers:
        await manager.close()


async def test_no_recorded_identity_makes_no_probe(make_manager, console):
    console.reply("GET", SYSTEM, {"name": "unas"})
    manager = make_manager(console_identity=None)
    with patch(VERIFY, new=AsyncMock()) as verify:
        assert await manager.get(SYSTEM) == {"name": "unas"}
    verify.assert_not_called()
    assert len(console.calls("POST", LOGIN)) == 1


async def test_a_mismatch_refuses_the_login_and_sends_nothing(make_manager, console, caplog):
    caplog.set_level(logging.DEBUG)
    manager = make_manager()
    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        with pytest.raises(UniFiConnectionError) as raised:
            await manager.get(SYSTEM)
    assert console.requests == []
    assert str(raised.value) == "The console now answers as a different console."
    assert manager.last_connection_error == str(raised.value)
    assert not manager.reconnect_blocked  # no login was refused, so logins are not paused
    assert "[drive] Not logging in: The console now answers" in caplog.text
    assert HOST not in caplog.text


async def test_an_unreachable_console_is_asked_again_then_refused(make_manager, console):
    manager = make_manager()
    with patch(VERIFY, new=AsyncMock(side_effect=STALL)) as verify:
        with pytest.raises(UniFiConnectionError):
            await manager.get(SYSTEM)
    assert verify.await_count == identity_module.IDENTITY_ATTEMPTS
    assert console.requests == []
    assert manager.last_connection_error == str(STALL)


async def test_a_console_that_stalls_once_logs_in(make_manager, console):
    console.reply("GET", SYSTEM, {"name": "unas"})
    manager = make_manager()
    with patch(VERIFY, new=AsyncMock(side_effect=[STALL, None])):
        assert await manager.get(SYSTEM) == {"name": "unas"}
    assert len(console.calls("POST", LOGIN)) == 1


async def test_a_relogin_confirms_the_console_first(make_manager, console):
    console.reply("GET", SYSTEM, {"name": "unas"})
    console.reply("GET", SYSTEM, status=401)
    manager = make_manager()
    with patch(VERIFY, new=AsyncMock(return_value=None)):
        assert await manager.get(SYSTEM) == {"name": "unas"}

    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        with pytest.raises(UniFiConnectionError) as raised:
            await manager.get(SYSTEM)
    assert len(console.calls("POST", LOGIN)) == 1  # only the first, confirmed login
    assert "different console" in str(raised.value)
    assert not manager.is_connected


async def test_logs_name_the_console_and_never_its_address(make_manager, console, caplog):
    caplog.set_level(logging.DEBUG)
    console.reply("GET", SYSTEM, {"name": "unas"})
    manager = make_manager(console_name="unas")
    with patch(VERIFY, new=AsyncMock(return_value=None)):
        await manager.get(SYSTEM)
    assert "Logged in to UniFi Drive on console 'unas'." in caplog.text
    refused = make_manager(console_name="unas")
    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        with pytest.raises(UniFiConnectionError):
            await refused.get(SYSTEM)
    assert "[drive] Not logging in to console 'unas'" in caplog.text
    assert HOST not in caplog.text
