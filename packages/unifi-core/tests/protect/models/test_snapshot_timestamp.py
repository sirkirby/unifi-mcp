"""parse_snapshot_timestamp: the one parser behind the MCP tool and the API action."""

from datetime import datetime, timedelta, timezone

import pytest
from unifi_core.protect.models._validators import parse_snapshot_timestamp


@pytest.mark.parametrize(
    "value",
    ["2026-01-15T14:30:00Z", "2026-01-15T15:30:00+01:00", "2026-01-15T14:30:00", "  2026-01-15T14:30:00Z  "],
)
def test_parses_iso_8601_and_reads_naive_as_utc(value):
    parsed = parse_snapshot_timestamp(value, include_image=True)
    assert parsed == datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc)
    assert parsed.tzinfo is timezone.utc


@pytest.mark.parametrize(
    "value",
    [
        "yesterday",
        "",
        "2026-13-45T99:00:00Z",
        "1700000000",
        "0001-01-01T00:00:00+05:00",
        "9999-12-31T23:59:59-05:00",
        None,
        1700000000,
    ],
)
def test_refuses_unparseable_without_quoting_it(value):
    with pytest.raises(ValueError, match="invalid timestamp: expected ISO 8601") as excinfo:
        parse_snapshot_timestamp(value, include_image=True)
    assert excinfo.value.__cause__ is None
    if value:
        assert str(value) not in str(excinfo.value)


def test_refuses_future_without_quoting_it():
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    with pytest.raises(ValueError, match="timestamp is in the future") as excinfo:
        parse_snapshot_timestamp(future, include_image=True)
    assert future not in str(excinfo.value)


def test_requires_include_image():
    with pytest.raises(ValueError, match="timestamp requires include_image=true"):
        parse_snapshot_timestamp("2026-01-15T14:30:00Z", include_image=False)
