"""Paging the Protect event history reaches every event once, however the NVR batches it."""

import time
from types import SimpleNamespace

import pytest
from unifi_core import event_history
from unifi_core.protect.managers.event_manager import EventManager, EventPosition


class _Nvr:
    """An event store with the NVR's own rules for limits, bounds, filters and order."""

    def __init__(self, events: list[dict]) -> None:
        self.events = events
        self.requests: list[dict] = []
        self.bootstrap = SimpleNamespace(cameras={})

    async def api_request_list(self, url: str, params: dict) -> list[dict]:
        assert url == "events"
        self.requests.append(params)
        if params["limit"] > 100 and not ("start" in params and "end" in params):
            raise RuntimeError("400: `start` and `end` are both required unless a valid `limit` is passed (1-100).")
        rows = [
            event
            for event in self.events
            if event["start"] <= params.get("end", event["start"])
            and event["type"] in params.get("types", [event["type"]])
            and event["camera"] in params.get("cameras", [event["camera"]])
            and set(params.get("smartDetectTypes", event["smartDetectTypes"])) & set(event["smartDetectTypes"])
        ]
        # Newest first. Events that share a start time are in no useful order.
        rows.sort(key=lambda event: (-event["start"], event["id"]))
        offset = params.get("offset", 0)
        return rows[offset : offset + params["limit"]]


def _event(number: int, start: int, **fields) -> dict:
    return {
        "id": f"e{number:05}",
        "start": start,
        "type": "smartDetectZone",
        "camera": "cam-1",
        "score": 90,
        "smartDetectTypes": ["person"],
        **fields,
    }


def _manager(events: list[dict]) -> tuple[EventManager, _Nvr]:
    nvr = _Nvr(events)
    return EventManager(SimpleNamespace(client=nvr)), nvr


async def _walk(read, **kwargs) -> list[list[str]]:
    pages, before = [], None
    while True:
        page = await read(before=before, **kwargs)
        pages.append([row["id"] for row in page.rows])
        before = page.next_before
        if before is None:
            return pages
        assert len(pages) < 200, "paging does not end"


