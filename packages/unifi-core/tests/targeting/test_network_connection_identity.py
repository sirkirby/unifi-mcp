"""The Network connection manager confirms the console's identity before it sends credentials."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.targeting import ConsoleIdentity, ConsoleIdentityMismatch, ConsoleIdentityUnavailable

RECORDED = ConsoleIdentity(kind="mac", value="02:00:00:00:00:01")
VERIFY = "unifi_core.network.managers.connection_manager.verify_console_identity"


def _manager(identity=RECORDED) -> ConnectionManager:
    return ConnectionManager("10.0.0.1", "user", "secret-password", console_identity=identity, max_retries=1)


async def test_no_recorded_identity_checks_nothing():
    manager = _manager(identity=None)
    with patch(VERIFY, new=AsyncMock()) as verify:
        assert await manager._confirm_console_identity() is True
    verify.assert_not_called()


async def test_matching_console_is_confirmed():
    manager = _manager()
    with patch(VERIFY, new=AsyncMock(return_value=None)) as verify:
        assert await manager._confirm_console_identity() is True
    profile = verify.await_args.args[0]
    assert profile.identity == RECORDED and profile.host == "10.0.0.1"


@pytest.mark.parametrize(
    "error",
    [ConsoleIdentityMismatch("Console 'console' now answers as a different console"), ConsoleIdentityUnavailable("x")],
)
async def test_session_login_never_starts_on_an_unconfirmed_console(error):
    manager = _manager()
    manager._new_session = MagicMock(side_effect=AssertionError("a session was opened"))
    with patch(VERIFY, new=AsyncMock(side_effect=error)):
        assert await manager._initialize_session() is False
    assert manager._last_connection_error
    assert "secret-password" not in manager._last_connection_error


async def test_api_key_route_never_starts_on_an_unconfirmed_console():
    manager = _manager()
    manager._new_api_key_session = AsyncMock(side_effect=AssertionError("a key session was opened"))
    with patch(VERIFY, new=AsyncMock(side_effect=ConsoleIdentityMismatch("Console 'console' differs"))):
        assert await manager._initialize_key() is False


async def test_relogin_never_sends_credentials_to_an_unconfirmed_console():
    manager = _manager()
    controller = MagicMock()
    controller.login = AsyncMock(side_effect=AssertionError("credentials were sent"))
    manager.controller = controller
    session = MagicMock()
    session.closed = False
    manager._aiohttp_session = session
    manager._discard_connection = AsyncMock()
    with patch(VERIFY, new=AsyncMock(side_effect=ConsoleIdentityMismatch("Console 'console' differs"))):
        assert await manager._reauthenticate(manager._auth_generation) is False
    controller.login.assert_not_called()
    manager._discard_connection.assert_awaited()


async def test_failure_text_names_no_address():
    manager = _manager()
    with patch(
        VERIFY,
        new=AsyncMock(side_effect=ConsoleIdentityMismatch("Console 'console' now answers as a different console.")),
    ):
        await manager._confirm_console_identity()
    assert "10.0.0.1" not in manager._last_connection_error
    assert manager._last_connection_error.startswith("The console")
