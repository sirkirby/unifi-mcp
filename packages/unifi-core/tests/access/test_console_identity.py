"""The Access connection manager confirms the console's identity before it sends credentials."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from unifi_core.access.managers import connection_manager as module
from unifi_core.access.managers.connection_manager import AccessConnectionManager, AccessUnavailableError
from unifi_core.targeting import (
    ConsoleIdentity,
    ConsoleIdentityMismatch,
    ConsoleIdentityUnreachable,
)

HOST = "192.0.2.41"
RECORDED = ConsoleIdentity(kind="mac", value="02:00:00:00:00:41")
VERIFY = "unifi_core.targeting.identity.verify_console_identity"
MISMATCH = ConsoleIdentityMismatch("Console 'console' now answers as a different console.")
STALL = ConsoleIdentityUnreachable("The console did not answer in time to read its identity.")


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch):
    monkeypatch.setattr(module, "_STARTUP_IDENTITY_RETRY_DELAY_SECONDS", 0)


def _manager(**kwargs) -> AccessConnectionManager:
    kwargs.setdefault("console_identity", RECORDED)
    manager = AccessConnectionManager(HOST, "admin", "secret-password", api_key="key", **kwargs)
    manager._try_api_client = AsyncMock()
    manager._try_proxy_session = AsyncMock()
    return manager


def _connected_paths(manager: AccessConnectionManager) -> None:
    async def proxy() -> None:
        manager._proxy_available = True

    manager._try_proxy_session = AsyncMock(side_effect=proxy)


def _response(status: int, payload=None) -> AsyncMock:
    response = AsyncMock()
    response.status = status
    response.text = AsyncMock(return_value="")
    response.json = AsyncMock(return_value=payload)
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)
    return response


async def test_no_recorded_identity_makes_no_probe():
    manager = _manager(console_identity=None)
    _connected_paths(manager)
    with patch(VERIFY, new=AsyncMock()) as verify:
        assert await manager.initialize() is True
    verify.assert_not_called()


async def test_a_mismatch_refuses_both_paths_and_sends_nothing(caplog):
    caplog.set_level(logging.DEBUG)
    manager = _manager()
    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        assert await manager.initialize() is False
    manager._try_api_client.assert_not_awaited()
    manager._try_proxy_session.assert_not_awaited()
    assert manager.last_connection_error == "The console now answers as a different console."
    assert manager._reconnect_block_remaining() == 0  # no login was rejected
    assert "[access] Not logging in: The console now answers" in caplog.text
    assert HOST not in caplog.text


async def test_an_unreachable_console_is_asked_on_the_start_up_schedule_then_refused():
    manager = _manager()
    with patch(VERIFY, new=AsyncMock(side_effect=STALL)) as verify:
        assert await manager.initialize() is False
    assert verify.await_count == module._STARTUP_IDENTITY_ATTEMPTS
    manager._try_proxy_session.assert_not_awaited()
    assert manager.last_connection_error == str(STALL)


async def test_a_matching_console_connects():
    manager = _manager()
    _connected_paths(manager)
    with patch(VERIFY, new=AsyncMock(return_value=None)) as verify:
        assert await manager.initialize() is True
    verify.assert_awaited_once()
    manager._try_proxy_session.assert_awaited_once()


async def test_a_reconnect_confirms_the_console_first():
    manager = _manager()
    manager._initialize_attempted = True
    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        assert await manager.reconnect() is False
    manager._try_proxy_session.assert_not_awaited()
    assert "different console" in manager.last_connection_error


async def test_a_proxy_relogin_confirms_the_console_first():
    manager = _manager()
    session = MagicMock()
    session.closed = False
    session.close = AsyncMock()
    session.request = MagicMock(side_effect=[_response(401)])
    manager._proxy_session = session
    manager._proxy_available = True
    manager._initialized = True
    manager._csrf_token = "csrf"
    manager._proxy_login = AsyncMock(side_effect=AssertionError("credentials were sent"))

    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        with pytest.raises(AccessUnavailableError) as raised:
            await manager.proxy_request("GET", "doors")
    manager._proxy_login.assert_not_awaited()
    assert "different console" in str(raised.value)
    assert HOST not in str(raised.value)
    assert manager._proxy_session is None and not manager.has_proxy
    assert manager._reconnect_block_remaining() == 0


async def test_logs_name_the_console_and_never_its_address(caplog):
    caplog.set_level(logging.DEBUG)
    manager = _manager(console_name="door")
    _connected_paths(manager)
    with patch(VERIFY, new=AsyncMock(return_value=None)):
        assert await manager.initialize() is True
    assert "Connected to UniFi Access on console 'door'" in caplog.text
    refused = _manager(console_name="door")
    with patch(VERIFY, new=AsyncMock(side_effect=MISMATCH)):
        await refused.initialize()
    assert "[access] Not logging in to console 'door'" in caplog.text
    assert HOST not in caplog.text


async def test_every_start_up_attempt_confirms_the_console_again(monkeypatch):
    """Confirmed, then a transient failure, then another console: the retry sends nothing."""
    import unifi_core.retry as retry_module

    monkeypatch.setattr(retry_module.asyncio, "sleep", AsyncMock())
    manager = _manager()
    with patch(VERIFY, new=AsyncMock(side_effect=[None, MISMATCH])) as verify:
        assert await manager.initialize() is False
    assert verify.await_count == 2
    manager._try_api_client.assert_awaited_once()
    manager._try_proxy_session.assert_awaited_once()
    assert manager.last_connection_error == "The console now answers as a different console."
    assert manager._reconnect_block_remaining() == 0
