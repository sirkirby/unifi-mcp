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
  LAN (``attr_hidden_id == "LAN"``);
* what a port actually runs is its profile's settings (``/rest/portconf``) with
  its override's own keys on top (:func:`effective_port`).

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
# Internet-side modems: online with no uplink to report, and nothing of the LAN is behind a switch port of theirs.
_MODEM_TYPES = frozenset({"uci"})

# Port-override keys that change nothing about forwarding.
_COSMETIC_PORT_KEYS = frozenset({"name"})
# Port settings that only set how the link trains: changing them re-trains the link once.
LINK_PORT_KEYS = frozenset({"autoneg", "speed", "full_duplex", "setting_preference"})
# What a port runs when neither its override nor its profile says: a profile spells these
# out where a hand-set override is silent. A key not listed here counts when one side lacks it.
_PORT_DEFAULTS: Dict[str, Any] = {
    "dot1x_ctrl": "force_authorized",
    "isolation": False,
    "op_mode": "switch",
    "port_security_enabled": False,
    "stormctrl_bcast_enabled": False,
    "stormctrl_mcast_enabled": False,
    "stormctrl_ucast_enabled": False,
    "stp_bpdu_guard_enabled": False,
    "stp_edge_state": "disabled",
    "stp_uplink": False,
}
# Additional defaults used only for the equivalent-profile comparison (matching
# switch_manager.py absent-value defaults without changing the shared _PORT_DEFAULTS).
_EQUIVALENCE_DEFAULTS: Dict[str, Any] = {
    **_PORT_DEFAULTS,
    "excluded_networkconf_ids": [],
    "voice_networkconf_id": None,
}
_MISSING_PORT_SETTING = object()
# Port-profile fields that describe the profile rather than set anything on a port.
_PROFILE_RECORD_KEYS = frozenset({"_id", "site_id", "external_id", "name"})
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
    port_profiles: Optional[List[Dict[str, Any]]] = None  # None: could not be read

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

    def unplaced_devices(self, switch: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Online devices whose place in the tree is unknown, so any port of ``switch`` might lead to them.

        A device is placed when its uplink chain ends at a gateway, a modem, or
        ``switch`` or a device above it (the top of a site without a gateway).
        """
        above = {_mac(d.get("mac")) for d in (switch, *self.ancestors(switch))}

        def placed(device: Dict[str, Any]) -> bool:
            top = [device, *self.ancestors(device)][-1]
            is_modem = str(top.get("type") or "").lower() in _MODEM_TYPES
            return self.is_gateway(top) or is_modem or _mac(top.get("mac")) in above

        return [d for d in self.devices if d.get("state") != 0 and not placed(d)]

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

    def unplaced_hosts(self) -> List[str]:
        """Hosts whose address is known but belongs to no device or client: off-site, or behind NAT on site."""
        hosts = ((self.source, "this server's host"), (self.controller, "the controller's host"))
        return [who for address, who in hosts if address is not None and self.host_attachment(address) is None]

    def clients_on(self, device_macs: Iterable[Any], ports: Optional[Dict[str, Set[int]]] = None) -> Any:
        """Clients attached to ``device_macs`` or to ``ports`` on a switch; ``UNKNOWN`` if unread."""
        if self.clients is None:
            return UNKNOWN
        wanted = {m for m in (_mac(x) for x in device_macs) if m}
        count = 0
        for client in self.clients:
            sw_mac, ap_mac = _mac(client.get("sw_mac")), _mac(client.get("ap_mac"))
            on_port = ports is not None and sw_mac in ports and client.get("sw_port") in ports[sw_mac]
            if on_port or sw_mac in wanted or ap_mac in wanted:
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

    # --- port profiles --------------------------------------------------------

    def port_profile(self, profile_id: Any) -> Optional[Dict[str, Any]]:
        return next((p for p in self.port_profiles or [] if p.get("_id") == profile_id), None)


def profile_settings(profile: Dict[str, Any]) -> Dict[str, Any]:
    """The settings a port profile applies to a port: every field but the profile's own record fields."""
    return {k: v for k, v in profile.items() if k not in _PROFILE_RECORD_KEYS and not k.startswith("attr_")}


def _without_empty_qos(settings: Dict[str, Any]) -> Dict[str, Any]:
    """``settings`` less a ``qos_profile`` that sets nothing.

    A profile can hold such an empty one, but the controller rejects it in
    the override of a switch without QoS support (``api.err.NotSupportQosConfig``).
    """
    qos = settings.get("qos_profile")
    if isinstance(qos, dict) and not qos.get("qos_policies") and qos.get("qos_profile_mode") in (None, "", "custom"):
        return {k: v for k, v in settings.items() if k != "qos_profile"}
    return settings


def effective_port(topology: Topology, entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What a port override makes the port run: its profile's settings, then the override's own keys.

    ``None`` when the entry names a profile that is not known (or profiles could not be read).
    """
    own = {k: v for k, v in entry.items() if k not in ("port_idx", "portconf_id")}
    profile_id = entry.get("portconf_id")
    if not profile_id:
        return _without_empty_qos(own)
    profile = topology.port_profile(profile_id)
    return None if profile is None else _without_empty_qos({**profile_settings(profile), **own})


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


# How a port passes a network to the device on its other end.
_TAGGED, _NATIVE, _BLOCKED = "tagged", "native", "blocked"


def _forwarded_port(topology: Topology, device: Dict[str, Any], row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What one of ``device``'s live port rows runs; ``None`` when its profile is not known.

    A row that follows a profile shows ``forward: all`` whatever the profile says,
    so only the profile and the port's override count there.
    """
    overrides = device.get("port_overrides")
    override = next(
        (
            entry
            for entry in (overrides if isinstance(overrides, list) else [])
            if isinstance(entry, dict) and entry.get("port_idx") == row.get("port_idx")
        ),
        {},
    )
    profile_id = override.get("portconf_id") or row.get("portconf_id")
    if not profile_id or row.get("disabled") is True:
        return row
    return effective_port(topology, {**override, "portconf_id": profile_id})


def _carries(port: Dict[str, Any], target_id: str, default_id: Any) -> tuple[str, str]:
    """``(how the port passes the target network, why)``: tagged, native, blocked or unknown."""
    forward, tagging = port.get("forward"), port.get("tagged_vlan_mgmt")
    if port.get("disabled") is True or forward == "disabled":
        return _BLOCKED, "is disabled"
    if (forward == "all" and tagging in ("block_all", "custom")) or (
        forward == "native" and tagging in ("auto", "custom")
    ):
        return UNKNOWN, "reports settings that contradict each other"
    allows_all = forward == "all" or tagging == "auto"
    native_only = forward == "native" or tagging == "block_all"
    if not (allows_all or native_only or forward == "customize" or tagging == "custom"):
        return UNKNOWN, "reports no forwarding mode this check knows"

    # A port that forwards everything leaves its native network out when it is the default one.
    native_id = port.get("native_networkconf_id") or (default_id if allows_all else None)
    if native_id == target_id:
        return _NATIVE, "has the target network as its native network"
    if native_only:
        if not native_id:
            return UNKNOWN, "only carries its native network and does not report which one that is"
        return _BLOCKED, "only carries another network"
    if not native_id and target_id == default_id:
        return UNKNOWN, "does not report its native network"

    excluded = port.get("excluded_networkconf_ids")
    if allows_all:
        if isinstance(excluded, list) and target_id in excluded:
            return UNKNOWN, "reports settings that contradict each other"
        return _TAGGED, "carries the target network"
    if "excluded_networkconf_ids" in port:
        if not isinstance(excluded, list):
            return UNKNOWN, "has a list of excluded networks that could not be read"
        return (_BLOCKED, "excludes the target network") if target_id in excluded else (_TAGGED, "carries it")
    included = port.get("tagged_networkconf_ids")
    if not isinstance(included, list):
        return UNKNOWN, "does not report which networks it carries"
    return (_TAGGED, "carries it") if target_id in included else (_BLOCKED, "does not include the target network")


def _management_delivery(topology: Topology, device: Dict[str, Any], target_id: Any) -> Dict[str, Any]:
    """Whether every link from ``device`` up to the gateway carries the target network.

    A device tags its management traffic unless it is on the default network, so
    on its own link the target has to arrive tagged, or for the default network
    untagged. Further up, both ends of a link only have to agree.
    """
    default_id = (topology.default_lan() or {}).get("_id")
    ports: List[Dict[str, Any]] = []
    blocked: List[str] = []
    unknown: List[str] = []

    def read_end(owner: Dict[str, Any], row: Optional[Dict[str, Any]], missing: str) -> str:
        if row is None:
            unknown.append(missing)
            return UNKNOWN
        name = f"Port {row.get('port_idx')} of {Topology.label(owner)}"
        port = _forwarded_port(topology, owner, row)
        carries, why = (
            _carries(port, target_id, default_id)
            if port is not None
            else (UNKNOWN, "follows a port profile that could not be read")
        )
        ports.append({"device": Topology.label(owner), "port": row.get("port_idx"), "target_network": carries})
        if carries in (_BLOCKED, UNKNOWN):
            (blocked if carries == _BLOCKED else unknown).append(f"{name} {why}.")
        return carries

    def port_row(owner: Dict[str, Any], wanted: Any) -> Optional[Dict[str, Any]]:
        rows = owner.get("port_table")
        return next(
            (
                row
                for row in (rows if isinstance(rows, list) else [])
                if isinstance(row, dict) and wanted is not None and str(row.get("port_idx")) == str(wanted)
            ),
            None,
        )

    if not isinstance(target_id, str) or not target_id:
        unknown.append("The target network has no usable ID.")
    chain = [device, *topology.ancestors(device)] if not unknown else []
    for child, parent in zip(chain, [*chain[1:], None]):
        name, uplink, own_link = Topology.label(child), topology.uplink(child), child is device
        if topology.is_gateway(child):
            break
        if parent is None:
            unknown.append(
                f"The device above {name} could not be read." if uplink else f"{name} does not report its uplink."
            )
            break
        if uplink.get("type") != "wire":
            unknown.append(f"The uplink of {name} is not wired, so what it carries cannot be checked.")
            continue
        arrives = uplink.get("uplink_remote_port")
        above = read_end(
            parent,
            port_row(parent, arrives),
            f"The port of {Topology.label(parent)} that leads to {name} was not found.",
        )
        if own_link and above == _NATIVE and target_id != default_id:
            blocked.append(
                f"Port {arrives} of {Topology.label(parent)} has the target network as its native network. "
                f"{name} would send its management traffic tagged, and the port expects that network untagged."
            )
        elif own_link and above == _TAGGED and target_id == default_id:
            unknown.append(
                f"Port {arrives} of {Topology.label(parent)} has another native network, so {name} could end up on "
                "that one instead of the default network."
            )
        if not str(child.get("type") or "").startswith("us"):
            continue  # An access point has no switch port of its own on this link.
        below = read_end(child, port_row(child, uplink.get("port_idx")), f"The uplink port of {name} was not found.")
        if {above, below} == {_TAGGED, _NATIVE}:
            unknown.append(
                f"The two ends of the link between {name} and {Topology.label(parent)} have different native networks."
            )

    status = _BLOCKED if blocked else UNKNOWN if unknown else "verified"
    details = blocked or unknown or ["Every port up to the gateway carries the target network."]
    return {"target_network_id": target_id, "status": status, "detail": " ".join(details), "ports": ports}


def assess_management_network(topology: Topology, device: Dict[str, Any], change: Dict[str, Any]) -> Dict[str, Any]:
    """Refuse a management network that a port on the way to the gateway does not carry; describe the rest.

    ``change`` is :func:`management_network_change`'s result. A path that could
    not be read all the way stays confirmable, with a warning.
    """
    name = Topology.label(device)
    requested = change.get("requested") or {}
    current_view = change.get("current") or {}
    current_network = topology.management_network(device)
    target_network = topology.network(requested.get("mgmt_network_id"))
    current_name = (current_network or {}).get("name") or current_view.get("name") or UNKNOWN
    target_name = (target_network or {}).get("name") or requested.get("name") or UNKNOWN
    delivery = _management_delivery(topology, device, (target_network or {}).get("_id"))
    if delivery["status"] == _BLOCKED:
        raise ReachabilityRefusal(
            f"Refusing to move {name} to management network '{target_name}': {delivery['detail']}"
        )

    checks = [delivery["detail"]] if delivery["status"] == "verified" else []
    warnings = [
        f"If {name} cannot obtain an address and reach the controller on '{target_name}', it and every device "
        "behind it lose contact with the controller."
    ]
    if delivery["status"] == UNKNOWN:
        warnings.append(f"Not every port on the way was confirmed to carry it. {delivery['detail']}")
    if target_network and target_network.get("network_isolation_enabled") is True:
        warnings.append(
            f"'{target_name}' is isolated from other networks, so {name} may not reach the controller from it."
        )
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


def _refuse_ports(
    topology: Topology,
    switch: Dict[str, Any],
    touched: Iterable[int],
    what: str,
    allowed: Iterable[int] = (),
    note: str = "",
    details: Optional[Dict[int, str]] = None,
) -> Dict[int, str]:
    protected = _protected_ports(topology, switch)
    exempt = set(allowed)
    hits = {port: protected[port] for port in sorted(set(touched)) if port in protected and port not in exempt}
    if hits:
        listed = "; ".join(f"port {port} ({why})" for port, why in hits.items())
        reasons = "".join(f" Port {port}: {details[port]}." for port in hits if details and port in details)
        raise ReachabilityRefusal(
            f"Refusing {what} on {Topology.label(switch)}: it changes {listed}, which would cut off what depends "
            f"on it, possibly including the controller and this server.{reasons}{note}"
        )
    return protected


def _port_block(
    topology: Topology,
    switch: Dict[str, Any],
    touched: Set[int],
    protected: Dict[int, str],
    what: str,
    link_only: Dict[int, str],
    equivalent: Set[int],
) -> Dict[str, Any]:
    name = Topology.label(switch)
    switch_mac = _mac(switch.get("mac"))
    behind = [
        c for c in topology.children(switch.get("mac")) if topology.uplink(c).get("uplink_remote_port") in touched
    ]
    affected = [*behind, *topology.descendants(d.get("mac") for d in behind)]
    path = topology.management_path()
    unplaced = topology.unplaced_hosts() if link_only else []
    warning = "Devices and clients on the changed ports may lose their link while the ports reconfigure."
    if link_only:
        retrained = ", ".join(_names(c for c in behind if topology.uplink(c).get("uplink_remote_port") in link_only))
        warning += (
            f" {retrained}, and the clients on it, drop off while the link re-trains; the link stays down if the "
            "device cannot use the new speed."
        )
    if unplaced:
        warning += (
            f" The site has no record of where {' or '.join(unplaced)} connects (off-site, or behind NAT); anything of "
            f"theirs behind {retrained} drops off too."
        )
    path_known = path is not UNKNOWN and not unplaced
    path_touched = (
        path_known
        and bool(equivalent)
        and (
            bool(equivalent & path[1].get(switch_mac, {}).keys())
            or any(_mac(device.get("mac")) in path[0] for device in affected)
        )
    )
    own_uplink = any(protected[port] == "this switch's uplink" for port in equivalent)
    path_touched = path_touched or (path_known and own_uplink and switch_mac in path[0])
    checks = [f"port {port} keeps the settings it runs with the assigned profile" for port in sorted(equivalent)]
    if not equivalent:
        check = "no changed port is an uplink of this switch"
        checks.append(check if link_only else f"{check} or of a device behind it")
    checks.extend(link_only[port] for port in sorted(link_only))
    if path_known and not path_touched:
        checks.append("no changed port carries this server or the controller")
    recovery = f"Revert the ports from the controller; {name} keeps its own uplink, so it stays reachable."
    if own_uplink:
        recovery = (
            f"If {name} loses its uplink during reconfiguration, use local access to restore the previous settings."
        )
    return block(
        target=f"{what} on {name}",
        affected_devices=_names(affected),
        affected_ports=sorted(touched),
        affected_clients=topology.clients_on([d.get("mac") for d in affected], {switch_mac: touched}),
        operator_path=("touched" if path_touched else "not touched") if path_known else UNKNOWN,
        uplink={**_uplink_view(topology, switch), "protected_ports": {str(p): w for p, w in sorted(protected.items())}},
        checks_passed=checks,
        warning=warning,
        recovery=recovery,
    )


def _override_touches(entry: Dict[str, Any], previous: Optional[Dict[str, Any]]) -> Set[int]:
    """Ports an override entry reconfigures: its own, LAG members and mirror target.

    An entry that matches ``previous`` apart from cosmetic keys reconfigures nothing, so it touches no port: a client
    that writes back the whole list must not be refused for a LAG uplink or a mirror it left as it was. The same
    holds for a new entry carrying only cosmetic keys: naming a port that has no override yet is a rename, not a
    reconfiguration.
    """
    ports: Set[int] = set()
    port = entry.get("port_idx")
    before = previous or {}
    changed = _changed_port_keys(before, entry) - {"port_idx"}
    if not changed:
        # An entry sent back unchanged (a client that writes the whole list), only renamed, or newly added with
        # nothing but a name reconfigures nothing: not its own port, and not the LAG members or mirror target it
        # names.
        return ports
    if isinstance(port, int):
        ports.add(port)
    return ports | _linked_ports(before) | _linked_ports(entry)


def _changed_port_keys(before: Dict[str, Any], after: Dict[str, Any]) -> Set[str]:
    return {
        key
        for key in (before.keys() | after.keys()) - _COSMETIC_PORT_KEYS
        if before.get(key, _MISSING_PORT_SETTING) != after.get(key, _MISSING_PORT_SETTING)
    }


def _linked_ports(entry: Dict[str, Any]) -> Set[int]:
    """The other ports an override entry reconfigures: its LAG members and its mirror target."""
    ports: Set[int] = set()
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


def _link_only_uplinks(
    topology: Topology,
    switch: Dict[str, Any],
    changes: Dict[int, Set[str]],
    linked: Set[int],
) -> Dict[int, str]:
    """``{port: why}`` for changed ports that may change their link although a device uplinks through them.

    A port qualifies when what it runs (:func:`effective_port`, before and after, a
    silent key read as its default) differs at most in :data:`LINK_PORT_KEYS` and its
    name, no other entry reconfigures it, it is not this switch's own uplink, and every
    device arriving on it has no online device behind it and is off the known path this
    server and the controller depend on. Such a change re-trains one link to a leaf
    device; the switch stays reachable to undo it.
    """
    path = topology.management_path()
    if path is UNKNOWN:
        return {}
    path_macs, path_ports = path
    switch_mac = _mac(switch.get("mac"))
    table = {e.get("port_idx"): e for e in switch.get("port_table") or [] if isinstance(e, dict)}
    allowed: Dict[int, str] = {}
    for port, changed in changes.items():
        live = table.get(port, {})
        if port in linked or live.get("is_uplink") or port in path_ports.get(switch_mac, {}):
            continue
        if changed - LINK_PORT_KEYS:
            continue
        behind = [c for c in topology.children(switch_mac) if topology.uplink(c).get("uplink_remote_port") == port]
        # A device that is offline keeps naming its last parent; it has no link to lose.
        beyond = [d for d in topology.descendants(c.get("mac") for c in behind) if d.get("state") != 0]
        if not behind or beyond or any(_mac(c.get("mac")) in path_macs for c in behind):
            continue
        what = f"changes only its link ({', '.join(sorted(changed))})" if changed else "keeps the settings it runs"
        allowed[port] = (
            f"port {port} {what}, and {', '.join(_names(behind))} on it has no other online network device behind it"
        )
    return allowed


def assess_port_overrides(topology: Topology, switch: Dict[str, Any], plan: Dict[str, Any]) -> Dict[str, Any]:
    """Check port-override changes on uplinks and management ports.

    ``plan`` is the switch manager's merge plan (current, merged, changed/added/removed ports). A
    profile assignment that keeps the effective settings can run on any uplink.
    A port that feeds a leaf device may also change only its link settings
    (:func:`_link_only_uplinks`).

    The manager assesses a fresh plan at confirmation. Another controller
    client can still edit the port or its profile between that read and the write.
    """
    current = {e.get("port_idx"): e for e in plan.get("current") or [] if isinstance(e, dict)}
    merged = {e.get("port_idx"): e for e in plan.get("merged") or [] if isinstance(e, dict)}
    removed: Set[int] = set(plan.get("removed_ports") or [])
    touched: Set[int] = set()
    for port in removed:
        entry = current.get(port) or {}
        if port in current and not _changed_port_keys({}, entry) - {"port_idx"}:
            # Removing an entry that only ever named the port reconfigures nothing, like renaming it.
            continue
        touched.add(port)
        touched |= _linked_ports(effective_port(topology, entry) or entry)
    linked = set(touched)
    # A LAG or mirror already set on another port reconfigures with its members, sent or not.
    for entry in [*current.values(), *merged.values()]:
        linked |= _linked_ports(entry)
    uplinks = topology.uplink_ports(switch)
    live_profiles = {
        entry.get("port_idx"): entry["portconf_id"]
        for entry in switch.get("port_table") or []
        if isinstance(entry, dict) and entry.get("portconf_id")
    }
    changes: Dict[int, Set[str]] = {}
    equivalent: Set[int] = set()
    details: Dict[int, str] = {}
    for port in [*(plan.get("changed_ports") or []), *(plan.get("added_ports") or [])]:
        entry = merged.get(port) or {}
        previous = current.get(port)
        ports = _override_touches(entry, previous)
        if not ports:
            continue
        # A port without an override runs the profile its port table names.
        baseline = previous or ({"portconf_id": live_profiles[port]} if port in live_profiles else None)
        before = effective_port(topology, baseline) if baseline is not None else None
        after = effective_port(topology, entry)
        effective_links = _linked_ports(before or {}) | _linked_ports(after or {})
        linked |= effective_links
        if before is not None and after is not None:
            left = {**_EQUIVALENCE_DEFAULTS, **before}
            right = {**_EQUIVALENCE_DEFAULTS, **after}
            for side in (left, right):
                if side.get("excluded_networkconf_ids") is None:
                    side["excluded_networkconf_ids"] = []
            changed = _changed_port_keys(left, right)
            if not changed and port in uplinks and entry.get("portconf_id") and port not in linked:
                equivalent.add(port)
                continue
            changes[port] = changed
            if changed:
                details[port] = f"effective settings would change ({', '.join(sorted(changed))})"
        elif after is None:
            details[port] = "the requested port profile could not be read"
        else:
            details[port] = "the current effective settings could not be read"
        touched |= ports | effective_links
    link_only = _link_only_uplinks(topology, switch, changes, linked)
    note = ""
    unplaced = topology.unplaced_devices(switch) if link_only else []
    if unplaced:
        note = (
            " A change to only the link is let through when nothing else depends on the port, but "
            f"{', '.join(_names(unplaced))} (online) does not say where it connects, so it could be behind it."
        )
        link_only = {}
    protected = _refuse_ports(
        topology, switch, touched, "this port change", allowed=link_only, note=note, details=details
    )
    return _port_block(topology, switch, touched | equivalent, protected, "port overrides", link_only, equivalent)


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
    """Read devices (required), and clients, networks and port profiles (``None`` when unreadable)."""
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
            logger.debug("Port profiles unavailable for reachability (%s)", type(e).__name__)
    return Topology(
        devices=devices,
        networks=network_rows,
        clients=client_rows,
        port_profiles=profile_rows,
        source=await connection_source_address(connection),
        controller=await controller_address(connection),
    )


__all__ = [
    "LINK_PORT_KEYS",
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
    "effective_port",
    "profile_ports",
    "profile_settings",
    "read_topology",
]
