"""A collection refresh that reports an unreadable reply fails the read.

``ConnectionManager.refresh_handler`` returns ``False`` when the controller's
reply was not a list; the aiounifi collection then still holds what it held
before. Reading it anyway turns "unknown" into "none" (cold) or into the
previous inventory presented as current (warm).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiounifi.errors import RequestError
from unifi_core.exceptions import UniFiMalformedResponseError
from unifi_core.network.managers import system_manager as system_manager_module
from unifi_core.network.managers.client_manager import ClientManager, FixedApOperationError
from unifi_core.network.managers.stats_manager import StatsManager
from unifi_core.network.managers.system_manager import SystemManager

CLIENT_MAC = "aa:bb:cc:dd:ee:ff"
AP_MAC = "11:22:33:44:55:66"


def _connection(**collections) -> MagicMock:
    conn = MagicMock()
    conn.site = "default"
    conn.has_api_key = False
    conn.ensure_connected = AsyncMock(return_value=True)
    conn.ensure_session_connected = AsyncMock(return_value=True)
    conn.get_cached = MagicMock(return_value=None)
    conn._update_cache = MagicMock()
    conn._invalidate_cache = MagicMock()
    conn.refresh_handler = AsyncMock(return_value=False)
    conn.request = AsyncMock(return_value=[])
    conn.controller = MagicMock()
    for name, items in collections.items():
        getattr(conn.controller, name).values.return_value = items
    return conn


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [[], [MagicMock(name="stale-client")]], ids=["cold", "stale"])
async def test_online_clients_unreadable_refresh_raises_without_caching(held) -> None:
    conn = _connection(clients=held)

    with pytest.raises(UniFiMalformedResponseError, match="/stat/sta"):
        await ClientManager(conn).get_clients()

    conn.refresh_handler.assert_awaited_once_with("clients")
    conn.request.assert_not_awaited()
    conn._update_cache.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [[], [MagicMock(name="stale-client")]], ids=["cold", "stale"])
async def test_all_clients_unreadable_refresh_raises_without_caching(held) -> None:
    conn = _connection(clients_all=held)

    with pytest.raises(UniFiMalformedResponseError, match="/rest/user"):
        await ClientManager(conn).get_all_clients()

    conn.refresh_handler.assert_awaited_once_with("clients_all")
    conn.request.assert_not_awaited()
    conn._update_cache.assert_not_called()


@pytest.mark.asyncio
async def test_online_clients_readable_refresh_still_returns_collection() -> None:
    client = MagicMock(name="client")
    conn = _connection(clients=[client])
    conn.refresh_handler.return_value = True

    assert await ClientManager(conn).get_clients() == [client]
    conn._update_cache.assert_called_once()


@pytest.mark.asyncio
async def test_fixed_ap_unreadable_device_refresh_writes_nothing() -> None:
    record = {"_id": "user-1", "mac": CLIENT_MAC, "noted": True, "is_wired": False}
    stale_ap = MagicMock(mac=AP_MAC, raw={"mac": AP_MAC, "type": "uap", "is_access_point": True, "adopted": True})
    conn = _connection(devices=[stale_ap])
    conn.request = AsyncMock(return_value=[dict(record)])
    manager = ClientManager(conn, readback_sleep=AsyncMock())
    manager.get_client_details = AsyncMock(return_value=SimpleNamespace(raw=dict(record)))

    with pytest.raises(FixedApOperationError, match="UniFiMalformedResponseError"):
        await manager.set_client_fixed_ap(CLIENT_MAC, True, AP_MAC)

    conn.refresh_handler.assert_awaited_once_with("devices")
    assert all(call.args[0].method == "get" for call in conn.request.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["dpi_apps", "dpi_groups"])
async def test_dpi_stats_unreadable_refresh_raises_without_caching(failing) -> None:
    conn = _connection(dpi_apps=[MagicMock(name="stale-app")], dpi_groups=[MagicMock(name="stale-group")])
    conn.refresh_handler = AsyncMock(side_effect=lambda name: name != failing)

    with pytest.raises(RequestError, match="UniFiMalformedResponseError"):
        await StatsManager(conn, MagicMock()).get_dpi_stats()

    conn._update_cache.assert_not_called()


@pytest.mark.asyncio
async def test_threat_posture_unreadable_device_refresh_raises(monkeypatch) -> None:
    conn = _connection(devices=[MagicMock(name="stale-gateway")])
    conn.request = AsyncMock(return_value=[{"summary": "ok"}])
    build = MagicMock()
    monkeypatch.setattr(system_manager_module, "threat_posture_from_controller", build)

    with pytest.raises(RuntimeError, match="Failed to read threat posture"):
        await SystemManager(conn).get_threat_posture("DAY")

    conn.refresh_handler.assert_awaited_once_with("devices")
    build.assert_not_called()
