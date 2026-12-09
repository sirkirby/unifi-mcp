"""Shared field models for Network device management.

Mirrors the Strawberry types in
``unifi_api.graphql.types.network.device``:

- ``Device``      — list_devices + get_device_details (mutable: name)
- ``DeviceRadio`` — get_device_radio + update_device_radio (mutable: radio update fields)

Factory helpers:
- ``from_controller``              — normalise raw dict → Device
- ``radio_from_controller``        — normalise raw radio entry dict → DeviceRadio
- ``normalize_radio_channel``      — controller channel value → canonical int (0 = auto)
- ``normalize_radio_ht``           — controller width value → canonical MHz string
- ``to_controller_update``         — filter a partial Device dict to mutable keys
- ``radio_to_controller_update``   — filter a partial radio dict to mutable keys
- ``antenna_change``               — check an antenna_id against the device's antenna_table
- ``management_network_change``    — check and describe a management-network change
- ``ip_settings_change``           — check a device IP settings change and build its config_network

Per-class MUTABLE_FIELDS constants drive the cross-layer symmetry test.
"""

from __future__ import annotations

import ipaddress
import logging
from typing import Any, Dict, List, Optional

from pydantic import Field

from unifi_core.core_model import CoreModel
from unifi_core.mac import mac_equal

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Device — top-level device (mutable: name only; other mutations are actions)
# ---------------------------------------------------------------------------


class Device(CoreModel):
    """Canonical network device model.

    Most device mutations are action-shaped (reboot, locate, adopt — handled
    separately).  The only configurable field in the standard update API is
    ``name``.
    """

    # --- read-only ---
    mac: Optional[str] = Field(
        default=None,
        description="Device MAC address (primary key)",
        json_schema_extra={"mutable": False},
    )
    model: Optional[str] = Field(
        default=None,
        description="Device model identifier",
        json_schema_extra={"mutable": False},
    )
    type: Optional[str] = Field(
        default=None,
        description="Device type code (uap, usw, ugw, …)",
        json_schema_extra={"mutable": False},
    )
    version: Optional[str] = Field(
        default=None,
        description="Firmware version string",
        json_schema_extra={"mutable": False},
    )
    uptime: Optional[int] = Field(
        default=None,
        description="Device uptime in seconds",
        json_schema_extra={"mutable": False},
    )
    state: Optional[str] = Field(
        default=None,
        description="Device connection state (connected, disconnected, provisioning, …)",
        json_schema_extra={"mutable": False},
    )
    ip: Optional[str] = Field(
        default=None,
        description="Device IP address",
        json_schema_extra={"mutable": False},
    )

    # --- mutable ---
    name: Optional[str] = Field(
        default=None,
        description="Device display name (editable in the controller)",
    )


# ---------------------------------------------------------------------------
# DeviceRadio — per-band radio configuration (mutable: update fields)
# ---------------------------------------------------------------------------


class DeviceRadio(CoreModel):
    """Canonical per-radio entry model for device radio updates.

    Mutable fields mirror the DEVICE_RADIO_UPDATE_SCHEMA.  The model is used
    to type-check and filter radio update dicts before passing them to the
    device manager.
    """

    # --- read-only context ---
    radio: Optional[str] = Field(
        default=None,
        description="Radio band identifier: na (5GHz), ng (2.4GHz), 6e (6GHz)",
        json_schema_extra={"mutable": False},
    )

    # --- mutable (accepted by update) ---
    tx_power_mode: Optional[str] = Field(
        default=None,
        description="Transmit power mode: auto, high, medium, low, custom",
    )
    tx_power: Optional[int] = Field(
        default=None,
        description="Custom transmit power in dBm (only used when tx_power_mode is 'custom')",
    )
    channel: Optional[int] = Field(
        default=None,
        description="Channel number (0 for auto)",
    )
    ht: Optional[str] = Field(
        default=None,
        description="Channel width: 20, 40, 80, 160, or 320 MHz",
    )
    min_rssi_enabled: Optional[bool] = Field(
        default=None,
        description="Enable minimum RSSI client filtering",
    )
    min_rssi: Optional[int] = Field(
        default=None,
        description="Minimum RSSI threshold in dBm",
    )
    assisted_roaming_enabled: Optional[bool] = Field(
        default=None,
        description="Enable 802.11k/v assisted roaming",
    )
    antenna_gain: Optional[int] = Field(
        default=None,
        description="External antenna gain in dBi",
    )
    antenna_id: Optional[int] = Field(
        default=None,
        description=(
            "Selected antenna: an id from the device's antenna_table, which lists the antennas "
            "an AP with external-antenna options supports and the gain of each per radio. "
            "Device-wide: the controller keeps the same id on every radio (-1 means the default option)"
        ),
    )
    vwire_enabled: Optional[bool] = Field(
        default=None,
        description="Enable virtual wire mode",
    )
    sens_level_enabled: Optional[bool] = Field(
        default=None,
        description="Enable receive sensitivity level adjustment",
    )
    sens_level: Optional[int] = Field(
        default=None,
        description="Receive sensitivity level in dBm",
    )


