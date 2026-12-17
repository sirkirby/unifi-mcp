"""What a reachability-class change could cut off, and the targets core refuses.

A ``reachability`` tool can cut a device, its clients or this server off from
the controller. Each one reads the site's topology (:func:`read_topology`),
asks the matching ``assess_*`` function what the change touches, and puts the
returned block in its preview as ``reachability``. The same function raises
:class:`ReachabilityRefusal` for a target it can tell is unsafe, and the
manager's write path calls it again before writing, so the preview and the
confirmed call refuse alike.

What the topology says, and where it comes from:

* a device's uplink parent is ``uplink.uplink_mac``, else ``last_uplink``;
  the port it arrives on at the parent is ``uplink_remote_port``;
* a switch's uplink ports are its ``port_table`` entries with ``is_uplink``,
  and the ports a child device's uplink arrives on;
* this server's host is the client whose ``ip`` is the address this host routes
  to the controller from (:func:`connection_source_address`); its path is the
  switch port or AP it is attached to and every device up to the gateway. The
  controller's own host is found the same way when it is a client, and is the
  device with its address when it is a console;
* a device's management network is its ``mgmt_network_id``, else the default
  LAN (``attr_hidden_id == "LAN"``).

Anything the reads cannot settle (no client record for this host, no subnet for
a network, an outlet's load) is reported as ``"unknown"``, never guessed.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Set

from aiounifi.models.api import ApiRequest

from unifi_core.exceptions import UniFiValidationError
from unifi_core.mac import canonical_mac
from unifi_core.network.operator_path import IPAddress, connection_source_address, parse_address, parse_network

logger = logging.getLogger(__name__)

UNKNOWN = "unknown"
_GATEWAY_TYPE_PREFIXES = ("ugw", "udm", "uxg")

# Port-override keys that change nothing about forwarding.
_COSMETIC_PORT_KEYS = frozenset({"name"})
# Port-profile fields that change nothing about forwarding.
_COSMETIC_PROFILE_KEYS = frozenset({"name"})
# Network fields whose change on a network carrying management can strand what is on it.
_NETWORK_PATH_FIELDS = frozenset({"ip_subnet", "vlan", "vlan_enabled", "purpose", "networkgroup"})


class ReachabilityRefusal(UniFiValidationError):
    """A reachability change core refuses: it would cut off a detectable dependent."""


def _mac(value: Any) -> Optional[str]:
    return canonical_mac(value)


def _rows(response: Any) -> List[Dict[str, Any]]:
    rows = response.get("data", []) if isinstance(response, dict) else response
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


@dataclass(frozen=True)
class Topology:
    """One read of the site, enough to say what a change touches."""

    devices: List[Dict[str, Any]]
    networks: Optional[List[Dict[str, Any]]] = None  # None: could not be read
    clients: Optional[List[Dict[str, Any]]] = None  # None: could not be read
    source: Optional[IPAddress] = None  # this host's address toward the controller
    controller: Optional[IPAddress] = None  # the controller's address, when known
    port_profiles: Optional[List[Dict[str, Any]]] = None  # None: not read or could not be read

    # --- devices --------------------------------------------------------------

    def device(self, mac: Any) -> Optional[Dict[str, Any]]:
        wanted = _mac(mac)
        return next((d for d in self.devices if wanted and _mac(d.get("mac")) == wanted), None)

    @staticmethod
    def label(device: Optional[Dict[str, Any]]) -> str:
        if not device:
            return UNKNOWN
        return str(device.get("name") or device.get("model") or device.get("mac") or UNKNOWN)

    @staticmethod
    def uplink(device: Dict[str, Any]) -> Dict[str, Any]:
        """``uplink`` when it names a parent, else ``last_uplink``, else ``{}``."""
        for key in ("uplink", "last_uplink"):
            block = device.get(key)
            if isinstance(block, dict) and block.get("uplink_mac"):
                return block
        return {}

    def parent(self, device: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return self.device(self.uplink(device).get("uplink_mac"))

    def children(self, mac: Any) -> List[Dict[str, Any]]:
        wanted = _mac(mac)
        return [d for d in self.devices if wanted and _mac(self.uplink(d).get("uplink_mac")) == wanted]

    def descendants(self, macs: Iterable[Any]) -> List[Dict[str, Any]]:
        """Every device whose uplink chain passes through one of ``macs`` (not those devices)."""
        frontier = [m for m in (_mac(x) for x in macs) if m]
        seen: Set[str] = set(frontier)
        found: List[Dict[str, Any]] = []
        while frontier:
            for child in self.children(frontier.pop()):
                child_mac = _mac(child.get("mac"))
                if child_mac and child_mac not in seen:
                    seen.add(child_mac)
                    found.append(child)
                    frontier.append(child_mac)
        return found

    def ancestors(self, device: Dict[str, Any]) -> List[Dict[str, Any]]:
        chain, seen = [], {_mac(device.get("mac"))}
        parent = self.parent(device)
        while parent is not None and _mac(parent.get("mac")) not in seen:
            seen.add(_mac(parent.get("mac")))
            chain.append(parent)
            parent = self.parent(parent)
        return chain

    @staticmethod
    def is_gateway(device: Dict[str, Any]) -> bool:
        device_type = str(device.get("type") or "").lower()
        return device_type.startswith(_GATEWAY_TYPE_PREFIXES) or isinstance(device.get("wan1"), dict)

    def uplink_ports(self, switch: Dict[str, Any]) -> Dict[int, str]:
        """``{port_idx: why}`` for the switch's own uplink ports and those its child devices arrive on."""
        ports: Dict[int, str] = {}
        for entry in switch.get("port_table") or []:
            if isinstance(entry, dict) and entry.get("is_uplink") and isinstance(entry.get("port_idx"), int):
                ports[entry["port_idx"]] = "this switch's uplink"
        for child in self.children(switch.get("mac")):
            port = self.uplink(child).get("uplink_remote_port")
            if isinstance(port, int):
                ports.setdefault(port, f"uplink of {self.label(child)}")
        return ports

    def port_profile(self, profile_id: Any) -> Optional[Dict[str, Any]]:
        return next((p for p in self.port_profiles or [] if p.get("_id") == profile_id), None)

    # --- hosts ----------------------------------------------------------------

    def client_at(self, address: Optional[IPAddress]) -> Any:
        """The client record holding ``address``; ``UNKNOWN`` when clients or the address are unknown."""
        if address is None or self.clients is None:
            return UNKNOWN
        return next((c for c in self.clients if parse_address(c.get("ip")) == address), None)

    def host_attachment(self, address: Optional[IPAddress]) -> Any:
        """Where a host attaches: ``{device, port}``; ``None`` when off-site, ``UNKNOWN`` when unknown."""
        device = next((d for d in self.devices if address is not None and parse_address(d.get("ip")) == address), None)
        if device is not None:
            return {"device": device, "port": None, "is_device": True}
        client = self.client_at(address)
        if client is UNKNOWN or client is None:
            return client
        attached = self.device(client.get("sw_mac") or client.get("ap_mac"))
        if attached is None:
            return UNKNOWN
        port = client.get("sw_port") if client.get("sw_mac") else None
        return {"device": attached, "port": port if isinstance(port, int) else None, "is_device": False}

    def management_path(self) -> Any:
        """``(device macs, {switch mac: {port: why}})`` this server and the controller depend on, or ``UNKNOWN``.

        The devices are each host's attachment point and every device above
        it; the ports are where each host plugs into its switch. A host that is
        not on the site (reaching it over the internet) adds nothing. Unknown
        when either host's attachment is: a partial path would understate it.
        """
        macs: Set[str] = set()
        ports: Dict[str, Dict[int, str]] = {}
        for address, who in ((self.source, "this server's host"), (self.controller, "the controller's host")):
            attachment = self.host_attachment(address)
            if attachment is UNKNOWN:
                return UNKNOWN
            if attachment is None:
                continue
            device = attachment["device"]
            chain = [device, *self.ancestors(device)]
            macs.update(m for m in (_mac(d.get("mac")) for d in chain) if m)
            if attachment["port"] is not None:
                ports.setdefault(_mac(device.get("mac")), {})[attachment["port"]] = who
        return macs, ports

    def clients_on(self, device_macs: Iterable[Any], ports: Optional[Dict[str, Set[int]]] = None) -> Any:
        """Clients attached to ``device_macs`` (or only to ``ports`` on those switches); ``UNKNOWN`` if unread."""
        if self.clients is None:
            return UNKNOWN
        wanted = {m for m in (_mac(x) for x in device_macs) if m}
        count = 0
        for client in self.clients:
            sw_mac, ap_mac = _mac(client.get("sw_mac")), _mac(client.get("ap_mac"))
            if ports is not None:
                if sw_mac in ports and client.get("sw_port") in ports[sw_mac]:
                    count += 1
            elif sw_mac in wanted or ap_mac in wanted:
                count += 1
        return count

    # --- networks -------------------------------------------------------------

    def network(self, network_id: Any) -> Optional[Dict[str, Any]]:
        return next((n for n in self.networks or [] if n.get("_id") == network_id), None)

    def default_lan(self) -> Optional[Dict[str, Any]]:
        return next((n for n in self.networks or [] if n.get("attr_hidden_id") == "LAN"), None)

    def management_network(self, device: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if self.networks is None:
            return None
        managed_on = device.get("mgmt_network_id")
        return self.network(managed_on) if managed_on else self.default_lan()


def block(
    *,
    target: str,
    affected_devices: Any,
    affected_clients: Any,
    operator_path: str,
    uplink: Dict[str, Any],
    checks_passed: List[str],
    warning: str,
    recovery: str,
    management_address: Optional[Dict[str, Any]] = None,
    affected_ports: Any = None,
) -> Dict[str, Any]:
    """The ``reachability`` block a reachability tool's preview carries."""
    result: Dict[str, Any] = {
        "target": target,
        "management_address": management_address or {"current": "unchanged", "new": "unchanged"},
        "affected_devices": affected_devices,
        "affected_clients": affected_clients,
        "operator_path": operator_path,
        "uplink": uplink,
        "checks_passed": checks_passed,
        "warning": warning,
        "recovery": recovery,
    }
    if affected_ports is not None:
        result["affected_ports"] = affected_ports
    return result


def _names(devices: Iterable[Dict[str, Any]]) -> List[str]:
    return [Topology.label(d) for d in devices]


def _uplink_view(topology: Topology, device: Dict[str, Any]) -> Dict[str, Any]:
    up = topology.uplink(device)
    parent = topology.parent(device)
    return {
        "parent": Topology.label(parent) if parent else (UNKNOWN if up else None),
        "parent_port": up.get("uplink_remote_port", UNKNOWN) if up else None,
        "dependents": _names(topology.children(device.get("mac"))),
    }


def _path_state(topology: Topology, device_macs: Iterable[Any]) -> str:
    path = topology.management_path()
    if path is UNKNOWN:
        return UNKNOWN
    wanted = {m for m in (_mac(x) for x in device_macs) if m}
    return "touched" if wanted & path[0] else "not touched"


# ---------------------------------------------------------------------------
# Device IP settings
# ---------------------------------------------------------------------------


def assess_device_ip(topology: Topology, device: Dict[str, Any], change: Dict[str, Any]) -> Dict[str, Any]:
    """Refuse a static address outside the device's management network; describe the rest.

    ``change`` is :func:`ip_settings_change`'s result.
    """
    name = Topology.label(device)
    requested = change.get("requested") or {}
    checks: List[str] = []
    network = topology.management_network(device)
    subnet = parse_network(network.get("ip_subnet")) if network else None
    new_address: Any = UNKNOWN
    warnings: List[str] = []
    if requested.get("mode") == "static":
        new_address = requested.get("ip")
        address = parse_address(new_address)
        if subnet is None or address is None:
            warnings.append("The device's management subnet is unknown, so the new address was not checked against it.")
        elif address not in subnet:
            raise ReachabilityRefusal(
                f"Refusing to give {name} the address {address}: it is outside {subnet}, the subnet of its management "
                f"network '{network.get('name')}', so the device could no longer reach the controller."
            )
        else:
            checks.append(f"{address} is inside the management network '{network.get('name')}' ({subnet})")
            gateway = parse_address(requested.get("gateway"))
            expected_gateway = parse_address(str(network.get("ip_subnet") or "").split("/")[0])
            if gateway is not None and expected_gateway is not None and gateway != expected_gateway:
                warnings.append(
                    f"The gateway {gateway} is not the network's gateway {expected_gateway}; the device reaches "
                    "the controller only if that gateway routes to it."
                )
    elif requested.get("mode") == "dhcp":
        new_address = "assigned by DHCP"
    descendants = topology.descendants([device.get("mac")])
    affected = [device, *descendants]
    return block(
        target=f"device {name}",
        management_address={"current": device.get("ip") or UNKNOWN, "new": new_address},
        affected_devices=_names(affected),
        affected_clients=topology.clients_on(d.get("mac") for d in affected),
        operator_path=_path_state(topology, [device.get("mac")]),
        uplink=_uplink_view(topology, device),
        checks_passed=checks,
        warning=" ".join(
            [
                f"If the address is wrong, {name} and every device behind it lose contact with the controller.",
                *warnings,
            ]
        ),
        recovery=(
            f"Set {name} back to DHCP while it still reports in; if it stops reporting, reset it to defaults on "
            "site (it then takes a DHCP address) and adopt it again."
        ),
    )


# ---------------------------------------------------------------------------
# Device management networks
# ---------------------------------------------------------------------------


def _forwarding_delivery(port: Dict[str, Any], target_id: Any) -> tuple[str, str]:
    """Whether one port or resolved port profile carries the target network."""
    if port.get("forward") == "disabled":
        return "blocked", "The upstream switch port is disabled."
    if port.get("forward") == "all" or port.get("tagged_vlan_mgmt") == "auto":
        return "verified", "The upstream switch port forwards all networks."
    if port.get("forward") == "native" or port.get("tagged_vlan_mgmt") == "block_all":
        native_id = port.get("native_networkconf_id")
        if not native_id:
            return UNKNOWN, "The native-only uplink does not report its native network."
        if native_id == target_id:
            return "verified", "The target network is the upstream port's native network."
        return "blocked", "The native-only upstream switch port does not carry the target network."
    if port.get("forward") == "customize" or port.get("tagged_vlan_mgmt") == "custom":
        native_id = port.get("native_networkconf_id")
        if native_id == target_id:
            return "verified", "The target network is the custom upstream port's native network."
        if "excluded_networkconf_ids" in port:
            excluded = port["excluded_networkconf_ids"]
            if not isinstance(excluded, list):
                return UNKNOWN, "The custom upstream switch port's excluded-network list is unreadable."
            if target_id in excluded:
                return "blocked", "The custom upstream switch port excludes the target network."
            return "verified", "The target network is not excluded on the custom upstream switch port."
        included = port.get("tagged_networkconf_ids")
        if not isinstance(included, list):
            return UNKNOWN, "The custom upstream switch port does not report its tagged networks."
        if target_id not in included:
            return "blocked", "The custom upstream switch port does not include the target network."
        return "verified", "The target network is tagged on the custom upstream switch port."
    return UNKNOWN, "The upstream switch port's forwarding mode is unrecognized; verify VLAN delivery."


def _management_uplink_delivery(
    topology: Topology, device: Dict[str, Any], target_network: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """Best-effort delivery check using only the topology's resolved uplink and parent."""
    target_id = target_network.get("_id") if target_network else None
    result: Dict[str, Any] = {"target_network_id": target_id}

    def finish(status: str, detail: str, **context: Any) -> Dict[str, Any]:
        return {**result, "status": status, "detail": detail, **context}

    if not isinstance(target_id, str) or not target_id:
        return finish(UNKNOWN, "The target network has no usable ID; target network delivery cannot be verified.")
    uplink = topology.uplink(device)
    if not uplink:
        return finish(UNKNOWN, "The device reports no uplink; target network delivery cannot be verified.")
    if uplink.get("type") != "wire":
        return finish(
            UNKNOWN,
            "The device's mesh or non-wired uplink cannot be checked for target network delivery.",
        )
    parent = topology.parent(device)
    if parent is None:
        return finish(UNKNOWN, "The upstream switch could not be read; target network delivery is unverified.")
    port_idx = uplink.get("uplink_remote_port")
    ports = parent.get("port_table")
    port = None
    if port_idx is not None and isinstance(ports, list):
        port = next(
            (item for item in ports if isinstance(item, dict) and str(item.get("port_idx")) == str(port_idx)),
            None,
        )
    if port is None:
        return finish(UNKNOWN, "The upstream switch port was not found; target network delivery is unverified.")
    context = {"source": "switch_port", "port_idx": port.get("port_idx")}
    if port.get("disabled") is True or port.get("forward") == "disabled":
        return finish("blocked", "The upstream switch port is disabled.", **context)
    profile_id = port.get("portconf_id")
    if profile_id:
        context["port_profile_id"] = profile_id
        profile = topology.port_profile(profile_id)
        if profile is None:
            reason = "could not be read" if topology.port_profiles is None else "was not found"
            return finish(
                UNKNOWN,
                f"The upstream switch port's profile {reason}; target network delivery is unverified.",
                **context,
            )
        context["port_profile_name"] = profile.get("name") or UNKNOWN
        status, detail = _forwarding_delivery(profile, target_id)
        return finish(status, detail, **context)
    status, detail = _forwarding_delivery(port, target_id)
    return finish(status, detail, **context)


def assess_management_network(topology: Topology, device: Dict[str, Any], change: Dict[str, Any]) -> Dict[str, Any]:
    """Assess target-network delivery over a device's current wired uplink.

    ``change`` is :func:`management_network_change`'s result. Unknown delivery
    remains confirmable with a warning; an explicitly blocked uplink is refused.
    """
    name = Topology.label(device)
    requested = change.get("requested") or {}
    current_view = change.get("current") or {}
    current_network = topology.management_network(device)
    target_network = topology.network(requested.get("mgmt_network_id"))
    current_name = (current_network or {}).get("name") or current_view.get("name") or UNKNOWN
    target_name = (target_network or {}).get("name") or requested.get("name") or UNKNOWN
    delivery = _management_uplink_delivery(topology, device, target_network)
    if delivery["status"] == "blocked":
        raise ReachabilityRefusal(
            f"Refusing to move {name} to management network '{target_name}': {delivery['detail']}"
        )

    checks = [delivery["detail"]] if delivery["status"] == "verified" else []
    warnings = [
        f"If {name} cannot obtain an address and reach the controller on '{target_name}', it and every device "
        "behind it lose contact with the controller."
    ]
    if delivery["status"] == UNKNOWN:
        warnings.append(delivery["detail"])
    if target_network and target_network.get("purpose") == "vlan-only":
        warnings.extend(
            [
                "External DHCP on the target VLAN was acknowledged, but Core cannot verify it.",
                "The route from the target VLAN back to the controller is unverified.",
            ]
        )
    descendants = topology.descendants([device.get("mac")])
    affected = [device, *descendants]
    return block(
        target=f"management network of {name}",
        management_address={"current": current_name, "new": target_name},
        affected_devices=_names(affected),
        affected_clients=topology.clients_on(d.get("mac") for d in affected),
        operator_path=_path_state(topology, [device.get("mac")]),
        uplink={**_uplink_view(topology, device), "delivery": delivery},
        checks_passed=checks,
        warning=" ".join(warnings),
        recovery=(
            f"Move {name} back to its previous management network '{current_name}' while it still reports in; "
            "otherwise reset it on site and re-adopt it."
        ),
    )


# ---------------------------------------------------------------------------
# Radios
# ---------------------------------------------------------------------------


def _wireless_children(topology: Topology, device: Dict[str, Any], band: Optional[str]) -> List[Dict[str, Any]]:
    found = []
    for child in topology.children(device.get("mac")):
        up = topology.uplink(child)
        if str(up.get("type") or "").lower() != "wireless":
            continue
        child_band = up.get("radio") or up.get("radio_band")
        if band is None or child_band in (None, band):
            found.append(child)
    return found


def assess_radio(
    topology: Topology, device: Dict[str, Any], band: Optional[str], updates: Dict[str, Any]
) -> Dict[str, Any]:
    """Refuse a minimum-RSSI threshold above a mesh child's uplink signal on this radio; describe the rest."""
    name = Topology.label(device)
    mesh = _wireless_children(topology, device, band)
    checks: List[str] = []
    unknown_signal: List[str] = []
    if updates.get("min_rssi_enabled") is True and isinstance(updates.get("min_rssi"), int):
        threshold = updates["min_rssi"]
        for child in mesh:
            signal = topology.uplink(child).get("signal")
            if not isinstance(signal, (int, float)) or signal >= 0:
                unknown_signal.append(Topology.label(child))
                continue
            if signal < threshold:
                raise ReachabilityRefusal(
                    f"Refusing a minimum RSSI of {threshold} dBm on {name}: the mesh device {Topology.label(child)} "
                    f"uplinks through this radio at {signal} dBm and would be disconnected."
                )
        if mesh and not unknown_signal:
            checks.append(f"every mesh uplink on this radio is above {threshold} dBm")
    affected = [*mesh, *topology.descendants(d.get("mac") for d in mesh)]
    warning = "The radio restarts; clients and mesh devices on it reconnect."
    if mesh:
        warning += f" Mesh devices uplink through it: {', '.join(_names(mesh))}."
    if unknown_signal:
        warning += f" Uplink signal unknown for: {', '.join(unknown_signal)}."
    path = _path_state(topology, [d.get("mac") for d in affected])
    attachment = topology.host_attachment(topology.source)
    if isinstance(attachment, dict) and _mac(attachment["device"].get("mac")) == _mac(device.get("mac")):
        path = "touched"
    return block(
        target=f"radio {band or UNKNOWN} on {name}",
        affected_devices=_names(affected),
        affected_clients=topology.clients_on([device.get("mac")]),
        operator_path=path,
        uplink={**_uplink_view(topology, device), "mesh_dependents": _names(mesh)},
        checks_passed=checks,
        warning=warning,
        recovery=(
            f"Undo the change from the controller while {name} is reachable over its wired uplink; a mesh device "
            "that lost its uplink needs a wired connection to be reached again."
        ),
    )


# ---------------------------------------------------------------------------
# PDU outlets
# ---------------------------------------------------------------------------


def assess_outlet(topology: Topology, pdu: Dict[str, Any], outlet_index: int, relay_state: bool) -> Dict[str, Any]:
    """Describe an outlet change. What an outlet powers is not reported, so it is never refused."""
    name = Topology.label(pdu)
    off = relay_state is False
    return block(
        target=f"outlet {outlet_index} on {name}",
        affected_devices=UNKNOWN if off else [],
        affected_clients=UNKNOWN if off else 0,
        operator_path=UNKNOWN if off else "not touched",
        uplink={**_uplink_view(topology, pdu), "powered_device": UNKNOWN},
        checks_passed=["the outlet has a controllable relay"],
        warning=(
            "The controller does not report what an outlet powers; if it feeds the gateway, a switch or this "
            "server's host, they go dark."
            if off
            else "Powering an outlet on cuts nothing off."
        ),
        recovery=f"Switch the outlet back on from the controller, or with the button on {name}.",
    )


# ---------------------------------------------------------------------------
# Switch ports
# ---------------------------------------------------------------------------


def _protected_ports(topology: Topology, switch: Dict[str, Any]) -> Dict[int, str]:
    ports = dict(topology.uplink_ports(switch))
    path = topology.management_path()
    if path is not UNKNOWN:
        for port, why in path[1].get(_mac(switch.get("mac")), {}).items():
            ports.setdefault(port, f"the port {why} is plugged into")
    return ports


def _refuse_ports(topology: Topology, switch: Dict[str, Any], touched: Iterable[int], what: str) -> Dict[int, str]:
    protected = _protected_ports(topology, switch)
    hits = {port: protected[port] for port in sorted(set(touched)) if port in protected}
    if hits:
        listed = "; ".join(f"port {port} ({why})" for port, why in hits.items())
        raise ReachabilityRefusal(
            f"Refusing {what} on {Topology.label(switch)}: it changes {listed}, which would cut off what depends "
            "on it, possibly including the controller and this server."
        )
    return protected


def _port_block(
    topology: Topology, switch: Dict[str, Any], touched: Set[int], protected: Dict[int, str], what: str
) -> Dict[str, Any]:
    name = Topology.label(switch)
    behind = [
        c for c in topology.children(switch.get("mac")) if topology.uplink(c).get("uplink_remote_port") in touched
    ]
    affected = [*behind, *topology.descendants(d.get("mac") for d in behind)]
    path = topology.management_path()
    return block(
        target=f"{what} on {name}",
        affected_devices=_names(affected),
        affected_ports=sorted(touched),
        affected_clients=topology.clients_on([], {_mac(switch.get("mac")): touched}),
        operator_path=UNKNOWN if path is UNKNOWN else "not touched",
        uplink={**_uplink_view(topology, switch), "protected_ports": {str(p): w for p, w in sorted(protected.items())}},
        checks_passed=[
            "no changed port is an uplink of this switch or of a device behind it",
            *([] if path is UNKNOWN else ["no changed port carries this server or the controller"]),
        ],
        warning="Devices and clients on the changed ports may lose their link while the ports reconfigure.",
        recovery=f"Revert the ports from the controller; {name} keeps its own uplink, so it stays reachable.",
    )


def _override_touches(entry: Dict[str, Any], previous: Optional[Dict[str, Any]]) -> Set[int]:
    """Ports an override entry reconfigures: its own, LAG members and mirror target.

    An entry that matches ``previous`` apart from cosmetic keys reconfigures nothing, so it touches no port: a client
    that writes back the whole list must not be refused for a LAG uplink or a mirror it left as it was.
    """
    ports: Set[int] = set()
    port = entry.get("port_idx")
    before = previous or {}
    changed = {k for k in set(entry) | set(before) if entry.get(k) != before.get(k)} - {"port_idx"}
    if previous is not None and not changed - _COSMETIC_PORT_KEYS:
        # An entry sent back unchanged (a client that writes the whole list) or only renamed reconfigures nothing:
        # not its own port, and not the LAG members or mirror target it names.
        return ports
    if isinstance(port, int):
        ports.add(port)
    for member in entry.get("aggregate_members") or []:
        if isinstance(member, int):
            ports.add(member)
    mirror = entry.get("mirror_port_idx")
    try:
        if mirror not in (None, ""):
            ports.add(int(mirror))
    except (TypeError, ValueError):
        pass
    return ports


def assess_port_overrides(topology: Topology, switch: Dict[str, Any], plan: Dict[str, Any]) -> Dict[str, Any]:
    """Refuse a port-override change touching an uplink or management port; describe the rest.

    ``plan`` is the switch manager's merge plan (current, merged, changed/added/removed ports).
    """
    current = {e.get("port_idx"): e for e in plan.get("current") or [] if isinstance(e, dict)}
    merged = {e.get("port_idx"): e for e in plan.get("merged") or [] if isinstance(e, dict)}
    touched: Set[int] = set(plan.get("removed_ports") or [])
    for port in [*(plan.get("changed_ports") or []), *(plan.get("added_ports") or [])]:
        touched |= _override_touches(merged.get(port) or {}, current.get(port))
    protected = _refuse_ports(topology, switch, touched, "this port change")
    return _port_block(topology, switch, touched, protected, "port overrides")


def profile_ports(topology: Topology, profile_id: str) -> Dict[str, Set[int]]:
    """``{switch mac: ports}`` whose override or port table assigns the profile."""
    found: Dict[str, Set[int]] = {}
    for device in topology.devices:
        mac = _mac(device.get("mac"))
        for key in ("port_overrides", "port_table"):
            for entry in device.get(key) or []:
                if isinstance(entry, dict) and entry.get("portconf_id") == profile_id:
                    if isinstance(entry.get("port_idx"), int) and mac:
                        found.setdefault(mac, set()).add(entry["port_idx"])
    return found


def assess_port_profile(topology: Topology, profile_id: str, updates: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Refuse changing or deleting (``updates=None``) a profile an uplink or management port uses."""
    using = profile_ports(topology, profile_id)
    forwarding = updates is None or bool(set(updates) - _COSMETIC_PROFILE_KEYS)
    what = "deleting this port profile" if updates is None else "this port profile change"
    protected_all: Dict[str, Dict[int, str]] = {}
    for mac, ports in using.items():
        switch = topology.device(mac)
        if switch is None:
            continue
        if forwarding:
            protected_all[mac] = _refuse_ports(topology, switch, ports, what)
        else:
            protected_all[mac] = _protected_ports(topology, switch)
    affected: List[Dict[str, Any]] = []
    for mac, ports in using.items():
        behind = [c for c in topology.children(mac) if topology.uplink(c).get("uplink_remote_port") in ports]
        affected += [*behind, *topology.descendants(d.get("mac") for d in behind)]
    path = topology.management_path()
    return block(
        target=f"port profile {profile_id}",
        affected_devices=_names(affected),
        affected_ports={Topology.label(topology.device(mac)): sorted(ports) for mac, ports in using.items()},
        affected_clients=topology.clients_on([], using) if using else 0,
        operator_path=UNKNOWN if path is UNKNOWN else "not touched",
        uplink={
            "protected_ports": {
                Topology.label(topology.device(mac)): {str(p): w for p, w in sorted(ports.items())}
                for mac, ports in protected_all.items()
                if ports
            }
        },
        checks_passed=(
            ["only the profile name changes"]
            if not forwarding
            else ["no port using this profile is an uplink or carries this server or the controller"]
        ),
        warning=(
            "Every port using this profile "
            + ("reverts to the default profile." if updates is None else "takes the change at once.")
        ),
        recovery="Reassign the ports' profile, or restore the profile's previous values, from the controller.",
    )


# ---------------------------------------------------------------------------
# Networks
# ---------------------------------------------------------------------------


def assess_network(topology: Topology, network: Dict[str, Any], updates: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Refuse deleting, or re-addressing, disabling or re-VLANing (``updates``) a network management depends on."""
    network_id = network.get("_id")
    name = network.get("name") or network_id
    subnet = parse_network(network.get("ip_subnet"))
    managed = [d for d in topology.devices if (topology.management_network(d) or {}).get("_id") == network_id]
    carries: List[str] = []
    if managed:
        carries.append(f"the management traffic of {len(managed)} device(s)")
    host_state, judged = UNKNOWN, False
    for address, who in ((topology.source, "this server's host"), (topology.controller, "the controller")):
        client = topology.client_at(address)
        if (subnet is not None and address is not None and address in subnet) or (
            isinstance(client, dict) and client.get("network_id") == network_id
        ):
            carries.append(who)
            host_state = "touched"
        elif address is not None and (subnet is not None or client is not UNKNOWN):
            judged = True
    if host_state != "touched" and judged:
        host_state = "not touched"
    risky = updates is None or bool(set(updates) & _NETWORK_PATH_FIELDS) or updates.get("enabled") is False
    action = "delete" if updates is None else "change"
    if carries and risky:
        raise ReachabilityRefusal(
            f"Refusing to {action} network '{name}': it carries {', '.join(carries)}, and "
            + ("deleting it" if updates is None else "changing its addressing, VLAN, purpose or enabled state")
            + " would cut them off from the controller."
        )
    checks = []
    if topology.networks is not None and not carries:
        checks.append("no device is managed on this network, and it does not carry this server or the controller")
    elif carries:
        checks.append("the change leaves its addressing, VLAN, purpose and enabled state alone")
    return block(
        target=f"network {name}",
        management_address={
            "current": network.get("ip_subnet") or UNKNOWN,
            "new": (updates or {}).get("ip_subnet", "unchanged") if updates is not None else "removed",
        },
        affected_devices=_names(managed),
        affected_clients=(
            UNKNOWN
            if topology.clients is None
            else sum(1 for c in topology.clients if c.get("network_id") == network_id)
        ),
        operator_path=host_state if topology.networks is not None else UNKNOWN,
        uplink={"carries": carries},
        checks_passed=checks,
        warning=(
            f"Clients on '{name}' lose their addressing or connectivity."
            if risky
            else f"Clients on '{name}' may renew their leases."
        ),
        recovery="Restore the network's previous settings (they are in this preview) from the controller.",
    )


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


async def controller_address(connection: Any) -> Optional[IPAddress]:
    """The controller's address: ``connection.host`` as given, or resolved when it is a name; ``None`` if unknown."""
    host = getattr(connection, "host", None)
    literal = parse_address(host)
    if literal is not None or not isinstance(host, str) or not host:
        return literal
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return None
    return next((a for a in (parse_address(info[4][0]) for info in infos) if a is not None), None)


async def read_topology(
    connection: Any, *, clients: bool = True, networks: bool = True, port_profiles: bool = False
) -> Topology:
    """Read one assessment's topology; optional collections are ``None`` when unread or unreadable."""
    devices = _rows(await connection.request(ApiRequest(method="get", path="/stat/device")))
    client_rows: Optional[List[Dict[str, Any]]] = None
    network_rows: Optional[List[Dict[str, Any]]] = None
    profile_rows: Optional[List[Dict[str, Any]]] = None
    if clients:
        try:
            client_rows = _rows(await connection.request(ApiRequest(method="get", path="/stat/sta")))
        except Exception as e:  # unknown, not fatal: the block says so
            logger.debug("Client list unavailable for reachability (%s)", type(e).__name__)
    if networks:
        try:
            network_rows = _rows(await connection.request(ApiRequest(method="get", path="/rest/networkconf")))
        except Exception as e:
            logger.debug("Network list unavailable for reachability (%s)", type(e).__name__)
    if port_profiles:
        try:
            profile_rows = _rows(await connection.request(ApiRequest(method="get", path="/rest/portconf")))
        except Exception as e:
            logger.debug("Port profile list unavailable for reachability (%s)", type(e).__name__)
    return Topology(
        devices=devices,
        networks=network_rows,
        clients=client_rows,
        port_profiles=profile_rows,
        source=await connection_source_address(connection),
        controller=await controller_address(connection),
    )


__all__ = [
    "UNKNOWN",
    "ReachabilityRefusal",
    "Topology",
    "assess_device_ip",
    "assess_management_network",
    "assess_network",
    "assess_outlet",
    "assess_port_overrides",
    "assess_port_profile",
    "assess_radio",
    "block",
    "profile_ports",
    "read_topology",
]
