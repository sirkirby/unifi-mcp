"""Strawberry types for network/traffic-flows.

Read shape emitted by ``TrafficFlowManager.get_traffic_flows()`` (LIST). Each
flow dict comes from ``traffic_flow_from_controller(...).model_dump(
exclude_none=True)`` and carries scalar fields plus ``source`` / ``destination``
endpoint sub-objects.

- ``TrafficFlowEndpoint`` — one side of a flow (source or destination).
- ``TrafficFlow`` — a single traffic-flow record.
- ``TrafficFlowPage`` — paginated wrapper around ``TrafficFlow`` items.

Each type's ``from_manager_output(raw)`` classmethod shapes the manager dict
into the type; ``to_dict()`` exposes the dict contract the REST routes return.

The controller's policy dicts vary by firmware, so ``TrafficFlowPolicy`` projects
only the stable string keys and reports anything else as null.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import strawberry

from unifi_api.graphql.scalars import BigInt


def _get(obj: Any, *keys: str, default: Any = None) -> Any:
    """Return the first non-None value among ``keys`` (dict input), else ``default``.

    Matches the variadic helper convention in ``session.py`` so field aliases can
    be added by listing extra keys rather than changing the signature.
    """
    if not isinstance(obj, dict):
        return default
    for k in keys:
        v = obj.get(k)
        if v is not None:
            return v
    return default


@strawberry.type(description="One side (source or destination) of a traffic flow.")
class TrafficFlowEndpoint:
    name: str | None
    mac: str | None
    ip: str | None
    port: int | None
    network_name: str | None
    zone_name: str | None
    region: str | None = strawberry.field(
        description="Region (uppercase country code) the controller records for the address; null if none."
    )
    domains: list[str]

    @classmethod
    def from_manager_output(cls, obj: Any) -> "TrafficFlowEndpoint":
        return cls(
            name=_get(obj, "name"),
            mac=_get(obj, "mac"),
            ip=_get(obj, "ip"),
            port=_get(obj, "port"),
            network_name=_get(obj, "network_name"),
            zone_name=_get(obj, "zone_name"),
            region=_get(obj, "region"),
            domains=_get(obj, "domains", default=[]),
        )


@strawberry.type(description="A policy that matched a traffic flow.")
class TrafficFlowPolicy:
    id: str | None
    type: str | None = strawberry.field(description="Policy type, such as FIREWALL or INTRUSION_PREVENTION.")
    internal_type: str | None = strawberry.field(description="Policy subtype, such as SIGNATURE or CONNTRACK.")
    name: str | None
    ips_category: str | None = strawberry.field(description="IPS category; null unless the policy is an IPS match.")

    @classmethod
    def from_manager_output(cls, obj: Any) -> "TrafficFlowPolicy":
        def text(key: str) -> str | None:
            value = _get(obj, key)
            return value if isinstance(value, str) else None

        return cls(
            id=text("id"),
            type=text("type"),
            internal_type=text("internal_type"),
            name=text("name"),
            ips_category=text("ips_category"),
        )


@strawberry.type(description="IPS signature details for a traffic flow matched by intrusion prevention.")
class TrafficFlowIps:
    signature: str | None = strawberry.field(description="Matched IPS signature; null if none.")
    signature_id: BigInt | None = strawberry.field(description="IPS signature ID; null if none.")
    category_name: str | None = strawberry.field(description="IPS category name; null if none.")
    advanced_information: str | None = strawberry.field(description="IPS alert details; null if none.")

    @classmethod
    def from_manager_output(cls, obj: Any) -> "TrafficFlowIps | None":
        def text(key: str) -> str | None:
            value = _get(obj, key)
            return value if isinstance(value, str) else None

        signature_id = _get(obj, "signature_id")
        ips = cls(
            signature=text("signature"),
            signature_id=signature_id if type(signature_id) is int else None,
            category_name=text("category_name"),
            advanced_information=text("advanced_information"),
        )
        return ips if any(value is not None for value in asdict(ips).values()) else None


@strawberry.type(description="A single UniFi traffic-flow record.")
class TrafficFlow:
    id: str | None
    action: str | None
    risk: str | None
    service: str | None
    protocol: str | None
    direction: str | None
    count: int | None
    duration_milliseconds: int | None
    time: BigInt | None
    flow_start_time: BigInt | None
    flow_end_time: BigInt | None
    bytes_total: BigInt | None
    bytes_rx: BigInt | None
    bytes_tx: BigInt | None
    source: TrafficFlowEndpoint
    destination: TrafficFlowEndpoint
    policies: list[TrafficFlowPolicy]
    ips: TrafficFlowIps | None = strawberry.field(
        description="IPS signature details when the flow matched an IPS policy; null otherwise."
    )

    @classmethod
    def render_hint(cls, kind: str) -> dict:
        return {
            "kind": kind,
            "primary_key": "id",
            "display_columns": [
                "time",
                "source",
                "destination",
                "service",
                "risk",
                "action",
            ],
            "sort_default": "time:desc",
        }

    @classmethod
    def from_manager_output(cls, record: Any) -> "TrafficFlow":
        return cls(
            id=_get(record, "id"),
            action=_get(record, "action"),
            risk=_get(record, "risk"),
            service=_get(record, "service"),
            protocol=_get(record, "protocol"),
            direction=_get(record, "direction"),
            count=_get(record, "count"),
            duration_milliseconds=_get(record, "duration_milliseconds"),
            time=_get(record, "time"),
            flow_start_time=_get(record, "flow_start_time"),
            flow_end_time=_get(record, "flow_end_time"),
            bytes_total=_get(record, "bytes_total"),
            bytes_rx=_get(record, "bytes_rx"),
            bytes_tx=_get(record, "bytes_tx"),
            source=TrafficFlowEndpoint.from_manager_output(_get(record, "source")),
            destination=TrafficFlowEndpoint.from_manager_output(_get(record, "destination")),
            policies=[TrafficFlowPolicy.from_manager_output(p) for p in _get(record, "policies", default=[])],
            ips=TrafficFlowIps.from_manager_output(_get(record, "ips")),
        )

    def to_dict(self) -> dict:
        return asdict(self)


@strawberry.type(description="Paginated page of UniFi traffic flows.")
class TrafficFlowPage:
    items: list[TrafficFlow]
    next_cursor: str | None = None
    truncated: bool = strawberry.field(
        default=False,
        description=(
            "True when the controller stopped before the window's last flow; narrow the window to read the rest."
        ),
    )


# ---------------------------------------------------------------------------
# Traffic-flow statistics (Insights > Flows "Flow Summary")
#
# Mirrors ``TrafficFlowManager.get_traffic_flow_statistics()``. Count-by-risk /
# region maps are exposed as ``JSON`` scalars (dynamic key sets); the Top-Talker
# rankings are enumerated sub-types.
# ---------------------------------------------------------------------------


@strawberry.type(description="A client in a traffic-flow Top-Talkers ranking.")
class TrafficFlowTopClient:
    count: int | None
    client_mac: str | None
    client_name: str | None

    @classmethod
    def from_manager_output(cls, obj: Any) -> "TrafficFlowTopClient":
        return cls(
            count=_get(obj, "count"),
            client_mac=_get(obj, "client_mac"),
            client_name=_get(obj, "client_name"),
        )


@strawberry.type(description="A destination in a traffic-flow Top-Talkers ranking.")
class TrafficFlowTopDestination:
    count: int | None
    destination: str | None
    most_frequent_region: str | None

    @classmethod
    def from_manager_output(cls, obj: Any) -> "TrafficFlowTopDestination":
        return cls(
            count=_get(obj, "count"),
            destination=_get(obj, "destination"),
            most_frequent_region=_get(obj, "most_frequent_region"),
        )


@strawberry.type(description="An application in a traffic-flow Top-Talkers ranking (by bytes).")
class TrafficFlowTopApplication:
    application_id: int | None = strawberry.field(
        description=(
            "Low V2 traffic-flow application ID. Scoped to the V2 traffic-flow tool family; "
            "do not pass it to Integration API DPI tools."
        )
    )
    category_id: int | None = strawberry.field(
        description=(
            "V2 traffic-flow category ID used for one-way name annotation. Scoped to the V2 "
            "traffic-flow tool family; do not pass it to Integration API DPI tools."
        )
    )
    bytes: BigInt | None
    application_name: str | None
    category_name: str | None

    @classmethod
    def from_manager_output(cls, obj: Any) -> "TrafficFlowTopApplication":
        return cls(
            application_id=_get(obj, "application_id"),
            category_id=_get(obj, "category_id"),
            bytes=_get(obj, "bytes"),
            application_name=_get(obj, "application_name"),
            category_name=_get(obj, "category_name"),
        )


@strawberry.type(description="A policy in a traffic-flow blocked-flow ranking.")
class TrafficFlowTopPolicy:
    count: int | None
    policy_id: str | None
    policy_name: str | None
    policy_type: str | None

    @classmethod
    def from_manager_output(cls, obj: Any) -> "TrafficFlowTopPolicy":
        return cls(
            count=_get(obj, "count"),
            policy_id=_get(obj, "policy_id"),
            policy_name=_get(obj, "policy_name"),
            policy_type=_get(obj, "policy_type"),
        )


@strawberry.type(description="Aggregated Insights > Flows summary (latest-statistics).")
class TrafficFlowStatistics:
    # Count maps keyed by risk band (low/medium/high) or region (country code);
    # dynamic key sets, so exposed as JSON scalars.
    allowed_count_by_risk: strawberry.scalars.JSON  # type: ignore[name-defined]
    blocked_count_by_risk: strawberry.scalars.JSON  # type: ignore[name-defined]
    allowed_count_by_region_by_risk: strawberry.scalars.JSON  # type: ignore[name-defined]
    all_count_by_region: strawberry.scalars.JSON  # type: ignore[name-defined]
    blocked_count_by_region: strawberry.scalars.JSON  # type: ignore[name-defined]
    top_clients: list[TrafficFlowTopClient]
    top_blocked_clients: list[TrafficFlowTopClient]
    top_destinations: list[TrafficFlowTopDestination]
    top_applications: list[TrafficFlowTopApplication]
    top_blocked_policies: list[TrafficFlowTopPolicy]

    @classmethod
    def render_hint(cls, kind: str) -> dict:
        return {"kind": kind}

    @classmethod
    def from_manager_output(cls, obj: Any) -> "TrafficFlowStatistics":
        def _list(key: str, sub: Any) -> list:
            return [sub.from_manager_output(i) for i in (_get(obj, key, default=[]) or [])]

        return cls(
            allowed_count_by_risk=_get(obj, "allowed_count_by_risk", default={}),
            blocked_count_by_risk=_get(obj, "blocked_count_by_risk", default={}),
            allowed_count_by_region_by_risk=_get(obj, "allowed_count_by_region_by_risk", default={}),
            all_count_by_region=_get(obj, "all_count_by_region", default={}),
            blocked_count_by_region=_get(obj, "blocked_count_by_region", default={}),
            top_clients=_list("top_clients", TrafficFlowTopClient),
            top_blocked_clients=_list("top_blocked_clients", TrafficFlowTopClient),
            top_destinations=_list("top_destinations", TrafficFlowTopDestination),
            top_applications=_list("top_applications", TrafficFlowTopApplication),
            top_blocked_policies=_list("top_blocked_policies", TrafficFlowTopPolicy),
        )

    def to_dict(self) -> dict:
        return asdict(self)
