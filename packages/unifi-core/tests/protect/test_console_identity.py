"""The Protect connection manager confirms the console's identity before it sends credentials."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from unifi_core.exceptions import UniFiConnectionError
from unifi_core.protect.managers import connection_manager as module
from unifi_core.targeting import (
    ConsoleIdentity,
    ConsoleIdentityMismatch,
    ConsoleIdentityUnreachable,
)

HOST = "192.0.2.31"
RECORDED = ConsoleIdentity(kind="mac", value="02:00:00:00:00:31")
VERIFY = "unifi_core.targeting.identity.verify_console_identity"
MISMATCH = ConsoleIdentityMismatch("Console 'console' now answers as a different console.")
STALL = ConsoleIdentityUnreachable("The console did not answer in time to read its identity.")


def _client() -> MagicMock:
    client = MagicMock()
    client.update = AsyncMock()
    client.authenticate = AsyncMock()
    client.async_disconnect_ws = AsyncMock()
    client.close_session = AsyncMock()
    return client


async def _single_attempt(operation, policy=None):
    return await operation()


@pytest.fixture
def make_manager(monkeypatch):
    managers = []

    def _make(client=None, **kwargs):
        factory = MagicMock(return_value=client or _client())
        monkeypatch.setattr(module, "ProtectApiClient", factory)
        monkeypatch.setattr(module, "retry_with_backoff", _single_attempt)
        monkeypatch.setattr(module, "_STARTUP_IDENTITY_RETRY_DELAY_SECONDS", 0)
        kwargs.setdefault("console_identity", RECORDED)
        manager = module.ProtectConnectionManager(
            HOST, "user", "secret-password", bootstrap_refresh_seconds=0, **kwargs
        )
        managers.append(manager)
        return manager, factory

    yield _make


async def test_no_recorded_identity_makes_no_probe(make_manager):
    manager, factory = make_manager(console_identity=None)
    with patch(VERIFY, new=AsyncMock()) as verify:
        assert await manager.initialize() is True
    verify.assert_not_called()
    factory.assert_called_once()


async def test_a_mismatch_refuses_the_login_and_sends_nothing(make_manager, caplog):
    caplog.set_level(logging.DEBUG)
    manager, factory = make_manager()
    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        assert await manager.initialize() is False
    factory.assert_not_called()  # no client, so no login and no bootstrap request
    assert manager.last_connection_error == (
        "UniFi Protect is not logged in: The console now answers as a different console."
    )
    with pytest.raises(UniFiConnectionError) as raised:
        manager.client
    assert "different console" in str(raised.value)
    assert not manager.reconnect_cooldown_active  # no login was rejected
    assert "[protect] Not logging in: The console now answers" in caplog.text
    assert HOST not in caplog.text


async def test_an_unreachable_console_is_asked_on_the_start_up_schedule_then_refused(make_manager):
    manager, factory = make_manager()
    with patch(VERIFY, new=AsyncMock(side_effect=STALL)) as verify:
        assert await manager.initialize() is False
    assert verify.await_count == module._STARTUP_IDENTITY_ATTEMPTS
    factory.assert_not_called()
    assert manager.last_connection_error.endswith(str(STALL))


async def test_a_matching_console_connects(make_manager):
    client = _client()
    manager, factory = make_manager(client)
    with patch(VERIFY, new=AsyncMock(return_value=None)) as verify:
        assert await manager.initialize() is True
    verify.assert_awaited_once()
    client.update.assert_awaited_once()
    assert manager.last_connection_error is None


async def test_a_reconnect_confirms_the_console_first(make_manager):
    manager, factory = make_manager()
    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        assert await manager.ensure_connected() is False
    factory.assert_not_called()
    assert "different console" in manager.last_connection_error


async def test_an_sdk_relogin_on_the_live_connection_confirms_the_console(make_manager):
    client = _client()
    login = client.authenticate
    manager, _ = make_manager(client)
    with patch(VERIFY, new=AsyncMock(return_value=None)):
        assert await manager.initialize() is True

    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        with pytest.raises(UniFiConnectionError) as raised:
            await client.authenticate()
    login.assert_not_awaited()
    assert "different console" in str(raised.value)
    assert HOST not in str(raised.value)

    with patch(VERIFY, new=AsyncMock(return_value=None)):
        await client.authenticate()
    login.assert_awaited_once()
    assert manager.last_connection_error is None


async def test_logs_name_the_console_and_never_its_address(make_manager, caplog):
    caplog.set_level(logging.DEBUG)
    manager, _ = make_manager(console_name="nvr")
    with patch(VERIFY, new=AsyncMock(return_value=None)):
        assert await manager.initialize() is True
    assert "Connected to UniFi Protect on console 'nvr'" in caplog.text
    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        manager2, _ = make_manager(console_name="nvr")
        await manager2.initialize()
    assert "[protect] Not logging in to console 'nvr'" in caplog.text
    assert HOST not in caplog.text


async def test_every_start_up_attempt_confirms_the_console_again(make_manager, monkeypatch):
    """Confirmed, then a failed bootstrap, then another console: no second client logs in."""
    import unifi_core.retry as retry_module

    failing = _client()
    failing.update = AsyncMock(side_effect=OSError("transient"))
    manager, factory = make_manager(client=failing)
    monkeypatch.setattr(module, "retry_with_backoff", retry_module.retry_with_backoff)
    monkeypatch.setattr(retry_module.asyncio, "sleep", AsyncMock())
    with patch(VERIFY, new=AsyncMock(side_effect=[None, MISMATCH])) as verify:
        assert await manager.initialize() is False
    assert verify.await_count == 2
    factory.assert_called_once()  # the retry built no client, so nothing logged in
    assert "different console" in manager.last_connection_error
    assert not manager.reconnect_cooldown_active
