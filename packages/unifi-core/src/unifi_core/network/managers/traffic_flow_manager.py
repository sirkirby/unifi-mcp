"""Manager for UniFi Network Traffic Flows (private v2 /traffic-flows endpoint).

Read-only. Results are cached with a short ~45s TTL keyed on the full query
body (sorted JSON) and the active site, matching the 60s alerts-cache precedent
used by upstream stats managers. Mirrors the ApiRequestV2 pattern used by
event_manager for /system-log.
"""

import json
import logging
from typing import Any, Dict, Protocol

from aiounifi.models.api import ApiRequestV2

from unifi_core.exceptions import UniFiAuthError
from unifi_core.mac import canonical_mac, looks_like_mac
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.network.models.traffic_flows import (
    DPI_NAMES_API_KEY_REQUIRED,
    DPI_NAMES_CATALOGUE_UNAVAILABLE,
    TrafficFlowQuery,
    dpi_name_resolution_unavailable,
    enrich_traffic_flow_statistics_dpi_names,
    traffic_flow_from_controller,
    traffic_flow_statistics_from_controller,
)

logger = logging.getLogger(__name__)

_FLOWS_CACHE_TTL = 45  # seconds; short-lived, matching the 60s alerts-cache precedent

# Network 11.0.104 serves at most this many rows for one query: the page after the
# last one comes back empty with has_next false and or_more false, and the count
# reads 5,000 or over (5,126 in measurement). Network 11.1.56 serves every row of a
# larger window, so on a page with more after it only a count just at the cap marks
# it, and a last page marks it when its rows end before the count.
#
# A response with or_more set counts only a lower bound. Network 11.1.58 sets it for
# a window above 10,000 flows and raises the count as the pages advance, yet serves
# every row: the last page carries the exact count with or_more false. So a lower
# bound marks only a last page, where no page is left to hold the rest.
_RESULT_LIMIT = 5000
_RESULT_LIMIT_MARGIN = 100

# Periods accepted by /traffic-flow-latest-statistics (the UI's 1h/1D/1W/1M).
_STATISTICS_PERIODS = ("HOUR", "DAY", "WEEK", "MONTH")


class UnknownSourceHost(ValueError):
    """A ``source_host`` filter name that matched no host in filter data or the client list.

    A ``ValueError``, so callers that already catch one keep working. ``name`` is
    the caller's own value; a surface that answers with fixed text names only
    the filter.
    """

    def __init__(self, name: str) -> None:
        super().__init__(f"source_host {name!r} matched no host in traffic-flow filter data or the client list")
        self.name = name


class DpiCatalogProvider(Protocol):
    """Narrow dependency used for read-only traffic-flow DPI annotation."""

    async def get_full_dpi_catalog(self) -> Dict[str, list[dict[str, Any]]]: ...


class ClientListProvider(Protocol):
    """Narrow dependency used to resolve names the flow filter-data omits."""

    async def get_clients(self, include_offline: bool = False) -> list[Any]: ...


def validate_statistics_period(period: str) -> str:
    """Normalize and validate a traffic-flow statistics period."""
    normalized = (period or "").upper()
    if normalized not in _STATISTICS_PERIODS:
        raise ValueError(f"period must be one of {', '.join(_STATISTICS_PERIODS)}")
    return normalized


# User-facing filter arrays (populated from TrafficFlowQuery).
_FILTER_FIELDS = (
    "risk",
    "action",
    "direction",
    "protocol",
    "service",
    "source_mac",
    "source_ip",
    "source_host",
    "source_network_id",
    "source_port",
    "destination_domain",
    "destination_ip",
    "destination_port",
    "destination_region",
)
# Remaining array fields the endpoint expects present in the body; not exposed
# as filters in v1, so always sent as empty arrays.
_ALL_ARRAY_FIELDS = _FILTER_FIELDS + (
    "policy",
    "policy_type",
    "source_domain",
    "source_zone_id",
    "source_region",
    "destination_host",
    "destination_mac",
    "destination_network_id",
    "destination_zone_id",
    "in_network_id",
    "out_network_id",
    "next_ai_query",
    "except_for",
)


