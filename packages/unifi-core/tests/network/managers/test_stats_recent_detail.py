"""Daily rows over a month take their last week from hourly points.

Over windows longer than a week the Network 11 engine answers in 8-hour
blocks aligned to UTC (00:00, 08:00, 16:00). In a zone such as New York a
block starting at 00:00 UTC begins at 19:00 the previous local evening, so a
whole block lands on the earlier day. The engine keeps hourly points for
about a week, and those place each hour on its own local day.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from unifi_core.network import stats_series
from unifi_core.network.managers.stats_manager import StatsManager

NEW_YORK = ZoneInfo("America/New_York")
SITE = "11111111-2222-3333-4444-555555555555"
GW_MAC = "aa:bb:cc:00:00:09"
HOUR = 3_600_000
BLOCK = 8 * HOUR
GB = 1_000_000_000


def _utc(*args: int) -> int:
    return int(datetime(*args, tzinfo=timezone.utc).timestamp() * 1000)


def _local(*args: int) -> int:
    return int(datetime(*args, tzinfo=NEW_YORK).timestamp() * 1000)


END = _utc(2026, 12, 7, 12)  # the read happens on 7 December
START = END - 30 * 24 * HOUR
# The transfer: 01:00-03:00 on Tuesday 1 December, New York time (06:00-08:00 UTC).
TRANSFER = {_utc(2026, 12, 1, 6): 327 * GB, _utc(2026, 12, 1, 7): 68 * GB}
# An older one, outside the hourly week: 03:00-06:00 on 28 November (08:00-11:00 UTC).
OLDER_TRANSFER = 439 * GB


def _month_points() -> List[Dict[str, Any]]:
    """UTC-aligned 8-hour blocks across the month, as the engine returns them."""
    first = (START // BLOCK + 1) * BLOCK
    points = []
    for stamp in range(first, END, BLOCK):
        value = 0
        if stamp == _utc(2026, 12, 1, 0):
            value = sum(TRANSFER.values())
        if stamp == _utc(2026, 11, 28, 8):
            value = OLDER_TRANSFER
        points.append({"timestamp": stamp, "duration": BLOCK, "rxBytes": value, "txBytes": 0})
    return points


def _week_points() -> List[Dict[str, Any]]:
    """Hourly points for the last week, which the engine still keeps."""
    first = END - 7 * 24 * HOUR
    return [
        {"timestamp": stamp, "duration": HOUR, "rxBytes": TRANSFER.get(stamp, 0), "txBytes": 0}
        for stamp in range(first, END, HOUR)
    ]


def _manager() -> tuple[StatsManager, MagicMock]:
    connection = MagicMock()
    connection.site = "default"
    connection.get_cached.return_value = None

    async def request(api_request):
        path = api_request.path
        if path.startswith("/source"):
            return "MODERN"
        if path.startswith("/self"):
            return [{"site_id": SITE}]
        if path.startswith("/get/setting/locale"):
            return [{"key": "locale", "timezone": "America/New_York"}]
        if path.startswith("/recent/series"):
            points = _month_points() if "period=MONTH" in path else _week_points()
            assert "period=MONTH" in path or "period=WEEK" in path, path
            return [{"siteId": SITE, "deviceMac": GW_MAC, "series": points}]
        raise AssertionError(f"unexpected request {path}")

    connection.request = AsyncMock(side_effect=request)
    return StatsManager(connection, MagicMock()), connection


def _series_paths(connection: MagicMock) -> List[str]:
    return [c[0][0].path for c in connection.request.call_args_list if c[0][0].path.startswith("/recent/series")]


def test_an_8_hour_block_alone_puts_early_morning_traffic_on_the_previous_day():
    """The bug as reported: without hourly points, 01:00-03:00 local lands a day early."""
    rows = stats_series.legacy_rows(
        [{"series": _month_points()}],
        {"rxBytes": "lan-rx_bytes"},
        start_ms=START,
        end_ms=END,
        granularity="daily",
        tz=NEW_YORK,
    )

    assert rows[_local(2026, 11, 30)]["lan-rx_bytes"] == 395 * GB
    assert rows[_local(2026, 12, 1)]["lan-rx_bytes"] == 0


@pytest.mark.asyncio
async def test_month_of_daily_gateway_rows_puts_last_weeks_traffic_on_its_local_day(monkeypatch):
    monkeypatch.setattr("unifi_core.network.managers.stats_manager._now_ms", lambda: END)
    manager, connection = _manager()
    monkeypatch.setattr(manager, "_gateway_mac", AsyncMock(return_value=GW_MAC))

    rows = await manager.get_gateway_stats(duration_hours=30 * 24, granularity="daily")

    by_day = {row["time"]: row for row in rows}
    assert by_day[_local(2026, 12, 1)]["lan-rx_bytes"] == 395 * GB
    assert by_day[_local(2026, 11, 30)]["lan-rx_bytes"] == 0
    # Older than a week only 8-hour blocks exist; this one starts at 03:00 local and stays put.
    assert by_day[_local(2026, 11, 28)]["lan-rx_bytes"] == OLDER_TRANSFER
    # Nothing is counted twice where the hourly points take over.
    assert sum(row.get("lan-rx_bytes", 0) for row in rows) == 395 * GB + OLDER_TRANSFER
    # One month read and one week read per schema (WAN, LAN, system).
    paths = _series_paths(connection)
    assert sum("period=MONTH" in p for p in paths) == 3
    assert sum("period=WEEK" in p for p in paths) == 3


@pytest.mark.asyncio
async def test_a_week_or_less_reads_once(monkeypatch):
    monkeypatch.setattr("unifi_core.network.managers.stats_manager._now_ms", lambda: END)
    manager, connection = _manager()
    monkeypatch.setattr(manager, "_gateway_mac", AsyncMock(return_value=GW_MAC))

    await manager.get_gateway_stats(duration_hours=7 * 24, granularity="daily")

    paths = _series_paths(connection)
    assert len(paths) == 3 and all("period=WEEK" in p for p in paths)


@pytest.mark.parametrize(
    ("hours", "granularity", "expected"),
    [
        (30 * 24, "daily", True),
        (30 * 24, "monthly", True),
        (7 * 24 + 1, "daily", True),
        (7 * 24, "daily", False),
        (30 * 24, "hourly", False),
        (30 * 24, "5minutes", False),
    ],
)
def test_needs_recent_detail(hours, granularity, expected):
    assert stats_series.needs_recent_detail(0, hours * HOUR, granularity) is expected


# --- refine_rows ---------------------------------------------------------------------------


def _row(points, **keys):
    return {"siteId": SITE, **keys, "series": points}


def test_refine_switches_at_the_first_block_after_hourly_points_begin():
    coarse = [
        _row(
            [
                {"timestamp": 0, "rxBytes": 1},
                {"timestamp": BLOCK, "rxBytes": 2},
                {"timestamp": 2 * BLOCK, "rxBytes": 4},
            ],
            deviceMac=GW_MAC,
        )
    ]
    # Hourly points begin mid-block, at hour 10; the block starting at 8 keeps hours 8-15.
    fine = [_row([{"timestamp": h * HOUR, "rxBytes": 100} for h in range(10, 24)], deviceMac=GW_MAC)]

    (row,) = stats_series.refine_rows(coarse, fine)

    stamps = [p["timestamp"] for p in row["series"]]
    assert stamps == [0, BLOCK] + [h * HOUR for h in range(16, 24)]


def test_refine_keeps_rows_only_one_read_reports():
    coarse = [_row([{"timestamp": 0, "rxBytes": 1}], deviceMac="aa:bb:cc:00:00:01")]
    fine = [_row([{"timestamp": HOUR, "rxBytes": 2}], deviceMac="aa:bb:cc:00:00:02")]

    rows = stats_series.refine_rows(coarse, fine)

    assert sorted((r["deviceMac"], [p["timestamp"] for p in r["series"]]) for r in rows) == [
        ("aa:bb:cc:00:00:01", [0]),
        ("aa:bb:cc:00:00:02", [HOUR]),
    ]


def test_refine_keeps_coarse_points_when_no_block_starts_after_the_hourly_points():
    coarse = [_row([{"timestamp": 0, "rxBytes": 1}])]
    fine = [_row([{"timestamp": HOUR, "rxBytes": 2}])]

    (row,) = stats_series.refine_rows(coarse, fine)

    assert row["series"] == [{"timestamp": 0, "rxBytes": 1}]


def test_refine_drops_repeated_hourly_timestamps():
    coarse = [_row([{"timestamp": 0, "rxBytes": 1}, {"timestamp": BLOCK, "rxBytes": 1}])]
    fine = [
        _row([{"timestamp": BLOCK, "rxBytes": 5}]),
        _row([{"timestamp": BLOCK, "rxBytes": 5}, {"timestamp": BLOCK + HOUR, "rxBytes": 6}]),
    ]

    (row,) = stats_series.refine_rows(coarse, fine)

    assert row["series"] == [
        {"timestamp": 0, "rxBytes": 1},
        {"timestamp": BLOCK, "rxBytes": 5},
        {"timestamp": BLOCK + HOUR, "rxBytes": 6},
    ]


def test_refine_drops_repeated_timestamps_on_rows_only_the_hourly_read_reports():
    fine = [
        _row([{"timestamp": BLOCK, "rxBytes": 5}], deviceMac=GW_MAC),
        _row([{"timestamp": BLOCK, "rxBytes": 5}, {"timestamp": BLOCK + HOUR, "rxBytes": 6}], deviceMac=GW_MAC),
    ]

    (row,) = stats_series.refine_rows([], fine)
    folded = stats_series.legacy_rows([row], {"rxBytes": "rx_bytes"}, start_ms=0, end_ms=2 * BLOCK, granularity="daily")

    assert [p["timestamp"] for p in row["series"]] == [BLOCK, BLOCK + HOUR]
    assert folded[0]["rx_bytes"] == 11


def test_averages_weight_each_point_by_its_duration():
    """A day of two 8-hour blocks at 0% and eight hourly points at 100% averages 33.3%, not 80%."""
    points = [
        {"timestamp": 0, "duration": BLOCK, "avgCpuUtilizationPct": 0, "rxBytes": 10},
        {"timestamp": BLOCK, "duration": BLOCK, "avgCpuUtilizationPct": 0, "rxBytes": 10},
    ] + [
        {"timestamp": 2 * BLOCK + h * HOUR, "duration": HOUR, "avgCpuUtilizationPct": 100, "rxBytes": 1}
        for h in range(8)
    ]

    (row,) = stats_series.legacy_rows(
        [{"series": points}],
        {"avgCpuUtilizationPct": "cpu", "rxBytes": "rx_bytes"},
        start_ms=0,
        end_ms=24 * HOUR,
        granularity="daily",
    ).values()

    assert row["cpu"] == pytest.approx(100 / 3)
    assert row["rx_bytes"] == 28


@pytest.mark.asyncio
async def test_hourly_points_are_used_when_the_month_read_is_empty(monkeypatch):
    monkeypatch.setattr("unifi_core.network.managers.stats_manager._now_ms", lambda: END)
    manager, connection = _manager()

    async def request(api_request):
        path = api_request.path
        if path.startswith("/self"):
            return [{"site_id": SITE}]
        if path.startswith("/get/setting/locale"):
            return [{"key": "locale", "timezone": "America/New_York"}]
        if path.startswith("/recent/series"):
            if "period=MONTH" in path:
                return []
            return [{"siteId": SITE, "deviceMac": GW_MAC, "series": _week_points()}]
        raise AssertionError(f"unexpected request {path}")

    connection.request = AsyncMock(side_effect=request)

    rows = await manager._series(
        "portTrafficBySiteByDevice", {"rxBytes": "lan-rx_bytes"}, START, END, "daily", device_mac=GW_MAC
    )

    assert rows[_local(2026, 12, 1)]["lan-rx_bytes"] == 395 * GB
