"""When the event listener starts: only with a login, also one that is regained later."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from unifi_network_mcp.main import start_event_listener_if_enabled

CONFIG = SimpleNamespace(network=SimpleNamespace(events={"websocket_enabled": True}))


class Connection:
    def __init__(self, *, expected: bool) -> None:
        self.session_expected, self.key_serves, self.regained = expected, True, asyncio.Event()

    @property
    def authentication_status(self):
        return SimpleNamespace(session_configured=True, api_key_available=self.key_serves)

    async def wait_until_regained(self) -> None:
        await self.regained.wait()


async def _start(connection):
    events = SimpleNamespace(start_listening=AsyncMock())
    return events, asyncio.create_task(
        start_event_listener_if_enabled(config=CONFIG, connection_manager=connection, event_manager=events)
    )


@pytest.mark.asyncio
async def test_events_start_once_the_login_is_back():
    connection = Connection(expected=True)
    events, started = await _start(connection)
    await asyncio.sleep(0.01)
    events.start_listening.assert_not_awaited()
    connection.key_serves = False
    connection.regained.set()
    assert await started is True
    events.start_listening.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("expected", [True, False])
async def test_events_stay_off_while_only_the_key_works(expected):
    connection = Connection(expected=expected)
    connection.regained.set()
    events, started = await _start(connection)
    assert await started is False
    events.start_listening.assert_not_awaited()
