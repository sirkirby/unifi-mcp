"""Shared field model for Network LAN/VLAN network definitions.

Mirrors the Strawberry type in
``unifi_api.graphql.types.network.network`` (class ``Network``).

- ``Network`` — list_networks + get_network_details +
  create_network + update_network

Factory helpers:
- ``from_controller``      — normalise the raw controller dict → Network
- ``to_controller_create`` — translate a Network → create payload
- ``to_controller_update`` — filter a partial dict to mutable keys only

``MUTABLE_FIELDS`` drives the cross-layer symmetry test: the Strawberry
type must expose every field listed here.
"""

from __future__ import annotations

import re
from ipaddress import IPv6Interface, ip_address, ip_interface
from typing import Any, Dict, List, Mapping, Optional

from pydantic import Field, ValidationError

from unifi_core.core_model import CoreModel

UNSAFE_GUEST_PURPOSE_ERROR = (
    "Changing an existing network to purpose='guest' is not supported. The controller derives guest purpose "
    "from the firewall zone and can silently keep the network as purpose='corporate' in the Internal firewall "
    "zone. Create a new guest network with firewall_zone_id set to the built-in Hotspot zone, or move the "
    "existing network to the Hotspot zone in the UniFi UI."
)

GUEST_HOTSPOT_ZONE_ERROR = (
    "purpose='guest' requires firewall_zone_id set to the built-in Hotspot zone's V2 firewall-zone ID "
    "(zone_key 'hotspot'). Without it the controller silently stores the network as purpose='corporate' "
    "in the Internal firewall zone; no network mutation was attempted."
)

GUEST_HOTSPOT_ZONE_UNVERIFIED_ERROR = (
    "The guest network's firewall_zone_id could not be verified as the built-in Hotspot zone, so "
    "no network mutation was attempted. Without the Hotspot zone the controller silently stores "
    "the network as purpose='corporate' in the Internal firewall zone."
)

# The controller's networkconf save hook derives guest purpose from the zone:
# a Hotspot zone turns a corporate network into guest. The UI therefore sends
# corporate plus the Hotspot zone, and guest creates use that same wire shape.
GUEST_WIRE_PURPOSE = "corporate"
HOTSPOT_ZONE_KEY = "hotspot"

# The save hook skips Layer-3 (switch-routed) networks, which the controller
# identifies by gateway_type='switch'; the UI also blocks Hotspot for SD-WAN
# underlays and isolated networks. Values listed here are the neutral ones.
_GUEST_UNSUPPORTED_FIELDS: Dict[str, tuple[Any, ...]] = {
    "gateway_type": (None, "default"),
    "gateway_device": (None, ""),
    "l3_interface_type": (None,),
    "sdwan_underlay": (None, False),
    "sdwan_remote_site_id": (None, ""),
}

MDNS_ENABLED_DESCRIPTION = (
    "Whether mDNS is enabled for this network. Read-only and not authoritative: mDNS is "
    "configured site-wide on current UniFi Network versions, and this key only mirrors that "
    "site-wide scope — the mirror can go stale for hours, so treat the site-level setting as "
    "the source of truth (this server does not expose it). The controller accepts this field "
    "on the per-network write path but silently ignores it; unifi_update_network rejects it "
    "as read-only."
)

# ---------------------------------------------------------------------------
# Pydantic domain model
# ---------------------------------------------------------------------------