# ---------------------------------------------------------------------------
# Field sets
# ---------------------------------------------------------------------------

DEVICE_MUTABLE_FIELDS: frozenset[str] = frozenset(
    name for name, field in Device.model_fields.items() if (field.json_schema_extra or {}).get("mutable", True)
)

DEVICE_READ_ONLY_FIELDS: frozenset[str] = frozenset(
    name for name, field in Device.model_fields.items() if (field.json_schema_extra or {}).get("mutable", True) is False
)

DEVICERADIO_MUTABLE_FIELDS: frozenset[str] = frozenset(
    name for name, field in DeviceRadio.model_fields.items() if (field.json_schema_extra or {}).get("mutable", True)
)

DEVICERADIO_READ_ONLY_FIELDS: frozenset[str] = frozenset(
    name
    for name, field in DeviceRadio.model_fields.items()
    if (field.json_schema_extra or {}).get("mutable", True) is False
)

# Module-level alias for generic usage
MUTABLE_FIELDS = DEVICE_MUTABLE_FIELDS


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


# ---------------------------------------------------------------------------
# Public factory helpers — Device
# ---------------------------------------------------------------------------


def from_controller(raw: Any) -> Device:
    """Build a Device from a controller API response dict."""
    state_raw = _get(raw, "state")
    _STATE_MAP = {
        0: "disconnected",
        1: "connected",
        2: "pending",
        4: "upgrading",
        5: "provisioning",
        6: "heartbeat-missed",
        7: "adopting",
        9: "adoption-error",
        11: "isolated",
    }
    return Device(
        mac=_get(raw, "mac"),
        name=_get(raw, "name"),
        model=_get(raw, "model"),
        type=_get(raw, "type"),
        version=_get(raw, "version"),
        uptime=_get(raw, "uptime"),
        state=_STATE_MAP.get(state_raw, str(state_raw) if state_raw is not None else None),
        ip=_get(raw, "ip"),
    )


def to_controller_update(fields: Dict[str, Any]) -> Dict[str, Any]:
    """Filter a partial Device dict to only mutable, recognised keys.

    Currently only ``name`` is mutable on the Device document.
    Read-only fields and unrecognised keys are dropped.
    ``None`` values are dropped; boolean ``False`` is preserved.
    """
    return {k: v for k, v in fields.items() if k in DEVICE_MUTABLE_FIELDS and v is not None}


# ---------------------------------------------------------------------------
# Public factory helpers — DeviceRadio
# ---------------------------------------------------------------------------


def normalize_radio_channel(value: Any) -> Optional[int]:
    """Normalise a controller channel value to the canonical int form.

    APs report an int; gateways report the string ``"auto"`` when the radio
    selects its own channel. ``"auto"`` maps to 0 — the convention the update
    schema already documents ("0 for auto").
    """
    if value == "auto":
        return 0
    if isinstance(value, str):
        if value.isdigit():
            return int(value)
        logger.warning("Unrecognised radio channel value %r dropped from read output", value)
        return None
    return value


def normalize_radio_ht(value: Any) -> Optional[str]:
    """Normalise a controller channel-width value to the canonical MHz string.

    APs report a string (``"20"``); gateways report an int (``160``). The
    canonical form is the string, matching VALID_HT_VALUES and the update
    schema.
    """
    if value is None:
        return None
    return str(value)


