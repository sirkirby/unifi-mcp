"""Network 11 statistics engine, read in the shape of the legacy reports.

Network 11 moved time-series statistics to a new engine. On those
controllers ``GET /v2/api/stats/source`` answers ``MODERN`` and the legacy
``stat/report/*`` endpoints no longer return data. History lives behind
``/v2/api/stats/recent/series`` instead: one series per schema
(``wanBySite``, ``wirelessBySiteByDevice``, ...), rows keyed by a site UUID
and, for device schemas, a device MAC (``clientId``, also a MAC, for client
schemas).

The stats tools and the API server read the legacy report rows, so this
module turns series points into those rows: renamed fields, one row per
requested granularity bucket, with ``time`` in epoch milliseconds.

The window is requested as a ``period`` ending at ``end`` rather than
``start``/``end``, because Network 11 releases before 11.0.89 ignore
``start``. The longest period is 30 days; further back the engine keeps
calendar-month buckets that a request must align to in the controller's
time zone, so a longer window is refused rather than paged. The period
fixes the bucket size: HOUR and DAY return 5-minute points, WEEK hourly
points and MONTH 8-hour points. Points outside the
window are dropped, and a granularity finer than the period's buckets
yields the period's buckets.

Daily and monthly rows are cut at midnight in the site's time zone, as the
legacy reports are, not at UTC midnight. A point counts toward the bucket
its start falls in.

MONTH points are 8-hour blocks aligned to UTC (00:00, 08:00, 16:00), so
outside zones whose offset is a multiple of 8 hours a local midnight falls
inside a block and the whole block lands on one day. The engine keeps
hourly points only for about the last week: a WEEK read ending further back
returns the same 8-hour blocks. A daily or monthly read longer than a week
therefore takes the recent part of its window from hourly points
(:func:`refine_rows`), which place each hour on its own local day for any
whole-hour offset. Older days can only be as exact as the 8-hour blocks.
"""

from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from math import isfinite
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from aiounifi.models.api import ApiRequestV2

from unifi_core.exceptions import UniFiMalformedResponseError
from unifi_core.mac import mac_equal

STATS_SOURCE_MODERN = "MODERN"
PORT_SCHEMA = "portBySiteByDevice"
_PORT_COUNTERS = {
    "rxBytes": "rx_bytes",
    "txBytes": "tx_bytes",
    "rxPackets": "rx_packets",
    "txPackets": "tx_packets",
    "rxErrorPackets": "rx_errors",
    "txErrorPackets": "tx_errors",
    "rxDroppedPackets": "rx_dropped",
    "txDroppedPackets": "tx_dropped",
}

_HOUR_MS = 3_600_000
_PERIODS = (("HOUR", _HOUR_MS), ("DAY", 24 * _HOUR_MS), ("WEEK", 7 * 24 * _HOUR_MS), ("MONTH", 30 * 24 * _HOUR_MS))
_BUCKET_MS = {"5minutes": 300_000, "hourly": _HOUR_MS, "daily": 24 * _HOUR_MS}
WEEK_MS = _PERIODS[2][1]


class StatsApiRequest(ApiRequestV2):
    """A request under ``/v2/api/stats``, which is controller-wide, not site-scoped."""

    def full_path(self, site: str, is_unifi_os: bool) -> str:
        if is_unifi_os:
            return f"/proxy/network/v2/api/stats{self.path}"
        return f"/v2/api/stats{self.path}"


def source_from_response(response: Any) -> Optional[str]:
    """Read the engine name from a ``/stats/source`` response."""
    value = response[0] if isinstance(response, list) and response else response
    return value.upper() if isinstance(value, str) else None


def period_for_window(start_ms: int, end_ms: int) -> str:
    """The shortest series period that covers ``start_ms``..``end_ms``."""
    span = end_ms - start_ms
    for name, length in _PERIODS:
        if span <= length:
            return name
    return _PERIODS[-1][0]


def window_fits(start_ms: int, end_ms: int) -> bool:
    """Whether one series request covers the window: the longest period is 30 days."""
    return end_ms - start_ms <= _PERIODS[-1][1]


