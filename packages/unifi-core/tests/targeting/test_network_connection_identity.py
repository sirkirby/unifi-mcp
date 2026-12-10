"""The Network connection manager confirms the console's identity before it sends credentials."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.targeting import (
    ConsoleIdentity,
    ConsoleIdentityMismatch,
    ConsoleIdentityUnavailable,
    ConsoleIdentityUnreachable,
)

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


class TestAskingAgain:
    """A console that did not answer is asked again on the login's schedule; any other answer is final."""

    @staticmethod
    def _retrying(**kwargs) -> ConnectionManager:
        return ConnectionManager(
            "10.0.0.1", "user", "pw", console_identity=RECORDED, max_retries=3, retry_delay=0, **kwargs
        )

    async def test_a_console_that_stalls_once_is_confirmed(self):
        manager = self._retrying()
        stall = ConsoleIdentityUnreachable("The console did not answer in time to read its identity.")
        with patch(VERIFY, new=AsyncMock(side_effect=[stall, None])) as verify:
            assert await manager._confirm_console_identity() is True
        assert verify.await_count == 2

    async def test_a_console_that_never_answers_is_refused_after_every_attempt(self):
        manager = self._retrying()
        stall = ConsoleIdentityUnreachable("The console did not answer in time to read its identity.")
        with patch(VERIFY, new=AsyncMock(side_effect=stall)) as verify:
            assert await manager._confirm_console_identity() is False
        assert verify.await_count == 3
        assert manager._last_connection_error == "The console did not answer in time to read its identity."

    @pytest.mark.parametrize(
        "error",
        [
            ConsoleIdentityMismatch("Console 'console' now answers as a different console"),
            ConsoleIdentityUnavailable("The console did not report an identity"),
        ],
    )
    async def test_a_final_answer_is_not_asked_again(self, error):
        manager = self._retrying()
        with patch(VERIFY, new=AsyncMock(side_effect=error)) as verify:
            assert await manager._confirm_console_identity() is False
        assert verify.await_count == 1


async def test_every_login_attempt_confirms_the_console_again():
    """A console confirmed for the first attempt is confirmed again before the next: the address can move between."""
    import aiohttp

    manager = ConnectionManager(
        "10.0.0.1", "user", "secret-password", console_identity=RECORDED, max_retries=3, retry_delay=0
    )
    sessions = MagicMock(side_effect=[aiohttp.ClientConnectionError("transient"), AssertionError("credentials sent")])
    manager._new_session = sessions
    with patch(VERIFY, new=AsyncMock(side_effect=[None, ConsoleIdentityMismatch("Console 'console' differs")])) as v:
        assert await manager._initialize_session() is False
    assert v.await_count == 2
    assert sessions.call_count == 1  # the second attempt never opened a session
