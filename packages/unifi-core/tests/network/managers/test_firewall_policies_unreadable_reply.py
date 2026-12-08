"""An unreadable firewall-policy reply raises instead of reading as no policies."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.exceptions import UniFiMalformedResponseError
from unifi_core.network.managers.firewall_manager import FirewallManager


def _manager(response):
    connection = MagicMock()
    connection.site = "default"
    connection.ensure_connected = AsyncMock(return_value=True)
    connection.request = AsyncMock(return_value=response)
    connection.get_cached = MagicMock(return_value=None)
    connection._update_cache = MagicMock()
    return FirewallManager(connection), connection


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [None, {}, {"meta": {"rc": "ok"}}, {"data": None}, "<html>login</html>"])
async def test_unreadable_reply_raises_and_is_not_cached(response) -> None:
    manager, connection = _manager(response)

    with pytest.raises(UniFiMalformedResponseError):
        await manager.get_firewall_policies()

    connection._update_cache.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "count"),
    [([], 0), ({"data": []}, 0), ([{"_id": "a", "predefined": False}], 1)],
)
async def test_readable_reply_is_returned_and_cached(response, count) -> None:
    manager, connection = _manager(response)

    result = await manager.get_firewall_policies()

    assert len(result) == count
    connection._update_cache.assert_called_once()
