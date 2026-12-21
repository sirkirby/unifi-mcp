"""An unreadable port-profile reply raises instead of reading as no profiles."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.exceptions import UniFiMalformedResponseError
from unifi_core.network.managers.switch_manager import SwitchManager


def _manager(response):
    connection = MagicMock()
    connection.site = "default"
    connection.ensure_connected = AsyncMock(return_value=True)
    connection.request = AsyncMock(return_value=response)
    connection.get_cached = MagicMock(return_value=None)
    connection._update_cache = MagicMock()
    return SwitchManager(connection), connection


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [None, {}, {"meta": {"rc": "ok"}}, {"data": None}, "<html>login</html>"])
async def test_unreadable_reply_raises_and_is_not_cached(response) -> None:
    manager, connection = _manager(response)

    with pytest.raises(UniFiMalformedResponseError):
        await manager.get_port_profiles()

    connection._update_cache.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [([], []), ({"data": []}, []), ([{"_id": "a"}], [{"_id": "a"}])],
)
async def test_readable_reply_is_returned_and_cached(response, expected) -> None:
    manager, connection = _manager(response)

    result = await manager.get_port_profiles()

    assert result == expected
    connection._update_cache.assert_called_once()
