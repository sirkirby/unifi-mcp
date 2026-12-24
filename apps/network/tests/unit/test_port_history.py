"""The port stats tool preserves the live table and can request bounded history."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiounifi.errors import Forbidden

from unifi_core.network.managers.switch_manager import SwitchManager

MAC = "02:00:00:00:00:01"


@pytest.mark.asyncio
async def test_mac_only_keeps_live_table() -> None:
    with patch("unifi_network_mcp.tools.switch.switch_manager") as manager:
        from unifi_network_mcp.tools.switch import get_port_stats

        manager.get_port_stats = AsyncMock(return_value={"port_table": [{"port_idx": 1, "up": True}]})
        result = await get_port_stats(MAC)
    manager.get_port_stats.assert_awaited_once_with(MAC)
    assert result == {"success": True, "device_mac": MAC, "details": {"port_table": [{"port_idx": 1, "up": True}]}}


@pytest.mark.asyncio
async def test_history_reads_selected_ports_on_the_same_connection() -> None:
    connection = MagicMock(site="default")
    connection.get_cached.return_value = None
    connection.request = AsyncMock(
        side_effect=[
            ["MODERN"],
            [
                {
                    "name": "portBySiteByDevice",
                    "nested": [{"name": "byPort", "keys": ["portIdx"], "values": ["rxBytes"]}],
                }
            ],
            [],
        ]
    )
    with patch("unifi_network_mcp.tools.switch.switch_manager", SwitchManager(connection)):
        from unifi_network_mcp.tools.switch import get_port_stats

        result = await get_port_stats(MAC, port_indices=[3], start="2027-01-15T08:00:00Z", end="1800000300")

    assert result == {
        "success": True,
        "data": {
            "device_mac": MAC,
            "site": "default",
            "start_ms": 1_800_000_000_000,
            "end_ms": 1_800_000_300_000,
            "ports": [
                {
                    "port_idx": 3,
                    "covered_ms": 0,
                    "samples": [],
                    "gaps": [{"start_ms": 1_800_000_000_000, "end_ms": 1_800_000_300_000}],
                }
            ],
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"start": "1800000000"}, "port_indices"),
        ({"port_indices": [1], "start": "2026-01-01T00:00:00"}, "UTC offset"),
        ({"port_indices": [1], "start": "1800000300", "end": "1800000000"}, "start must be before"),
    ],
)
async def test_invalid_history_never_falls_back_to_live(kwargs, expected) -> None:
    connection = MagicMock()
    connection.request = AsyncMock()
    with patch("unifi_network_mcp.tools.switch.switch_manager", SwitchManager(connection)):
        from unifi_network_mcp.tools.switch import get_port_stats

        result = await get_port_stats(MAC, **kwargs)
    assert result["success"] is False and expected in result["error"]
    connection.request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("response,expected", [(Forbidden("redact-me"), "Full Admin"), (["LEGACY"], "Network 11")])
async def test_history_unavailable_reports_reason(response, expected) -> None:
    connection = MagicMock()
    connection.get_cached.return_value = None
    connection.request = AsyncMock(side_effect=[response])
    with patch("unifi_network_mcp.tools.switch.switch_manager", SwitchManager(connection)):
        from unifi_network_mcp.tools.switch import get_port_stats

        result = await get_port_stats(MAC, port_indices=[1])
    assert result["success"] is False and expected in result["error"]
    assert "redact-me" not in result["error"]
