"""The InnerSpace connection manager confirms the console's identity before it sends credentials."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, patch

import pytest
from unifi_core.innerspace.managers.connection_manager import (
    INTEGRATION_PREFIX,
    InnerSpaceConnectionManager,
    InnerSpaceUnavailableError,
)
from unifi_core.targeting import (
    ConsoleIdentity,
    ConsoleIdentityMismatch,
    ConsoleIdentityUnreachable,
)
from unifi_core.targeting import identity as identity_module

from tests.innerspace.conftest import HOST, LOGOUT, PASSWORD, USERNAME

RECORDED = ConsoleIdentity(kind="mac", value="02:00:00:00:00:51")
VERIFY = "unifi_core.targeting.identity.verify_console_identity"
MISMATCH = ConsoleIdentityMismatch("Console 'console' now answers as a different console.")
STALL = ConsoleIdentityUnreachable("The console did not answer in time to read its identity.")
FLOOR_PLANS = f"{INTEGRATION_PREFIX}/floor_plans"
OP = "List floor plans"


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch):
    monkeypatch.setattr(identity_module, "IDENTITY_RETRY_DELAY_SECONDS", 0)


@pytest.fixture
async def make_manager(console):
    managers = []

    def _make(**kwargs) -> InnerSpaceConnectionManager:
        kwargs.setdefault("console_identity", RECORDED)
        manager = InnerSpaceConnectionManager(HOST, USERNAME, PASSWORD, base_url=console.base_url, **kwargs)
        managers.append(manager)
        return manager

    yield _make
    for manager in managers:
        await manager.close()


async def test_no_recorded_identity_makes_no_probe(make_manager, console):
    manager = make_manager(console_identity=None)
    with patch(VERIFY, new=AsyncMock()) as verify:
        assert await manager.initialize() is True
    verify.assert_not_called()
    assert console.logins == 1


async def test_a_mismatch_refuses_the_login_and_sends_nothing(make_manager, console, caplog):
    caplog.set_level(logging.DEBUG)
    manager = make_manager()
    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        assert await manager.initialize() is False
    assert console.requests == []
    assert manager.last_connection_error == "The console now answers as a different console."
    assert not manager.reconnect_blocked  # no login was refused
    assert "[innerspace] Not logging in: The console now answers" in caplog.text
    assert HOST not in caplog.text


async def test_an_unreachable_console_is_asked_again_then_refused(make_manager, console):
    manager = make_manager()
    with patch(VERIFY, new=AsyncMock(side_effect=STALL)) as verify:
        assert await manager.initialize() is False
    assert verify.await_count == identity_module.IDENTITY_ATTEMPTS
    assert console.logins == 0
    assert manager.last_connection_error == str(STALL)


async def test_a_matching_console_logs_in(make_manager, console):
    manager = make_manager()
    with patch(VERIFY, new=AsyncMock(return_value=None)) as verify:
        assert await manager.initialize() is True
    verify.assert_awaited_once()
    assert console.logins == 1


async def test_a_relogin_confirms_the_console_first(make_manager, console):
    manager = make_manager()
    with patch(VERIFY, new=AsyncMock(return_value=None)):
        assert await manager.initialize() is True
    console.expire_session(401)

    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        with pytest.raises(InnerSpaceUnavailableError) as raised:
            await manager.request("GET", FLOOR_PLANS, operation=OP)
    assert console.logins == 1  # only the first, confirmed login
    assert console.calls("POST", LOGOUT) == []  # the old session cookie went nowhere either
    assert "different console" in str(raised.value)
    assert HOST not in str(raised.value)
    assert not manager.is_connected


async def test_logs_name_the_console_and_never_its_address(make_manager, caplog):
    caplog.set_level(logging.DEBUG)
    manager = make_manager(console_name="main")
    with patch(VERIFY, new=AsyncMock(return_value=None)):
        assert await manager.initialize() is True
    assert "Logged in to console 'main'" in caplog.text
    refused = make_manager(console_name="main")
    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        await refused.initialize()
    assert "[innerspace] Not logging in to console 'main'" in caplog.text
    assert HOST not in caplog.text
