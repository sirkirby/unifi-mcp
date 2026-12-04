"""A refresh that reports an unreadable reply must not serve the stale device collection."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.exceptions import UniFiMalformedResponseError
from unifi_core.network.managers.device_manager import DeviceManager


def _manager(refreshed, stored=()):
    connection = MagicMock()
    connection.site = "default"
    connection.has_api_key = False
    connection.ensure_connected = AsyncMock(return_value=True)
    connection.refresh_handler = AsyncMock(return_value=refreshed)
    connection.controller.devices = {str(i): d for i, d in enumerate(stored)}
    connection.get_cached = MagicMock(return_value=None)
    connection._update_cache = MagicMock()
    return DeviceManager(connection), connection


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [(), ("stale-device",)])
async def test_unreadable_refresh_raises_and_is_not_cached(stored) -> None:
    manager, connection = _manager(False, stored)

    with pytest.raises(UniFiMalformedResponseError):
        await manager.get_devices()

    connection._update_cache.assert_not_called()


@pytest.mark.asyncio
async def test_empty_refresh_is_an_empty_result_and_cached() -> None:
    manager, connection = _manager(True)

    assert await manager.get_devices() == []

    connection._update_cache.assert_called_once()
