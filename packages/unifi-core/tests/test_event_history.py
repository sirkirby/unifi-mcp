"""Paging the Network and Access event logs reaches every event once.

The fakes follow the controllers' own rules: newest first, an inclusive end
bound on the event's time, and totals for the whole matching log. The Protect
reader, which shares the paging, is covered in ``protect/test_event_history.py``.
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from unifi_core.access.managers.event_manager import EventManager as AccessEventManager
from unifi_core.access.models.events import event_position as access_position
from unifi_core.event_history import EventBatch, EventPosition, read_event_history
from unifi_core.exceptions import UniFiConnectionError, UniFiMalformedResponseError, UniFiOperationError
from unifi_core.network.managers.event_manager import EventManager as NetworkEventManager
from unifi_core.network.managers.stats_manager import StatsManager

BASE = 1_700_000_000_000
LIMITS = [1, 7, 50, 100, 250, 500]


async def _walk(read, **kwargs) -> list[list[dict]]:
    pages, before = [], None
    while True:
        page = await read(before=before, **kwargs)
        pages.append(page.rows)
        before = page.next_before
        if before is None:
            return pages
        assert len(pages) < 800, "paging does not end"


def _flat(pages: list[list[dict]]) -> list[dict]:
    return [row for page in pages for row in page]


class _Network:
    """A controller with the v2 system log, and optionally the legacy endpoints."""

    site = "default"

    def __init__(self, rows=(), *, legacy_events=None, legacy_ips=(), page_cap=5000, page_counts=True) -> None:
        self.rows = list(rows)
        self.legacy_events = legacy_events
        self.legacy_ips = list(legacy_ips)
        self.page_cap = page_cap
        self.page_counts = page_counts
        self.requests: list[dict] = []

    async def request(self, api_request):
        path, data = api_request.path, api_request.data
        if path == "/system-log/count":
            if self.legacy_events is not None:
                raise RuntimeError("Call https://x received 404 Not Found")
            return [{}]
        if path == "/stat/ips/event":
            return self.legacy_ips[: data["_limit"]]
        self.requests.append(data)
        if path == "/stat/event":
            return self.legacy_events[: data["_limit"]]
        assert path == "/system-log/all"
        rows = [
            row
            for row in self.rows
            if data["timestampFrom"] <= row["timestamp"] <= data["timestampTo"]
            and row["category"] in data["categories"]
            and row.get("subcategory") in data.get("subcategories", [row.get("subcategory")])
        ]
        rows.sort(key=lambda row: (-row["timestamp"], row["id"]))
        size, page = min(data["pageSize"], self.page_cap), data["pageNumber"]
        envelope = {"data": rows[page * size : (page + 1) * size], "total_element_count": len(rows)}
        if self.page_counts:
            envelope["total_page_count"] = -(-len(rows) // size)
        return [envelope]


def _log_row(number: int, timestamp: int, **fields) -> dict:
    return {"id": f"n{number:05}", "timestamp": timestamp, "category": "SECURITY", "key": "K", **fields}


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", LIMITS)
@pytest.mark.parametrize("sharing", [1, 4])
async def test_network_events_reach_the_start_of_the_log(limit, sharing) -> None:
    rows = [_log_row(n, BASE + n // sharing) for n in range(40 if limit == 1 else 1130)]
    pages = await _walk(NetworkEventManager(_Network(rows)).events_history, limit=limit)

    assert _flat(pages) == rows[::-1]
    assert all(len(page) == limit for page in pages[:-1])


@pytest.mark.asyncio
@pytest.mark.parametrize("page_counts", [True, False])
@pytest.mark.parametrize("crowd", [1, 50])
async def test_a_network_controller_that_caps_the_page_size_loses_nothing(page_counts, crowd) -> None:
    # ``crowd`` events share the newest time.
    rows = [_log_row(n, BASE + min(n, 100)) for n in range(100 + crowd)]
    controller = _Network(rows, page_cap=60, page_counts=page_counts)
    pages = await _walk(NetworkEventManager(controller).events_history, limit=50)

    assert _flat(pages) == rows[::-1]


@pytest.mark.asyncio
async def test_new_network_events_do_not_shift_later_pages() -> None:
    controller = _Network([_log_row(n, BASE + n) for n in range(300)])
    manager = NetworkEventManager(controller)
    first = await manager.events_history(limit=50)
    controller.rows.append(_log_row(900, BASE + 900))
    second = await manager.events_history(limit=50, before=first.next_before)

    assert [row["id"] for row in second.rows] == [f"n{n:05}" for n in range(249, 199, -1)]
    assert len(controller.requests) == 2


@pytest.mark.asyncio
async def test_a_wrong_clock_on_this_host_hides_no_network_events(monkeypatch) -> None:
    monkeypatch.setattr("unifi_core.network.managers.event_manager.time.time", lambda: 0.0)
    rows = [_log_row(n, BASE + n) for n in range(5)]

    assert _flat(await _walk(NetworkEventManager(_Network(rows)).events_history, limit=50)) == rows[::-1]


@pytest.mark.asyncio
async def test_legacy_network_events_page_through_one_read() -> None:
    rows = [{"_id": f"l{n:05}", "time": BASE + n, "key": "EVT"} for n in range(730)][::-1]
    controller = _Network(legacy_events=rows)

    assert _flat(await _walk(NetworkEventManager(controller).events_history, limit=50)) == rows
    assert {request["within"] for request in controller.requests} == {24}


@pytest.mark.asyncio
async def test_an_unreadable_network_row_fails_the_read() -> None:
    controller = SimpleNamespace(site="default", request=AsyncMock(return_value=[{"data": ["junk"]}]))
    with pytest.raises(UniFiMalformedResponseError):
        await NetworkEventManager(controller).events_history(limit=5)


@pytest.mark.asyncio
async def test_a_failed_network_read_carries_no_controller_text() -> None:
    controller = _Network([])
    manager = NetworkEventManager(controller)
    await manager.events_history(limit=5)
    controller.request = AsyncMock(side_effect=RuntimeError("Call https://10.0.0.1 received 500 secret"))

    with pytest.raises(Exception, match="/system-log/all failed") as raised:
        await manager.events_history(limit=5)
    assert "secret" not in str(raised.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_ips_events_reach_the_start_of_the_log(legacy) -> None:
    ips = [_log_row(n, BASE + n * 5, subcategory="SECURITY_INTRUSION_PREVENTION") for n in range(230)]
    blocks = [_log_row(1000 + n, BASE + n, subcategory="SECURITY_FIREWALL") for n in range(900)]
    controller = _Network(legacy_ips=ips[::-1]) if legacy else _Network(ips + blocks)

    pages = await _walk(StatsManager(controller, None).ips_events_history, limit=50)

    assert _flat(pages) == ips[::-1]
    assert bool(controller.requests) is not legacy


class _Access:
    """An Access system log, whose rows carry no id of their own."""

    has_proxy = True
    is_connected = True

    def __init__(self, rows, *, totals=True) -> None:
        self.rows, self.totals = rows, totals
        self.bodies: list[dict] = []

    async def proxy_request(self, method, path, json):
        self.bodies.append(json)
        query = dict(part.split("=") for part in path.split("?")[1].split("&") if "=" in part)
        size, page = int(query["page_size"]), int(query["page_num"]) - 1
        until = json.get("until")
        until_ms = datetime.fromisoformat(until).timestamp() * 1000 if until else float("inf")
        rows = sorted((r for r in self.rows if r["published"] <= until_ms), key=lambda r: -r["published"])
        answer = {"data": {"events": rows[page * size : (page + 1) * size]}}
        return {**answer, "total": len(rows)} if self.totals else answer

    @staticmethod
    def extract_data(response):
        return response["data"]


def _access_row(number: int, published: int) -> dict:
    return {"id": "", "event_type": "access.door.unlock", "message": f"row {number}", "published": published}


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", LIMITS)
@pytest.mark.parametrize("totals", [True, False])
async def test_access_events_reach_the_start_of_the_log(limit, totals) -> None:
    # Access times are whole seconds, so events often share one.
    rows = [_access_row(n, BASE + n // 3 * 1000) for n in range(40 if limit == 1 else 1130)]
    controller = _Access(rows, totals=totals)
    pages = await _walk(AccessEventManager(controller).events_history, limit=limit, topic="unlocks")

    returned = _flat(pages)
    assert len(returned) == len(rows)
    assert {row["message"] for row in returned} == {row["message"] for row in rows}
    assert returned == sorted(returned, key=access_position, reverse=True)
    assert all(row["id"] for row in returned)
    assert {body["topic"] for body in controller.bodies} == {"unlocks"}
    assert "until" not in controller.bodies[0]


@pytest.mark.asyncio
async def test_an_access_record_logged_twice_is_returned_once() -> None:
    rows = [_access_row(n, BASE + n * 1000) for n in range(300)]
    pages = await _walk(AccessEventManager(_Access(rows + rows[40:60])).events_history, limit=50)

    assert len(_flat(pages)) == 300


@pytest.mark.asyncio
async def test_access_history_refuses_an_unknown_topic_and_a_missing_session() -> None:
    manager = AccessEventManager(_Access([]))
    with pytest.raises(ValueError, match="supported system log topic"):
        await manager.events_history(limit=5, topic="doors")

    manager = AccessEventManager(
        SimpleNamespace(has_proxy=False, is_connected=True, unavailable_error=UniFiConnectionError)
    )
    with pytest.raises(UniFiConnectionError):
        await manager.events_history(limit=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [[], ["junk"]])
async def test_an_access_log_that_reports_events_it_does_not_return_fails(rows) -> None:
    access = _Access([])
    access.proxy_request = AsyncMock(return_value={"total": 1, "data": {"events": rows}})

    with pytest.raises(UniFiMalformedResponseError):
        await AccessEventManager(access).events_history(limit=5)


@pytest.mark.asyncio
async def test_an_access_answer_without_events_is_empty_only_when_it_says_so() -> None:
    access = _Access([])
    access.proxy_request = AsyncMock(return_value={"total": 0, "data": {"events": None}})
    assert await AccessEventManager(access).events_history(limit=5) == ([], None)

    access.proxy_request = AsyncMock(return_value={"data": {}})
    with pytest.raises(UniFiMalformedResponseError):
        await AccessEventManager(access).events_history(limit=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 3])
async def test_ips_history_reads_a_bare_list(count) -> None:
    rows = [_log_row(n, BASE + n, subcategory="SECURITY_INTRUSION_PREVENTION") for n in range(count)][::-1]
    controller = SimpleNamespace(site="default", request=AsyncMock(side_effect=[[], rows]))

    assert await StatsManager(controller, None).ips_events_history(limit=5) == (rows, None)


@pytest.mark.asyncio
async def test_an_unreadable_legacy_ips_row_fails_the_read() -> None:
    legacy = [_log_row(1, BASE), "junk"]
    with pytest.raises(UniFiMalformedResponseError):
        await StatsManager(_Network(legacy_ips=legacy), None).ips_events_history(limit=5)


def _position(row: dict) -> EventPosition:
    return EventPosition(row.get("start", 0), row["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("has_more", [True, False])
@pytest.mark.parametrize("limit", [1, 5])
async def test_an_undated_event_fails_rather_than_hiding_the_rest(has_more, limit) -> None:
    async def read(until_ms, size):
        return EventBatch([{"id": "a", "start": BASE}, {"id": "b"}], has_more=has_more)

    with pytest.raises(UniFiMalformedResponseError, match="no time"):
        await read_event_history(read, position=_position, limit=limit, before=None)


@pytest.mark.asyncio
async def test_a_crowded_time_behind_a_page_cap_fails_rather_than_skipping() -> None:
    controller = _Network([_log_row(n, BASE + min(n, 1)) for n in range(121)], page_cap=60)

    with pytest.raises(UniFiMalformedResponseError, match="share one time"):
        await NetworkEventManager(controller).events_history(limit=50)
    assert len(controller.requests) == 2


@pytest.mark.asyncio
async def test_network_events_without_an_id_are_told_apart_by_content() -> None:
    rows = [{"timestamp": BASE, "key": "K", "category": "SECURITY", "id": "", "message": f"m{n}"} for n in range(3)]
    pages = await _walk(NetworkEventManager(_Network(rows)).events_history, limit=1)

    assert sorted(row["message"] for row in _flat(pages)) == ["m0", "m1", "m2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ips", [False, True])
async def test_a_full_legacy_read_serves_its_rows_then_says_it_cannot_continue(ips) -> None:
    rows = [{"_id": f"l{n:05}", "time": BASE + n, "key": "EVT"} for n in range(3000)][::-1]
    if ips:
        read = StatsManager(_Network(legacy_ips=rows), None).ips_events_history
    else:
        read = NetworkEventManager(_Network(legacy_events=rows)).events_history

    seen, before = [], None
    for _ in range(7):
        page = await read(limit=450, before=before)
        seen, before = seen + page.rows, page.next_before
        assert before is not None
    assert seen == rows
    with pytest.raises(UniFiOperationError, match="newest 3000 events"):
        await read(limit=450, before=before)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [100, 730])
async def test_ips_history_continues_past_a_capped_bare_list(count) -> None:
    rows = [_log_row(n, BASE + n, subcategory="SECURITY_INTRUSION_PREVENTION") for n in range(count)]
    controller = _Network(rows, page_cap=100)
    enveloped = controller.request

    async def bare(api_request):
        answer = await enveloped(api_request)
        return answer[0]["data"] if api_request.path == "/system-log/all" else answer

    controller.request = bare
    assert _flat(await _walk(StatsManager(controller, None).ips_events_history, limit=250)) == rows[::-1]