def radio_from_controller(raw: Any) -> DeviceRadio:
    """Build a DeviceRadio (single radio entry) from a controller radio_table row."""
    return DeviceRadio(
        radio=_get(raw, "radio"),
        tx_power_mode=_get(raw, "tx_power_mode"),
        tx_power=_get(raw, "tx_power"),
        channel=normalize_radio_channel(_get(raw, "channel")),
        ht=normalize_radio_ht(_get(raw, "ht")),
        min_rssi_enabled=_get(raw, "min_rssi_enabled"),
        min_rssi=_get(raw, "min_rssi"),
        assisted_roaming_enabled=_get(raw, "assisted_roaming_enabled"),
        antenna_gain=_get(raw, "antenna_gain"),
        antenna_id=_get(raw, "antenna_id"),
        vwire_enabled=_get(raw, "vwire_enabled"),
        sens_level_enabled=_get(raw, "sens_level_enabled"),
        sens_level=_get(raw, "sens_level"),
    )


def radio_to_controller_update(fields: Dict[str, Any]) -> Dict[str, Any]:
    """Filter a partial radio update dict to only mutable, recognised keys.

    Read-only fields (radio) and unrecognised keys are dropped.
    ``None`` values are dropped; boolean ``False`` is preserved.
    """
    return {k: v for k, v in fields.items() if k in DEVICERADIO_MUTABLE_FIELDS and v is not None}


VALID_RADIOS: frozenset[str] = frozenset({"na", "ng", "6e", "wifi6e"})
VALID_TX_POWER_MODES: frozenset[str] = frozenset({"auto", "high", "medium", "low", "custom"})
VALID_HT_VALUES: frozenset[str] = frozenset({"20", "40", "80", "160", "320"})