class TrafficFlowManager:
    """Reads completed traffic flows from the controller's private v2 API."""

    def __init__(
        self,
        connection_manager: ConnectionManager,
        dpi_manager: DpiCatalogProvider | None = None,
        client_manager: ClientListProvider | None = None,
    ):
        self._connection = connection_manager
        self._dpi_manager = dpi_manager
        self._client_manager = client_manager

    def _build_body(self, query: TrafficFlowQuery) -> Dict[str, Any]:
        if query.time_from is None or query.time_to is None:
            raise ValueError("time_from and time_to are required")
        body: Dict[str, Any] = {field: [] for field in _ALL_ARRAY_FIELDS}
        for field in _FILTER_FIELDS:
            value = getattr(query, field, None)
            if value:
                body[field] = list(value)
        body["timestampFrom"] = query.time_from
        body["timestampTo"] = query.time_to
        body["pageNumber"] = query.page_number
        body["pageSize"] = query.page_size
        body["search_text"] = query.search_text or ""
        body["skip_count"] = False
        return body

    async def _get_flow_filter_data(self) -> Dict[str, Any]:
        """Fetch /traffic-flows/filter-data, cached with the flows TTL.

        The response lists the host objects that source_host/destination_host
        filter elements must carry; Network 11 rejects plain strings there.
        """
        cache_key = f"traffic_flow_filter_data_{self._connection.site}"
        cached = self._connection.get_cached(cache_key, timeout=_FLOWS_CACHE_TTL)
        if cached is not None:
            return cached

        api_request = ApiRequestV2(method="get", path="/traffic-flows/filter-data")
        response = await self._connection.request(api_request)

        if isinstance(response, list):
            response = response[0] if response else {}
        if not isinstance(response, dict):
            response = {}

        self._connection._update_cache(cache_key, response, timeout=_FLOWS_CACHE_TTL)
        return response

    @staticmethod
    def _client_raw(client: Any) -> Dict[str, Any]:
        """Raw payload of a client-list entry, whether dict or model object."""
        if isinstance(client, dict):
            return client
        raw = getattr(client, "raw", None)
        return raw if isinstance(raw, dict) else {}

    async def _resolve_source_hosts(self, names: list[str]) -> list[Dict[str, Any]]:
        """Resolve source host/client names to minimal {"mac": ...} objects.

        Filter-data hosts are tried first; names it omits fall back to the
        client list including offline clients. A MAC-shaped entry passes
        through directly, covering devices that only carry a generated
        display name. The controller accepts a bare {"mac": ...} element,
        which keeps the POST body minimal.
        """
        resolved: list[Dict[str, Any]] = []
        seen: set[str] = set()

        def add(mac: Any) -> bool:
            """Add a usable MAC; False when the record carries none."""
            canonical = canonical_mac(mac)
            if canonical is None:
                return False
            if canonical not in seen:
                seen.add(canonical)
                resolved.append({"mac": canonical})
            return True

        hosts: list[Any] | None = None
        clients: list[Any] | None = None
        for name in names:
            if looks_like_mac(name):
                add(name)
                continue
            if hosts is None:
                # Lazy: filter-data is only needed once a real name shows up,
                # and the fetch is cached across names and queries.
                filter_data = await self._get_flow_filter_data()
                source = filter_data.get("source")
                hosts = (source.get("hosts") or []) if isinstance(source, dict) else []
            folded = name.casefold()
            matches = [
                host
                for host in hosts
                if isinstance(host, dict)
                and folded
                in {
                    str(host.get("client_name") or "").casefold(),
                    str(host.get("host_name") or "").casefold(),
                }
            ]
            # A name resolves only to a usable MAC: matching records without one fall through to the
            # client list, then fail, because an empty host filter would match every client's flows.
            if any([add(host.get("mac")) for host in matches]):
                continue
            if self._client_manager is not None:
                if clients is None:
                    clients = await self._client_manager.get_clients(include_offline=True)
                client_matches = [
                    client
                    for client in clients
                    if folded
                    in {
                        str(self._client_raw(client).get("name") or "").casefold(),
                        str(self._client_raw(client).get("hostname") or "").casefold(),
                    }
                ]
                if any([add(self._client_raw(client).get("mac")) for client in client_matches]):
                    continue
            raise UnknownSourceHost(name)
        return resolved

    async def get_traffic_flows(self, query: TrafficFlowQuery) -> Dict[str, Any]:
        """POST the query and return the full pagination envelope.

        Results are cached for ~45s keyed on the full query body and active site.
        Errors propagate to the caller; the tool layer logs and maps them.
        """
        body = self._build_body(query)
        if query.source_host:
            body["source_host"] = await self._resolve_source_hosts(query.source_host)
        cache_key = "traffic_flows_" + json.dumps(body, sort_keys=True) + f"_{self._connection.site}"
        cached = self._connection.get_cached(cache_key, timeout=_FLOWS_CACHE_TTL)
        if cached is not None:
            return cached

        api_request = ApiRequestV2(method="post", path="/traffic-flows", data=body)
        # ConnectionManager.request() returns the decoded v2 response. aiounifi's
        # ApiRequestV2.decode wraps the envelope dict as data=[envelope], so the
        # full pagination envelope arrives list-wrapped (unwrapped just below),
        # mirroring event_manager's /system-log path.
        response = await self._connection.request(api_request)

        if isinstance(response, list):
            response = response[0] if response else {}
        if not isinstance(response, dict):
            response = {}

        raw_flows = response.get("data") or []
        flows = [traffic_flow_from_controller(f).model_dump(exclude_none=True) for f in raw_flows]
        total = response.get("total_element_count", len(flows))
        or_more = response.get("or_more", False)
        page_number = response.get("page_number", query.page_number)
        has_next = response.get("has_next", False)
        counted = isinstance(total, int)
        result = {
            "flows": flows,
            "page_number": page_number,
            "total_element_count": total,
            "total_page_count": response.get("total_page_count", 1),
            "has_next": has_next,
            "or_more": or_more,
            # True when the pages may end before the window's last flow: narrow the
            # window to read the rest.
            "truncated": (bool(or_more) and not has_next)
            or (counted and _RESULT_LIMIT <= total < _RESULT_LIMIT + _RESULT_LIMIT_MARGIN)
            or (
                counted
                and not has_next
                and isinstance(page_number, int)
                and page_number * query.page_size + len(raw_flows) < total
            ),
        }
        self._connection._update_cache(cache_key, result, timeout=_FLOWS_CACHE_TTL)
        return result

    async def get_traffic_flow_statistics(self, period: str = "DAY", top: int = 10) -> Dict[str, Any]:
        """Fetch aggregated Insights > Flows statistics (latest-statistics).

        ``period`` is one of HOUR/DAY/WEEK/MONTH (the UI's 1h/1D/1W/1M); ``top``
        bounds each Top-Talker ranking (clamped 1-100). Validated client-side so
        an unknown period fails clearly instead of as an opaque controller 400.
        Cached ~45s keyed on period+top+site.
        """
        period = validate_statistics_period(period)
        top = max(1, min(int(top), 100))

        cache_key = f"traffic_flow_statistics_{period}_{top}_{self._connection.site}"
        cached = self._connection.get_cached(cache_key, timeout=_FLOWS_CACHE_TTL)
        if cached is not None:
            return cached

        api_request = ApiRequestV2(method="get", path=f"/traffic-flow-latest-statistics?period={period}&top={top}")
        response = await self._connection.request(api_request)

        # aiounifi's ApiRequestV2.decode list-wraps the response object (data=[obj]),
        # mirroring the /traffic-flows path; unwrap to the single statistics object.
        if isinstance(response, list):
            response = response[0] if response else {}
        if not isinstance(response, dict):
            response = {}

        statistics = traffic_flow_statistics_from_controller(response)
        if self._dpi_manager is None:
            statistics = dpi_name_resolution_unavailable(statistics, reason=DPI_NAMES_CATALOGUE_UNAVAILABLE)
        elif statistics.top_applications:
            try:
                dpi_catalog = await self._dpi_manager.get_full_dpi_catalog()
            except UniFiAuthError as exc:
                logger.info("Traffic-flow DPI names unresolved: %s", type(exc).__name__)
                statistics = dpi_name_resolution_unavailable(
                    statistics,
                    reason=DPI_NAMES_API_KEY_REQUIRED,
                    env_prefix=getattr(self._connection, "tls_env_prefix", None),
                )
            except Exception as exc:
                logger.warning("Failed to enrich traffic-flow DPI names: %s", type(exc).__name__)
                statistics = dpi_name_resolution_unavailable(statistics, reason=DPI_NAMES_CATALOGUE_UNAVAILABLE)
            else:
                statistics = enrich_traffic_flow_statistics_dpi_names(
                    statistics,
                    applications=dpi_catalog.get("applications", []),
                    categories=dpi_catalog.get("categories", []),
                )

        result = statistics.model_dump()
        self._connection._update_cache(cache_key, result, timeout=_FLOWS_CACHE_TTL)
        return result
