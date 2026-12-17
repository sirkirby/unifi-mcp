"""Shared field model for Network switch port profiles.

Mirrors the Strawberry type in
``unifi_api.graphql.types.network.switch`` (class ``PortProfile``).

Only ``PortProfile`` is in Phase 4 scope. The other Strawberry types
(``PortOverrideRow``, ``SwitchPorts``, ``PortStatRow``, ``PortStats``,
``SwitchCapabilities``) are read-only / action shapes out of scope.

- ``PortProfile`` — list_port_profiles + get_port_profile_details +
  create_port_profile + delete_port_profile

Factory helpers:
- ``from_controller``      — normalise the raw controller dict → PortProfile
- ``to_controller_create`` — translate a PortProfile → create payload
- ``to_controller_update`` — filter a partial dict to mutable keys only

``MUTABLE_FIELDS`` drives the cross-layer symmetry test: the Strawberry
type must expose every field listed here.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field, ValidationError

from unifi_core.core_model import CoreModel

MAX_STORM_CONTROL_RATE_PPS = 14_880_000
LINK_FIELDS = frozenset({"autoneg", "speed", "full_duplex"})
LINK_SPEEDS_MBPS = frozenset({10, 100, 1000, 2500, 5000, 10000, 20000, 25000, 40000, 50000, 100000})

# ---------------------------------------------------------------------------
# Pydantic domain model
# ---------------------------------------------------------------------------


class PortProfile(CoreModel):
    """Canonical port profile model (read + mutable create/update fields)."""

    # --- read-only ---
    id: Optional[str] = Field(
        default=None,
        description="Port profile UUID (assigned by controller)",
        json_schema_extra={"mutable": False},
    )
    attr_no_delete: Optional[bool] = Field(
        default=None,
        description="Whether this is a system profile that cannot be deleted",
        json_schema_extra={"mutable": False},
    )

    # --- mutable (accepted by create and update) ---
    name: Optional[str] = Field(
        default=None,
        description="Profile name",
    )
    forward: Optional[str] = Field(
        default=None,
        description=(
            "Forwarding mode: all (trunk), native (access), or customize (selective trunk). "
            "The controller rewrites this to agree with tagged_vlan_mgmt, so an access "
            "port needs forward='native' together with tagged_vlan_mgmt='block_all'"
        ),
    )
    tagged_vlan_mgmt: Optional[str] = Field(
        default=None,
        description=(
            "Tagged VLAN Management — decides whether the port trunks: "
            "'auto' (allow all), 'block_all' (access port), or 'custom' "
            "(only tagged_networkconf_ids, minus excluded_networkconf_ids)"
        ),
    )
    excluded_networkconf_ids: Optional[List[str]] = Field(
        default=None,
        description="Network IDs excluded when tagged_vlan_mgmt is 'custom'",
    )
    native_networkconf_id: Optional[str] = Field(
        default=None,
        description="Native network/VLAN ID for untagged traffic",
    )
    tagged_networkconf_ids: Optional[List[str]] = Field(
        default=None,
        description="List of tagged VLAN network IDs",
    )
    voice_networkconf_id: Optional[str] = Field(
        default=None,
        description="Voice VLAN network ID",
    )
    isolation: Optional[bool] = Field(
        default=None,
        description="Enable port isolation (blocks inter-client traffic)",
    )
    poe_mode: Optional[str] = Field(
        default=None,
        description="PoE mode: auto, off, pasv24, passthrough",
    )
    stp_port_mode: Optional[bool] = Field(
        default=None,
        description="Enable STP on this port",
    )
    # The UI's single "Port Mode: Infrastructure | Edge" control maps to these
    # three stored fields; Edge is stp_edge_state='enabled' + BPDU guard on +
    # stp_uplink false.
    stp_edge_state: Optional[str] = Field(
        default=None,
        description="STP edge state: 'enabled' for end-device (Edge) ports, 'disabled' for uplinks",
    )
    stp_bpdu_guard_enabled: Optional[bool] = Field(
        default=None,
        description="Shut the port if it receives a BPDU (paired with stp_edge_state for Edge ports)",
    )
    stp_uplink: Optional[bool] = Field(
        default=None,
        description="Treat the port as an STP uplink (Infrastructure ports)",
    )
    dot1x_ctrl: Optional[str] = Field(
        default=None,
        description="802.1X control: force_authorized, auto, force_unauthorized, mac_based, multi_host",
    )
    stormctrl_bcast_enabled: Optional[bool] = Field(
        default=None,
        description="Enable broadcast storm control on ports using this profile",
    )
    stormctrl_bcast_rate: Optional[int] = Field(
        default=None,
        description="Broadcast storm-control packet-rate limit in packets per second (0-14,880,000)",
    )
    stormctrl_mcast_enabled: Optional[bool] = Field(
        default=None,
        description="Enable multicast storm control on ports using this profile",
    )
    stormctrl_mcast_rate: Optional[int] = Field(
        default=None,
        description="Multicast storm-control packet-rate limit in packets per second (0-14,880,000)",
    )
    stormctrl_ucast_enabled: Optional[bool] = Field(
        default=None,
        description="Enable unknown-unicast storm control on ports using this profile",
    )
    stormctrl_ucast_rate: Optional[int] = Field(
        default=None,
        description="Unknown-unicast storm-control packet-rate limit in packets per second (0-14,880,000)",
    )
    autoneg: Optional[bool] = Field(
        default=None,
        description="Negotiate the link; false pins it to speed and full_duplex",
    )
    speed: Optional[int] = Field(
        default=None,
        description="Link speed in Mbps when autoneg is false",
    )
    full_duplex: Optional[bool] = Field(
        default=None,
        description="Full duplex when autoneg is false",
    )
    flow_control_enabled: Optional[bool] = Field(
        default=None,
        description="Enable flow control (pause frames) on ports using this profile",
    )
    lldpmed_enabled: Optional[bool] = Field(
        default=None,
        description="Enable LLDP-MED on ports using this profile",
    )


# ---------------------------------------------------------------------------
# Field sets
# ---------------------------------------------------------------------------

MUTABLE_FIELDS: frozenset[str] = frozenset(
    name for name, field in PortProfile.model_fields.items() if (field.json_schema_extra or {}).get("mutable", True)
)

READ_ONLY_FIELDS: frozenset[str] = frozenset(
    name
    for name, field in PortProfile.model_fields.items()
    if (field.json_schema_extra or {}).get("mutable", True) is False
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    raw = getattr(obj, "raw", None)
    if isinstance(raw, dict):
        return raw.get(key, default)
    return getattr(obj, key, default)


def check_link_pin(profile: Dict[str, Any], sent: Dict[str, Any]) -> None:
    """Refuse a write that leaves ``profile`` with a half-set link pin.

    ``profile`` is the whole profile as it would be stored and ``sent`` the
    fields this write changes. A write that changes no link field passes: what
    the controller already holds is not this write's to refuse.
    """
    if not LINK_FIELDS & set(sent):
        return
    pinned = profile.get("autoneg") is False
    if (pinned and not profile.get("speed")) or (not pinned and sent.get("speed") is not None):
        raise ValueError("Pinning the link takes autoneg=false together with speed (and optionally full_duplex).")
    if sent.get("full_duplex") is False and not pinned:
        raise ValueError("full_duplex=false only applies to a pinned link; send autoneg=false and speed with it.")


def _validate_write_fields(fields: Dict[str, Any]) -> Dict[str, Any]:
    """Strictly validate mutable port-profile fields before a controller write."""
    try:
        model = PortProfile.model_validate(fields, strict=True)
    except ValidationError as error:
        raise ValueError(error.errors()[0]["msg"]) from None

    for name in ("stormctrl_bcast_rate", "stormctrl_mcast_rate", "stormctrl_ucast_rate"):
        value = getattr(model, name)
        if value is not None and not 0 <= value <= MAX_STORM_CONTROL_RATE_PPS:
            raise ValueError(f"'{name}' must be between 0 and {MAX_STORM_CONTROL_RATE_PPS} packets per second.")
    if model.speed is not None and model.speed not in LINK_SPEEDS_MBPS:
        raise ValueError(f"'speed' must be one of {', '.join(map(str, sorted(LINK_SPEEDS_MBPS)))} Mbps.")

    return model.model_dump(include=set(fields), exclude_none=True)


# ---------------------------------------------------------------------------
# Public factory helpers
# ---------------------------------------------------------------------------


def from_controller(raw: Any) -> PortProfile:
    """Build a PortProfile from a controller API response dict."""
    tagged = _get(raw, "tagged_networkconf_ids") or []
    if not isinstance(tagged, list):
        tagged = []
    excluded = _get(raw, "excluded_networkconf_ids")
    speed = _get(raw, "speed")
    return PortProfile(
        id=_get(raw, "_id") or _get(raw, "id"),
        attr_no_delete=_get(raw, "attr_no_delete"),
        name=_get(raw, "name"),
        forward=_get(raw, "forward"),
        tagged_vlan_mgmt=_get(raw, "tagged_vlan_mgmt"),
        excluded_networkconf_ids=list(excluded) if isinstance(excluded, list) else None,
        native_networkconf_id=_get(raw, "native_networkconf_id"),
        tagged_networkconf_ids=list(tagged),
        voice_networkconf_id=_get(raw, "voice_networkconf_id"),
        isolation=_get(raw, "isolation"),
        poe_mode=_get(raw, "poe_mode"),
        stp_port_mode=_get(raw, "stp_port_mode"),
        stp_edge_state=_get(raw, "stp_edge_state"),
        stp_bpdu_guard_enabled=_get(raw, "stp_bpdu_guard_enabled"),
        stp_uplink=_get(raw, "stp_uplink"),
        dot1x_ctrl=_get(raw, "dot1x_ctrl"),
        stormctrl_bcast_enabled=_get(raw, "stormctrl_bcast_enabled"),
        stormctrl_bcast_rate=_get(raw, "stormctrl_bcast_rate"),
        stormctrl_mcast_enabled=_get(raw, "stormctrl_mcast_enabled"),
        stormctrl_mcast_rate=_get(raw, "stormctrl_mcast_rate"),
        stormctrl_ucast_enabled=_get(raw, "stormctrl_ucast_enabled"),
        stormctrl_ucast_rate=_get(raw, "stormctrl_ucast_rate"),
        autoneg=_get(raw, "autoneg"),
        speed=speed if isinstance(speed, int) else None,  # the controller may store "" for unset
        full_duplex=_get(raw, "full_duplex"),
        flow_control_enabled=_get(raw, "flow_control_enabled"),
        lldpmed_enabled=_get(raw, "lldpmed_enabled"),
    )


def build_create_payload(
    name: str,
    forward: str,
    native_networkconf_id: str = "",
    tagged_vlan_mgmt: str = "",
    tagged_networkconf_ids: Optional[List[str]] = None,
    excluded_networkconf_ids: Optional[List[str]] = None,
    voice_networkconf_id: str = "",
    isolation: bool = False,
    poe_mode: str = "auto",
    stp_port_mode: bool = True,
    stp_edge_state: str = "",
    stp_bpdu_guard_enabled: Optional[bool] = None,
    stp_uplink: Optional[bool] = None,
    dot1x_ctrl: str = "",
    stormctrl_bcast_enabled: Optional[bool] = None,
    stormctrl_bcast_rate: Optional[int] = None,
    stormctrl_mcast_enabled: Optional[bool] = None,
    stormctrl_mcast_rate: Optional[int] = None,
    stormctrl_ucast_enabled: Optional[bool] = None,
    stormctrl_ucast_rate: Optional[int] = None,
    autoneg: Optional[bool] = None,
    speed: Optional[int] = None,
    full_duplex: Optional[bool] = None,
    flow_control_enabled: Optional[bool] = None,
    lldpmed_enabled: Optional[bool] = None,
) -> Dict[str, Any]:
    """Build a controller create payload from the tool's flat parameters.

    ``poe_mode``, ``stp_port_mode`` and ``isolation`` are always included:
    omitting a value that happens to equal the default let the controller apply
    its own instead, so the documented default was not the one that took effect.
    Everything else is sent only when the caller supplied it, leaving the
    controller's own default in place.

    Shared by the MCP tool and the ``/v1/actions`` dispatch translator so the two
    entry points cannot drift.
    """
    payload: Dict[str, Any] = {
        "name": name,
        "forward": forward,
        "isolation": isolation,
        "poe_mode": poe_mode,
        "stp_port_mode": stp_port_mode,
    }
    if native_networkconf_id:
        payload["native_networkconf_id"] = native_networkconf_id
    if tagged_vlan_mgmt:
        payload["tagged_vlan_mgmt"] = tagged_vlan_mgmt
    if tagged_networkconf_ids is not None:
        payload["tagged_networkconf_ids"] = tagged_networkconf_ids
    if excluded_networkconf_ids is not None:
        payload["excluded_networkconf_ids"] = excluded_networkconf_ids
    if voice_networkconf_id:
        payload["voice_networkconf_id"] = voice_networkconf_id
    if stp_edge_state:
        payload["stp_edge_state"] = stp_edge_state
    if stp_bpdu_guard_enabled is not None:
        payload["stp_bpdu_guard_enabled"] = stp_bpdu_guard_enabled
    if stp_uplink is not None:
        payload["stp_uplink"] = stp_uplink
    if dot1x_ctrl:
        payload["dot1x_ctrl"] = dot1x_ctrl
    if stormctrl_bcast_enabled is not None:
        payload["stormctrl_bcast_enabled"] = stormctrl_bcast_enabled
    if stormctrl_bcast_rate is not None:
        payload["stormctrl_bcast_rate"] = stormctrl_bcast_rate
    if stormctrl_mcast_enabled is not None:
        payload["stormctrl_mcast_enabled"] = stormctrl_mcast_enabled
    if stormctrl_mcast_rate is not None:
        payload["stormctrl_mcast_rate"] = stormctrl_mcast_rate
    if stormctrl_ucast_enabled is not None:
        payload["stormctrl_ucast_enabled"] = stormctrl_ucast_enabled
    if stormctrl_ucast_rate is not None:
        payload["stormctrl_ucast_rate"] = stormctrl_ucast_rate
    if autoneg is not None:
        payload["autoneg"] = autoneg
    if speed is not None:
        payload["speed"] = speed
    if full_duplex is not None:
        payload["full_duplex"] = full_duplex
    if flow_control_enabled is not None:
        payload["flow_control_enabled"] = flow_control_enabled
    if lldpmed_enabled is not None:
        payload["lldpmed_enabled"] = lldpmed_enabled
    check_link_pin(payload, payload)
    return _validate_write_fields(payload)


def to_controller_create(model: PortProfile) -> Dict[str, Any]:
    """Produce a controller create payload from a PortProfile model."""
    payload: Dict[str, Any] = {}
    for field_name in MUTABLE_FIELDS:
        value = getattr(model, field_name, None)
        if value is not None:
            payload[field_name] = value
    return _validate_write_fields(payload)


def to_controller_update(fields: Dict[str, Any]) -> Dict[str, Any]:
    """Filter a partial dict to only mutable, recognised keys.

    Read-only fields and unrecognised keys are dropped.
    ``None`` values are dropped; boolean ``False`` is preserved.
    """
    accepted = {k: v for k, v in fields.items() if k in MUTABLE_FIELDS and v is not None}
    return _validate_write_fields(accepted)
