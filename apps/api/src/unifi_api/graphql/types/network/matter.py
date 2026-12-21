"""Strawberry read projections for Network 11+ Matter and Thread inventory."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import strawberry
from unifi_core.network.models.matter import (
    matter_node_from_controller,
    thread_network_from_controller,
)
from unifi_core.redaction import redact_sensitive_fields


@strawberry.type(description="A Thread border router observed on a Thread network.")
class ThreadBorderRouter:
    name: str | None = strawberry.field(description="Border router name.")
    model: str | None = strawberry.field(description="Model name.")
    vendor: str | None = strawberry.field(description="Vendor name.")
    mac: str | None = strawberry.field(description="Border router MAC address.")
    ip: str | None = strawberry.field(description="Border router IP address.")
    thread_version: str | None = strawberry.field(description="Thread version advertised by the router.")
    network_name: str | None = strawberry.field(description="Thread network name.")
    extended_address: str | None = strawberry.field(description="Thread extended address.")
    reporter_mac: str | None = strawberry.field(description="MAC of the UniFi device that reported the router.")
    fresh: bool | None = strawberry.field(description="Whether the router advertisement is current.")
    first_seen: str | None = strawberry.field(description="First seen timestamp (ISO 8601 UTC).")
    last_seen: str | None = strawberry.field(description="Last seen timestamp (ISO 8601 UTC).")


@strawberry.type(description="A Matter fabric (controller ecosystem) present on a Thread network.")
class MatterFabric:
    label: str | None = strawberry.field(description="Fabric label.")
    vendor_id: int | None = strawberry.field(description="Matter vendor ID of the fabric controller.")
    vendor_name: str | None = strawberry.field(description="Vendor name when known by the controller.")


@strawberry.type(
    description=(
        "A Thread network detected by the UniFi Network console (Network 11+), including "
        "border routers and Matter fabrics. Commissioned Matter nodes link to Thread client "
        "records via thread_client_id (unifi_list_clients(filter_type='thread'))."
    )
)
class ThreadNetwork:
    name: str | None = strawberry.field(description="Thread network name.")
    extended_pan_id: str | None = strawberry.field(description="Extended PAN ID.")
    channel: int | None = strawberry.field(description="IEEE 802.15.4 channel.")
    device_count: int | None = strawberry.field(description="Thread devices counted on this network.")
    controller: str | None = strawberry.field(description="Ecosystem managing the network (e.g. HOME_ASSISTANT).")
    border_routers: list[ThreadBorderRouter] = strawberry.field(description="Border routers on this network.")
    fabrics: list[MatterFabric] = strawberry.field(description="Matter fabrics present on this network.")
    last_seen: str | None = strawberry.field(description="Last seen timestamp (ISO 8601 UTC).")

    @classmethod
    def render_hint(cls, kind: str) -> dict:
        return {
            "kind": kind,
            "primary_key": "extended_pan_id",
            "display_columns": ["name", "channel", "device_count", "controller"],
        }

    @classmethod
    def from_manager_output(cls, obj: Any, *, redact_sensitive: bool = True) -> "ThreadNetwork":
        data = redact_sensitive_fields(
            thread_network_from_controller(obj).model_dump(),
            redact_sensitive=redact_sensitive,
        )
        return cls(
            name=data["name"],
            extended_pan_id=data["extended_pan_id"],
            channel=data["channel"],
            device_count=data["device_count"],
            controller=data["controller"],
            border_routers=[ThreadBorderRouter(**router) for router in data["border_routers"]],
            fabrics=[MatterFabric(**fabric) for fabric in data["fabrics"]],
            last_seen=data["last_seen"],
        )

    def to_dict(self) -> dict:
        return asdict(self)


@strawberry.type(
    description=(
        "A Matter node commissioned through the UniFi Network console (Network 11+). "
        "Pairing/setup codes are never exposed. thread_client_id links to the matching "
        "client record returned by unifi_list_clients(filter_type='thread')."
    )
)
class MatterNode:
    node_id: int | None = strawberry.field(description="Matter node ID.")
    name: str | None = strawberry.field(description="Display name.")
    device_name: str | None = strawberry.field(description="Device name reported by the node.")
    status: str | None = strawberry.field(description="Commissioning status (e.g. COMMISSIONED).")
    controller: str | None = strawberry.field(description="Ecosystem the node was commissioned into.")
    channel: int | None = strawberry.field(description="Thread channel.")
    thread_client_id: str | None = strawberry.field(
        description="Controller ID linking to client records retrieved via unifi_list_clients(filter_type='thread')."
    )
    has_identify: bool | None = strawberry.field(description="Whether the node supports Identify.")
    error_code: str | None = strawberry.field(description="Commissioning error code when commissioning failed.")
    created_at: str | None = strawberry.field(description="Commissioning requested timestamp (ISO 8601 UTC).")
    finished_at: str | None = strawberry.field(description="Commissioning finished timestamp (ISO 8601 UTC).")

    @classmethod
    def render_hint(cls, kind: str) -> dict:
        return {
            "kind": kind,
            "primary_key": "node_id",
            "display_columns": ["name", "status", "controller", "channel"],
        }

    @classmethod
    def from_manager_output(cls, obj: Any, *, redact_sensitive: bool = True) -> "MatterNode":
        data = redact_sensitive_fields(
            matter_node_from_controller(obj).model_dump(),
            redact_sensitive=redact_sensitive,
        )
        return cls(**data)

    def to_dict(self) -> dict:
        return asdict(self)