BASE = 1_700_000_000_001


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["events_history", "smart_detections_history"])
@pytest.mark.parametrize("limit", [1, 7, 50, 99, 100, 101, 250])
@pytest.mark.parametrize("sharing", [1, 3, 40])
async def test_every_event_is_returned_once_and_in_order(method, limit, sharing) -> None:
    count = 60 if limit == 1 else 730
    events = [_event(n, BASE + n // sharing) for n in range(count)]
    manager, _ = _manager(events)

    pages = await _walk(getattr(manager, method), limit=limit)

    assert [id_ for page in pages for id_ in page] == [event["id"] for event in reversed(events)]
    assert all(len(page) == limit for page in pages[:-1])


@pytest.mark.asyncio
async def test_an_ordinary_page_is_one_small_request() -> None:
    manager, nvr = _manager([_event(n, BASE + n) for n in range(500)])
    page = await manager.events_history(limit=50)
    page = await manager.events_history(limit=50, before=page.next_before)

    assert [request["limit"] for request in nvr.requests] == [100, 100]
    assert "end" not in nvr.requests[0]
    assert nvr.requests[1]["end"] == BASE + 450
    assert [row["id"] for row in page.rows][0] == "e00449"


@pytest.mark.asyncio
async def test_late_recorded_and_new_events_do_not_shift_later_pages() -> None:
    events = [_event(n, BASE + n * 10) for n in range(300)]
    manager, nvr = _manager(events)
    first = await manager.events_history(limit=50)
    nvr.events += [_event(900, BASE + 2995), _event(901, BASE + 99_999)]
    second = await manager.events_history(limit=50, before=first.next_before)

    assert [row["id"] for row in second.rows] == [f"e{n:05}" for n in range(249, 199, -1)]


@pytest.mark.asyncio
async def test_a_filter_that_drops_rows_still_fills_the_page() -> None:
    events = [_event(n, BASE + n, score=95 if n % 9 == 0 else 60) for n in range(2000)]
    manager, _ = _manager(events)

    pages = await _walk(manager.smart_detections_history, limit=50, min_confidence=90)

    assert [len(page) for page in pages] == [50, 50, 50, 50, 23]


@pytest.mark.asyncio
async def test_a_rare_match_ends_the_read_early_but_not_the_history(monkeypatch) -> None:
    monkeypatch.setattr(event_history, "_BATCH_MAX", 200)
    monkeypatch.setattr(event_history, "_BATCHES", 3)
    # Every batch edge falls among events that share a start time.
    events = [_event(n, BASE + n // 3, score=99 if n == 4 else 60) for n in range(2000)]
    manager, nvr = _manager(events)

    page = await manager.smart_detections_history(limit=50, min_confidence=90)
    assert page.rows == []
    assert page.next_before is not None
    assert len(nvr.requests) == 3

    pages = await _walk(manager.smart_detections_history, limit=50, min_confidence=90)
    assert [id_ for rows in pages for id_ in rows] == ["e00004"]


@pytest.mark.asyncio
async def test_a_slow_read_stops_early_and_can_continue(monkeypatch) -> None:
    monkeypatch.setattr(event_history, "_SECONDS", -1.0)
    manager, nvr = _manager([_event(n, BASE + n, score=99 if n == 4 else 60) for n in range(400)])

    pages = await _walk(manager.smart_detections_history, limit=50, min_confidence=90)

    assert [id_ for rows in pages for id_ in rows] == ["e00004"]
    assert len(nvr.requests) == len(pages) > 1


def _ids(pages: list[list[str]]) -> list[str]:
    return [id_ for page in pages for id_ in page]


def _expected(events: list[dict]) -> list[str]:
    return [event["id"] for event in sorted(events, key=lambda e: (e["start"], e["id"]), reverse=True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [20, 100, 200])
@pytest.mark.parametrize("newer", [0, 3])
async def test_a_start_time_shared_by_more_than_one_batch_is_read_whole(limit, newer) -> None:
    events = [_event(n, BASE) for n in range(450)]
    events += [_event(900 + n, BASE - 1 - n) for n in range(5)] + [_event(800 + n, BASE + 1 + n) for n in range(newer)]
    manager, _ = _manager(events)

    assert _ids(await _walk(manager.events_history, limit=limit)) == _expected(events)


@pytest.mark.asyncio
async def test_slow_reads_move_past_a_shared_start_time(monkeypatch) -> None:
    monkeypatch.setattr(event_history, "_SECONDS", -1.0)
    events = [_event(n, BASE, score=60) for n in range(99)] + [_event(200 + n, BASE - 1) for n in range(120)]
    manager, _ = _manager(events)

    pages = await _walk(manager.smart_detections_history, limit=50, min_confidence=90)

    assert _ids(pages) == _expected(events[99:])


@pytest.mark.asyncio
async def test_more_at_one_start_time_than_the_largest_batch_is_read_whole(monkeypatch) -> None:
    monkeypatch.setattr(event_history, "_BATCH_MAX", 200)
    events = [_event(n, BASE) for n in range(700)] + [_event(900, BASE - 1)]
    manager, nvr = _manager(events)

    assert _ids(await _walk(manager.events_history, limit=100)) == _expected(events)
    assert max(request.get("offset", 0) for request in nvr.requests) == 600


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [50, 100, 200])
async def test_a_recorder_clock_ahead_of_this_host_hides_nothing(limit) -> None:
    events = [_event(n, int(time.time() * 1000) + 3_600_000 + n) for n in range(250)]
    manager, _ = _manager(events)

    assert _ids(await _walk(manager.events_history, limit=limit)) == _expected(events)


@pytest.mark.asyncio
async def test_filters_reach_the_nvr() -> None:
    manager, nvr = _manager([])
    await manager.events_history(limit=5, event_type="smart_detect", camera_id="cam-1")
    await manager.events_history(limit=5, event_type="automationDeleted")
    await manager.smart_detections_history(limit=5, detection_type="license_plate", camera_id="cam-1")

    assert nvr.requests[0]["types"] == ["smartDetectZone"]
    assert nvr.requests[0]["cameras"] == ["cam-1"]
    assert nvr.requests[1]["types"] == ["automationDeleted"]
    assert nvr.requests[2]["types"] == ["smartDetectZone", "smartDetectLine"]
    assert nvr.requests[2]["smartDetectTypes"] == ["licensePlate"]


@pytest.mark.asyncio
async def test_smart_detections_use_the_configured_confidence() -> None:
    nvr = _Nvr([_event(1, BASE, score=60), _event(2, BASE + 1, score=80)])
    manager = EventManager(SimpleNamespace(client=nvr), {"smart_detection_min_confidence": 70})

    assert [row["id"] for row in (await manager.smart_detections_history(limit=5)).rows] == ["e00002"]
    assert len((await manager.smart_detections_history(limit=5, min_confidence=0)).rows) == 2


@pytest.mark.asyncio
async def test_zero_limit_reads_nothing() -> None:
    manager, nvr = _manager([_event(1, BASE)])
    assert await manager.events_history(limit=0, before=EventPosition(BASE, "x")) == ([], None)
    assert nvr.requests == []