def series_path(
    schema: str,
    period: str,
    end_ms: int,
    *,
    device_mac: Optional[str] = None,
    client_mac: Optional[str] = None,
    projection: Optional[str] = None,
) -> str:
    """Build a ``/recent/series`` path. MACs must already be normalized."""
    path = f"/recent/series?schema={schema}&period={period}&end={int(end_ms)}"
    if device_mac:
        path += f"&filter=deviceMac.eq('{device_mac}')"
    elif client_mac:
        path += f"&filter=clientId.eq('{client_mac}')"
    if projection:
        path += f"&projection={projection}"
    return path


def series_rows(response: Any, *, site_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """The keyed rows of a series response, limited to ``site_id`` when given."""
    rows = [row for row in response if isinstance(row, dict)] if isinstance(response, list) else []
    if site_id is not None:
        rows = [row for row in rows if row.get("siteId") == site_id]
    return rows


def supports_port_history(schemas: Any) -> bool:
    """A device-wide traffic schema alone cannot answer per-port queries."""
    if not isinstance(schemas, list):
        raise UniFiMalformedResponseError("Invalid statistics schema list.")
    for schema in schemas:
        if not isinstance(schema, dict) or schema.get("name") != PORT_SCHEMA:
            continue
        for group in schema.get("nested") or []:
            if isinstance(group, dict) and group.get("name") == "byPort":
                return "portIdx" in (group.get("keys") or []) and bool(
                    _PORT_COUNTERS.keys() & (group.get("values") or [])
                )
    return False


def check_port_rows(response: Any) -> None:
    """Refuse a port series response with a row that cannot be placed.

    A row without its site or device would be filtered out as another one's, and
    the port would then report a gap where the controller sent data.
    """
    if not isinstance(response, list) or not all(
        isinstance(row, dict) and isinstance(row.get("siteId"), str) and isinstance(row.get("deviceMac"), str)
        for row in response
    ):
        raise UniFiMalformedResponseError("Invalid port statistics series response.")


def port_history(
    rows: Iterable[Mapping[str, Any]], device_mac: str, port_indices: List[int], start_ms: int, end_ms: int
) -> List[Dict[str, Any]]:
    """Keep native per-port samples and the uncovered ranges in [start_ms, end_ms).

    The aggregate report reducer rounds counters and folds points into buckets.
    Here a missing port, even on a point reporting its peers, must leave a gap.
    """
    samples: Dict[int, List[Dict[str, Any]]] = {idx: [] for idx in port_indices}
    for row in rows:
        # The controller-wide query filter alone is not a scope guarantee.
        if not mac_equal(row.get("deviceMac"), device_mac):
            continue
        if not isinstance(row.get("series"), list):
            raise UniFiMalformedResponseError("Missing port statistics series.")
        for point in row["series"]:
            timestamp = point.get("timestamp") if isinstance(point, dict) else None
            if type(timestamp) is not int:
                raise UniFiMalformedResponseError("Invalid port sample timestamp.")
            if not start_ms <= timestamp < end_ms:
                continue
            duration = point.get("duration")
            ports = point.get("byPort")
            if ports is None:
                continue
            if not isinstance(ports, list):
                raise UniFiMalformedResponseError("Invalid nested port statistics.")
            for port in ports:
                idx = port.get("portIdx") if isinstance(port, dict) else None
                if type(idx) is not int or idx not in samples:
                    continue
                counters = {
                    name: value
                    for key, name in _PORT_COUNTERS.items()
                    if type(value := port.get(key)) in (int, float) and isfinite(value)
                }
                if not counters:
                    continue
                if type(duration) is not int or duration <= 0:
                    raise UniFiMalformedResponseError("Invalid port sample duration.")
                samples[idx].append(
                    {
                        "timestamp_ms": timestamp,
                        "duration_ms": duration,
                        "partial": duration < _BUCKET_MS["5minutes"] or timestamp + duration > end_ms,
                        **counters,
                    }
                )

    result = []
    for idx, points in samples.items():
        points.sort(key=lambda p: p["timestamp_ms"])
        cursor = start_ms
        gaps = []
        for sample in points:
            timestamp = sample["timestamp_ms"]
            if timestamp < cursor:
                raise UniFiMalformedResponseError("Overlapping port samples cannot be attributed unambiguously.")
            if timestamp > cursor:
                gaps.append({"start_ms": cursor, "end_ms": timestamp})
            cursor = timestamp + sample["duration_ms"]
        if cursor < end_ms:
            gaps.append({"start_ms": cursor, "end_ms": end_ms})
        covered = end_ms - start_ms - sum(g["end_ms"] - g["start_ms"] for g in gaps)
        result.append({"port_idx": idx, "covered_ms": covered, "gaps": gaps, "samples": points})
    return result


def _reducer(field: str) -> Callable[[List[Tuple[float, float]]], float]:
    """How ``(value, duration)`` points of one metric combine into a coarser bucket.

    The engine spreads counters across its points, so byte and packet points
    carry fractions; their sums are rounded to the whole numbers the legacy
    reports hold. Averages are weighted by each point's duration, because a
    bucket can mix hourly and 8-hour points (see :func:`refine_rows`).
    """
    if field.endswith(("Bytes", "Packets")):
        return lambda points: round(sum(value for value, _ in points))
    if field.startswith("max") or field.startswith("distinct") or field.endswith("S"):
        return lambda points: max(value for value, _ in points)
    return lambda points: sum(value * weight for value, weight in points) / sum(weight for _, weight in points)


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def _point_weight(point: Mapping[str, Any]) -> float:
    """A point's duration, the weight of its averages; 1 when it reports none."""
    duration = point.get("duration")
    if _is_finite_number(duration) and duration > 0:
        return duration
    return 1


def _bucket_start(timestamp: int, granularity: str, tz: tzinfo = timezone.utc) -> int:
    """The start of the bucket holding ``timestamp``; days and months begin at midnight in ``tz``."""
    if granularity in ("daily", "monthly"):
        moment = datetime.fromtimestamp(timestamp / 1000, tz=tz)
        day = 1 if granularity == "monthly" else moment.day
        return int(datetime(moment.year, moment.month, day, tzinfo=tz).timestamp() * 1000)
    size = _BUCKET_MS[granularity]
    return timestamp - timestamp % size


def _point_values(point: Mapping[str, Any], fields: Mapping[str, str], nested: Optional[Tuple[str, str]]):
    """Yield ``(legacy name, series name, value)`` for each metric of one series point."""
    for source, target in fields.items():
        value = point.get(source)
        if _is_finite_number(value):
            yield target, source, value
    if nested:
        group, key = nested
        for entry in point.get(group) or []:
            if not isinstance(entry, dict) or not isinstance(entry.get(key), str):
                continue
            for source, target in fields.items():
                value = entry.get(source)
                if _is_finite_number(value):
                    yield f"{entry[key]}-{target}", source, value


def legacy_rows(
    rows: Iterable[Mapping[str, Any]],
    fields: Mapping[str, str],
    *,
    start_ms: int,
    end_ms: int,
    granularity: str,
    nested: Optional[Tuple[str, str]] = None,
    tz: tzinfo = timezone.utc,
) -> Dict[int, Dict[str, Any]]:
    """Fold series points into legacy report rows, keyed by bucket start.

    ``fields`` maps series metric names to legacy report names. ``nested``
    names a nested group and its key (``("byRadioBand", "radioBand")``),
    whose metrics become ``<key value>-<legacy name>``, as the legacy AP
    report spells per-band counters (``ng-num_sta``). ``tz`` is the site's
    time zone, where daily and monthly buckets begin.
    """
    collected: Dict[int, Dict[str, Tuple[str, List[Tuple[float, float]]]]] = {}
    for row in rows:
        for point in row.get("series") or []:
            timestamp = point.get("timestamp") if isinstance(point, dict) else None
            if type(timestamp) is not int or not start_ms <= timestamp < end_ms:
                continue
            bucket = collected.setdefault(_bucket_start(timestamp, granularity, tz), {})
            weight = _point_weight(point)
            for target, source, value in _point_values(point, fields, nested):
                bucket.setdefault(target, (source, []))[1].append((value, weight))
    folded: Dict[int, Dict[str, Any]] = {}
    for bucket_start, metrics in collected.items():
        folded[bucket_start] = {target: _reducer(source)(values) for target, (source, values) in metrics.items()}
    return folded


def merge_rows(
    *parts: Mapping[int, Mapping[str, Any]], extra: Optional[Mapping[str, Any]] = None
) -> List[Dict[str, Any]]:
    """Merge folded rows from several schemas into time-ordered report rows."""
    merged: Dict[int, Dict[str, Any]] = {}
    for part in parts:
        for bucket_start, values in part.items():
            merged.setdefault(bucket_start, {"time": bucket_start, **(extra or {})}).update(values)
    for row in merged.values():
        if "bytes" not in row and ("rx_bytes" in row or "tx_bytes" in row):
            row["bytes"] = row.get("rx_bytes", 0) + row.get("tx_bytes", 0)
    return [merged[key] for key in sorted(merged)]


def needs_recent_detail(start_ms: int, end_ms: int, granularity: str) -> bool:
    """Whether a read should take its last week from hourly points (see :func:`refine_rows`).

    Only daily and monthly rows over windows longer than a week need it: shorter
    windows already read hourly or finer points, and hourly rows over a longer
    window keep the period's 8-hour buckets.
    """
    return granularity in ("daily", "monthly") and end_ms - start_ms > WEEK_MS


def _row_identity(row: Mapping[str, Any]) -> Tuple[Tuple[str, Any], ...]:
    return tuple(
        sorted(
            (key, value)
            for key, value in row.items()
            if key != "series" and (value is None or isinstance(value, (str, int, float, bool)))
        )
    )


def _timestamps(points: Iterable[Any]) -> List[int]:
    return [p["timestamp"] for p in points if isinstance(p, dict) and type(p.get("timestamp")) is int]


def refine_rows(coarse: Iterable[Mapping[str, Any]], fine: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Replace the tail of each coarse series with the finer points that cover it.

    Rows match by their keys (site, device or client). For each one the
    switch happens at the first coarse point that starts at or after the
    first fine point, so the coarse block before it ends where the fine
    points take over and no span is counted twice. A row with no coarse
    point at or after that time keeps its coarse series; a row only the
    fine read reports is kept whole.
    """
    fine_by_identity: Dict[Tuple[Tuple[str, Any], ...], List[Any]] = {}
    fine_rows: Dict[Tuple[Tuple[str, Any], ...], Mapping[str, Any]] = {}
    for row in fine:
        identity = _row_identity(row)
        fine_by_identity.setdefault(identity, []).extend(row.get("series") or [])
        fine_rows.setdefault(identity, row)

    refined: List[Dict[str, Any]] = []
    for row in coarse:
        identity = _row_identity(row)
        coarse_points = list(row.get("series") or [])
        fine_points = fine_by_identity.pop(identity, None)
        fine_starts = _timestamps(fine_points or [])
        if not fine_starts:
            refined.append(dict(row))
            continue
        first_fine = min(fine_starts)
        cut = min((t for t in _timestamps(coarse_points) if t >= first_fine), default=None)
        if cut is None:
            refined.append(dict(row))
            continue
        series = [
            point
            for point in coarse_points
            if isinstance(point, dict) and type(point.get("timestamp")) is int and point["timestamp"] < cut
        ]
        series += [point for point in _unique_by_timestamp(fine_points or []) if point["timestamp"] >= cut]
        refined.append({**row, "series": series})
    for identity, points in fine_by_identity.items():
        refined.append({**fine_rows[identity], "series": _unique_by_timestamp(points)})
    return refined


def _unique_by_timestamp(points: Iterable[Any]) -> List[Any]:
    """Points in order, keeping the first one at each timestamp."""
    seen: set = set()
    unique = []
    for point in points:
        stamp = point.get("timestamp") if isinstance(point, dict) else None
        if type(stamp) is int and stamp not in seen:
            seen.add(stamp)
            unique.append(point)
    return unique