class Network(CoreModel):
    """Canonical Network (LAN/VLAN) model (read + mutable create/update fields)."""

    # --- read-only ---
    id: Optional[str] = Field(
        default=None,
        description="Network UUID (assigned by controller)",
        json_schema_extra={"mutable": False},
    )
    site_id: Optional[str] = Field(
        default=None,
        description="Site ID this network belongs to",
        json_schema_extra={"mutable": False},
    )

    # --- mutable (accepted by create and update) ---
    name: Optional[str] = Field(
        default=None,
        description="Network name",
    )
    purpose: Optional[str] = Field(
        default=None,
        description="Network purpose/type: corporate, guest, wan, vlan-only, vpn-client, vpn-server",
    )
    enabled: Optional[bool] = Field(
        default=None,
        description="Whether the network is enabled",
    )
    vlan_enabled: Optional[bool] = Field(
        default=None,
        description="Whether VLAN tagging is enabled",
    )
    vlan: Optional[str] = Field(
        default=None,
        description="VLAN ID (if VLAN is enabled)",
    )
    ip_subnet: Optional[str] = Field(
        default=None,
        description="IP subnet in host-address-form CIDR (e.g., '192.168.1.1/24')",
    )
    domain_name: Optional[str] = Field(
        default=None,
        description="DNS domain name for the network",
    )
    # DHCP
    dhcpd_enabled: Optional[bool] = Field(
        default=None,
        description="Enable the DHCP server on this network",
    )
    dhcpd_start: Optional[str] = Field(
        default=None,
        description="DHCP range start IP address",
    )
    dhcpd_stop: Optional[str] = Field(
        default=None,
        description="DHCP range end IP address",
    )
    dhcpd_leasetime: Optional[int] = Field(
        default=None,
        description="DHCP lease time in seconds",
    )
    dhcpd_gateway: Optional[str] = Field(
        default=None,
        description="Custom DHCP gateway IP",
    )
    dhcpd_gateway_enabled: Optional[bool] = Field(
        default=None,
        description="Enable custom DHCP gateway",
    )
    dhcpd_dns_1: Optional[str] = Field(
        default=None,
        description="Primary DNS server IPv4 address for DHCP clients; an empty string clears the slot",
    )
    dhcpd_dns_2: Optional[str] = Field(
        default=None,
        description="Secondary DNS server IPv4 address for DHCP clients; an empty string clears the slot",
    )
    dhcpd_dns_3: Optional[str] = Field(
        default=None,
        description="Third DNS server IPv4 address for DHCP clients; an empty string clears the slot",
    )
    dhcpd_dns_4: Optional[str] = Field(
        default=None,
        description="Fourth DNS server IPv4 address for DHCP clients; an empty string clears the slot",
    )
    dhcpd_dns_enabled: Optional[bool] = Field(
        default=None,
        description="Enable custom DNS servers in DHCP",
    )
    dhcpd_ntp_1: Optional[str] = Field(
        default=None,
        description="Primary NTP server IPv4 address for DHCP clients",
    )
    dhcpd_ntp_2: Optional[str] = Field(
        default=None,
        description="Secondary NTP server IPv4 address for DHCP clients",
    )
    dhcpd_ntp_enabled: Optional[bool] = Field(
        default=None,
        description="Enable NTP server option in DHCP responses",
    )
    dhcpd_wins_1: Optional[str] = Field(
        default=None,
        description="Primary WINS server IP for DHCP clients",
    )
    dhcpd_wins_2: Optional[str] = Field(
        default=None,
        description="Secondary WINS server IP for DHCP clients",
    )
    dhcpd_wins_enabled: Optional[bool] = Field(
        default=None,
        description="Enable WINS server option in DHCP responses",
    )
    dhcpd_unifi_controller: Optional[str] = Field(
        default=None,
        description="UniFi controller IP for DHCP option 43",
    )
    dhcpd_tftp_server: Optional[str] = Field(
        default=None,
        description="TFTP server name/IP for DHCP option 150",
    )
    dhcpd_boot_server: Optional[str] = Field(
        default=None,
        description="PXE boot server IP",
    )
    dhcpd_boot_filename: Optional[str] = Field(
        default=None,
        description="PXE boot filename",
    )
    dhcpd_boot_enabled: Optional[bool] = Field(
        default=None,
        description="Enable PXE network boot options in DHCP",
    )
    dhcpd_conflict_checking: Optional[bool] = Field(
        default=None,
        description="Enable DHCP conflict checking",
    )
    dhcp_relay_enabled: Optional[bool] = Field(
        default=None,
        description="Enable DHCP relay instead of local DHCP server",
    )
    dhcpd_ip_1: Optional[str] = Field(
        default=None,
        description="Trusted DHCP server IP for DHCP guard",
    )
    dhcpguard_enabled: Optional[bool] = Field(
        default=None,
        description="Enable DHCP guard (blocks rogue DHCP servers)",
    )
    auto_scale_enabled: Optional[bool] = Field(
        default=None,
        description="Enable automatic DHCP range scaling for this network",
    )
    # Multicast / mDNS
    igmp_snooping: Optional[bool] = Field(
        default=None,
        description="Enable IGMP snooping",
    )
    igmp_querier_switches: Optional[List[Any]] = Field(
        default=None,
        description="List of switches assigned as IGMP queriers",
    )
    igmp_flood_unknown_multicast: Optional[bool] = Field(
        default=None,
        description="Flood unknown multicast traffic to all ports",
    )
    mdns_enabled: Optional[bool] = Field(
        default=None,
        description=MDNS_ENABLED_DESCRIPTION,
        json_schema_extra={"mutable": False},
    )
    # Access control
    network_isolation_enabled: Optional[bool] = Field(
        default=None,
        description="Enable network isolation (corporate networks only)",
    )
    internet_access_enabled: Optional[bool] = Field(
        default=None,
        description="Allow this network to access the internet",
    )
    upnp_lan_enabled: Optional[bool] = Field(
        default=None,
        description="Enable UPnP on this network",
    )
    firewall_zone_id: Optional[str] = Field(
        default=None,
        description=(
            "V2 firewall-zone ID this network belongs to. These IDs are scoped to the V2 "
            "firewall/network tool family — do not pass Integration API firewall-zone UUIDs. "
            "VPN network entries may only use the system-defined Vpn zone; custom-zone assignments "
            "are rejected because UniFi does not enforce their policies on tunnel interfaces. "
            "Creating a purpose='guest' network requires the built-in Hotspot zone"
        ),
    )
    # --- WAN uplink (gateway interface; networkconf entries with purpose=wan) ---
    # NOTE: changing connectivity-critical WAN fields can interrupt internet access;
    # the update tool surfaces a warning in its confirm-preview for these.
    wan_type: Optional[str] = Field(
        default=None,
        description="WAN IPv4 addressing type: 'dhcp', 'static', 'pppoe', or 'disabled'",
    )
    wan_networkgroup: Optional[str] = Field(
        default=None,
        description="Physical WAN port group: 'WAN' (primary) or 'WAN2' (secondary)",
    )
    wan_dns_preference: Optional[str] = Field(
        default=None,
        description="WAN DNS source: 'auto' (from ISP) or 'manual'",
    )
    wan_dns1: Optional[str] = Field(
        default=None,
        description="Primary WAN IPv4 DNS server (required when wan_dns_preference='manual')",
    )
    wan_dns2: Optional[str] = Field(
        default=None,
        description="Secondary WAN IPv4 DNS server (when wan_dns_preference='manual')",
    )
    wan_load_balance_type: Optional[str] = Field(
        default=None,
        description="Dual-WAN mode: 'failover-only' or 'weighted' (load balance)",
    )
    wan_load_balance_weight: Optional[int] = Field(
        default=None,
        # Range (0-100) is enforced on the write path only (_validate_payload):
        # this model also parses controller reads, and an out-of-range legacy
        # value must not break whole-site listings.
        description="Load-balance weight for this WAN (0-100; used when type is 'weighted')",
    )
    wan_failover_priority: Optional[int] = Field(
        default=None,
        description="Failover priority (lower value = higher priority)",
    )
    wan_sla: Optional[str] = Field(
        default=None,
        description="Controller WAN-SLA configuration ID used for this uplink's failover health checks",
    )
    report_wan_event: Optional[bool] = Field(
        default=None,
        description="Report WAN failover/preempt events to the event log",
    )
    wan_smartq_enabled: Optional[bool] = Field(
        default=None,
        description="Enable Smart Queues (QoS / bufferbloat shaping) on this WAN",
    )
    wan_vlan_enabled: Optional[bool] = Field(
        default=None,
        description="Enable VLAN tagging on the WAN uplink (some ISPs require it)",
    )
    igmp_proxy_upstream: Optional[bool] = Field(
        default=None,
        description="Enable IGMP proxy on this WAN (upstream side, for IPTV multicast)",
    )
    igmp_proxy_for: Optional[Any] = Field(
        default=None,
        description="IGMP proxy downstream scope: 'none' (disabled) or a list of network refs (configured)",
    )
    mac_override_enabled: Optional[bool] = Field(
        default=None,
        description="Enable MAC-address clone/override on the WAN interface",
    )
    wan_ip_aliases: Optional[List[Any]] = Field(
        default=None,
        description="Secondary IP aliases on the WAN interface",
    )
    # --- WAN uplink — IPv6 (dual-stack; changing these does not drop IPv4 internet) ---
    ipv6_enabled: Optional[bool] = Field(
        default=None,
        description="Enable IPv6 on the WAN uplink",
    )
    wan_type_v6: Optional[str] = Field(
        default=None,
        description="WAN IPv6 addressing type (e.g. 'disabled', 'dhcpv6', 'slaac', 'static', 'pppoe')",
    )
    ipv6_setting_preference: Optional[str] = Field(
        default=None,
        description="IPv6 settings source: 'auto' or 'manual'",
    )
    ipv6_wan_delegation_type: Optional[str] = Field(
        default=None,
        description="IPv6 prefix-delegation type: 'none', 'pd', 'single_network', or 'static'",
    )
    wan_dhcpv6_pd_size: Optional[int] = Field(
        default=None,
        description="DHCPv6 prefix-delegation size (prefix length, e.g. 64)",
    )
    wan_dhcpv6_pd_size_auto: Optional[bool] = Field(
        default=None,
        description="Auto-negotiate the DHCPv6 prefix-delegation size",
    )
    wan_ipv6_dns_preference: Optional[str] = Field(
        default=None,
        description="WAN IPv6 DNS source: 'auto' (from ISP) or 'manual'",
    )
    wan_ipv6_dns1: Optional[str] = Field(
        default=None,
        description="Primary WAN IPv6 DNS server (when wan_ipv6_dns_preference='manual')",
    )
    wan_ipv6_dns2: Optional[str] = Field(
        default=None,
        description="Secondary WAN IPv6 DNS server (when wan_ipv6_dns_preference='manual')",
    )
    # --- LAN-side IPv6 (per-network; distinct from the WAN uplink fields above) ---
    ipv6_interface_type: Optional[str] = Field(
        default=None,
        description=(
            "LAN IPv6 addressing mode: 'none', 'static', or 'pd' (prefix delegation). "
            "Switching a delegated ('pd') network to 'static' drops its delegated prefix"
        ),
    )
    ipv6_subnet: Optional[str] = Field(
        default=None,
        description=(
            "Static LAN IPv6 address of the gateway on this network and its prefix length in CIDR form "
            "(e.g. 'fd00:0:0:50::1/64'); used when ipv6_interface_type is 'static'"
        ),
    )
    ipv6_aliases: Optional[List[str]] = Field(
        default=None,
        description=(
            "Additional IPv6 prefixes on this network's interface ('Additional IPs'), "
            "e.g. a ULA alongside a delegated prefix. Replaces the whole list — pass "
            "every prefix you want to keep"
        ),
    )
    ipv6_ra_enabled: Optional[bool] = Field(
        default=None,
        description="Enable IPv6 router advertisements on this network",
    )
    ipv6_ra_priority: Optional[str] = Field(
        default=None,
        description="Router Advertisement router preference: 'high', 'medium', or 'low'",
    )
    ipv6_ra_preferred_lifetime: Optional[int] = Field(
        default=None,
        description="Router Advertisement preferred lifetime in seconds",
    )
    ipv6_client_address_assignment: Optional[str] = Field(
        default=None,
        description="How LAN clients get addresses: 'slaac' or 'dhcpv6'",
    )
    ipv6_pd_interface: Optional[str] = Field(
        default=None,
        description="WAN interface the prefix is delegated from (e.g. 'wan', 'wan2')",
    )
    ipv6_pd_prefixid: Optional[str] = Field(
        default=None,
        description="Per-network prefix ID within the delegated prefix (hex, e.g. '50')",
    )
    ipv6_pd_auto_prefixid_enabled: Optional[bool] = Field(
        default=None,
        description="Auto-assign the prefix ID; set False to pin ipv6_pd_prefixid",
    )
    ipv6_pd_start: Optional[str] = Field(
        default=None,
        description="Start of the address range within the delegated prefix (e.g. '::2')",
    )
    ipv6_pd_stop: Optional[str] = Field(
        default=None,
        description="End of the address range within the delegated prefix (e.g. '::7d1')",
    )
    dhcpdv6_enabled: Optional[bool] = Field(
        default=None,
        description="Enable the DHCPv6 server on this network",
    )
    dhcpdv6_allow_slaac: Optional[bool] = Field(
        default=None,
        description="Permit SLAAC addressing alongside DHCPv6",
    )
    dhcpdv6_dns_auto: Optional[bool] = Field(
        default=None,
        description=(
            "Advertise DNS servers automatically over DHCPv6; when false, at least one of "
            "dhcpdv6_dns_1..dhcpdv6_dns_4 must be set"
        ),
    )
    dhcpdv6_dns_1: Optional[str] = Field(
        default=None,
        description=(
            "Primary IPv6 DNS server advertised to clients when dhcpdv6_dns_auto is false; "
            "an empty string clears the slot"
        ),
    )
    dhcpdv6_dns_2: Optional[str] = Field(
        default=None,
        description=(
            "Secondary IPv6 DNS server advertised to clients when dhcpdv6_dns_auto is false; "
            "an empty string clears the slot"
        ),
    )
    dhcpdv6_dns_3: Optional[str] = Field(
        default=None,
        description=(
            "Third IPv6 DNS server advertised to clients when dhcpdv6_dns_auto is false; "
            "an empty string clears the slot"
        ),
    )
    dhcpdv6_dns_4: Optional[str] = Field(
        default=None,
        description=(
            "Fourth IPv6 DNS server advertised to clients when dhcpdv6_dns_auto is false; "
            "an empty string clears the slot"
        ),
    )
    dhcpdv6_leasetime: Optional[int] = Field(
        default=None,
        description="DHCPv6 lease time in seconds",
    )
    dhcpdv6_start: Optional[str] = Field(
        default=None,
        description="Start of the DHCPv6 assignment range (e.g. '::2')",
    )
    dhcpdv6_stop: Optional[str] = Field(
        default=None,
        description="End of the DHCPv6 assignment range (e.g. '::7d1')",
    )


