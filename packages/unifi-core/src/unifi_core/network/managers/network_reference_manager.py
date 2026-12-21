"""What references a network, read from the session API.

The Integration API references endpoint fails for networks that a firewall
policy or a switch-port override names, so the same dependencies are read here
from the session objects that hold them: WLANs, port profiles, device port
overrides, V2 firewall policies and clients.

Each family is read on its own. A family whose read fails is reported in
``unavailable`` and kept out of ``counts``, so a failed read never looks like a
network with no references. A family whose list may stop short of everything
the controller holds is reported in ``partial``, so its entries and count are
a minimum. The read needs the controller session: in API-key-only mode the
connection reports that before any family is read.

A client's fixed IP and virtual network override come from its saved record,
and where it is connected comes from its live record. A saved ``network_id``
can still hold an id the network had before the controller renumbered it, so a
reservation belongs to the network whose subnet holds the address.
"""

from __future__ import annotations

import logging
from functools import partial
from typing import Any, Dict, List, Optional

from unifi_core.exceptions import (
    UniFiConnectionError,
    UniFiMalformedResponseError,
    UniFiNotFoundError,
)
from unifi_core.mac import normalize_mac
from unifi_core.network.managers.client_manager import ClientManager
from unifi_core.network.managers.connection_manager import REST_USER_ROW_CAP, ConnectionManager
from unifi_core.network.managers.device_manager import DeviceManager
from unifi_core.network.managers.firewall_manager import FirewallManager
from unifi_core.network.managers.network_manager import NetworkManager
from unifi_core.network.managers.switch_manager import SwitchManager
from unifi_core.network.operator_path import IPNetwork, parse_address, parse_network

logger = logging.getLogger("unifi-network-mcp")

# Families whose entries carry a role, where an exclusion alone is not a use.
ROLED_FAMILIES = ("port_profiles", "device_port_overrides")


def _raw(obj: Any) -> Dict[str, Any]:
    """The controller payload behind an aiounifi item or a plain dict.

    Raises:
        UniFiMalformedResponseError: the entry carries no JSON payload, so the
            family cannot be read as a whole.
    """
    raw = getattr(obj, "raw", None)
    if isinstance(raw, dict):
        return raw
    if isinstance(obj, dict):
        return obj
    raise UniFiMalformedResponseError("A controller entry in a reference read carried no JSON payload.")


