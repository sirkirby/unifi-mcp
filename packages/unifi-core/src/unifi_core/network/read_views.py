"""Shared public read views for UniFi Network manager results.

Managers return controller-domain objects.  Both the Network MCP app and the
catalog-driven API expose richer filtering and shaping on top of those objects.
The pure functions in this module are the single source of truth for that
public contract; they perform no controller I/O and import no app packages.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from unifi_core.network.models.clients import _is_online, _stringify_dt, client_from_controller
from unifi_core.network.models.devices import normalize_radio_channel
from unifi_core.network.models.events import affected_devices_from_controller, threat_event_log_from_controller
from unifi_core.network.models.firewall import SELECTOR_ACTIVATION, _activator_matches, activator_is_known
from unifi_core.network.models.firewall import from_controller as firewall_policy_from_controller
from unifi_core.network.models.networks import from_controller as network_from_controller
from unifi_core.network.models.system import alarm_from_controller
from unifi_core.network.models.vouchers import voucher_from_controller

LEGACY_ENGINE_HINT = (
    "No zone-based firewall configuration was returned. This site may still be running the "
    "legacy (pre-zone-based) firewall engine, whose rules are not visible here. Call "
    "unifi_list_legacy_firewall_rules before concluding that no firewall rules are configured."
)

_POWER_DEVICE_MODELS = {"UP1", "UP6", "USP"}
_DASHBOARD_TIMESERIES_SECTIONS = frozenset(
    {
        "radio_activity",
        "wan_activity",
        "wan_history",
        "wifi_activity",
    }
)


def _raw(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    raw = getattr(value, "raw", None)
    return raw if isinstance(raw, dict) else {}


def _with_inventory_source(response: dict[str, Any], records: list[Any]) -> dict[str, Any]:
    if getattr(records, "source_api", None) == "integration" or any(
        _raw(record).get("source_api") == "integration" for record in records
    ):
        response["_meta"] = {
            "source_api": "integration",
            "complete": False,
            "note": (
                "Public inventory has limited fields/coverage. integration_id is a public UUID, not a legacy ID. "
                "Missing legacy fields are unknown; legacy operations may require session credentials."
            ),
        }
    return response


# Filter values the list views accept. An unknown value is refused rather than
# matching nothing or skipping the filter, which would echo a filter that was
# never applied. Device types are what ``classify_device`` can return.
CLIENT_TYPE_FILTERS = ("all", "wired", "wireless")
CLIENT_LIST_FILTERS = (*CLIENT_TYPE_FILTERS, "thread")
DEVICE_TYPE_FILTERS = ("all", "ap", "switch", "gateway", "pdu", "wan", "unknown")
DEVICE_STATUS_STATES = {"online": 1, "offline": 0, "pending": 2, "adopting": 4, "provisioning": 5, "upgrading": 6}
DEVICE_STATUS_FILTERS = ("all", *DEVICE_STATUS_STATES)


def invalid_filter(name: str, value: Any, allowed: tuple[str, ...]) -> dict[str, Any] | None:
    """The error envelope for a filter value outside ``allowed``, or None when it is valid."""
    if value in allowed:
        return None
    return {"success": False, "error": f"Invalid {name} '{value}'. Must be one of: {', '.join(allowed)}."}


def classify_device(device: dict[str, Any]) -> str:
    """Classify a raw controller device into its public semantic category."""
    if device.get("source_api") == "integration":
        return device.get("device_category", "unknown")
    device_type = device.get("type", "")
    model = device.get("model", "")
    if device_type.startswith("usp"):
        return "pdu"
    if device_type.startswith("uap"):
        is_ap = device.get("is_access_point")
        if is_ap is not None:
            return "ap" if is_ap else "pdu"
        if any(model.upper().startswith(prefix) for prefix in _POWER_DEVICE_MODELS):
            return "pdu"
        return "ap"
    if device_type[:3] in ("usw", "usk"):
        return "switch"
    if device_type[:3] in ("ugw", "udm", "uxg"):
        return "gateway"
    if device_type in ("uci", "umbb"):
        return "wan"
    return "unknown"


_WAN_KEY = re.compile(r"wan[1-9]\d*")


def _wan_keys(device: dict[str, Any]) -> list[str]:
    """``wan1`` and ``wan2``, then every further ``wanN`` uplink the gateway reports, in order.

    Gateways number their uplinks sparsely: a failover modem can be ``wan3``
    with no ``wan2`` configured, so the numbered keys are read from the device.
    """
    extra = {key for key, value in device.items() if _WAN_KEY.fullmatch(key) and isinstance(value, dict)}
    return sorted({"wan1", "wan2"} | extra, key=lambda key: int(key[3:]))


def get_wifi_bands(device: dict[str, Any]) -> list[str]:
    """Return stable display names for active radios."""
    bands = set()
    for radio in device.get("radio_table", []):
        if radio.get("radio") == "na":
            bands.add("5GHz")
        elif radio.get("radio") == "ng":
            bands.add("2.4GHz")
        elif radio.get("radio") == "wifi6e":
            bands.add("6GHz")
    return sorted(bands)


def shape_client_list(
    clients: list[Any],
    *,
    site: str,
    filter_type: str = "all",
    search: str | None = None,
    limit: int = 100,
    fields: str | None = None,
) -> dict[str, Any]:
    """Apply the public client-list filters, projection, and envelope."""
    if error := invalid_filter("filter_type", filter_type, CLIENT_TYPE_FILTERS):
        return error
    clients_raw = [_raw(client) for client in clients]
    if filter_type == "wireless":
        clients_raw = [client for client in clients_raw if client.get("is_wired", False) is False]
    elif filter_type == "wired":
        clients_raw = [client for client in clients_raw if client.get("is_wired", False)]

    if search and search.strip():
        search_lower = search.strip().lower()
        clients_raw = [
            client
            for client in clients_raw
            if search_lower in (client.get("name") or "").lower()
            or search_lower in (client.get("hostname") or "").lower()
            or search_lower in (client.get("ip") or "").lower()
            or search_lower in (client.get("last_ip") or "").lower()
            or search_lower in (client.get("mac") or "").lower()
        ]

    total_count = len(clients_raw)
    clients_raw = clients_raw[:limit]
    known_fields = {
        "source_api",
        "integration_id",
        "mac",
        "name",
        "hostname",
        "ip",
        "connection_type",
        "status",
        "last_seen",
        "_id",
        "fixed_ip",
        "essid",
        "signal_dbm",
        "channel",
        "radio",
    }
    requested_fields: set[str] | None = None
    unknown_fields: list[str] = []
    if fields and fields.strip():
        requested_fields = {field.strip() for field in fields.split(",")}
        unknown_fields = sorted(requested_fields - known_fields)

    formatted_clients = []
    for client in clients_raw:
        full_data = client_from_controller(client).model_dump(exclude_none=True)
        full_data["connection_type"] = "Wired" if client.get("is_wired", False) else "Wireless"
        full_data["_id"] = client.get("_id")
        if client.get("use_fixedip") and client.get("fixed_ip"):
            full_data["fixed_ip"] = client["fixed_ip"]
        if client.get("source_api") == "integration":
            full_data.update(source_api="integration", integration_id=client["integration_id"])
            full_data.update(is_wired=client.get("is_wired"), is_guest=None)
            if client.get("is_wired") is None:
                full_data["connection_type"] = None
        if not client.get("is_wired", False):
            full_data["essid"] = client.get("essid", "Unknown")
            full_data["signal_dbm"] = client.get("signal")
            full_data["channel"] = client.get("channel", "Unknown")
            full_data["radio"] = client.get("radio", "Unknown")
        if client.get("source_api") == "integration":
            full_data.update(essid=None, channel=None, radio=None)
        formatted_clients.append(
            {key: value for key, value in full_data.items() if key in requested_fields}
            if requested_fields
            else full_data
        )

    response: dict[str, Any] = {
        "success": True,
        "site": site,
        "filter_type": filter_type,
        "search": search,
        "fields": fields,
        "total_count": total_count,
        "returned_count": len(formatted_clients),
        "count": len(formatted_clients),
        "limit": limit,
        "clients": formatted_clients,
    }
    if unknown_fields:
        response["unknown_fields"] = unknown_fields
    return _with_inventory_source(response, clients)


THREAD_CLIENT_FIELDS = (
    "thread_client_id",
    "name",
    "model",
    "vendor",
    "connection_type",
    "status",
    "matter_status",
    "first_seen",
    "last_seen",
    "ipv6_addresses",
    "thread_network_name",
    "thread_network_id",
    "channel",
    "signal_dbm",
    "parent_mac",
    "parent_name",
    "border_router_mac",
    "border_router_name",
)


def thread_client_from_controller(raw: dict[str, Any]) -> dict[str, Any]:
    """Public shape of one V2 ``MATTER_THREAD`` active-client record.

    Thread end devices have no MAC address; ``thread_client_id`` is the
    controller's own identifier for the record. Serial numbers and Matter
    fabric/endpoint internals are deliberately not exposed.
    """
    matter = raw.get("matter") if isinstance(raw.get("matter"), dict) else {}
    basic_info = matter.get("basic_info") if isinstance(matter.get("basic_info"), dict) else {}
    ipv6 = raw.get("ipv6_address")
    shaped = {
        "thread_client_id": raw.get("id"),
        "name": raw.get("name") or raw.get("display_name"),
        "model": raw.get("model_name") or basic_info.get("product_name"),
        "vendor": basic_info.get("vendor_name"),
        "connection_type": "Thread",
        "status": raw.get("status"),
        "matter_status": matter.get("status"),
        "first_seen": _stringify_dt(raw.get("first_seen")),
        "last_seen": _stringify_dt(raw.get("last_seen")),
        "ipv6_addresses": [addr for addr in ipv6 if isinstance(addr, str)] if isinstance(ipv6, list) else None,
        "thread_network_name": raw.get("network_name"),
        "thread_network_id": raw.get("network_id"),
        "channel": raw.get("channel"),
        "signal_dbm": raw.get("signal") if raw.get("signal") is not None else raw.get("last_rssi"),
        "parent_mac": raw.get("uplink_id"),
        "parent_name": raw.get("uplink_name"),
        "border_router_mac": raw.get("uplink_tbr_mac"),
        "border_router_name": raw.get("uplink_tbr_name"),
    }
    return {key: value for key, value in shaped.items() if value is not None}


def shape_thread_client_list(
    clients: list[Any],
    *,
    site: str,
    search: str | None = None,
    limit: int = 100,
    fields: str | None = None,
) -> dict[str, Any]:
    """Apply the public client-list filters and envelope to Matter/Thread clients."""
    shaped = [thread_client_from_controller(_raw(client)) for client in clients]
    if search and search.strip():
        needle = search.strip().lower()
        shaped = [
            client
            for client in shaped
            if any(
                needle in str(client.get(key) or "").lower()
                for key in ("name", "model", "vendor", "thread_client_id", "parent_mac", "border_router_mac")
            )
            or any(needle in addr.lower() for addr in client.get("ipv6_addresses", []))
        ]
    total_count = len(shaped)
    shaped = shaped[:limit]
    unknown_fields: list[str] = []
    if fields and fields.strip():
        requested = {field.strip() for field in fields.split(",")}
        unknown_fields = sorted(requested - set(THREAD_CLIENT_FIELDS))
        shaped = [{key: value for key, value in client.items() if key in requested} for client in shaped]
    response: dict[str, Any] = {
        "success": True,
        "site": site,
        "filter_type": "thread",
        "search": search,
        "fields": fields,
        "total_count": total_count,
        "returned_count": len(shaped),
        "count": len(shaped),
        "limit": limit,
        "clients": shaped,
        "note": (
            "Matter/Thread clients have no MAC address and cannot be passed to the MAC-based client tools. "
            "thread_client_id is scoped to Thread client listings."
        ),
    }
    if unknown_fields:
        response["unknown_fields"] = unknown_fields
    return response


def shape_client_inventory(
    inventory: dict[str, Any],
    *,
    site: str,
    filter_type: str = "all",
    search: str | None = None,
    limit: int = 100,
    fields: str | None = None,
) -> dict[str, Any]:
    """Public client list from :meth:`ClientManager.get_client_inventory`.

    ``thread`` lists the Matter/Thread end devices in their own shape. The
    other filters keep the MAC-keyed wired/Wi-Fi list; for ``all`` the count
    of Thread end devices is added when the controller has any, so totals
    reconcile with the Network UI.
    """
    if error := invalid_filter("filter_type", filter_type, CLIENT_LIST_FILTERS):
        return error
    if filter_type == "thread":
        return shape_thread_client_list(
            inventory.get("thread_clients") or [], site=site, search=search, limit=limit, fields=fields
        )
    # An empty PublicInventory still identifies the limited Integration API source.
    clients = inventory.get("clients")
    result = shape_client_list(
        clients if clients is not None else [],
        site=site,
        filter_type=filter_type,
        search=search,
        limit=limit,
        fields=fields,
    )
    thread_clients = inventory.get("thread_clients")
    if (
        filter_type == "all"
        and result.get("success")
        and result.get("_meta", {}).get("source_api") != "integration"
        and thread_clients
    ):
        result["included_connection_types"] = ["Wired", "Wireless"]
        result["thread_client_count"] = len(thread_clients)
        result["thread_hint"] = "Use filter_type='thread' to list Matter/Thread clients."
    return result


def shape_client_details(
    client: Any,
    *,
    site: str,
    mac_address: str,
    include: str = "basic",
    summary: bool = False,
) -> dict[str, Any]:
    """Shape full or section-selected client details."""
    if not client:
        return {"success": False, "error": f"Client not found with MAC address: {mac_address}"}
    raw = _raw(client)
    if not summary:
        shaped = client_from_controller(client).model_dump(exclude_none=True)
        merged: dict[str, Any] = dict(raw)
        for key in ("last_seen", "first_seen", "status", "name", "hostname"):
            if key in shaped:
                merged[key] = shaped[key]
        return {"success": True, "site": site, "client": merged}

    known_sections = {"basic", "network", "wireless", "traffic", "fingerprint", "all"}
    sections = {section.strip().lower() for section in include.split(",")}
    unknown_sections = sorted(sections - known_sections)
    include_all = "all" in sections
    client_data: dict[str, Any] = {}
    if include_all or "basic" in sections:
        client_data.update(
            {
                "mac": raw.get("mac"),
                "name": raw.get("name") or raw.get("hostname", "Unknown"),
                "hostname": raw.get("hostname"),
                "ip": raw.get("ip"),
                "connection_type": "Wired" if raw.get("is_wired", False) else "Wireless",
                "status": "Online" if _is_online(raw) else "Offline",
                "last_seen": raw.get("last_seen"),
                "uptime": raw.get("uptime"),
                "first_seen": raw.get("first_seen"),
            }
        )
    if include_all or "network" in sections:
        client_data.update(
            {
                "network_id": raw.get("network_id"),
                "network": raw.get("network"),
                "vlan": raw.get("vlan"),
                "use_fixedip": raw.get("use_fixedip", False),
                "fixed_ip": raw.get("fixed_ip"),
                "local_dns_record_enabled": raw.get("local_dns_record_enabled", False),
                "local_dns_record": raw.get("local_dns_record"),
                "fixed_ap_enabled": raw.get("fixed_ap_enabled", False),
                "fixed_ap_mac": raw.get("fixed_ap_mac"),
            }
        )
    if (include_all or "wireless" in sections) and not raw.get("is_wired", False):
        client_data.update(
            {
                "essid": raw.get("essid"),
                "bssid": raw.get("bssid"),
                "channel": raw.get("channel"),
                "radio": raw.get("radio"),
                "radio_proto": raw.get("radio_proto"),
                "signal": raw.get("signal"),
                "rssi": raw.get("rssi"),
                "noise": raw.get("noise"),
                "satisfaction": raw.get("satisfaction"),
                "ap_mac": raw.get("ap_mac"),
            }
        )
    if include_all or "traffic" in sections:
        client_data.update(
            {
                "tx_bytes": raw.get("tx_bytes"),
                "rx_bytes": raw.get("rx_bytes"),
                "tx_packets": raw.get("tx_packets"),
                "rx_packets": raw.get("rx_packets"),
                "tx_rate": raw.get("tx_rate"),
                "rx_rate": raw.get("rx_rate"),
            }
        )
    if include_all or "fingerprint" in sections:
        client_data.update(
            {
                "oui": raw.get("oui"),
                "os_name": raw.get("os_name"),
                "dev_cat": raw.get("dev_cat"),
                "dev_family": raw.get("dev_family"),
                "dev_vendor": raw.get("dev_vendor"),
                "dev_id": raw.get("dev_id"),
                "fingerprint_source": raw.get("fingerprint_source"),
            }
        )
    response: dict[str, Any] = {
        "success": True,
        "site": site,
        "include": include,
        "summary_mode": True,
        "client": client_data,
    }
    if unknown_sections:
        response["unknown_sections"] = unknown_sections
    return response


def _device_base(device: dict[str, Any]) -> dict[str, Any]:
    if device.get("source_api") == "integration":
        return {
            "mac": device.get("mac"),
            "name": device.get("name"),
            "model": device.get("model"),
            "ip": device.get("ip"),
            "firmware": device.get("version"),
            "upgradable": device.get("upgradable"),
            "status": {
                0: "offline",
                1: "online",
                2: "pending_adoption",
                4: "managed_by_other/adopting",
                5: "provisioning",
                6: "upgrading",
            }.get(device.get("state")),
            "device_category": classify_device(device),
            "adopted": True,
            "_id": None,
            "source_api": "integration",
            "integration_id": device["integration_id"],
            "uptime": None,
            "last_seen": None,
            "type": None,
            "connection_network": None,
            "uplink": None,
            "load_avg_1": None,
            "mem_pct": None,
            "model_eol": None,
        }
    state = device.get("state", 0)
    state_map = {
        0: "offline",
        1: "online",
        2: "pending_adoption",
        4: "managed_by_other/adopting",
        5: "provisioning",
        6: "upgrading",
        11: "error/heartbeat_missed",
    }
    sys_stats = device.get("sys_stats", {})
    mem_total = sys_stats.get("mem_total", 0)
    mem_used = sys_stats.get("mem_used", 0)
    uplink = device.get("uplink", device.get("last_uplink", {}))
    uplink_info = None
    if uplink:
        uplink_info = {
            "type": uplink.get("type", "unknown"),
            "speed": uplink.get("speed", 0),
            "uplink_device": uplink.get("uplink_device_name"),
            "uplink_port": uplink.get("uplink_remote_port"),
        }
    return {
        "mac": device.get("mac", ""),
        "name": device.get("name", device.get("model", "Unknown")),
        "model": device.get("model", ""),
        "type": device.get("type", ""),
        "device_category": classify_device(device),
        "ip": device.get("ip", ""),
        # A gateway's ip is the address the controller reports, its active
        # WAN; lan_ip is the address it serves the LAN on.
        **({"lan_ip": device["lan_ip"]} if device.get("lan_ip") else {}),
        "status": state_map.get(state, f"unknown_state ({state})"),
        "uptime": str(timedelta(seconds=device.get("uptime", 0))) if device.get("uptime") else "N/A",
        "last_seen": datetime.fromtimestamp(device.get("last_seen", 0), tz=timezone.utc).isoformat()
        if device.get("last_seen")
        else "N/A",
        "firmware": device.get("version", ""),
        "upgradable": device.get("upgradable", False),
        "adopted": device.get("adopted", False),
        "connection_network": device.get("connection_network_name", ""),
        "uplink": uplink_info,
        "load_avg_1": sys_stats.get("loadavg_1"),
        "mem_pct": round((mem_used / mem_total) * 100, 1) if mem_total else None,
        "model_eol": device.get("model_in_eol", False),
        "_id": device.get("_id", ""),
    }


def _radio_power_summary(device: dict[str, Any], radio: dict[str, Any]) -> dict[str, Any]:
    """Transmit-power fields for a compact radio summary.

    ``tx_power`` in ``radio_table`` is the stored custom-mode value: it only
    takes effect when ``tx_power_mode`` is ``custom`` and otherwise keeps a
    stale default. Report the mode next to it, plus the power the radio is
    actually transmitting at (``radio_table_stats``) when the device reports it.
    """
    summary: dict[str, Any] = {
        "tx_power_mode": radio.get("tx_power_mode"),
        "tx_power": radio.get("tx_power"),
    }
    name = radio.get("name")
    for stats in device.get("radio_table_stats") or []:
        if name and stats.get("name") == name:
            summary["current_tx_power"] = stats.get("tx_power")
            break
    return summary


def _switch_poe_power(device: dict[str, Any]) -> Any:
    """Total PoE draw of a switch, in watts.

    Switches report it as ``total_used_power``; the device object carries no
    ``poe_power`` key (that name is per port, in ``port_table``). The old key
    is still read first in case a firmware sends it.
    """
    power = device.get("poe_power")
    return power if power is not None else device.get("total_used_power")


def _add_device_details(device: dict[str, Any], target: dict[str, Any], *, summary: bool) -> None:
    if device.get("source_api") == "integration":
        return
    category = classify_device(device)
    target.update(
        {
            "serial": device.get("serial", ""),
            "hw_revision": device.get("hw_rev", ""),
            "model_display": device.get("model_display", device.get("model")),
            "clients": device.get("num_sta", 0),
        }
    )
    if summary and category == "ap":
        radio_table = device.get("radio_table", [])
        vap_table = device.get("vap_table", [])
        target.update(
            {
                "radio_count": len(radio_table),
                "radios": [
                    {
                        "band": radio.get("radio"),
                        "channel": radio.get("channel"),
                        **_radio_power_summary(device, radio),
                    }
                    for radio in radio_table
                ],
                "vap_count": len(vap_table),
                "wifi_bands": get_wifi_bands(device),
                "experience_score": device.get("satisfaction", 0),
                "num_clients": device.get("num_sta", 0),
            }
        )
    elif summary and category == "switch":
        port_table = device.get("port_table", [])
        target.update(
            {
                "total_ports": len(port_table),
                "ports_up": sum(1 for port in port_table if port.get("up", False)),
                "ports_poe_enabled": sum(1 for port in port_table if port.get("poe_enable", False)),
                "num_clients": device.get("user-num_sta", 0) + device.get("guest-num_sta", 0),
                "poe_power": _switch_poe_power(device),
                "poe_voltage": device.get("poe_voltage"),
            }
        )
    elif summary and category == "gateway":
        network_table = device.get("network_table", [])
        system_stats = device.get("system-stats", {})
        for key in _wan_keys(device):
            wan = device.get(key) or {}
            target[f"{key}_ip"] = wan.get("ip") if wan else None
            target[f"{key}_up"] = wan.get("up", False) if wan else None
        target.update(
            {
                "num_clients": device.get("user-num_sta", 0) + device.get("guest-num_sta", 0),
                "network_count": len(network_table),
                "cpu_usage": system_stats.get("cpu"),
                "mem_usage": system_stats.get("mem"),
            }
        )
    elif not summary and category == "ap":
        target.update(
            {
                "radio_table": device.get("radio_table", []),
                "vap_table": device.get("vap_table", []),
                "wifi_bands": get_wifi_bands(device),
                "experience_score": device.get("satisfaction", 0),
                "num_clients": device.get("num_sta", 0),
            }
        )
    elif not summary and category == "switch":
        port_table = device.get("port_table", [])
        target.update(
            {
                "ports": port_table,
                "total_ports": len(port_table),
                "num_clients": device.get("user-num_sta", 0) + device.get("guest-num_sta", 0),
                "poe_info": {
                    "poe_current": device.get("poe_current"),
                    "poe_power": _switch_poe_power(device),
                    "poe_voltage": device.get("poe_voltage"),
                },
            }
        )
    elif not summary and category == "gateway":
        target.update({key: device.get(key, {}) for key in _wan_keys(device)})
        target.update(
            {
                "num_clients": device.get("user-num_sta", 0) + device.get("guest-num_sta", 0),
                "network_table": device.get("network_table", []),
                "system_stats": device.get("system-stats", {}),
                "speedtest_status": device.get("speedtest-status", {}),
            }
        )


DEVICE_LIST_FIELDS = frozenset(
    "mac name model type device_category ip lan_ip status uptime last_seen firmware upgradable adopted "
    "connection_network uplink load_avg_1 mem_pct model_eol _id source_api integration_id "
    "serial hw_revision model_display clients radio_count radios vap_count wifi_bands experience_score "
    "num_clients total_ports ports_up ports_poe_enabled poe_power poe_voltage wan1_ip wan1_up wan2_ip "
    "wan2_up network_count cpu_usage mem_usage radio_table vap_table ports poe_info wan1 wan2 "
    "network_table system_stats speedtest_status".split()
)


_WAN_FIELD = re.compile(r"wan[1-9]\d*(_ip|_up)?")


def shape_device_list(
    devices: list[Any],
    *,
    site: str,
    device_type: str = "all",
    status: str = "all",
    search: str | None = None,
    limit: int | None = None,
    include_details: bool = False,
    summary: bool = True,
    fields: str | None = None,
) -> dict[str, Any]:
    """Apply device inventory filters and compact/raw detail shaping."""
    if fields is not None and not isinstance(fields, str):
        return {"success": False, "error": "Invalid fields: expected a comma-separated string."}
    requested_fields = {field.strip() for field in (fields or "").split(",") if field.strip()}
    if any(field not in DEVICE_LIST_FIELDS and not _WAN_FIELD.fullmatch(field) for field in requested_fields):
        return {
            "success": False,
            "error": "Unknown device projection field. Supported fields: "
            + ", ".join(sorted(DEVICE_LIST_FIELDS))
            + ". Further gateway uplinks follow the same pattern (wan3, wan3_ip, wan3_up).",
        }
    if error := invalid_filter("device_type", device_type, DEVICE_TYPE_FILTERS) or invalid_filter(
        "status", status, DEVICE_STATUS_FILTERS
    ):
        return error
    devices_raw = [_raw(device) for device in devices]
    if device_type != "all":
        devices_raw = [device for device in devices_raw if classify_device(device) == device_type]
    if status != "all":
        state = DEVICE_STATUS_STATES[status]
        devices_raw = [device for device in devices_raw if device.get("state") == state]
    if search and search.strip():
        search_lower = search.strip().lower()
        devices_raw = [
            device
            for device in devices_raw
            if search_lower in (device.get("name") or "").lower()
            or search_lower in (device.get("ip") or "").lower()
            or search_lower in (device.get("lan_ip") or "").lower()
            or search_lower in (device.get("mac") or "").lower()
        ]
    total_count = len(devices_raw)
    if limit is not None:
        devices_raw = devices_raw[:limit]
    formatted = []
    for device in devices_raw:
        item = _device_base(device)
        if include_details:
            _add_device_details(device, item, summary=summary)
        formatted.append(
            {key: value for key, value in item.items() if key in requested_fields} if requested_fields else item
        )
    return _with_inventory_source(
        {
            "success": True,
            "site": site,
            "filter_type": device_type,
            "filter_status": status,
            "search": search,
            "total_count": total_count,
            "returned_count": len(formatted),
            "count": len(formatted),
            "limit": limit,
            "devices": formatted,
        },
        devices,
    )


def shape_device_details(
    device: Any,
    *,
    site: str,
    mac_address: str,
    include: str = "basic,ports",
    summary: bool = False,
) -> dict[str, Any]:
    """Shape full or section-selected device details."""
    if not device:
        return {"success": False, "error": f"Device not found with MAC address: {mac_address}"}
    raw = _raw(device)
    if not summary:
        return {"success": True, "site": site, "include": "all", "summary_mode": False, "device": raw}
    known_sections = {"basic", "ports", "radios", "stats", "uplink", "lldp", "all"}
    sections = {section.strip().lower() for section in include.split(",")}
    unknown_sections = sorted(sections - known_sections)
    include_all = "all" in sections
    data: dict[str, Any] = {}
    if include_all or "basic" in sections:
        state = raw.get("state", 0)
        state_map = {
            0: "offline",
            1: "online",
            2: "pending_adoption",
            4: "managed_by_other/adopting",
            5: "provisioning",
            6: "upgrading",
            11: "error/heartbeat_missed",
        }
        data.update(
            {
                "mac": raw.get("mac"),
                "name": raw.get("name", raw.get("model", "Unknown")),
                "model": raw.get("model"),
                "type": raw.get("type"),
                "ip": raw.get("ip"),
                **({"lan_ip": raw["lan_ip"]} if raw.get("lan_ip") else {}),
                "status": state_map.get(state, f"unknown ({state})"),
                "uptime": str(timedelta(seconds=raw.get("uptime", 0))) if raw.get("uptime") else None,
                "firmware": raw.get("version"),
                "adopted": raw.get("adopted", False),
            }
        )
    if (include_all or "ports" in sections) and "port_table" in raw:
        lldp_by_port = {
            entry["local_port_idx"]: {
                "mac": entry.get("chassis_id"),
                "name": entry.get("chassis_name"),
                "port": entry.get("port_id"),
            }
            for entry in raw.get("lldp_table", [])
            if entry.get("local_port_idx") is not None
        }
        data["port_summary"] = [
            {
                "port_idx": port.get("port_idx"),
                "name": port.get("name"),
                "up": port.get("up"),
                "speed": port.get("speed"),
                "poe_enable": port.get("poe_enable"),
                "poe_power": port.get("poe_power"),
                "last_seen_mac": port.get("last_connection", {}).get("mac"),
                "lldp_neighbor": lldp_by_port.get(port.get("port_idx")),
            }
            for port in raw["port_table"]
        ]
        data["port_count"] = len(raw["port_table"])
    if (include_all or "radios" in sections) and "radio_table" in raw:
        data["radio_summary"] = [
            {
                "radio": radio.get("radio"),
                "channel": normalize_radio_channel(radio.get("channel")),
                **_radio_power_summary(raw, radio),
            }
            for radio in raw["radio_table"]
        ]
        data["radio_count"] = len(raw["radio_table"])
        if "vap_table" in raw:
            data["vap_count"] = len(raw["vap_table"])
    if (include_all or "stats" in sections) and "system-stats" in raw:
        data["system_stats"] = raw["system-stats"]
    if (include_all or "uplink" in sections) and "uplink" in raw:
        uplink = raw["uplink"]
        data["uplink"] = {
            "type": uplink.get("type"),
            "uplink_mac": uplink.get("uplink_mac"),
            "uplink_device_name": uplink.get("uplink_device_name"),
            "uplink_remote_port": uplink.get("uplink_remote_port"),
            "speed": uplink.get("speed"),
            "ip": uplink.get("ip"),
        }
    if (include_all or "lldp" in sections) and "lldp_table" in raw:
        data["lldp_table"] = raw["lldp_table"]
    response: dict[str, Any] = {
        "success": True,
        "site": site,
        "include": include,
        "summary_mode": True,
        "device": data,
    }
    if unknown_sections:
        response["unknown_sections"] = unknown_sections
    return response


def shape_network_list(
    networks: list[dict[str, Any]],
    *,
    site: str,
    search: str | None = None,
    purpose: str | None = None,
    limit: int = 25,
    fields: str | None = None,
) -> dict[str, Any]:
    """Apply network filters and field projection."""
    filtered = list(networks)
    if purpose and purpose.strip():
        filtered = [network for network in filtered if network.get("purpose") == purpose.strip().lower()]
    if search and search.strip():
        search_lower = search.strip().lower()
        filtered = [
            network
            for network in filtered
            if search_lower in (network.get("name") or "").lower() or search_lower == str(network.get("vlan") or "")
        ]
    total_count = len(filtered)
    filtered = filtered[:limit]
    known_fields = {
        "source_api",
        "integration_id",
        "_id",
        "name",
        "enabled",
        "purpose",
        "ip_subnet",
        "vlan_enabled",
        "vlan",
        "dhcpd_enabled",
        "dhcpd_start",
        "dhcpd_stop",
    }
    requested_fields: set[str] | None = None
    unknown_fields: list[str] = []
    if fields and fields.strip():
        requested_fields = {field.strip() for field in fields.split(",")}
        unknown_fields = sorted(requested_fields - known_fields)
    formatted = []
    for network in filtered:
        shaped = network_from_controller(network)
        full_data = {
            "_id": shaped.id,
            "name": shaped.name,
            "enabled": shaped.enabled,
            "purpose": shaped.purpose,
            "ip_subnet": shaped.ip_subnet,
            "vlan_enabled": shaped.vlan_enabled,
            "vlan": shaped.vlan,
            "dhcpd_enabled": shaped.dhcpd_enabled,
            "dhcpd_start": shaped.dhcpd_start,
            "dhcpd_stop": shaped.dhcpd_stop,
        }
        if network.get("source_api") == "integration":
            full_data.update(source_api="integration", integration_id=network["integration_id"])
        formatted.append(
            {key: value for key, value in full_data.items() if key in requested_fields}
            if requested_fields
            else full_data
        )
    response: dict[str, Any] = {
        "success": True,
        "site": site,
        "search": search,
        "purpose_filter": purpose,
        "fields": fields,
        "total_count": total_count,
        "returned_count": len(formatted),
        "count": len(formatted),
        "limit": limit,
        "networks": formatted,
    }
    if unknown_fields:
        response["unknown_fields"] = unknown_fields
    return _with_inventory_source(response, networks)


def shape_network_details(
    network: dict[str, Any] | None,
    *,
    site: str,
    network_id: str,
    include: str = "basic",
    summary: bool = False,
) -> dict[str, Any]:
    """Shape full or section-selected network details."""
    if not network:
        return {"success": False, "error": f"Network with ID '{network_id}' not found."}
    if not summary:
        return {
            "success": True,
            "site": site,
            "network_id": network_id,
            "include": "all",
            "summary_mode": False,
            "details": json.loads(json.dumps(network, default=str)),
        }
    known_sections = {"basic", "dhcp", "ipv6", "vpn", "wan", "all"}
    sections = {section.strip().lower() for section in include.split(",")}
    unknown_sections = sorted(sections - known_sections)
    include_all = "all" in sections
    data: dict[str, Any] = {}
    if include_all or "basic" in sections:
        data.update(
            {
                "_id": network.get("_id"),
                "name": network.get("name"),
                "enabled": network.get("enabled"),
                "purpose": network.get("purpose"),
                "ip_subnet": network.get("ip_subnet"),
                "vlan_enabled": network.get("vlan_enabled"),
                "vlan": network.get("vlan"),
                "domain_name": network.get("domain_name"),
                "is_nat": network.get("is_nat"),
                "network_isolation_enabled": network.get("network_isolation_enabled"),
            }
        )
    if include_all or "dhcp" in sections:
        for key in (
            "dhcpd_enabled",
            "dhcpd_start",
            "dhcpd_stop",
            "dhcpd_leasetime",
            "dhcpd_dns_enabled",
            "dhcpd_dns_1",
            "dhcpd_dns_2",
            "dhcpd_dns_3",
            "dhcpd_dns_4",
            "dhcpd_gateway_enabled",
            "dhcpd_unifi_controller",
        ):
            data[key] = network.get(key)
    if include_all or "ipv6" in sections:
        for key in (
            "ipv6_interface_type",
            "ipv6_subnet",
            "ipv6_aliases",
            "ipv6_pd_interface",
            "ipv6_pd_prefixid",
            "ipv6_pd_auto_prefixid_enabled",
            "ipv6_pd_start",
            "ipv6_pd_stop",
            "ipv6_ra_enabled",
            "ipv6_ra_priority",
            "ipv6_ra_preferred_lifetime",
            "ipv6_client_address_assignment",
            "dhcpdv6_enabled",
            "dhcpdv6_allow_slaac",
            "dhcpdv6_dns_auto",
            "dhcpdv6_dns_1",
            "dhcpdv6_dns_2",
            "dhcpdv6_dns_3",
            "dhcpdv6_dns_4",
            "dhcpdv6_leasetime",
            "dhcpdv6_start",
            "dhcpdv6_stop",
        ):
            data[key] = network.get(key)
    if include_all or "vpn" in sections:
        for key in ("vpn_type", "remote_site_id", "remote_site_subnets"):
            data[key] = network.get(key)
    if include_all or "wan" in sections:
        for key in (
            "wan_networkgroup",
            "wan_type",
            "wan_dns_preference",
            "wan_dns1",
            "wan_dns2",
            "wan_load_balance_type",
            "wan_load_balance_weight",
            "wan_failover_priority",
            "wan_smartq_enabled",
            "wan_vlan_enabled",
            "igmp_proxy_upstream",
            "igmp_proxy_for",
            "mac_override_enabled",
            "wan_ip_aliases",
            "ipv6_enabled",
            "wan_type_v6",
            "ipv6_setting_preference",
            "ipv6_wan_delegation_type",
            "wan_dhcpv6_pd_size",
            "wan_dhcpv6_pd_size_auto",
            "wan_ipv6_dns_preference",
            "wan_ipv6_dns1",
            "wan_ipv6_dns2",
        ):
            data[key] = network.get(key)
    response: dict[str, Any] = {
        "success": True,
        "site": site,
        "network_id": network_id,
        "include": include,
        "summary_mode": True,
        "details": data,
    }
    if unknown_sections:
        response["unknown_sections"] = unknown_sections
    return response


def _wlan_security_details(wlan: dict[str, Any]) -> dict[str, Any]:
    """The fields that tell WPA2, WPA2/WPA3 and WPA3 apart, and the bands an SSID is on.

    ``security`` is ``wpapsk`` for all three personal modes. Only fields the
    controller reported are returned, so an unknown value is never shown as false.
    """
    fields = ("wpa_mode", "wpa3_support", "wpa3_transition", "wlan_bands")
    return {field: wlan[field] for field in fields if wlan.get(field) is not None}


def shape_wlan_list(
    wlans: list[Any],
    *,
    site: str,
    search: str | None = None,
    enabled_only: bool = False,
    limit: int = 25,
) -> dict[str, Any]:
    """Apply WLAN filters and public list projection."""
    raw = [_raw(wlan) for wlan in wlans]
    if enabled_only:
        raw = [wlan for wlan in raw if wlan.get("enabled", False)]
    if search and search.strip():
        search_lower = search.strip().lower()
        raw = [wlan for wlan in raw if search_lower in (wlan.get("name") or "").lower()]
    total_count = len(raw)
    raw = raw[:limit]
    formatted = [
        {
            "id": wlan.get("_id"),
            "name": wlan.get("name"),
            "enabled": wlan.get("enabled"),
            "security": wlan.get("security"),
            **_wlan_security_details(wlan),
            "network_id": wlan.get("networkconf_id"),
            "usergroup_id": wlan.get("usergroup_id"),
            **(
                {"source_api": "integration", "integration_id": wlan["integration_id"]}
                if wlan.get("source_api") == "integration"
                else {}
            ),
        }
        for wlan in raw
    ]
    return _with_inventory_source(
        {
            "success": True,
            "site": site,
            "search": search,
            "enabled_only": enabled_only,
            "total_count": total_count,
            "returned_count": len(formatted),
            "count": len(formatted),
            "limit": limit,
            "wlans": formatted,
        },
        wlans,
    )


# selector -> ((activating enum key, value), ...); a selector under any other value is
# not shown. The selectors are the write side's SELECTOR_ACTIVATION, which retires them
# when an update moves their activator, but a stale one survives on any policy last
# written elsewhere — and showing `ips` beside `matching_target: ANY` reports a
# zone-wide rule as if it were address-scoped, which is the reading this summary must
# never produce. The inversion flags are gated here for display only.
_SELECTOR_ACTIVATION: dict[str, tuple[tuple[str, str], ...]] = {
    **SELECTOR_ACTIVATION,
    "match_opposite_ips": (("matching_target", "IP"),),
    "match_opposite_networks": (("matching_target", "NETWORK"),),
    "match_opposite_ports": (("port_matching_type", "SPECIFIC"),),
}


def _selector_is_active(endpoint: dict[str, Any], activators: tuple[tuple[str, str], ...]) -> bool:
    """Whether a stored selector is one the controller acts on, for display purposes."""
    for position, (key, activating) in enumerate(activators):
        value = endpoint.get(key)
        if value is None and position:
            # A refining enum (matching_target_type under IP) that is not stored does
            # not say which address form is in force, so both stay shown.
            continue
        if value is not None and not activator_is_known(key, value):
            # A target this project has not seen (App, Web, Region, ...). The controller
            # may well be enforcing the selector, and reporting a narrow rule as broad is
            # the worse error on the surface the firewall auditor reads.
            return True
        if not _activator_matches(value, activating):
            return False
    return True


_FIREWALL_TARGETING_KEYS = (
    "matching_target_type",
    "ips",
    "ip_group_id",
    "network_ids",
    "client_macs",
    "port",
    "port_group_id",
    "match_opposite_ips",
    "match_opposite_networks",
    "match_opposite_ports",
)


def shape_firewall_policy_list(
    policies: list[Any],
    *,
    site: str,
    search: str | None = None,
    action: str | None = None,
    enabled_only: bool = False,
    limit: int = 50,
    summary: bool = True,
    include_predefined: bool = True,
) -> dict[str, Any]:
    """Apply firewall policy filters and curated/full projection.

    Pass every policy the controller returned and leave predefined ones out with
    ``include_predefined=False``: only then can the note tell a zone-based site
    without user-defined policies from one that returned no policies at all.
    """
    raw = [_raw(policy) for policy in policies]
    controller_policy_count = len(raw)
    if not include_predefined:
        raw = [policy for policy in raw if not policy.get("predefined", False)]
    listed_policy_count = len(raw)
    if enabled_only:
        raw = [policy for policy in raw if policy.get("enabled", False)]
    if action and action.strip():
        raw = [policy for policy in raw if policy.get("action") == action.strip().upper()]
    if search and search.strip():
        search_lower = search.strip().lower()
        raw = [policy for policy in raw if search_lower in (policy.get("name") or "").lower()]
    total_count = len(raw)
    raw = raw[:limit]
    formatted = []
    for policy in raw:
        shaped = firewall_policy_from_controller(policy)
        if not summary:
            formatted.append(shaped.model_dump(exclude_none=True))
            continue
        entry = {
            "id": shaped.id,
            "name": shaped.name,
            "enabled": shaped.enabled,
            "action": shaped.action,
            "rule_index": shaped.index,
            "description": policy.get("description", policy.get("desc", "")),
        }
        if shaped.protocol:
            entry["protocol"] = shaped.protocol
        for direction in ("source", "destination"):
            endpoint = getattr(shaped, direction)
            if endpoint and isinstance(endpoint, dict):
                targeting = {"zone_id": endpoint.get("zone_id"), "matching_target": endpoint.get("matching_target")}
                port_matching_type = endpoint.get("port_matching_type")
                if port_matching_type and port_matching_type != "ANY":
                    targeting["port_matching_type"] = port_matching_type
                # Selectors and inversion flags, in display order; only set (truthy) values are shown,
                # and a port selector only under the port_matching_type that activates it.
                for key in _FIREWALL_TARGETING_KEYS:
                    activator = _SELECTOR_ACTIVATION.get(key)
                    if key == "match_opposite_ports" and _activator_matches(port_matching_type, "OBJECT"):
                        # Inversion also applies to a stored port-group match.
                        activator = None
                    if activator and not _selector_is_active(endpoint, activator):
                        continue
                    if endpoint.get(key):
                        targeting[key] = endpoint[key]
                entry[direction] = targeting
        formatted.append(entry)
    response = {
        "success": True,
        "site": site,
        "search": search,
        "action_filter": action,
        "enabled_only": enabled_only,
        "total_count": total_count,
        "returned_count": len(formatted),
        "count": len(formatted),
        "limit": limit,
        "policies": formatted,
    }
    if controller_policy_count == 0:
        response["note"] = LEGACY_ENGINE_HINT
    elif listed_policy_count == 0:
        response["note"] = (
            f"No user-defined firewall policies. Predefined policies left out: {controller_policy_count}. "
            "Set include_predefined=true to list them."
        )
    return response


def _rogue_ap_summary(ap: dict[str, Any]) -> dict[str, Any]:
    return {
        "bssid": ap.get("bssid"),
        "ssid": ap.get("essid"),
        "channel": ap.get("channel"),
        "signal": ap.get("signal"),
        "rssi": ap.get("rssi"),
        "band": ap.get("band"),
        "bandwidth": ap.get("bw"),
        "security": ap.get("security"),
        "ap_mac": ap.get("ap_mac"),
        "ap_name": ap.get("ap_name"),
        "last_seen": ap.get("last_seen"),
        "is_rogue": ap.get("is_rogue"),
    }


def shape_rogue_ap_list(
    rogue_aps: list[dict[str, Any]],
    *,
    site: str,
    within_hours: int = 24,
    channel: int | None = None,
    min_signal: int | None = None,
    limit: int = 100,
    offset: int = 0,
    summary: bool = True,
) -> dict[str, Any]:
    """Apply rogue-AP filters, pagination, and compact/raw projection."""
    filtered = list(rogue_aps)
    if channel is not None:
        filtered = [ap for ap in filtered if ap.get("channel") == channel]
    if min_signal is not None:
        filtered = [ap for ap in filtered if ap.get("signal", -100) >= min_signal]
    total_count = len(filtered)
    page = filtered[offset : offset + limit]
    formatted = [_rogue_ap_summary(ap) for ap in page] if summary else page
    next_offset = offset + len(page) if offset + len(page) < total_count else None
    return {
        "success": True,
        "site": site,
        "within_hours": within_hours,
        "filters": {"channel": channel, "min_signal": min_signal},
        "summary_mode": summary,
        "total_count": total_count,
        "returned_count": len(formatted),
        "count": len(formatted),
        "limit": limit,
        "offset": offset,
        "next_offset": next_offset,
        "has_more": next_offset is not None,
        "rogue_aps": formatted,
    }


def shape_system_log(
    records: list[dict[str, Any]],
    *,
    source_view: Literal["events", "alarms"],
    include_affected_devices: bool = False,
    compact_events: bool = True,
) -> list[dict[str, Any]]:
    """Project each view independently. An event and an alarm can share an ID and timestamp."""
    rows = []
    for raw in records:
        if source_view == "alarms":
            row = alarm_from_controller(raw).model_dump()
            # Keep the original alarm keys even when null, but omit absent actor fields.
            for field in ("mac", "ip", "severity"):
                if row[field] is None:
                    del row[field]
        else:
            row = threat_event_log_from_controller(raw).model_dump(exclude_none=compact_events)
            # The typed API keeps null event fields except for severity.
            if row.get("severity") is None:
                row.pop("severity", None)
        row["source_view"] = source_view
        group = affected_devices_from_controller(raw, include_devices=include_affected_devices)
        if group is not None:
            row.update(group.model_dump(exclude_none=True))
        rows.append(row)
    return rows


def shape_alerts(
    alerts: list[dict[str, Any]],
    *,
    site: str,
    limit: int = 10,
    include_archived: bool = False,
) -> dict[str, Any]:
    """Apply the public alert limit and response envelope."""
    return {
        "success": True,
        "site": site,
        "limit": limit,
        "include_archived": include_archived,
        "alerts": alerts[:limit],
    }


def shape_dashboard(
    dashboard: list[dict[str, Any]],
    *,
    site: str,
    summary: bool = True,
    history_seconds: int = 86400,
) -> dict[str, Any]:
    """Apply dashboard time-series compression and response metadata."""
    omitted = (
        sorted({key for entry in dashboard for key in _DASHBOARD_TIMESERIES_SECTIONS if key in entry})
        if summary
        else []
    )
    formatted = (
        [
            {key: value for key, value in entry.items() if key not in _DASHBOARD_TIMESERIES_SECTIONS}
            for entry in dashboard
        ]
        if summary
        else dashboard
    )
    return {
        "success": True,
        "site": site,
        "summary_mode": summary,
        "history_seconds": history_seconds,
        "omitted_sections": omitted,
        "dashboard": formatted,
    }


VOUCHER_ALLOWED_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "code",
        "status",
        "duration",
        "qos_overwrite",
        "created_at",
        "used_at",
        "quota",
        "used",
        "note",
        "up_limit_kbps",
        "down_limit_kbps",
        "data_limit_mb",
    }
)


def _matches_voucher_search(v: dict[str, Any], search_lower: str) -> bool:
    """Match search query against voucher code and note, including UI hyphenated codes."""
    code = (v.get("code") or "").lower()
    note = (v.get("note") or "").lower()
    if search_lower in code or search_lower in note:
        return True
    if "-" in search_lower:
        search_digits = search_lower.replace("-", "")
        if search_digits.isdigit() and search_digits in code.replace("-", ""):
            return True
    return False


def shape_voucher_list(
    vouchers: list[Any],
    *,
    site: str,
    search: str | None = None,
    limit: int | None = None,
    offset: int = 0,
    fields: str | None = None,
) -> dict[str, Any]:
    """Apply voucher filtering, deterministic paging, and strict field projection.

    Deterministic pagination for shaped requests sorts by created_at descending with
    id descending tie-break. Unshaped calls preserve controller return order for
    backward compatibility. Search matches case-insensitively over note and code,
    including UI hyphenated digit codes.
    """
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 1000:
            return {
                "success": False,
                "error": f"Invalid limit: {limit}. Must be an integer between 1 and 1000.",
            }

    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        return {
            "success": False,
            "error": f"Invalid offset: {offset}. Must be a non-negative integer.",
        }

    requested_fields: set[str] | None = None
    if fields is not None:
        if not isinstance(fields, str):
            return {
                "success": False,
                "error": f"Invalid fields parameter type: {type(fields).__name__}. Expected comma-separated string.",
            }
        field_items = [f.strip() for f in fields.split(",") if f.strip()]
        if field_items:
            unknown_fields = set(field_items) - VOUCHER_ALLOWED_FIELDS
            if unknown_fields:
                return {
                    "success": False,
                    "error": (
                        f"Unknown projection fields: {sorted(unknown_fields)}. "
                        f"Allowed fields: {sorted(VOUCHER_ALLOWED_FIELDS)}"
                    ),
                }
            requested_fields = set(field_items)

    formatted_vouchers = []
    for v in vouchers:
        shaped = voucher_from_controller(v)
        formatted = shaped.model_dump(exclude_none=True)
        raw = _raw(v)
        if raw.get("quota") is not None:
            formatted["quota"] = raw.get("quota", 1)
        if raw.get("used") is not None:
            formatted["used"] = raw.get("used", 0)
        if raw.get("note"):
            formatted["note"] = raw.get("note")
        if raw.get("qos_rate_max_up"):
            formatted["up_limit_kbps"] = raw.get("qos_rate_max_up")
        if raw.get("qos_rate_max_down"):
            formatted["down_limit_kbps"] = raw.get("qos_rate_max_down")
        if raw.get("qos_usage_quota"):
            formatted["data_limit_mb"] = raw.get("qos_usage_quota")
        formatted_vouchers.append(formatted)

    shaping_requested = (
        limit is not None
        or (isinstance(offset, int) and offset > 0)
        or bool(search and search.strip())
        or bool(requested_fields)
    )

    if search and search.strip():
        search_lower = search.strip().lower()
        formatted_vouchers = [v for v in formatted_vouchers if _matches_voucher_search(v, search_lower)]

    if shaping_requested:
        formatted_vouchers.sort(
            key=lambda v: (v.get("created_at") or 0, v.get("id") or ""),
            reverse=True,
        )

    total_count = len(formatted_vouchers)

    if offset >= total_count:
        paged_vouchers = []
    elif limit is not None:
        paged_vouchers = formatted_vouchers[offset : offset + limit]
    else:
        paged_vouchers = formatted_vouchers[offset:]

    if requested_fields is not None:
        paged_vouchers = [{k: v for k, v in voucher.items() if k in requested_fields} for voucher in paged_vouchers]

    if shaping_requested:
        return {
            "success": True,
            "site": site,
            "count": len(paged_vouchers),
            "total_count": total_count,
            "limit": limit,
            "offset": offset,
            "vouchers": paged_vouchers,
        }
    return {
        "success": True,
        "site": site,
        "count": len(paged_vouchers),
        "vouchers": paged_vouchers,
    }