def validate_radio_update(radio: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    """Validate cross-field radio rules and return the controller update payload."""
    if radio not in VALID_RADIOS and not radio.startswith("wifi"):
        raise ValueError(
            f"radio is not a radio. Must be a band code ({', '.join(sorted(VALID_RADIOS))}) "
            "or an internal radio name (e.g. 'wifi0', 'wifi1')."
        )
    tx_power_mode = fields.get("tx_power_mode")
    if tx_power_mode is not None and tx_power_mode not in VALID_TX_POWER_MODES:
        raise ValueError(
            f"tx_power_mode is not a power mode. Must be one of: {', '.join(sorted(VALID_TX_POWER_MODES))}"
        )
    if fields.get("tx_power") is not None and tx_power_mode != "custom":
        raise ValueError("tx_power can only be set when tx_power_mode is 'custom'.")
    ht = fields.get("ht")
    if ht is not None and ht not in VALID_HT_VALUES:
        raise ValueError(f"ht is not a channel width. Must be one of: {', '.join(sorted(VALID_HT_VALUES))}")
    if fields.get("min_rssi") is not None and fields.get("min_rssi_enabled") is not True:
        raise ValueError("min_rssi can only be set when min_rssi_enabled is true.")
    if fields.get("sens_level") is not None and fields.get("sens_level_enabled") is not True:
        raise ValueError("sens_level can only be set when sens_level_enabled is true.")
    antenna_id = fields.get("antenna_id")
    if antenna_id is not None and (isinstance(antenna_id, bool) or not isinstance(antenna_id, int) or antenna_id < 0):
        raise ValueError("antenna_id must be a non-negative integer id from the device's antenna_table.")

    updates = radio_to_controller_update(fields)
    if not updates:
        raise ValueError("No radio settings provided to update.")
    return updates


# ---------------------------------------------------------------------------
# Antenna selection and outdoor mode
# ---------------------------------------------------------------------------

OUTDOOR_MODES: tuple[str, ...] = ("default", "on", "off")


def _antenna_options(device_raw: Dict[str, Any]) -> list[Dict[str, Any]]:
    table = device_raw.get("antenna_table")
    return [option for option in table if isinstance(option, dict)] if isinstance(table, list) else []


def _same_id(a: Any, b: Any) -> bool:
    return a is not None and b is not None and not isinstance(a, bool) and str(a) == str(b)


def _radios(device_raw: Dict[str, Any]) -> list[Dict[str, Any]]:
    return [radio for radio in device_raw.get("radio_table") or [] if isinstance(radio, dict)]


def antenna_summary(option: Optional[Dict[str, Any]], radios: list[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """An antenna_table option as ``{id, name, gain_dbi}``, or ``None``.

    ``gain_dbi`` maps each radio's band (``ng``, ``na``, ``6e``) to the
    option's gain for it; options key gains by the radio's internal name
    (``wifi0_gain``, ``wifi1_gain``).
    """
    if option is None:
        return None
    return {
        "id": option.get("id"),
        "name": option.get("name"),
        "gain_dbi": {
            radio.get("radio") or radio.get("name"): option.get(f"{radio.get('name')}_gain")
            for radio in radios
            if radio.get("name")
        },
    }


def antenna_change(device_raw: Dict[str, Any], antenna_id: int) -> Dict[str, Any]:
    """Check ``antenna_id`` against the device's antenna_table and describe the change.

    The antenna is a device-wide choice: the controller keeps the same
    ``antenna_id`` on every radio_table entry. A radio whose ``antenna_id`` is
    missing or ``-1`` (single-option models report ``-1``) uses the option
    marked ``default``.

    Returns ``{antenna_id, current, requested, unchanged}``: ``antenna_id`` is
    the option's own id value, to write as the controller spells it;
    ``requested`` is the option's :func:`antenna_summary`; ``current`` is the
    summary of the option every radio uses, or, when radios disagree,
    ``{"per_radio": {band: summary}}``; ``unchanged`` is true when every radio
    already uses the requested option.

    Raises:
        ValueError: The device has no antenna_table, or the id is not one of
            its antennas.
    """
    options = _antenna_options(device_raw)
    if not options:
        raise ValueError(
            "This device has no selectable antennas (it reports no antenna_table), so antenna_id cannot be set."
        )
    target = next((option for option in options if _same_id(option.get("id"), antenna_id)), None)
    if target is None:
        choices = ", ".join(f"{option.get('id')} ({option.get('name')})" for option in options)
        raise ValueError(f"antenna_id is not one of this device's antennas. Choose one of: {choices}.")

    default = next((option for option in options if option.get("default") is True), None)

    def in_use(radio: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        selected = radio.get("antenna_id")
        if selected is None or _same_id(selected, -1):
            return default
        return next((option for option in options if _same_id(option.get("id"), selected)), None)

    radios = _radios(device_raw)
    used = [in_use(radio) for radio in radios]
    if all(option is used[0] for option in used):
        current = antenna_summary(used[0] if used else default, radios)
    else:
        current = {
            "per_radio": {
                radio.get("radio") or radio.get("name"): antenna_summary(option, [radio])
                for radio, option in zip(radios, used)
            }
        }
    return {
        "antenna_id": target.get("id"),
        "current": current,
        "requested": antenna_summary(target, radios),
        "unchanged": bool(radios) and all(option is target for option in used),
    }


_GATEWAY_TYPE_PREFIXES: tuple[str, ...] = ("ugw", "udm", "uxg")

# ---------------------------------------------------------------------------
# Device management network (mgmt_network_id)
# ---------------------------------------------------------------------------


def management_network_change(
    device_raw: Dict[str, Any],
    networks: list[Dict[str, Any]],
    network_id: str,
    *,
    external_dhcp_ack: bool = False,
) -> Dict[str, Any]:
    """Validate and describe a management-network change without performing I/O."""
    if str(device_raw.get("type") or "")[:3] in _GATEWAY_TYPE_PREFIXES:
        raise ValueError("A gateway's network addresses come from its network settings, not its management network.")
    if str(device_raw.get("type") or "")[:3] not in {"uap", "usw", "usk"}:
        raise ValueError(
            "Only access points and switches are supported; other device types need separate verification."
        )
    if device_raw.get("adopted") is not True:
        raise ValueError("The device must be adopted before its management network can be changed.")
    config = device_raw.get("config_network")
    if not isinstance(config, dict) or config.get("type") != "dhcp":
        raise ValueError(
            "Only devices using DHCP are supported; switch the device to DHCP in a separate verified operation first."
        )

    targets = [network for network in networks if network.get("_id") == network_id]
    if len(targets) != 1:
        raise ValueError("The target management network was not found or is ambiguous.")
    target = targets[0]
    current_id = device_raw.get("mgmt_network_id")
    current_network = next((network for network in networks if network.get("_id") == current_id), None)
    if current_id is None:
        # UniFi omits mgmt_network_id when the built-in Default network is in use.
        current_network = next((network for network in networks if network.get("attr_hidden_id") == "LAN"), None)
        if current_network is not None:
            current_id = current_network.get("_id")

    def view(identifier: Any, network: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        result = {"mgmt_network_id": identifier}
        if network and network.get("name"):
            result["name"] = network["name"]
        return result

    change = {
        "current": view(current_id, current_network),
        "requested": view(network_id, target),
        "unchanged": current_id == network_id,
    }
    if change["unchanged"]:
        return change

    if target.get("enabled") is False:
        raise ValueError("The target management network is disabled.")
    if target.get("purpose") not in {"corporate", "vlan-only"}:
        raise ValueError("The target must be a corporate or VLAN-only network, not a WAN, VPN, or guest network.")
    if target.get("purpose") == "corporate" and target.get("dhcpd_enabled") is not True:
        if target.get("dhcp_relay_enabled") is True:
            raise ValueError(
                "Corporate targets using DHCP relay are not supported; choose a network with controller DHCP enabled."
            )
        raise ValueError("The target corporate network must report DHCP enabled.")
    if target.get("purpose") == "vlan-only" and not external_dhcp_ack:
        raise ValueError(
            "A VLAN-only target requires explicit acknowledgment that the device's uplink provides external DHCP."
        )
    return change


def management_uplink_check(
    device_raw: Dict[str, Any], upstream_raw: Optional[Dict[str, Any]], target_network: Dict[str, Any]
) -> Dict[str, Any]:
    """Best-effort check that a wired switch uplink carries the target network."""
    target_id = target_network.get("_id")
    uplink = device_raw.get("uplink") or device_raw.get("last_uplink")
    result: Dict[str, Any] = {"target_network_id": target_id}

    def finish(status: str, detail: str, **context: Any) -> Dict[str, Any]:
        response = {**result, "status": status, "detail": detail, **context}
        if status != "verified":
            response["warning"] = detail
        return response

    if not isinstance(uplink, dict):
        return finish("unknown", "The device reports no uplink; target network delivery cannot be verified.")
    port_idx = uplink.get("uplink_remote_port")
    if uplink.get("type") != "wire":
        return finish(
            "unknown",
            "The device's mesh or non-wired uplink cannot be checked for target network delivery.",
        )
    if upstream_raw is None:
        return finish("unknown", "The upstream switch could not be read; target network delivery is unverified.")
    ports = upstream_raw.get("port_table")
    port = next(
        (item for item in ports or [] if isinstance(item, dict) and str(item.get("port_idx")) == str(port_idx)),
        None,
    )
    if port is None:
        return finish("unknown", "The upstream switch port was not found; target network delivery is unverified.")
    result.update(source="switch_port", port_idx=port.get("port_idx"))
    if port.get("disabled") is True or port.get("forward") == "disabled":
        return finish("blocked", "The upstream switch port is disabled.")
    if port.get("portconf_id"):
        return finish(
            "unknown",
            "A bound port profile prevents a reliable uplink check; verify that it carries the target network.",
        )
    if port.get("forward") == "all" or port.get("tagged_vlan_mgmt") == "auto":
        return finish("verified", "The upstream switch port forwards all networks.")
    if port.get("forward") == "native" or port.get("tagged_vlan_mgmt") == "block_all":
        native_id = port.get("native_networkconf_id")
        if native_id is None:
            return finish("unknown", "The native-only uplink does not report its native network.")
        if native_id == target_id:
            return finish("verified", "The target network is the upstream port's native network.")
        return finish("blocked", "The native-only upstream switch port does not carry the target network.")
    if port.get("forward") == "customize" or port.get("tagged_vlan_mgmt") == "custom":
        native_id = port.get("native_networkconf_id")
        if native_id == target_id:
            return finish("verified", "The target network is the custom upstream port's native network.")
        excluded = port.get("excluded_networkconf_ids")
        if excluded is not None and not isinstance(excluded, list):
            return finish("unknown", "The custom upstream switch port's excluded-network list is unreadable.")
        if isinstance(excluded, list) and target_id in excluded:
            return finish("blocked", "The custom upstream switch port excludes the target network.")
        included = port.get("tagged_networkconf_ids")
        if not isinstance(included, list):
            return finish("unknown", "The custom upstream switch port does not report its tagged networks.")
        if target_id not in included:
            return finish("blocked", "The custom upstream switch port does not include the target network.")
        return finish("verified", "The target network is tagged on the custom upstream switch port.")
    return finish("unknown", "The upstream switch port's forwarding mode is unrecognized; verify VLAN delivery.")


# ---------------------------------------------------------------------------
# Device IP settings (config_network)
# ---------------------------------------------------------------------------

IP_SETTINGS_MODES: tuple[str, ...] = ("dhcp", "static")
_STATIC_KEYS: tuple[str, ...] = ("ip", "netmask", "gateway", "dns1", "dns2", "dnssuffix")


def ip_settings_view(config: Dict[str, Any]) -> Dict[str, Any]:
    """A ``config_network`` as ``{mode, ...}``; address fields appear only in static mode.

    A device in DHCP mode can keep a stale ``ip`` in its record, which it does
    not use, so DHCP shows the mode alone.
    """
    mode = config.get("type")
    view: Dict[str, Any] = {"mode": mode}
    if mode == "static":
        view.update({key: config[key] for key in _STATIC_KEYS if config.get(key) not in (None, "")})
    return view


def _ipv4(value: str, label: str) -> ipaddress.IPv4Address:
    try:
        return ipaddress.IPv4Address(value)
    except ValueError:
        pass
    # Raised outside the handler: the parser's error quotes the value, and even a
    # suppressed context stays reachable on the exception.
    raise ValueError(f"{label} is not an IPv4 address.")


def _static_config(current: Dict[str, Any], given: Dict[str, str]) -> Dict[str, Any]:
    kept = current if current.get("type") == "static" else {}
    merged = {key: kept[key] for key in _STATIC_KEYS if key in kept}
    merged.update(given)
    missing = [key for key in ("ip", "netmask", "gateway") if not merged.get(key)]
    if missing:
        raise ValueError(f"Static IP settings need {', '.join(missing)}.")

    address = _ipv4(str(merged["ip"]), "ip")
    gateway = _ipv4(str(merged["gateway"]), "gateway")
    try:
        network = ipaddress.IPv4Network(f"{address}/{str(merged['netmask']).lstrip('/')}", strict=False)
    except ValueError:
        network = None
    if network is None:
        raise ValueError("netmask is not an IPv4 netmask (dotted, such as 255.255.255.0, or a prefix length).")
    if network.prefixlen > 30:
        raise ValueError(f"netmask /{network.prefixlen} leaves no room for a gateway; use /30 or wider.")
    if address in (network.network_address, network.broadcast_address):
        raise ValueError(f"ip {address} is the network or broadcast address of {network}.")
    if gateway not in network:
        raise ValueError(f"gateway {gateway} is outside {network}, the subnet that ip and netmask describe.")
    if gateway == address:
        raise ValueError("ip and gateway are the same address.")
    for key in ("dns1", "dns2"):
        if merged.get(key):
            _ipv4(str(merged[key]), key)

    merged["netmask"] = str(network.netmask)
    return {"type": "static", **merged}


def ip_settings_change(
    device_raw: Dict[str, Any],
    mode: str,
    *,
    ip: Optional[str] = None,
    netmask: Optional[str] = None,
    gateway: Optional[str] = None,
    dns1: Optional[str] = None,
    dns2: Optional[str] = None,
) -> Dict[str, Any]:
    """Check a device IP settings change and build the ``config_network`` to write.

    Static mode keeps the device's current static values for any field not
    given, so changing one DNS server needs only that field; an empty string
    clears ``dns1`` or ``dns2``. ``netmask`` takes dotted or prefix form and is
    written dotted. DHCP takes no address fields. Keys of ``config_network``
    other than the address fields (``bonding_enabled``) are carried over.

    Returns ``{config_network, current, requested, unchanged}``: the record to
    write, :func:`ip_settings_view` of the current and requested settings, and
    whether they are the same.

    Raises:
        ValueError: The device is a gateway, it reports no ``config_network``,
            the mode is unknown, or the requested settings are incomplete or
            inconsistent.
    """
    if str(device_raw.get("type") or "")[:3] in _GATEWAY_TYPE_PREFIXES:
        raise ValueError(
            "A gateway's addresses come from its WAN and LAN network settings, not device IP settings; "
            "change them with the network tools."
        )
    current = device_raw.get("config_network")
    if not isinstance(current, dict):
        raise ValueError("This device reports no IP settings (config_network), so they cannot be set.")
    if mode not in IP_SETTINGS_MODES:
        raise ValueError(f"mode is not an IP settings mode. Must be one of: {', '.join(IP_SETTINGS_MODES)}")

    fields = {"ip": ip, "netmask": netmask, "gateway": gateway, "dns1": dns1, "dns2": dns2}
    given = {key: str(value).strip() for key, value in fields.items() if value is not None}
    if mode == "dhcp":
        if given:
            raise ValueError(f"DHCP takes no address fields; drop {', '.join(given)} or use mode 'static'.")
        written: Dict[str, Any] = {"type": "dhcp"}
    else:
        written = _static_config(current, given)

    for key, value in current.items():
        if key != "type" and key not in _STATIC_KEYS:
            written[key] = value
    current_view = ip_settings_view(current)
    requested_view = ip_settings_view(written)
    return {
        "config_network": written,
        "current": current_view,
        "requested": requested_view,
        "unchanged": current_view == requested_view,
    }


# ---------------------------------------------------------------------------
# Disabling a device
# ---------------------------------------------------------------------------


def _uplink_parent_mac(device_raw: Dict[str, Any]) -> Optional[str]:
    """The MAC of the device this one uplinks through: ``uplink``, else ``last_uplink``."""
    for key in ("uplink", "last_uplink"):
        block = device_raw.get(key)
        if isinstance(block, dict) and block.get("uplink_mac"):
            return str(block["uplink_mac"])
    return None


def _is_gateway(device_raw: Dict[str, Any]) -> bool:
    device_type = str(device_raw.get("type") or "").lower()
    return device_type.startswith(_GATEWAY_TYPE_PREFIXES) or isinstance(device_raw.get("wan1"), dict)


def device_disable_refusal(device_raw: Dict[str, Any], site_devices: List[Dict[str, Any]]) -> Optional[str]:
    """Why disabling a device would cut others off, or ``None`` when it would not.

    A disabled device stays adopted and can be re-enabled remotely, but it
    stops passing traffic, so disabling one that others depend on cuts them
    off and can cut the controller off too. Refused:

    * a gateway (type ``ugw``/``udm``/``uxg``, or a device reporting a ``wan1``
      interface), which carries the site's routing;
    * any device another device uplinks through: some other device's
      ``uplink.uplink_mac`` (or ``last_uplink.uplink_mac`` when ``uplink``
      names none) is this device's MAC.

    Re-enabling is never refused; callers check only when disabling.
    """
    name = device_raw.get("name") or device_raw.get("mac") or "this device"
    if _is_gateway(device_raw):
        return (
            f"Refusing to disable {name}: it is the site's gateway, and disabling it would cut every device "
            "and client off, including this server's path to the controller."
        )
    mac = device_raw.get("mac")
    if not mac:
        return None
    dependents = sorted(
        str(other.get("name") or other.get("mac") or "a device")
        for other in site_devices
        if isinstance(other, dict)
        and not mac_equal(other.get("mac"), mac)
        and mac_equal(_uplink_parent_mac(other), mac)
    )
    if dependents:
        shown = ", ".join(dependents[:5]) + (f" and {len(dependents) - 5} more" if len(dependents) > 5 else "")
        return (
            f"Refusing to disable {name}: {len(dependents)} device(s) uplink through it ({shown}), and "
            "disabling it would cut them off from the controller. Disable those devices first, or move them."
        )
    return None
