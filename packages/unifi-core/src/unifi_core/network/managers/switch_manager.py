"""Manager for UniFi switch management operations.

Provides access to switch port profiles, port assignments, live port
statistics, LLDP neighbor discovery, switch capabilities, port mirroring,
link aggregation, PoE control, STP configuration, and jumbo frames.

API endpoints:
  Port profiles:    GET/POST/PUT/DELETE /rest/portconf[/{id}]     (v1 REST)
  Device config:    PUT /rest/device/{id}                          (v1 REST — port_overrides, STP, jumbo)
  Device stats:     GET /stat/device/{mac}                         (v1 stat — port_table, lldp_table, switch_caps)
  Device commands:  POST /cmd/devmgr                               (v1 cmd — power-cycle, locate, force-provision)
"""

import asyncio
import logging
import weakref
from dataclasses import replace
from typing import Any, Awaitable, Callable, Dict, List, Optional

from aiounifi.errors import RequestError
from aiounifi.models.api import ApiRequest

from unifi_core.exceptions import UniFiNotFoundError, UniFiValidationError
from unifi_core.mac import canonical_mac, normalize_mac
from unifi_core.merge import deep_merge
from unifi_core.network.managers.client_manager import ClientManager
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.network.managers.event_manager import _legacy_rows
from unifi_core.network.managers.stats_manager import StatsManager
from unifi_core.network.models.switch import LINK_FIELDS, LINK_SPEEDS_MBPS, check_link_pin
from unifi_core.network.reachability import (
    Topology,
    assess_port_overrides,
    assess_port_profile,
    effective_port,
    profile_settings,
    read_topology,
)
from unifi_core.request_paths import object_id
from unifi_core.write_verification import (
    READBACK_SETTLE_DELAYS_SECONDS,
    WriteVerificationResult,
    failed_write,
    noop_write,
    settle_readback,
    verify_write,
)

logger = logging.getLogger("unifi-network-mcp")

CACHE_PREFIX_PORT_PROFILES = "port_profiles"
_PORT_PROFILE_ABSENT_VALUE_DEFAULTS: Dict[str, Any] = {
    "tagged_networkconf_ids": [],
    "excluded_networkconf_ids": [],
}


# Device writes read port_overrides, change them and PUT the whole array back, so
# two overlapping writes to one switch would each restore the other's old
# entries. Locks are kept per connection, not per manager, because a server may
# build managers per request over one shared connection.
_DEVICE_WRITE_LOCKS: "weakref.WeakKeyDictionary[Any, Dict[str, asyncio.Lock]]" = weakref.WeakKeyDictionary()

# Waits for a write that pins a link: a switch takes about 17 seconds to apply it and report back. The total
# stays under the 30 seconds a relayed call is allowed.
LINK_SETTLE_DELAYS_SECONDS = (*READBACK_SETTLE_DELAYS_SECONDS, 2.0, 3.0, 5.0, 5.0, 4.0)
_REMOVED, _PRESENT = "removed", "present"


