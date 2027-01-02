"""Traffic Flows reader tool for the UniFi Network MCP server.

Read-only. Queries the private v2 /traffic-flows endpoint with a historical
time window, server-side filters, and pagination. Returns one page of flows
plus pagination metadata. Stateless — no caching.
"""

import logging
import time
from typing import Annotated, Any, Dict, List, Optional

from mcp.types import ToolAnnotations
from pydantic import Field

from unifi_core.network.models.traffic_flows import TrafficFlowQuery
from unifi_network_mcp.runtime import server, traffic_flow_manager

logger = logging.getLogger(__name__)


def _as_list(value: Optional[str]) -> Optional[List[str]]:
    return [value] if value else None


def _as_port_list(value: Optional[int]) -> Optional[List[int]]:
    return [value] if value is not None else None


@server.tool(
    name="unifi_get_traffic_flows",
    permission_action="read",
    description=(
        "Query historical UniFi Traffic Flows (Insights > Flows). Returns completed flow "
        "records — source/destination (incl. ports and resolved destination domains), service, risk, "
        "action, bytes, timestamps, and an optional ips object (signature, signature_id, "
        "category_name, advanced_information) when the flow matched an IPS signature — for a time "
        "window, with server-side filtering and "
        "pagination. Supply both time_from and time_to (epoch ms) for an explicit window, or "
        "use within_hours. Read-only; one page per call (use page/total_page_count to paginate). "
        "truncated=true means the pages end before the window's last flow, so narrow the window. "
        "Some controller versions stop at 5,000 flows per query and leave medium/high-risk and "
        "blocked flows out of a broad query (no risk or action filter, or several risk values): "
        "query those with a single value."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_traffic_flows(
    within_hours: Annotated[
        int, Field(ge=1, le=8760, description="Look-back window in hours (used when time_from/time_to absent)")
    ] = 24,
    time_from: Annotated[Optional[int], Field(description="Explicit window start, epoch ms")] = None,
    time_to: Annotated[Optional[int], Field(description="Explicit window end, epoch ms")] = None,
    source_mac: Annotated[Optional[str], Field(description="Filter by source MAC")] = None,
    source_ip: Annotated[Optional[str], Field(description="Filter by source IP")] = None,
    source_name: Annotated[Optional[str], Field(description="Filter by source host/client name")] = None,
    source_network_id: Annotated[Optional[str], Field(description="Filter by source network ID")] = None,
    source_port: Annotated[Optional[int], Field(ge=0, le=65535, description="Filter by source port")] = None,
    destination_domain: Annotated[Optional[str], Field(description="Filter by destination domain")] = None,
    destination_ip: Annotated[Optional[str], Field(description="Filter by destination IP")] = None,
    destination_port: Annotated[Optional[int], Field(ge=0, le=65535, description="Filter by destination port")] = None,
    destination_region: Annotated[Optional[str], Field(description="Filter by destination region/country")] = None,
    risk: Annotated[Optional[str], Field(description="Filter by risk (low/medium/high)")] = None,
    action: Annotated[Optional[str], Field(description="Filter by action (allowed/blocked)")] = None,
    service: Annotated[Optional[str], Field(description="Filter by service")] = None,
    protocol: Annotated[Optional[str], Field(description="Filter by protocol")] = None,
    direction: Annotated[Optional[str], Field(description="Filter by direction")] = None,
    search_text: Annotated[Optional[str], Field(description="Free-text match (destination domain/host aware)")] = None,
    page: Annotated[int, Field(ge=0, description="0-based page number")] = 0,
    page_size: Annotated[int, Field(description="Rows per page (<=1000)")] = 100,
) -> Dict[str, Any]:
    """Query historical traffic flows."""
    if (time_from is None) != (time_to is None):
        return {"success": False, "error": "provide both time_from and time_to, or use within_hours"}
    if time_from is None:
        if within_hours <= 0:
            return {"success": False, "error": "within_hours must be a positive integer"}
        now_ms = int(time.time() * 1000)
        time_from = now_ms - within_hours * 3600 * 1000
        time_to = now_ms

    try:
        query = TrafficFlowQuery(
            time_from=time_from,
            time_to=time_to,
            page_number=page,
            page_size=max(1, min(page_size, 1000)),
            search_text=search_text,
            risk=_as_list(risk),
            action=_as_list(action),
            direction=_as_list(direction),
            protocol=_as_list(protocol),
            service=_as_list(service),
            source_mac=_as_list(source_mac),
            source_ip=_as_list(source_ip),
            source_host=_as_list(source_name),
            source_network_id=_as_list(source_network_id),
            source_port=_as_port_list(source_port),
            destination_domain=_as_list(destination_domain),
            destination_ip=_as_list(destination_ip),
            destination_port=_as_port_list(destination_port),
            destination_region=_as_list(destination_region),
        )
        result = await traffic_flow_manager.get_traffic_flows(query)
        return {"success": True, "site": traffic_flow_manager._connection.site, **result}
    except Exception as e:
        logger.error("Error getting traffic flows: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get traffic flows: {e}"}


@server.tool(
    name="unifi_get_traffic_flow_statistics",
    permission_action="read",
    auth="either",
    description=(
        "Aggregated UniFi Traffic Flows summary (Insights > Flows 'Flow Summary'). Returns risk and "
        "region count breakdowns plus Top-Talker rankings for a preset period: top clients, top "
        "destinations, top applications (by bytes), top blocked clients, and top blocking policies. "
        "Risk bands are low/medium/high (the UI labels these Low/Suspicious/Concerning). Application "
        "entries include best-effort DPI application/category names resolved from the controller catalogue; "
        "names remain null when the catalogue is unavailable or has no matching entry, and "
        "dpi_name_resolution says which (status resolved/partial/unresolved/unavailable, with a fixed "
        "reason such as network_api_key_required and a remediation). The returned "
        "application_id is the low V2 traffic-flow application ID, not the Integration API compound ID. "
        "These IDs are scoped to the V2 traffic-flow tool family — do not pass them to Integration API DPI "
        "tools. Read-only."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)
async def get_traffic_flow_statistics(
    period: Annotated[str, Field(description="Time window: HOUR, DAY, WEEK, or MONTH")] = "DAY",
    top: Annotated[int, Field(description="Entries per ranking (1-100)")] = 10,
) -> Dict[str, Any]:
    """Query aggregated traffic-flow statistics."""
    try:
        result = await traffic_flow_manager.get_traffic_flow_statistics(period=period, top=top)
        return {"success": True, "site": traffic_flow_manager._connection.site, **result}
    except ValueError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        logger.error("Error getting traffic flow statistics: %s", e, exc_info=True)
        return {"success": False, "error": f"Failed to get traffic flow statistics: {e}"}
