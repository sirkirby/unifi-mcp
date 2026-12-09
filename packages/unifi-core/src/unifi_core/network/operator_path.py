"""What this server's own path to the controller depends on.

Some routine writes can cut off the operator rather than a device: blocking
the client this server runs on, disabling the VPN server it connects through,
or routing a local subnet away. Core refuses those when it can tell, and these
helpers say what it can tell:

* :func:`operator_source_address` is the local address this host uses to reach
  the controller, from a routing lookup (a UDP ``connect``, which sends
  nothing). Behind NAT or a tunnel the controller sees a different address, so
  a refusal keyed on it covers the direct and VPN cases, not every case.
* :func:`local_subnets` are the site's LAN subnets from its network configs.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from typing import Any, Dict, Iterable, List, Optional, Union

logger = logging.getLogger(__name__)

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]
IPNetwork = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]

# Network purposes that are not a local LAN: their ip_subnet is a tunnel pool or absent.
_NON_LAN_PURPOSES = frozenset({"wan", "remote-user-vpn", "site-vpn", "vpn-client", "vlan-only"})


async def operator_source_address(host: Any, port: Any = 443) -> Optional[IPAddress]:
    """The local address this host uses to reach ``host``, or ``None`` when unknown."""
    if not isinstance(host, str) or not host:
        return None
    try:
        port_number = int(port or 443)
        infos = await asyncio.get_running_loop().getaddrinfo(host, port_number, type=socket.SOCK_DGRAM)
    except (OSError, ValueError, TypeError):
        return None
    for family, sock_type, proto, _canonname, address in infos:
        try:
            with socket.socket(family, sock_type, proto) as probe:
                probe.connect(address)
                return ipaddress.ip_address(probe.getsockname()[0])
        except (OSError, ValueError):
            continue
    return None


async def connection_source_address(connection: Any) -> Optional[IPAddress]:
    """:func:`operator_source_address` for a Network connection manager."""
    return await operator_source_address(getattr(connection, "host", None), getattr(connection, "port", 443))


def parse_network(value: Any) -> Optional[IPNetwork]:
    """An address or CIDR as a network (host bits allowed), or ``None``."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return ipaddress.ip_network(value.strip(), strict=False)
    except ValueError:
        return None


def parse_address(value: Any) -> Optional[IPAddress]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def local_subnets(network_configs: Iterable[Dict[str, Any]]) -> List[tuple[str, IPNetwork]]:
    """``(name, subnet)`` for each enabled LAN network with an ``ip_subnet``."""
    subnets = []
    for config in network_configs:
        if not isinstance(config, dict) or config.get("enabled") is False:
            continue
        if str(config.get("purpose") or "").lower() in _NON_LAN_PURPOSES:
            continue
        subnet = parse_network(config.get("ip_subnet"))
        if subnet is not None:
            subnets.append((str(config.get("name") or config.get("_id") or "a network"), subnet))
    return subnets


def overlapping_local_subnet(
    destination: IPNetwork, subnets: Iterable[tuple[str, IPNetwork]], *, within_only: bool = False
) -> Optional[tuple[str, IPNetwork]]:
    """The first local subnet ``destination`` overlaps, or ``None``.

    With ``within_only``, only a destination inside a local subnet (or equal to
    it) counts: a destination-based route to a wider prefix loses to the
    connected route by longest-prefix match, so it strands nothing.
    """
    for name, subnet in subnets:
        if subnet.version != destination.version:
            continue
        if destination.subnet_of(subnet) if within_only else subnet.overlaps(destination):
            return name, subnet
    return None


_VPN_SERVER_SUBNET_KEYS = ("ip_subnet", "wireguard_server_subnet", "openvpn_server_subnet")


def vpn_server_path_refusal(server: Dict[str, Any], source: Optional[IPAddress]) -> Optional[str]:
    """Why disabling ``server`` would cut this server off, or ``None``.

    Refused when this host's source address toward the controller lies in the
    VPN server's client address pool: this server is connected through it.
    """
    if source is None or not isinstance(server, dict):
        return None
    for key in _VPN_SERVER_SUBNET_KEYS:
        values = server.get(key)
        for value in values if isinstance(values, list) else [values]:
            pool = parse_network(value)
            if pool is not None and pool.version == source.version and source in pool:
                return (
                    f"Refusing to disable VPN server '{server.get('name') or server.get('_id')}': this server reaches "
                    f"the controller from {source}, inside the VPN's client pool {pool}, so disabling it would cut "
                    "this server off."
                )
    return None


def route_path_refusal(
    destinations: Iterable[IPNetwork],
    subnets: Iterable[tuple[str, IPNetwork]],
    what: str,
    *,
    within_only: bool = False,
) -> Optional[str]:
    """Why routing ``destinations`` away would strand a local network, or ``None``.

    Static routes pass ``within_only`` (see :func:`overlapping_local_subnet`);
    policy-based traffic routes match before the routing table, so any overlap counts.
    """
    subnets = list(subnets)
    for destination in destinations:
        hit = overlapping_local_subnet(destination, subnets, within_only=within_only)
        if hit is not None:
            name, subnet = hit
            return (
                f"Refusing this {what}: its destination {destination} overlaps the local network '{name}' "
                f"({subnet}), so traffic to hosts on that network would be routed away from it. Route a "
                "destination outside the site's local networks."
            )
    return None


def traffic_route_destinations(route: Dict[str, Any]) -> List[IPNetwork]:
    """The IP destinations an IP-matching traffic route sends away, as networks."""
    if str(route.get("matching_target") or "").upper() != "IP":
        return []
    destinations: List[IPNetwork] = []
    for entry in route.get("ip_addresses") or []:
        network = parse_network(entry.get("ip_or_subnet")) if isinstance(entry, dict) else None
        if network is not None:
            destinations.append(network)
    for entry in route.get("ip_ranges") or []:
        if not isinstance(entry, dict):
            continue
        start, stop = parse_address(entry.get("ip_start")), parse_address(entry.get("ip_stop"))
        if start is not None and stop is not None and start.version == stop.version and start <= stop:
            destinations.extend(ipaddress.summarize_address_range(start, stop))
    return destinations