# ---------------------------------------------------------------------------
# Field sets
# ---------------------------------------------------------------------------

MUTABLE_FIELDS: frozenset[str] = frozenset(
    name for name, field in Network.model_fields.items() if (field.json_schema_extra or {}).get("mutable", True)
)

READ_ONLY_FIELDS: frozenset[str] = frozenset(
    name
    for name, field in Network.model_fields.items()
    if (field.json_schema_extra or {}).get("mutable", True) is False
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


# ---------------------------------------------------------------------------
# Public factory helpers
# ---------------------------------------------------------------------------


def from_controller(raw: Any) -> Network:
    """Build a Network from a controller API response dict."""
    return Network(
        id=_get(raw, "_id") or _get(raw, "id"),
        site_id=_get(raw, "site_id"),
        name=_get(raw, "name"),
        purpose=_get(raw, "purpose"),
        enabled=_get(raw, "enabled"),
        vlan_enabled=_get(raw, "vlan_enabled"),
        vlan=str(_get(raw, "vlan")) if _get(raw, "vlan") is not None else None,
        ip_subnet=_get(raw, "ip_subnet"),
        domain_name=_get(raw, "domain_name"),
        dhcpd_enabled=_get(raw, "dhcpd_enabled"),
        dhcpd_start=_get(raw, "dhcpd_start"),
        dhcpd_stop=_get(raw, "dhcpd_stop"),
        dhcpd_leasetime=_get(raw, "dhcpd_leasetime"),
        dhcpd_gateway=_get(raw, "dhcpd_gateway"),
        dhcpd_gateway_enabled=_get(raw, "dhcpd_gateway_enabled"),
        dhcpd_dns_1=_get(raw, "dhcpd_dns_1"),
        dhcpd_dns_2=_get(raw, "dhcpd_dns_2"),
        dhcpd_dns_3=_get(raw, "dhcpd_dns_3"),
        dhcpd_dns_4=_get(raw, "dhcpd_dns_4"),
        dhcpd_dns_enabled=_get(raw, "dhcpd_dns_enabled"),
        dhcpd_ntp_1=_get(raw, "dhcpd_ntp_1"),
        dhcpd_ntp_2=_get(raw, "dhcpd_ntp_2"),
        dhcpd_ntp_enabled=_get(raw, "dhcpd_ntp_enabled"),
        dhcpd_wins_1=_get(raw, "dhcpd_wins_1"),
        dhcpd_wins_2=_get(raw, "dhcpd_wins_2"),
        dhcpd_wins_enabled=_get(raw, "dhcpd_wins_enabled"),
        dhcpd_unifi_controller=_get(raw, "dhcpd_unifi_controller"),
        dhcpd_tftp_server=_get(raw, "dhcpd_tftp_server"),
        dhcpd_boot_server=_get(raw, "dhcpd_boot_server"),
        dhcpd_boot_filename=_get(raw, "dhcpd_boot_filename"),
        dhcpd_boot_enabled=_get(raw, "dhcpd_boot_enabled"),
        dhcpd_conflict_checking=_get(raw, "dhcpd_conflict_checking"),
        dhcp_relay_enabled=_get(raw, "dhcp_relay_enabled"),
        dhcpd_ip_1=_get(raw, "dhcpd_ip_1"),
        dhcpguard_enabled=_get(raw, "dhcpguard_enabled"),
        auto_scale_enabled=_get(raw, "auto_scale_enabled"),
        igmp_snooping=_get(raw, "igmp_snooping"),
        igmp_querier_switches=_get(raw, "igmp_querier_switches"),
        igmp_flood_unknown_multicast=_get(raw, "igmp_flood_unknown_multicast"),
        mdns_enabled=_get(raw, "mdns_enabled"),
        network_isolation_enabled=_get(raw, "network_isolation_enabled"),
        internet_access_enabled=_get(raw, "internet_access_enabled"),
        upnp_lan_enabled=_get(raw, "upnp_lan_enabled"),
        firewall_zone_id=_get(raw, "firewall_zone_id"),
        wan_type=_get(raw, "wan_type"),
        wan_networkgroup=_get(raw, "wan_networkgroup"),
        wan_dns_preference=_get(raw, "wan_dns_preference"),
        wan_dns1=_get(raw, "wan_dns1"),
        wan_dns2=_get(raw, "wan_dns2"),
        wan_load_balance_type=_get(raw, "wan_load_balance_type"),
        wan_load_balance_weight=_get(raw, "wan_load_balance_weight"),
        wan_failover_priority=_get(raw, "wan_failover_priority"),
        wan_sla=_get(raw, "wan_sla"),
        report_wan_event=_get(raw, "report_wan_event"),
        wan_smartq_enabled=_get(raw, "wan_smartq_enabled"),
        wan_vlan_enabled=_get(raw, "wan_vlan_enabled"),
        igmp_proxy_upstream=_get(raw, "igmp_proxy_upstream"),
        igmp_proxy_for=_get(raw, "igmp_proxy_for"),
        mac_override_enabled=_get(raw, "mac_override_enabled"),
        wan_ip_aliases=_get(raw, "wan_ip_aliases"),
        ipv6_enabled=_get(raw, "ipv6_enabled"),
        wan_type_v6=_get(raw, "wan_type_v6"),
        ipv6_setting_preference=_get(raw, "ipv6_setting_preference"),
        ipv6_wan_delegation_type=_get(raw, "ipv6_wan_delegation_type"),
        wan_dhcpv6_pd_size=_get(raw, "wan_dhcpv6_pd_size"),
        wan_dhcpv6_pd_size_auto=_get(raw, "wan_dhcpv6_pd_size_auto"),
        wan_ipv6_dns_preference=_get(raw, "wan_ipv6_dns_preference"),
        wan_ipv6_dns1=_get(raw, "wan_ipv6_dns1"),
        wan_ipv6_dns2=_get(raw, "wan_ipv6_dns2"),
        ipv6_interface_type=_get(raw, "ipv6_interface_type"),
        ipv6_subnet=_get(raw, "ipv6_subnet"),
        ipv6_aliases=_get(raw, "ipv6_aliases"),
        ipv6_ra_enabled=_get(raw, "ipv6_ra_enabled"),
        ipv6_ra_priority=_get(raw, "ipv6_ra_priority"),
        ipv6_ra_preferred_lifetime=_get(raw, "ipv6_ra_preferred_lifetime"),
        ipv6_client_address_assignment=_get(raw, "ipv6_client_address_assignment"),
        ipv6_pd_interface=_get(raw, "ipv6_pd_interface"),
        # Coerced like `vlan` above: the prefix ID is a hex string, but a controller
        # sending it as a number would otherwise fail validation for the whole site.
        ipv6_pd_prefixid=(str(_get(raw, "ipv6_pd_prefixid")) if _get(raw, "ipv6_pd_prefixid") is not None else None),
        ipv6_pd_auto_prefixid_enabled=_get(raw, "ipv6_pd_auto_prefixid_enabled"),
        ipv6_pd_start=_get(raw, "ipv6_pd_start"),
        ipv6_pd_stop=_get(raw, "ipv6_pd_stop"),
        dhcpdv6_enabled=_get(raw, "dhcpdv6_enabled"),
        dhcpdv6_allow_slaac=_get(raw, "dhcpdv6_allow_slaac"),
        dhcpdv6_dns_auto=_get(raw, "dhcpdv6_dns_auto"),
        dhcpdv6_dns_1=_get(raw, "dhcpdv6_dns_1"),
        dhcpdv6_dns_2=_get(raw, "dhcpdv6_dns_2"),
        dhcpdv6_dns_3=_get(raw, "dhcpdv6_dns_3"),
        dhcpdv6_dns_4=_get(raw, "dhcpdv6_dns_4"),
        dhcpdv6_leasetime=_get(raw, "dhcpdv6_leasetime"),
        dhcpdv6_start=_get(raw, "dhcpdv6_start"),
        dhcpdv6_stop=_get(raw, "dhcpdv6_stop"),
    )


def to_controller_create(model: Network) -> Dict[str, Any]:
    """Produce a controller create payload from a Network model."""
    payload: Dict[str, Any] = {}
    for field_name in MUTABLE_FIELDS:
        value = getattr(model, field_name, None)
        if value is not None:
            payload[field_name] = value
    return payload


def to_controller_update(fields: Dict[str, Any]) -> Dict[str, Any]:
    """Filter a partial dict to only mutable, recognised keys.

    Read-only fields and unrecognised keys are dropped.
    ``None`` values are dropped; boolean ``False`` is preserved.
    Callers accepting untrusted dictionaries must use ``validate_update`` first.
    """
    return {k: v for k, v in fields.items() if k in MUTABLE_FIELDS and v is not None}


# Prefix lengths accepted for a static ipv6_subnet: /0 and /128 can't name a LAN gateway.
_IPV6_SUBNET_MIN_PREFIX = 1
_IPV6_SUBNET_MAX_PREFIX = 127
_ALLOWED_PURPOSES = frozenset({"corporate", "wan", "vlan-only", "vpn-client", "vpn-server"})

# /rest/networkconf holds WAN uplinks and VPN configs alongside LANs; only
# LAN-class purposes are deletable through the network lifecycle path.
DELETABLE_PURPOSES = frozenset({"corporate", "guest", "vlan-only"})
_WRITE_ENUM_VALUES = {
    "wan_type": frozenset({"dhcp", "static", "pppoe", "disabled"}),
    "wan_dns_preference": frozenset({"auto", "manual"}),
    "wan_load_balance_type": frozenset({"failover-only", "weighted"}),
    "wan_type_v6": frozenset({"disabled", "dhcpv6", "slaac", "static", "pppoe"}),
    "ipv6_setting_preference": frozenset({"auto", "manual"}),
    "ipv6_wan_delegation_type": frozenset({"none", "pd", "single_network", "static"}),
    "wan_ipv6_dns_preference": frozenset({"auto", "manual"}),
    "ipv6_interface_type": frozenset({"none", "static", "pd"}),
    "ipv6_ra_priority": frozenset({"high", "medium", "low"}),
    "ipv6_client_address_assignment": frozenset({"slaac", "dhcpv6"}),
}
_CONTROLLER_READ_ONLY_FIELDS = READ_ONLY_FIELDS | {"_id"}

# Manual DNS server slots handed to LAN clients, in slot order.
DHCP_DNS_FIELDS = ("dhcpd_dns_1", "dhcpd_dns_2", "dhcpd_dns_3", "dhcpd_dns_4")
DHCPV6_DNS_FIELDS = ("dhcpdv6_dns_1", "dhcpdv6_dns_2", "dhcpdv6_dns_3", "dhcpdv6_dns_4")


def _normalize_vlan_payload(payload: Dict[str, Any]) -> None:
    """Emit vlan as the controller-native int regardless of caller input type."""
    if "vlan" in payload:
        payload["vlan"] = int(payload["vlan"])


def _validate_ipv6_subnet(value: str) -> str:
    """Return ``value`` normalised if it is a usable static LAN IPv6 range, else raise ``ValueError``.

    Accepts gateway-address form only (``fd00:0:0:50::1/64``): the controller
    stores the range that way, and a bare network address would make the
    gateway claim the network address. Error messages name the rule broken,
    never echo the value.
    """
    text = value.strip()
    if "%" in text:
        raise ValueError("'ipv6_subnet' must not include a scope ID.")
    if "/" not in text:
        raise ValueError("'ipv6_subnet' must be a valid IPv6 CIDR (gateway address/prefix length).")
    try:
        interface = IPv6Interface(text)
    except ValueError:
        raise ValueError("'ipv6_subnet' must be a valid IPv6 CIDR (gateway address/prefix length).") from None
    prefixlen = interface.network.prefixlen
    if not _IPV6_SUBNET_MIN_PREFIX <= prefixlen <= _IPV6_SUBNET_MAX_PREFIX:
        raise ValueError(
            f"'ipv6_subnet' prefix length must be between /{_IPV6_SUBNET_MIN_PREFIX} and /{_IPV6_SUBNET_MAX_PREFIX}."
        )
    address = interface.ip
    if address == interface.network.network_address:
        raise ValueError("'ipv6_subnet' must name the gateway address inside the range, not the network address.")
    if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_link_local:
        raise ValueError("'ipv6_subnet' must be a unicast, non-link-local gateway address.")
    return str(interface)


def _validate_ipv6_dns_server(field_name: str, value: str) -> str:
    """Return a manual IPv6 DNS server in canonical form, else raise ``ValueError``.

    Error messages name the rule broken, never echo the value.
    """
    if "%" in value:
        raise ValueError(f"'{field_name}' must not include a scope ID.")
    try:
        address = ip_address(value)
    except ValueError:
        raise ValueError(f"'{field_name}' must be a valid IPv6 address or an empty string.") from None
    if address.version != 6:
        raise ValueError(f"'{field_name}' must be a valid IPv6 address or an empty string.")
    if address.is_unspecified or address.is_loopback or address.is_multicast:
        raise ValueError(f"'{field_name}' must be a unicast IPv6 address.")
    return str(address)


def _validate_payload(fields: Dict[str, Any], *, operation: str) -> Network:
    if not isinstance(fields, dict) or not fields:
        payload_name = "network_data" if operation == "create" else "update_data"
        raise ValueError(f"{payload_name} cannot be empty")
    read_only = sorted(set(fields) & _CONTROLLER_READ_ONLY_FIELDS)
    if read_only:
        raise ValueError(f"Network field(s) are read-only and cannot be {operation}d: {', '.join(read_only)}")
    unknown = sorted(set(fields) - MUTABLE_FIELDS - _CONTROLLER_READ_ONLY_FIELDS)
    if unknown:
        raise ValueError(f"Unknown network field(s): {', '.join(unknown)}")

    normalized = dict(fields)
    if "wan_load_balance_weight" in normalized:
        raw_weight = normalized["wan_load_balance_weight"]
        if isinstance(raw_weight, bool) or not isinstance(raw_weight, (int, str)):
            raise ValueError("'wan_load_balance_weight' must be an integer between 0 and 100.")
        try:
            weight = int(raw_weight)
        except ValueError:
            raise ValueError("'wan_load_balance_weight' must be an integer between 0 and 100.") from None
        if isinstance(raw_weight, str) and raw_weight.strip() != str(weight):
            raise ValueError("'wan_load_balance_weight' must be an integer between 0 and 100.")
        if weight < 0 or weight > 100:
            raise ValueError("'wan_load_balance_weight' must be between 0 and 100.")
        normalized["wan_load_balance_weight"] = weight
    original_vlan = normalized.get("vlan")
    if isinstance(original_vlan, bool):
        raise ValueError("'vlan' must be an integer between 1 and 4094.")
    if isinstance(original_vlan, int):
        normalized["vlan"] = str(original_vlan)
    try:
        model = Network.model_validate(normalized, strict=True)
    except ValidationError as error:
        raise ValueError(f"Invalid network {operation} data: {error.errors()[0]['msg']}") from None

    for field_name, allowed in _WRITE_ENUM_VALUES.items():
        value = getattr(model, field_name)
        if value is not None and value not in allowed:
            raise ValueError(f"'{field_name}' is not an allowed value. Must be one of {sorted(allowed)}.")
    if model.wan_networkgroup is not None and not re.fullmatch(r"WAN\d*", model.wan_networkgroup):
        raise ValueError("Invalid 'wan_networkgroup': expected WAN, WAN2, or another numbered WAN group.")

    if model.purpose == "guest" and operation != "create":
        raise ValueError(UNSAFE_GUEST_PURPOSE_ERROR)
    allowed_purposes = _ALLOWED_PURPOSES | {"guest"} if operation == "create" else _ALLOWED_PURPOSES
    if model.purpose is not None and model.purpose not in allowed_purposes:
        raise ValueError(f"'purpose' is not an allowed purpose. Must be one of {sorted(allowed_purposes)}.")
    if model.vlan is not None:
        try:
            vlan = int(model.vlan)
        except (TypeError, ValueError):
            raise ValueError("'vlan' must be an integer between 1 and 4094.") from None
        if vlan < 1 or vlan > 4094:
            raise ValueError("'vlan' must be between 1 and 4094.")
    if model.ip_subnet is not None:
        try:
            ip_interface(model.ip_subnet)
        except ValueError:
            raise ValueError("'ip_subnet' must be a valid IPv4 or IPv6 CIDR.") from None
    if model.ipv6_subnet is not None:
        if model.ipv6_interface_type is not None and model.ipv6_interface_type != "static":
            raise ValueError("'ipv6_subnet' can only be set when 'ipv6_interface_type' is 'static'.")
        model.ipv6_subnet = _validate_ipv6_subnet(model.ipv6_subnet)
    for field_name in ("wan_dns1", "wan_dns2", *DHCP_DNS_FIELDS):
        value = getattr(model, field_name)
        if not value:
            continue
        try:
            address = ip_address(value)
        except ValueError:
            raise ValueError(f"'{field_name}' must be a valid IPv4 address or an empty string.") from None
        if address.version != 4:
            raise ValueError(f"'{field_name}' must be a valid IPv4 address or an empty string.")
    for field_name in DHCPV6_DNS_FIELDS:
        value = getattr(model, field_name)
        if value:
            setattr(model, field_name, _validate_ipv6_dns_server(field_name, value))
    return model


def validate_wan_dns_state(current: Dict[str, Any], updates: Dict[str, Any]) -> None:
    """Reject a touched WAN DNS configuration with manual mode but no primary resolver."""
    dns_fields = {"wan_dns_preference", "wan_dns1", "wan_dns2"}
    if not dns_fields.intersection(updates):
        return
    preference = updates.get("wan_dns_preference", current.get("wan_dns_preference"))
    primary = updates.get("wan_dns1", current.get("wan_dns1"))
    if preference != "manual":
        return
    if not isinstance(primary, str) or not primary.strip():
        raise ValueError(
            "'wan_dns1' is required when the effective 'wan_dns_preference' is 'manual'. "
            "Provide a primary IPv4 resolver in the same update or switch the preference to 'auto'."
        )
    try:
        address = ip_address(primary)
    except ValueError:
        raise ValueError(
            "The effective 'wan_dns1' must be a valid IPv4 address when 'wan_dns_preference' is 'manual'."
        ) from None
    if address.version != 4:
        raise ValueError("The effective 'wan_dns1' must be a valid IPv4 address when 'wan_dns_preference' is 'manual'.")


def validate_ipv6_dns_state(current: Dict[str, Any], updates: Dict[str, Any]) -> None:
    """Reject a touched LAN IPv6 DNS configuration that would advertise no server.

    The effective state is ``updates`` over the stored ``current`` record. When
    ``dhcpdv6_dns_auto`` is effectively false, at least one manual server slot
    must hold an address; otherwise clients get no IPv6 DNS server. Updates that
    leave every IPv6 DNS field alone are not checked, so an already stored state
    does not block unrelated changes.
    """
    if not {"dhcpdv6_dns_auto", *DHCPV6_DNS_FIELDS}.intersection(updates):
        return
    if updates.get("dhcpdv6_dns_auto", current.get("dhcpdv6_dns_auto")) is not False:
        return
    for field_name in DHCPV6_DNS_FIELDS:
        server = updates.get(field_name, current.get(field_name))
        if isinstance(server, str) and server.strip():
            return
    raise ValueError(
        "At least one of 'dhcpdv6_dns_1' to 'dhcpdv6_dns_4' must be set when the effective "
        "'dhcpdv6_dns_auto' is false; otherwise the network advertises no IPv6 DNS server. "
        "Provide an IPv6 DNS server in the same request or set 'dhcpdv6_dns_auto' to true."
    )


def validate_ipv6_subnet_state(current: Dict[str, Any], updates: Dict[str, Any]) -> None:
    """Reject ``ipv6_subnet`` when the effective ``ipv6_interface_type`` is not ``static``.

    The effective type is the one in ``updates`` if present, otherwise the stored
    one from ``current``. A stored network without the key counts as non-static.
    """
    if "ipv6_subnet" not in updates:
        return
    if updates.get("ipv6_interface_type", current.get("ipv6_interface_type")) != "static":
        raise ValueError(
            "'ipv6_subnet' can only be set when the effective 'ipv6_interface_type' is 'static'. "
            "Set 'ipv6_interface_type' to 'static' in the same request."
        )


def is_hotspot_zone(zone: Mapping[str, Any]) -> bool:
    """Whether a V2 firewall-zone record is the built-in Hotspot zone.

    Matches the canonical ``zone_key`` the controller checks, never the
    user-editable zone name.
    """
    return zone.get("zone_key") == HOTSPOT_ZONE_KEY


def _is_neutral(value: Any, neutral: tuple[Any, ...]) -> bool:
    # Exact type match: direct callers can pass 0, 1 or "true", which plain
    # equality would let through as False.
    return any(type(value) is type(candidate) and value == candidate for candidate in neutral)


def validate_guest_create_fields(fields: Mapping[str, Any]) -> None:
    """Reject guest-create inputs the controller cannot place in the Hotspot zone.

    Works on raw dictionaries so direct manager callers get the same checks as
    public model validation. Zone identity still needs a controller lookup.
    """
    zone_id = fields.get("firewall_zone_id")
    if not isinstance(zone_id, str) or not zone_id.strip():
        raise ValueError(GUEST_HOTSPOT_ZONE_ERROR)
    if zone_id != zone_id.strip():
        # The zone lookup matches the stripped ID but the wire payload sends it
        # verbatim, so surrounding whitespace would verify one ID and write another.
        raise ValueError(
            "Guest network firewall_zone_id must not contain leading or trailing whitespace. "
            "No network mutation was attempted."
        )
    if not _is_neutral(fields.get("network_isolation_enabled"), (None, False)):
        raise ValueError(
            "Guest networks require network_isolation_enabled to be omitted, null, or false: the Hotspot "
            "zone does not accept isolated networks. No network mutation was attempted."
        )
    unsupported = sorted(
        name for name, neutral in _GUEST_UNSUPPORTED_FIELDS.items() if not _is_neutral(fields.get(name), neutral)
    )
    if unsupported:
        raise ValueError(
            "Guest networks must be gateway-routed LANs; switch-routed (Layer 3) and SD-WAN settings are "
            f"not supported: {', '.join(unsupported)}. No network mutation was attempted."
        )


def to_guest_create_wire(fields: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the controller create payload for a validated guest request.

    The input is not mutated; every other field, including ones this model
    does not know, is sent unchanged.
    """
    if fields.get("purpose") != "guest":
        raise ValueError("to_guest_create_wire only translates purpose='guest' create requests.")
    return {**fields, "purpose": GUEST_WIRE_PURPOSE}


def validate_create(fields: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a public Network create dictionary and return controller fields."""
    model = _validate_payload(fields, operation="create")
    missing = [name for name in ("name", "purpose") if getattr(model, name) in (None, "")]
    if missing:
        raise ValueError(f"Missing required fields: {', '.join(missing)}")
    if model.purpose == "guest":
        validate_guest_create_fields(fields)
    if model.vlan_enabled and model.vlan is None:
        raise ValueError("'vlan' is required when vlan_enabled is true")
    if model.purpose == "vlan-only":
        if model.vlan is None:
            raise ValueError("'vlan' is required for network purpose 'vlan-only'.")
    elif model.ip_subnet is None:
        raise ValueError(f"'ip_subnet' is required for network purpose '{model.purpose}'")
    if model.purpose != "vlan-only" and model.dhcpd_enabled is not False:
        if not model.dhcpd_start or not model.dhcpd_stop:
            raise ValueError(
                "'dhcpd_start' and 'dhcpd_stop' are required if dhcpd_enabled is true (and purpose is not vlan-only)."
            )

    payload = to_controller_create(model)
    _normalize_vlan_payload(payload)
    payload.setdefault("enabled", True)
    validate_wan_dns_state({}, payload)
    validate_ipv6_dns_state({}, payload)
    validate_ipv6_subnet_state({}, payload)
    return payload


def validate_update(fields: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a public partial Network update dictionary and return controller fields."""
    model = _validate_payload(fields, operation="update")
    payload = to_controller_update(model.model_dump(include=set(fields), exclude_none=True))
    _normalize_vlan_payload(payload)
    if not payload:
        raise ValueError("No valid mutable fields provided for update.")
    return payload