class _Absent:
    """Read-back value of a key a written entry leaves out, once the switch no longer stores it."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<absent>"


_ABSENT = _Absent()


def _pinned_link(settings: Dict[str, Any]) -> Optional[tuple[Any, Any]]:
    """The ``(speed, full_duplex)`` port settings fix the link at, or ``None`` when it negotiates."""
    return (settings.get("speed"), settings.get("full_duplex")) if settings.get("autoneg") is False else None


def _written_entries(plan: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    """``{port: entry}`` for the override entries a plan changes or adds."""
    written = {*plan["changed_ports"], *plan["added_ports"]}
    return {e["port_idx"]: e for e in plan["merged"] if isinstance(e, dict) and e.get("port_idx") in written}


def _left_out_keys(plan: Dict[str, Any]) -> Dict[int, List[str]]:
    """``{port: keys}`` of each written port's stored override that its new entry leaves out.

    A sent entry replaces the port's whole override, so these keys are gone once the write applies.
    """
    stored = {e.get("port_idx"): e for e in plan["current"] if isinstance(e, dict)}
    left_out: Dict[int, List[str]] = {}
    for port, entry in _written_entries(plan).items():
        keys = [key for key in stored.get(port) or {} if key not in entry]
        if keys:
            left_out[port] = keys
    return left_out


class SwitchManager:
    """Manages switch-related operations on the UniFi controller."""

    def __init__(
        self,
        connection_manager: ConnectionManager,
        *,
        readback_sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ):
        """Args:
        connection_manager: The controller connection.
        readback_sleep: How to wait between read-backs while a write
            settles; tests pass a fake so they never sleep.
        """
        self._connection = connection_manager
        self._readback_sleep = readback_sleep

    def _device_write_lock(self, device_mac: str) -> asyncio.Lock:
        """The lock serializing read-modify-write updates of one switch's device record."""
        locks = _DEVICE_WRITE_LOCKS.setdefault(self._connection, {})
        # One key per switch however its MAC is spelled; opaque identifiers keep their own key.
        key = canonical_mac(device_mac) or normalize_mac(device_mac) or device_mac
        return locks.setdefault(key, asyncio.Lock())

    # ---- Port Profiles ----

    async def get_port_profiles(self) -> List[Dict[str, Any]]:
        """Get all port profiles (port configurations).

        Returns:
            List of port profile dictionaries.
        """
        cache_key = f"{CACHE_PREFIX_PORT_PROFILES}_{self._connection.site}"
        cached = self._connection.get_cached(cache_key)
        if cached is not None:
            return cached

        if not await self._connection.ensure_connected():
            raise ConnectionError("Not connected to controller")
        try:
            api_request = ApiRequest(method="get", path="/rest/portconf")
            response = await self._connection.request(api_request)
            data = _legacy_rows(response, "/rest/portconf")
            self._connection._update_cache(cache_key, data)
            return data
        except Exception as e:
            logger.error("Error getting port profiles: %s", e)
            raise

    async def get_port_profile_by_id(self, profile_id: str) -> Dict[str, Any]:
        """Get a specific port profile by ID.

        Raises:
            UniFiNotFoundError: If the profile does not exist.
        """
        if not await self._connection.ensure_connected():
            raise ConnectionError("Not connected to controller")

        api_request = ApiRequest(method="get", path=f"/rest/portconf/{object_id(profile_id, 'port profile')}")
        response = await self._connection.request(api_request)
        data = _legacy_rows(response, "/rest/portconf/{id}")
        if not data:
            raise UniFiNotFoundError("port_profile", profile_id)
        return data[0]

    async def create_port_profile(self, profile_data: Dict[str, Any]) -> WriteVerificationResult:
        """Create a new port profile.

        Args:
            profile_data: Dictionary with at minimum name and forward fields.

        Returns:
            Structured exact field-verification result with post-write state.
        """
        if not await self._connection.ensure_connected():
            raise ConnectionError("Not connected to controller")

        if not profile_data.get("name") or not profile_data.get("forward"):
            logger.error("Missing required fields 'name' and/or 'forward' for port profile")
            return failed_write("Missing required fields 'name' and/or 'forward'", operation="create")

        try:
            api_request = ApiRequest(method="post", path="/rest/portconf", data=profile_data)
            response = await self._connection.request(api_request)

            self._connection._invalidate_cache(CACHE_PREFIX_PORT_PROFILES)

            data = (
                response
                if isinstance(response, list)
                else response.get("data", [])
                if isinstance(response, dict)
                else []
            )
            created = data[0] if data and isinstance(data[0], dict) else None
            profile_id = created.get("_id") if created else None
            if not profile_id:
                return failed_write(
                    "Controller accepted the port profile create request but did not return a resource ID; "
                    "persistence could not be verified.",
                    operation="create",
                    mutation_applied=True,
                    resource=created,
                )

            try:
                stored = await self.get_port_profile_by_id(profile_id)
            except Exception as e:
                logger.warning("Created port profile %s could not be re-read: %s", profile_id, e)
                return failed_write(
                    f"Controller accepted the port profile create request but the resource could not be re-read: {e}",
                    operation="create",
                    mutation_applied=True,
                    resource=created,
                    metadata={"profile_id": profile_id},
                )

            return verify_write(
                operation="create",
                requested=profile_data,
                after=stored,
                absent_value_defaults=_PORT_PROFILE_ABSENT_VALUE_DEFAULTS,
                metadata={"profile_id": profile_id},
            )
        except Exception as e:
            logger.error("Error creating port profile: %s", e, exc_info=True)
            raise

    async def update_port_profile(self, profile_id: str, update_data: Dict[str, Any]) -> WriteVerificationResult:
        """Update an existing port profile by merging updates with current state.

        Returns:
            Structured exact field-verification result with post-write state.

        Raises:
            UniFiNotFoundError: If the profile does not exist.
        """
        if not await self._connection.ensure_connected():
            raise ConnectionError("Not connected to controller")

        existing = await self.get_port_profile_by_id(profile_id)  # raises on miss
        if not update_data:
            return noop_write(operation="update", resource=existing, metadata={"profile_id": profile_id})
        await self.assess_port_profile_change(profile_id, update_data)  # raises on refusal

        merged_data = deep_merge(existing, update_data)
        api_request = ApiRequest(
            method="put", path=f"/rest/portconf/{object_id(profile_id, 'port profile')}", data=merged_data
        )
        await self._connection.request(api_request)
        self._connection._invalidate_cache(CACHE_PREFIX_PORT_PROFILES)

        # The write has landed by this point. A read-back failure must not be
        # reported as a failed write — it only means the result is unverified.
        try:
            stored = await self.get_port_profile_by_id(profile_id)
        except Exception as e:
            logger.warning("Port profile %s was written but could not be re-read to verify it: %s", profile_id, e)
            return failed_write(
                f"Controller accepted the port profile update but the resource could not be re-read: {e}",
                operation="update",
                mutation_applied=True,
                metadata={"profile_id": profile_id, "details_before_attempt": existing},
            )
        return verify_write(
            operation="update",
            requested=update_data,
            before=existing,
            after=stored,
            absent_value_defaults=_PORT_PROFILE_ABSENT_VALUE_DEFAULTS,
            metadata={"profile_id": profile_id},
        )

    async def delete_port_profile(self, profile_id: str) -> bool:
        """Delete a port profile.

        Note: System profiles with attr_no_delete=true cannot be deleted.

        Args:
            profile_id: The ID of the port profile to delete.

        Returns:
            True on success, False on failure.
        """
        if not await self._connection.ensure_connected():
            raise ConnectionError("Not connected to controller")

        await self.assess_port_profile_change(profile_id)  # raises on refusal
        try:
            api_request = ApiRequest(method="delete", path=f"/rest/portconf/{object_id(profile_id, 'port profile')}")
            await self._connection.request(api_request)

            self._connection._invalidate_cache(CACHE_PREFIX_PORT_PROFILES)
            return True
        except Exception as e:
            logger.error("Error deleting port profile %s: %s", profile_id, e, exc_info=True)
            raise

    # ---- Device stat helpers ----

    async def _get_device_stat(self, device_mac: str) -> Optional[Dict[str, Any]]:
        """Get raw device stat data for a specific device."""
        device_mac = normalize_mac(device_mac) or device_mac
        if not await self._connection.ensure_connected():
            raise ConnectionError("Not connected to controller")

        try:
            api_request = ApiRequest(method="get", path=f"/stat/device/{object_id(device_mac, 'device MAC')}")
            response = await self._connection.request(api_request)
            data = (
                response
                if isinstance(response, list)
                else response.get("data", [])
                if isinstance(response, dict)
                else []
            )
            return data[0] if data else None
        except Exception as e:
            logger.error("Device statistics read failed: %s", type(e).__name__)
            raise RequestError(f"Device statistics read failed ({type(e).__name__}).") from None

    async def _get_device_id(self, device_mac: str) -> Optional[str]:
        """Get the device _id from its MAC address (needed for REST writes)."""
        device_mac = normalize_mac(device_mac) or device_mac
        device = await self._get_device_stat(device_mac)
        if device:
            return device.get("_id")
        return None

    # ---- Switch port read operations ----

    async def get_switch_ports(self, device_mac: str) -> Optional[Dict[str, Any]]:
        """Get port overrides (profile assignments) for a switch."""
        device_mac = normalize_mac(device_mac) or device_mac
        device = await self._get_device_stat(device_mac)
        if not device:
            return None
        return {
            "name": device.get("name", device.get("hostname", device_mac)),
            "model": device.get("model"),
            "port_overrides": device.get("port_overrides", []),
        }

    async def get_port_stats(
        self,
        device_mac: str,
        *,
        port_indices: Optional[List[int]] = None,
        start_ms: Optional[int] = None,
        end_ms: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Get the live port table or selected ports' history on this connection."""
        if port_indices is not None:
            stats = StatsManager(self._connection, ClientManager(self._connection))
            return await stats.get_port_history(device_mac, port_indices, start_ms=start_ms, end_ms=end_ms)
        if start_ms is not None or end_ms is not None:
            raise UniFiValidationError("Port history requires port_indices.")
        device_mac = normalize_mac(device_mac) or device_mac
        device = await self._get_device_stat(device_mac)
        if not device:
            return None
        return {
            "name": device.get("name", device.get("hostname", device_mac)),
            "model": device.get("model"),
            "port_table": device.get("port_table", []),
        }

    async def get_lldp_neighbors(self, device_mac: str) -> Optional[Dict[str, Any]]:
        """Get LLDP neighbor discovery table for a switch."""
        device_mac = normalize_mac(device_mac) or device_mac
        device = await self._get_device_stat(device_mac)
        if not device:
            return None
        return {
            "name": device.get("name", device.get("hostname", device_mac)),
            "model": device.get("model"),
            "lldp_table": device.get("lldp_table", []),
        }

    async def get_switch_capabilities(self, device_mac: str) -> Optional[Dict[str, Any]]:
        """Get switch hardware capabilities."""
        device_mac = normalize_mac(device_mac) or device_mac
        device = await self._get_device_stat(device_mac)
        if not device:
            return None
        return {
            "name": device.get("name", device.get("hostname", device_mac)),
            "model": device.get("model"),
            "switch_caps": device.get("switch_caps", {}),
            "stp_version": device.get("stp_version"),
            "stp_priority": device.get("stp_priority"),
            "jumboframe_enabled": device.get("jumboframe_enabled"),
            "dot1x_portctrl_enabled": device.get("dot1x_portctrl_enabled"),
        }

    # ---- Switch port write operations ----

    @staticmethod
    def _merge_port_overrides(
        current: List[Dict[str, Any]],
        port_overrides: List[Dict[str, Any]],
        remove_port_idxs: Optional[List[int]],
    ) -> Dict[str, Any]:
        """Merge *port_overrides* into *current* by ``port_idx``.

        The controller treats the PUT array as a full replacement, so a port
        missing from it reverts to defaults. Each sent entry replaces the entry
        for its port or is appended; every other current entry is kept as the
        controller returned it. An entry is dropped only when its port is in
        *remove_port_idxs*.
        """

        def port_of(entry: Any) -> int:
            port = entry.get("port_idx") if isinstance(entry, dict) else None
            if not isinstance(port, int) or isinstance(port, bool):
                raise ValueError("Every port override needs an integer port_idx.")
            return port

        stored = {entry.get("port_idx"): entry for entry in current if isinstance(entry, dict)}
        sent: Dict[int, Dict[str, Any]] = {}
        for entry in port_overrides:
            port = port_of(entry)
            if port in sent:
                raise ValueError(f"Port {port} appears more than once in port_overrides.")
            for key in ("autoneg", "full_duplex"):
                if key in entry and not isinstance(entry[key], bool):
                    raise ValueError(f"Port {port}: {key} must be true or false.")
            if "speed" in entry and (not isinstance(entry["speed"], int) or isinstance(entry["speed"], bool)):
                raise ValueError(f"Port {port}: speed must be an integer (Mbps).")
            # Only a link setting this write changes is judged, so a stored entry can always be sent back.
            before = stored.get(port) or {}
            if any(entry.get(key) != before.get(key) for key in LINK_FIELDS):
                if entry.get("speed") is not None and entry["speed"] not in LINK_SPEEDS_MBPS:
                    listed = ", ".join(map(str, sorted(LINK_SPEEDS_MBPS)))
                    raise ValueError(f"Port {port}: speed must be one of {listed} Mbps.")
                if entry.get("autoneg") is False and entry.get("speed") is None:
                    raise ValueError(f"Port {port}: autoneg=false pins the link and needs a speed (Mbps).")
            sent[port] = entry
        removed = list(dict.fromkeys(remove_port_idxs or []))
        if any(not isinstance(port, int) or isinstance(port, bool) for port in removed):
            raise ValueError("remove_port_idxs must hold integer port numbers.")
        both = sorted(set(sent) & set(removed))
        if both:
            raise ValueError(f"Port {both[0]} is both updated and removed; choose one.")
        existing = [port_of(entry) for entry in current if isinstance(entry, dict) and "port_idx" in entry]
        missing = [port for port in removed if port not in existing]
        if missing:
            raise ValueError(f"Port {missing[0]} has no override to remove.")
        if not sent and not removed:
            raise ValueError("No port override changes were given.")

        merged: List[Dict[str, Any]] = []
        changed, kept = [], []
        for entry in current:
            port = entry.get("port_idx") if isinstance(entry, dict) else None
            if port in removed:
                continue
            if port in sent:
                merged.append(sent.pop(port))
                changed.append(port)
            else:
                merged.append(entry)
                if port is not None:
                    kept.append(port)
        added = sorted(sent)
        merged.extend(sent[port] for port in added)
        return {
            "current": current,
            "merged": merged,
            "changed_ports": changed,
            "added_ports": added,
            "removed_ports": removed,
            "kept_ports": kept,
        }

    async def _port_override_target(self, device_mac: str) -> tuple[str, List[Dict[str, Any]], Dict[str, Any]]:
        device_mac = normalize_mac(device_mac) or device_mac
        if not await self._connection.ensure_connected():
            raise ConnectionError("Not connected to controller")
        device = await self._get_device_stat(device_mac)
        device_id = device.get("_id") if device else None
        if not device_id:
            raise ValueError(f"Device '{device_mac}' not found")
        current = device.get("port_overrides") or []
        return device_id, current if isinstance(current, list) else [], device

    async def plan_port_overrides(
        self,
        device_mac: str,
        port_overrides: List[Dict[str, Any]],
        remove_port_idxs: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Show what :meth:`set_port_overrides` would write, without writing.

        Returns the current and merged arrays plus the ports changed, added,
        removed and kept, for a preview, and ``reachability``
        (:func:`assess_port_overrides`).

        Raises:
            UniFiValidationError: The change touches an uplink port or the port
                this server or the controller is plugged into.
        """
        _, _, plan = await self._plan_overrides(device_mac, port_overrides, remove_port_idxs)
        return plan

    async def _plan_overrides(
        self,
        device_mac: str,
        port_overrides: List[Dict[str, Any]],
        remove_port_idxs: Optional[List[int]],
    ) -> tuple[str, Dict[str, Any], Dict[str, Any]]:
        """``(device id, switch, plan)`` for an override change; raises when the change is refused."""
        device_id, current, switch = await self._port_override_target(device_mac)
        plan = self._merge_port_overrides(current, port_overrides, remove_port_idxs)
        topology = await read_topology(self._connection, port_profiles=True)
        plan = self._expand_profiles(plan, topology)
        plan["reachability"] = assess_port_overrides(topology, topology.device(switch.get("mac")) or switch, plan)
        return device_id, switch, plan

    @staticmethod
    def _expand_profiles(plan: Dict[str, Any], topology: Topology) -> Dict[str, Any]:
        """Write a profile out into the override of each sent port that sets its link against it.

        The controller does not store ``autoneg``, ``speed`` or ``full_duplex``
        on a port that keeps a ``portconf_id``, so such a pin would be dropped
        while the write reports ok. The entry becomes the profile's settings
        with the sent keys on top and no ``portconf_id``, so the port forwards
        as before. ``profile_expanded_ports`` names the profile for each.
        """
        written = _written_entries(plan)
        expanded: Dict[int, str] = {}
        merged: List[Dict[str, Any]] = []
        for entry in plan["merged"]:
            port = entry.get("port_idx") if isinstance(entry, dict) else None
            profile_id = entry.get("portconf_id") if port in written else None
            if profile_id:
                profile = topology.port_profile(profile_id)
                settings = effective_port(topology, entry)
                if profile is None or settings is None:
                    if _pinned_link(entry) is not None:
                        raise UniFiValidationError(
                            f"Port {port} pins its link, which needs the settings of its port profile '{profile_id}' "
                            "written into the override, but that profile could not be read."
                        )
                elif _pinned_link(settings) != _pinned_link(profile_settings(profile)):
                    entry = {"port_idx": port, **settings, "setting_preference": "manual"}
                    expanded[port] = str(profile.get("name") or profile_id)
            merged.append(entry)
        return {**plan, "merged": merged, "profile_expanded_ports": expanded}

    @staticmethod
    def _requested_state(plan: Dict[str, Any]) -> Dict[str, Any]:
        """What :meth:`_override_state` reads once the write has fully applied.

        Every key the written entries leave out of a stored override is expected gone, so a
        read-back that still shows the record from before the write does not match it.
        """
        requested: Dict[str, Any] = {f"port_overrides[{port}]": _REMOVED for port in plan["removed_ports"]}
        for port, keys in _left_out_keys(plan).items():
            requested |= {f"port_overrides[{port}].{key}": _ABSENT for key in keys}
        for port, entry in _written_entries(plan).items():
            requested |= {f"port_overrides[{port}].{k}": v for k, v in entry.items() if k != "port_idx"}
            pinned = _pinned_link(entry)
            if pinned is not None and pinned[0] is not None:
                requested[f"port_table[{port}].speed"] = pinned[0]
        return requested

    @staticmethod
    def _reports_links(device: Optional[Dict[str, Any]], before: Dict[str, Any], plan: Dict[str, Any]) -> bool:
        """Whether ``device``'s port table is the switch's own report since the write.

        The controller copies a pinned speed into ``port_table`` as soon as it
        stores the override, while the link still runs as before. The table is
        the switch's again once the switch is connected and its configuration
        version matches the controller's, and has moved on unless the write
        changed nothing stored. An unchanged pin can still be an earlier one
        the switch is applying, so it needs the matching versions too.
        """
        device = device or {}

        def stored(source: Dict[str, Any]) -> Dict[Any, Any]:
            rows = source.get("port_overrides") or []
            return {e.get("port_idx"): e for e in rows if isinstance(e, dict) and e.get("port_idx") in written}

        written = _written_entries(plan)
        version = device.get("cfgversion")
        in_step = device.get("state") == 1 and bool(version) and version == device.get("known_cfgversion")
        return in_step and (version != before.get("cfgversion") or stored(device) == stored(before))

    @staticmethod
    def _override_state(
        device: Optional[Dict[str, Any]], plan: Dict[str, Any], *, links_reported: bool = True
    ) -> Dict[str, Any]:
        """The written ports' stored overrides and live link speeds, flattened for ``verify_write``.

        Keys are ``port_overrides[<port>].<key>`` for each stored key (and
        ``_ABSENT`` for a key the written entry left out that is no longer
        stored), ``port_overrides[<port>]`` (``removed``/``present``) for a removed
        port, and ``port_table[<port>].speed`` for a port whose link is up,
        left out when the port table is not the switch's report
        (:meth:`_reports_links`).
        """
        device = device or {}
        stored = {e.get("port_idx"): e for e in device.get("port_overrides") or [] if isinstance(e, dict)}
        links = {e.get("port_idx"): e for e in device.get("port_table") or [] if isinstance(e, dict)}
        state: Dict[str, Any] = {
            f"port_overrides[{port}]": _PRESENT if port in stored else _REMOVED for port in plan["removed_ports"]
        }
        left_out = _left_out_keys(plan)
        for port in _written_entries(plan):
            entry = stored.get(port, {})
            state |= {f"port_overrides[{port}].{key}": value for key, value in entry.items()}
            state |= {f"port_overrides[{port}].{key}": _ABSENT for key in left_out.get(port, ()) if key not in entry}
            link = links.get(port, {})
            if links_reported and link.get("up") and "speed" in link:
                state[f"port_table[{port}].speed"] = link["speed"]
        return state

    async def _verify_overrides(
        self, device_mac: str, before: Dict[str, Any], plan: Dict[str, Any]
    ) -> WriteVerificationResult:
        """Read the switch back until it shows the write, and classify what it stored and how its links came up."""
        requested = self._requested_state(plan)
        link_keys = {key for key in requested if key.startswith("port_table[")}
        metadata: Dict[str, Any] = {"device_mac": device_mac, "profile_expanded_ports": plan["profile_expanded_ports"]}

        def shows_write(device: Optional[Dict[str, Any]]) -> bool:
            # No switch record is no evidence: a missing record would read as every left-out key removed.
            if not device:
                return False
            # A pinned link that is down, or that the switch has not reported on yet, does not match: wait for it.
            reported = self._reports_links(device, before, plan)
            return verify_write(
                operation="update",
                requested=requested,
                after=self._override_state(device, plan, links_reported=reported),
            ).success

        try:
            settled = await settle_readback(
                lambda: self._get_device_stat(device_mac),
                shows_write,
                delays=LINK_SETTLE_DELAYS_SECONDS if link_keys else READBACK_SETTLE_DELAYS_SECONDS,
                sleep=self._readback_sleep,
            )
        except Exception as e:
            logger.warning("Port overrides were written but the switch could not be re-read: %s", type(e).__name__)
            return failed_write(
                "Controller accepted the port override update but the switch could not be re-read to verify it "
                f"({type(e).__name__}); read its ports before retrying.",
                operation="update",
                mutation_applied=None,
                metadata=metadata,
            )
        if not settled.value:
            logger.warning("Port overrides were written but the switch read back no record")
            return failed_write(
                "Controller accepted the port override update but the switch read back no record to verify it; "
                "read its ports before retrying.",
                operation="update",
                mutation_applied=None,
                metadata=metadata,
            )
        reported = self._reports_links(settled.value, before, plan)
        earlier = self._override_state(before, plan)
        after = self._override_state(settled.value, plan, links_reported=reported)
        # A switch can report the old speed once more after it applied the change, so another speed is no verdict.
        running = {key: after.pop(key) for key in link_keys if key in after and after[key] != requested[key]}
        result = verify_write(
            operation="update",
            requested=requested,
            before=earlier,
            after=after,
            unverifiable_fields=link_keys - after.keys(),
            metadata=metadata,
        )
        removed_keys = {
            str(port): [key for key in keys if f"port_overrides[{port}].{key}" in result.persisted_fields]
            for port, keys in _left_out_keys(plan).items()
        }
        removed_keys = {port: keys for port, keys in removed_keys.items() if keys}
        if removed_keys:
            result = replace(result, metadata={**result.metadata, "removed_override_keys": removed_keys})
        # Without a requested key in place the write may still have changed the port (a key it left out is gone).
        overrides_before = {key: value for key, value in earlier.items() if key not in link_keys}
        overrides_after = {key: value for key, value in after.items() if key not in link_keys}
        if not result.success and not result.persisted_fields and overrides_before == overrides_after:
            result = replace(
                result,
                mutation_applied=False,
                error="Controller accepted the port override update but applied none of it: "
                f"{', '.join(sorted({*result.dropped_fields, *result.coerced_fields}))}.",
            )
        link_errors, unconfirmed = [], {}
        for port, entry in _written_entries(plan).items():
            key = f"port_table[{port}].speed"
            if key not in link_keys or key in after or f"port_overrides[{port}].speed" not in after:
                continue
            if reported and key in earlier and key not in running:
                link_errors.append(
                    f"Port {port}'s link was up before the write and is down {settled.waited_seconds:.0f}s after it; "
                    "if it does not come back, the device cannot use this speed: revert the port."
                )
                continue
            seen = f"it last reported {running[key]} Mbps" if key in running else "it has not reported back yet"
            unconfirmed[str(port)] = (
                f"The pin to {entry['speed']} Mbps is stored, but the switch has not confirmed the link ({seen}). Read "
                f"the port's stats again in about a minute: if the link is down, revert the port."
            )
        if link_errors:
            result = replace(result, success=False, error=" ".join([*filter(None, [result.error]), *link_errors]))
        if unconfirmed:
            result = replace(result, metadata={**result.metadata, "unconfirmed_links": unconfirmed})
        return replace(result, resource=self._written_view(settled.value, plan, links_reported=reported))

    @staticmethod
    def _written_view(
        device: Optional[Dict[str, Any]], plan: Dict[str, Any], *, links_reported: bool
    ) -> Dict[str, Any]:
        """The written ports as they now read: stored override, and the live link once the switch reported it."""
        ports = {*_written_entries(plan), *plan["removed_ports"]}
        device = device or {}

        def rows(key: str) -> List[Dict[str, Any]]:
            return [e for e in device.get(key) or [] if isinstance(e, dict) and e.get("port_idx") in ports]

        link_keys = ("port_idx", "up", "speed", "full_duplex", "autoneg")
        return {
            "port_overrides": rows("port_overrides"),
            "links": [{k: e[k] for k in link_keys if k in e} for e in rows("port_table") if links_reported],
        }

    async def assess_port_profile_change(
        self, profile_id: str, update_data: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """The ``reachability`` block for changing, or deleting (no ``update_data``), a port profile.

        Raises:
            UniFiValidationError: A port using the profile is an uplink, or
                carries this server or the controller, and the change is more
                than a rename; or the change would leave the profile with a
                half-set link pin.
        """
        if LINK_FIELDS & set(update_data or {}):
            stored = await self.get_port_profile_by_id(profile_id)
            changes = {k: v for k, v in update_data.items() if stored.get(k) != v}
            try:
                check_link_pin({**stored, **changes}, changes)
            except ValueError as e:
                raise UniFiValidationError(str(e)) from None
        return assess_port_profile(await read_topology(self._connection), profile_id, update_data)

    async def set_port_overrides(
        self,
        device_mac: str,
        port_overrides: List[Dict[str, Any]],
        remove_port_idxs: Optional[List[int]] = None,
    ) -> WriteVerificationResult:
        """Change port overrides for a switch, keeping every port not named.

        The controller replaces the whole ``port_overrides`` array on write, so
        this reads the switch's current overrides and merges into them: each
        sent entry (matched by ``port_idx``) replaces that port's entry or is
        added, and other ports keep theirs. Pass ``remove_port_idxs`` to drop a
        port's override so it reverts to defaults. A port that pins its link
        against its profile has the profile written out into its override
        (:meth:`_expand_profiles`).

        The controller answers ok even when it drops keys, so the switch is
        read back after the write (waiting briefly for it to settle) and each
        sent key, each removal, and the live speed of each pinned link that is
        up, is checked.

        Args:
            device_mac: MAC address of the switch.
            port_overrides: Override entries for the ports to change.
            remove_port_idxs: Ports whose override to remove.

        Returns:
            The verified outcome: ``success`` only when the switch shows every
            change; dropped or different keys are named.

        Raises:
            ValueError: Unknown device, or changes that are empty or ambiguous.
            Exception: On API error.
        """
        async with self._device_write_lock(device_mac):
            device_id, switch, plan = await self._plan_overrides(device_mac, port_overrides, remove_port_idxs)
            api_request = ApiRequest(
                method="put",
                path=f"/rest/device/{object_id(device_id, 'device')}",
                data={"port_overrides": plan["merged"]},
            )
            await self._connection.request(api_request)
            return await self._verify_overrides(device_mac, switch, plan)

    async def update_device_config(self, device_mac: str, config_data: Dict[str, Any]) -> bool:
        """Update device-level configuration (STP, jumbo frames, etc.).

        The UniFi controller requires port_overrides to be included alongside
        device-level config changes. This method fetches the current port_overrides
        and merges them into the PUT payload automatically.

        Args:
            device_mac: MAC address of the device.
            config_data: Dict of fields to update (e.g., stp_priority, jumboframe_enabled).

        Returns:
            True on success.

        Raises:
            Exception: On API error — propagated to tool layer for user-facing message.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        if not await self._connection.ensure_connected():
            raise ConnectionError("Not connected to controller")

        async with self._device_write_lock(device_mac):
            device_id = await self._get_device_id(device_mac)
            if not device_id:
                raise ValueError(f"Device '{device_mac}' not found")

            # Fetch current port_overrides — the controller requires them in the PUT payload
            device = await self._get_device_stat(device_mac)
            port_overrides = device.get("port_overrides", []) if device else []

            payload = dict(config_data)
            payload["port_overrides"] = port_overrides

            api_request = ApiRequest(
                method="put",
                path=f"/rest/device/{object_id(device_id, 'device')}",
                data=payload,
            )
            await self._connection.request(api_request)
        return True

    # ---- Device commands ----

    async def power_cycle_port(self, device_mac: str, port_idx: int) -> bool:
        """Power cycle PoE on a specific port.

        Args:
            device_mac: MAC address of the switch.
            port_idx: 1-based port number to power cycle.

        Returns:
            True on success.

        Raises:
            Exception: On API error (e.g., non-PoE port).
        """
        device_mac = normalize_mac(device_mac) or device_mac
        if not await self._connection.ensure_connected():
            raise ConnectionError("Not connected to controller")

        api_request = ApiRequest(
            method="post",
            path="/cmd/devmgr",
            data={"cmd": "power-cycle", "mac": device_mac, "port_idx": port_idx},
        )
        await self._connection.request(api_request)
        return True
