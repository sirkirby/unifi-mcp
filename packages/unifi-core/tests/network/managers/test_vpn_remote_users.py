"""Active remote-user VPN session counts with synthetic controller data."""

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiounifi.errors import RequestError
from unifi_core.exceptions import UniFiMalformedResponseError
from unifi_core.network.managers.vpn_manager import VpnManager


def manager_with(response) -> tuple[VpnManager, MagicMock]:
    conn = MagicMock()
    conn.site = "default"
    conn.request = AsyncMock(return_value=response)
    return VpnManager(conn), conn


async def test_counts_only_active_sessions_for_selected_server() -> None:
    manager, conn = manager_with(
        [
            {"network_id": "server-a", "up": True},
            {"network_id": "server-a", "up": True},
            {"network_id": "server-a", "up": False},
            {"network_id": "server-a", "up": 1},
            {"network_id": "server-b", "up": True},
            {"up": True},
        ]
    )

    assert await manager.get_vpn_server_connected_client_count("server-a") == 2
    request = conn.request.await_args.args[0]
    assert request.method == "get"
    assert request.path == "/stat/remoteuservpn"


async def test_lists_active_sessions_with_public_fields() -> None:
    manager, _ = manager_with(
        [
            {
                "id": "internal-id-with-synthetic-key",
                "public_key": "synthetic-public-key",
                "user": "Laptop label",
                "network_id": "server-a",
                "tunnel_ip": "192.0.2.2",
                "remote_ip": "198.51.100.2",
                "assoc_time": 1000,
                "last_seen": 1200,
                "uptime": 200,
                "rx_bytes": 300,
                "tx_bytes": 400,
                "vpn_type": "wireguard-server",
                "up": True,
            },
            {"user": "Phone label", "network_id": "server-a", "up": True},
            {"user": "Disconnected", "network_id": "server-a", "up": False},
            {"user": "Non-boolean state", "network_id": "server-a", "up": 1},
            {"user": "Other server", "network_id": "server-b", "up": True},
        ]
    )

    sessions = await manager.list_vpn_server_sessions("server-a")

    assert len(sessions) == 2
    assert [session.model_dump(exclude_none=True) for session in sessions] == [
        {
            "user": "Laptop label",
            "network_id": "server-a",
            "tunnel_ip": "192.0.2.2",
            "remote_ip": "198.51.100.2",
            "connected_at": 1000,
            "last_seen": 1200,
            "duration": 200,
            "rx_bytes": 300,
            "tx_bytes": 400,
            "vpn_type": "wireguard-server",
        },
        {"user": "Phone label", "network_id": "server-a"},
    ]


async def test_no_active_sessions_is_zero() -> None:
    manager, _ = manager_with([])

    assert await manager.get_vpn_server_connected_client_count("server-a") == 0


async def test_no_active_sessions_is_an_empty_list() -> None:
    manager, _ = manager_with([])

    assert await manager.list_vpn_server_sessions("server-a") == []


@pytest.mark.parametrize("response", [None, {}, [None], ["not-a-record"]])
async def test_malformed_session_response_is_not_an_empty_count(response) -> None:
    manager, _ = manager_with(response)

    with pytest.raises(UniFiMalformedResponseError, match="invalid remote-user VPN response"):
        await manager.get_vpn_server_connected_client_count("server-a")


async def test_malformed_session_response_is_not_an_empty_session_list() -> None:
    manager, _ = manager_with({})

    with pytest.raises(UniFiMalformedResponseError, match="invalid remote-user VPN response"):
        await manager.list_vpn_server_sessions("server-a")


async def test_request_failure_propagates_without_logging_controller_details(caplog) -> None:
    manager, conn = manager_with(RequestError("sensitive-controller-detail"))
    conn.request.side_effect = conn.request.return_value

    with caplog.at_level(logging.ERROR), pytest.raises(RequestError):
        await manager.get_vpn_server_connected_client_count("server-a")

    assert "sensitive-controller-detail" not in caplog.text
