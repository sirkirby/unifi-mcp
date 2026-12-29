"""Password providers run only inside the shared connection attempt, never at discovery."""

import asyncio
import threading
from unittest.mock import AsyncMock, Mock

import pytest
from unifi_core.network.managers.connection_manager import ConnectionManager


def manager(provider):
    connection = ConnectionManager(host="192.0.2.1", username="test", password="", password_provider=provider)
    connection._initialize_routes = AsyncMock(return_value=True)
    return connection


@pytest.mark.asyncio
async def test_first_connection_resolves_off_loop_and_caches_password():
    caller_thread = threading.get_ident()
    threads = []

    def provider():
        threads.append(threading.get_ident())
        return "fake-password"

    connection = manager(provider)
    assert threads == []
    assert connection.authentication_status.session_configured is False
    assert await connection._connect_attempt() is True
    assert connection.password == "fake-password"
    assert len(threads) == 1
    assert threads[0] != caller_thread
    assert await connection._connect_attempt() is True
    assert len(threads) == 1


@pytest.mark.asyncio
async def test_concurrent_initialization_shares_one_provider_call():
    provider = Mock(return_value="fake-password")
    connection = manager(provider)
    results = await asyncio.gather(*(connection.initialize() for _ in range(5)))
    assert results == [True] * 5
    provider.assert_called_once_with()
    connection._initialize_routes.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError("SECRET-MUST-NOT-LEAK"), SystemExit(78)])
async def test_failed_provider_can_retry_without_logging_secrets(failure, caplog):
    provider = Mock(side_effect=[failure, "fake-password"])
    connection = manager(provider)
    assert await connection._connect_attempt() is False
    assert connection.password == ""
    connection._initialize_routes.assert_not_awaited()
    assert "SECRET-MUST-NOT-LEAK" not in caplog.text
    assert "SECRET-MUST-NOT-LEAK" not in connection.not_connected_message()
    assert await connection._connect_attempt() is True
    assert provider.call_count == 2
    assert connection.password == "fake-password"


@pytest.mark.asyncio
async def test_default_does_not_need_a_provider():
    connection = manager(None)
    assert await connection._connect_attempt() is True
    connection._initialize_routes.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_password_provider_does_not_block_independent_api_key():
    from unifi_core.auth import UniFiAuth

    provider = Mock(side_effect=RuntimeError("SECRET-MUST-NOT-LEAK"))
    connection = manager(provider)
    connection.unifi_auth = UniFiAuth(api_key="fake-key")
    assert await connection._connect_attempt() is True
    connection._initialize_routes.assert_awaited_once()
    assert connection._password_provider is provider