def _id_list(value: Any) -> List[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _counted(family: str, entries: List[Dict[str, Any]]) -> int:
    """Entries that use the network. An entry that only excludes it is not one."""
    if family in ROLED_FAMILIES:
        return sum(1 for entry in entries if any(role != "excluded" for role in entry.get("role") or []))
    return len(entries)


class NetworkReferenceManager:
    """Reads which controller objects reference a network."""

    def __init__(
        self,
        connection_manager: ConnectionManager,
        *,
        network_manager: NetworkManager,
        switch_manager: SwitchManager,
        device_manager: DeviceManager,
        firewall_manager: FirewallManager,
        client_manager: ClientManager,
    ):
        self._connection = connection_manager
        self._networks = network_manager
        self._switches = switch_manager
        self._devices = device_manager
        self._firewall = firewall_manager
        self._clients = client_manager

    async def get_network_references(self, network_id: str, *, include_clients: bool = True) -> Dict[str, Any]:
        """Return every object that names ``network_id``.

        Raises:
            UniFiAuthError: the connection is API-key-only and cannot read
                session objects; the connection raises its own remediation text.
            UniFiConnectionError: the controller did not answer.
            UniFiMalformedResponseError: the network list could not be read.
            UniFiNotFoundError: no network on the controller has that id.
        """
        if not await self._connection.ensure_connected():
            raise UniFiConnectionError("The controller did not answer the reference read.")
        try:
            networks = await self._networks.get_networks()
        except RuntimeError as exc:
            raise UniFiMalformedResponseError("The controller returned a network list that could not be read.") from exc
        network = next((item for item in networks if _raw(item).get("_id") == network_id), None)
        if network is None:
            raise UniFiNotFoundError("network", network_id)

        families: Dict[str, List[Dict[str, Any]]] = {}
        unavailable: List[str] = []
        incomplete: List[str] = []

        readers = {
            "wlans": self._wlans,
            "port_profiles": self._port_profiles,
            "device_port_overrides": self._device_port_overrides,
            "firewall_policies": self._firewall_policies,
        }
        if include_clients:
            readers["clients"] = partial(self._clients_referencing, networks=networks, incomplete=incomplete)

        for family, reader in readers.items():
            try:
                families[family] = await reader(network_id)
            except Exception as exc:
                logger.error("Error reading %s for network references: %s", family, type(exc).__name__)
                unavailable.append(family)

        return {
            "network_id": network_id,
            "name": _raw(network).get("name", ""),
            "references": families,
            "counts": {family: _counted(family, entries) for family, entries in families.items()},
            "unavailable": unavailable,
            "partial": incomplete,
        }

    async def _wlans(self, network_id: str) -> List[Dict[str, Any]]:
        references = []
        for wlan in await self._networks.get_wlans():
            raw = _raw(wlan)
            networks = {raw.get("networkconf_id")}
            for key in raw.get("private_preshared_keys") or []:
                if isinstance(key, dict):
                    networks.add(key.get("networkconf_id"))
            if network_id in networks:
                references.append({"id": raw.get("_id", ""), "name": raw.get("name", "")})
        return references

    async def _port_profiles(self, network_id: str) -> List[Dict[str, Any]]:
        references = []
        for profile in await self._switches.get_port_profiles():
            raw = _raw(profile)
            roles = _roles(raw, network_id)
            if roles:
                references.append({"id": raw.get("_id", ""), "name": raw.get("name", ""), "role": roles})
        return references

    async def _device_port_overrides(self, network_id: str) -> List[Dict[str, Any]]:
        references = []
        for device in await self._devices.get_devices():
            raw = _raw(device)
            for override in raw.get("port_overrides") or []:
                if not isinstance(override, dict):
                    continue
                roles = _roles(override, network_id)
                if roles:
                    references.append(
                        {
                            "device_id": raw.get("_id", ""),
                            "device_name": raw.get("name", ""),
                            "device_mac": raw.get("mac", ""),
                            "port_idx": override.get("port_idx"),
                            "role": roles,
                        }
                    )
        return references

    async def _firewall_policies(self, network_id: str) -> List[Dict[str, Any]]:
        references = []
        for policy in await self._firewall.get_firewall_policies(include_predefined=False):
            raw = _raw(policy)
            source = raw.get("source")
            destination = raw.get("destination")
            in_source = network_id in _id_list(source.get("network_ids") if isinstance(source, dict) else None)
            in_destination = network_id in _id_list(
                destination.get("network_ids") if isinstance(destination, dict) else None
            )
            if in_source or in_destination:
                direction = "both" if in_source and in_destination else ("source" if in_source else "destination")
                references.append({"id": raw.get("_id", ""), "name": raw.get("name", ""), "direction": direction})
        return references

    async def _clients_referencing(
        self, network_id: str, *, networks: List[Any], incomplete: List[str]
    ) -> List[Dict[str, Any]]:
        # Two separate reads: the merged offline view drops a failed live read
        # and writes live fields over the saved ones.
        saved_rows = [_raw(client) for client in await self._clients.get_all_clients()]
        saved = _by_mac(saved_rows)
        live = _by_mac([_raw(client) for client in await self._clients.get_clients()])
        subnets = _subnets(networks)

        references = []
        for key in {**saved, **live}:
            record = saved.get(key, {})
            online = live.get(key, {})
            reason = _client_reason(record, online, network_id, subnets)
            if reason is None:
                continue
            shown = {**record, **online}
            references.append(
                {
                    "mac": shown.get("mac", ""),
                    "name": shown.get("name", ""),
                    "hostname": shown.get("hostname", ""),
                    "reason": reason,
                }
            )
        if len(saved_rows) >= REST_USER_ROW_CAP:
            incomplete.append("clients")
        return references


def _by_mac(records: List[Dict[str, Any]]) -> Dict[Any, Dict[str, Any]]:
    """Client records keyed by MAC. A record without one stands alone."""
    return {normalize_mac(record.get("mac")) or id(record): record for record in records}


def _subnets(networks: List[Any]) -> Dict[str, IPNetwork]:
    """Each network's subnet by network id, for those that have one."""
    subnets = {}
    for network in networks:
        raw = _raw(network)
        subnet = parse_network(raw.get("ip_subnet"))
        if subnet is not None:
            subnets[raw.get("_id", "")] = subnet
    return subnets


def _reserved_on(record: Dict[str, Any], network_id: str, subnets: Dict[str, IPNetwork]) -> bool:
    """Whether a fixed IP reservation belongs to the network.

    The address decides. The saved ``network_id`` counts only when no subnet
    holds the address.
    """
    address = parse_address(record.get("fixed_ip"))
    holders = [] if address is None else [key for key, subnet in subnets.items() if address in subnet]
    if holders:
        return network_id in holders
    return record.get("network_id") == network_id


def _client_reason(
    record: Dict[str, Any], online: Dict[str, Any], network_id: str, subnets: Dict[str, IPNetwork]
) -> Optional[str]:
    """Why a client references the network, from its saved and live records."""
    if record.get("virtual_network_override_id") == network_id:
        return "network_override"
    if record.get("use_fixedip") and _reserved_on(record, network_id, subnets):
        return "fixed_ip"
    if online.get("network_id") == network_id:
        return "connected"
    return None


def _roles(raw: Dict[str, Any], network_id: str) -> List[str]:
    """The ways a port profile or port override names the network."""
    roles = []
    if raw.get("native_networkconf_id") == network_id:
        roles.append("native")
    if network_id in _id_list(raw.get("tagged_networkconf_ids")):
        roles.append("tagged")
    if network_id in _id_list(raw.get("excluded_networkconf_ids")):
        roles.append("excluded")
    return roles
