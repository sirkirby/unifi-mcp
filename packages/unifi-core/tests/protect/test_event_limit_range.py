"""The NVR refuses a limit above 100 unless both ends of the time range are sent."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from uiprotect.api import ProtectApiClient
from unifi_core.protect.managers.event_manager import EventManager

EARLIER = datetime(2026, 3, 15, tzinfo=timezone.utc)
LATER = datetime(2026, 3, 16, tzinfo=timezone.utc)


def _ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


class _Nvr:
    """Answers event requests by the NVR's own rule, behind uiprotect's real request code."""

    _minimum_score = 0
    get_events = ProtectApiClient.get_events
    get_events_raw = ProtectApiClient.get_events_raw

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.bootstrap = SimpleNamespace(cameras={})

    async def api_request_list(self, url: str, params: dict) -> list:
        assert url == "events"
        self.requests.append(params)
        if params["limit"] > 100 and not ("start" in params and "end" in params):
            raise RuntimeError("400: `start` and `end` are both required unless a valid `limit` is passed (1-100).")
        return []


QUERIES = [
    ("list_events", {}),
    ("list_events", {"event_type": "motion"}),
    ("list_events", {"event_type": "automationDeleted"}),
    ("list_events", {"camera_id": "camera"}),
    ("list_events", {"metadata_fields": ["*"]}),
    ("list_smart_detections", {}),
    ("list_smart_detections", {"detection_type": "person"}),
    ("list_smart_detections", {"detection_type": "drone"}),
    ("list_smart_detections", {"camera_id": "camera"}),
    ("list_smart_detections", {"metadata_fields": ["*"]}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [{}, {"start": EARLIER}, {"end": LATER}, {"start": EARLIER, "end": LATER}])
@pytest.mark.parametrize(("method", "filters"), QUERIES)
async def test_large_limit_is_one_request_the_nvr_accepts(method, filters, window) -> None:
    nvr = _Nvr()
    before = _ms(datetime.now(timezone.utc))
    await getattr(EventManager(SimpleNamespace(client=nvr)), method)(limit=101, **filters, **window)

    (request,) = nvr.requests
    assert request["limit"] == 101
    assert request["start"] == (_ms(EARLIER) if "start" in window else 0)
    if "end" in window:
        assert request["end"] == _ms(LATER)
    else:
        assert request["end"] >= before


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "filters"), QUERIES)
async def test_small_limit_adds_no_range(method, filters) -> None:
    nvr = _Nvr()
    await getattr(EventManager(SimpleNamespace(client=nvr)), method)(limit=100, **filters)

    (request,) = nvr.requests
    assert "start" not in request
    assert "end" not in request
