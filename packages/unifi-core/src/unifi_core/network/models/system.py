"""Shared field models for Network system settings.

Mirrors the Strawberry types in
``unifi_api.graphql.types.network.system``:

Scope-A classes (CRUD):
- ``SnmpSettings``        — get_snmp_settings + update_snmp_settings
- ``AutoBackupSettings``  — get_autobackup_settings + update_autobackup_settings

Scope-B classes (read-only):
- ``SystemInfo``     — get_system_info
- ``NetworkHealth``  — get_network_health
- ``Alarm``          — list_alarms
- ``Backup``         — list_backups
- ``SiteSettings``   — get_site_settings
- ``EventTypes``     — get_event_types
- ``TopClient``      — get_top_clients
- ``SpeedtestResult`` — get_speedtest_results

Factory helpers:
- ``snmp_from_controller``         — normalise raw → SnmpSettings
- ``autobackup_from_controller``   — normalise raw → AutoBackupSettings
- ``snmp_to_controller_update``    — filter partial dict to SNMP mutable keys
- ``autobackup_to_controller_update`` — filter partial dict to autobackup mutable keys
- ``system_info_from_controller``  — normalise raw → SystemInfo
- ``network_health_from_controller`` — normalise raw → NetworkHealth
- ``alarm_from_controller``        — normalise raw → Alarm
- ``backup_from_controller``       — normalise raw → Backup
- ``site_settings_from_controller`` — normalise raw → SiteSettings
- ``event_types_from_controller``  — normalise raw → EventTypes
- ``top_client_from_controller``   — normalise raw → TopClient
- ``speedtest_result_from_controller`` — normalise raw → SpeedtestResult

Per-class MUTABLE_FIELDS constants drive the cross-layer symmetry test.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from unifi_core.core_model import CoreModel

# ---------------------------------------------------------------------------
# SnmpSettings
# ---------------------------------------------------------------------------


class SnmpSettings(CoreModel):
    """Canonical SNMP settings model."""

    # --- mutable ---
    enabled: Optional[bool] = Field(
        default=None,
        description="Enable or disable SNMP on the site",
    )
    community: Optional[str] = Field(
        default=None,
        description="SNMP community string (e.g., 'public')",
    )
    enabled_v3: Optional[bool] = Field(
        default=None,
        description="Enable or disable SNMPv3 on the site (controller key enabledV3); independent of 'enabled'",
    )
    username: Optional[str] = Field(
        default=None,
        description="SNMPv3 user name",
    )
    x_password: Optional[str] = Field(
        default=None,
        description="SNMPv3 password (secret; redacted at egress)",
    )

    # --- read-only context ---
    port: Optional[int] = Field(
        default=None,
        description="SNMP listen port (read-only; set by controller)",
        json_schema_extra={"mutable": False},
    )
    version: Optional[str] = Field(
        default=None,
        description="SNMP version (read-only; set by controller)",
        json_schema_extra={"mutable": False},
    )


# ---------------------------------------------------------------------------
# AutoBackupSettings
# ---------------------------------------------------------------------------


class AutoBackupSettings(CoreModel):
    """Canonical auto-backup schedule and retention settings model.

    Field names match the controller's autobackup section keys
    (``autobackup_enabled``, ``autobackup_cron_expr``, etc.) so the
    pydantic model maps directly to the update payload without translation.
    """

    # --- mutable ---
    autobackup_enabled: Optional[bool] = Field(
        default=None,
        description="Enable or disable automatic backups",
    )
    autobackup_cron_expr: Optional[str] = Field(
        default=None,
        description="Cron expression for backup schedule (e.g., '30 2 * * *')",
    )
    autobackup_days: Optional[int] = Field(
        default=None,
        description="Backup retention in days (0 = use max_files instead)",
    )
    autobackup_max_files: Optional[int] = Field(
        default=None,
        description="Maximum number of backup files to keep",
    )
    autobackup_timezone: Optional[str] = Field(
        default=None,
        description="Timezone for backup schedule (e.g., 'America/Denver')",
    )
    autobackup_cloud_enabled: Optional[bool] = Field(
        default=None,
        description="Enable cloud backup storage",
    )


# ---------------------------------------------------------------------------
# MgmtSettings
# ---------------------------------------------------------------------------


class MgmtSettings(CoreModel):
    """Read-only posture view of the ``mgmt`` site setting: the device-SSH management plane.

    There is no writer for this record. Field names match the controller's
    keys where the value is passed through (verified on Network 10.6.102).
    The model is the allowlist: the four credentials the record carries
    (``x_ssh_password`` in clear text, ``x_ssh_sha512passwd``, ``x_mgmt_key``,
    ``x_api_token``) are not modelled at all and are reported only by the
    ``*_set`` presence flags, so no redaction policy can hand out the device
    root password, its hash or the adoption key. The authorised-key list is
    reported by presence and count only; the key objects never leave the
    converter.
    """

    x_ssh_enabled: Optional[bool] = Field(default=None, description="Whether SSH is enabled on adopted devices")
    x_ssh_username: Optional[str] = Field(default=None, description="Device SSH user name")
    x_ssh_auth_password_enabled: Optional[bool] = Field(
        default=None, description="Whether password authentication is allowed for device SSH"
    )
    x_ssh_bind_wildcard: Optional[bool] = Field(default=None, description="Whether device SSH binds all interfaces")
    ssh_keys_present: Optional[bool] = Field(
        default=None,
        description="Whether any authorised public keys are configured for device SSH (the keys are never returned)",
    )
    ssh_keys_count: Optional[int] = Field(
        default=None, description="Number of authorised public keys configured for device SSH"
    )
    ssh_password_set: Optional[bool] = Field(
        default=None, description="Whether a device SSH password is stored (the password is never returned)"
    )
    ssh_password_hash_set: Optional[bool] = Field(
        default=None, description="Whether a device SSH password hash is stored (the hash is never returned)"
    )
    mgmt_key_set: Optional[bool] = Field(
        default=None, description="Whether a management key is stored (the key is never returned)"
    )
    api_token_set: Optional[bool] = Field(
        default=None, description="Whether a management API token is stored (the token is never returned)"
    )
    debug_tools_enabled: Optional[bool] = Field(default=None, description="Whether device debug tools are enabled")
    auto_upgrade: Optional[bool] = Field(default=None, description="Whether device firmware is upgraded automatically")
    auto_upgrade_hour: Optional[int] = Field(default=None, description="Hour of day (0-23) for automatic upgrades")
    advanced_feature_enabled: Optional[bool] = Field(default=None, description="Advanced features enabled on the site")
    unifi_idp_enabled: Optional[bool] = Field(default=None, description="UniFi Identity integration enabled")
    wifiman_enabled: Optional[bool] = Field(default=None, description="WiFiman integration enabled")


# ---------------------------------------------------------------------------
# Field sets
# ---------------------------------------------------------------------------

SNMPSETTINGS_MUTABLE_FIELDS: frozenset[str] = frozenset(
    name for name, field in SnmpSettings.model_fields.items() if (field.json_schema_extra or {}).get("mutable", True)
)

SNMPSETTINGS_READ_ONLY_FIELDS: frozenset[str] = frozenset(
    name
    for name, field in SnmpSettings.model_fields.items()
    if (field.json_schema_extra or {}).get("mutable", True) is False
)

# MgmtSettings is a read-only posture view: no field is mutable.
MGMTSETTINGS_MUTABLE_FIELDS: frozenset[str] = frozenset()
MGMTSETTINGS_READ_ONLY_FIELDS: frozenset[str] = frozenset(MgmtSettings.model_fields)

AUTOBACKUPSETTINGS_MUTABLE_FIELDS: frozenset[str] = frozenset(
    name
    for name, field in AutoBackupSettings.model_fields.items()
    if (field.json_schema_extra or {}).get("mutable", True)
)

AUTOBACKUPSETTINGS_READ_ONLY_FIELDS: frozenset[str] = frozenset(
    name
    for name, field in AutoBackupSettings.model_fields.items()
    if (field.json_schema_extra or {}).get("mutable", True) is False
)

# Module-level alias
MUTABLE_FIELDS = SNMPSETTINGS_MUTABLE_FIELDS


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get(obj: Any, *keys: str, default: Any = None) -> Any:
    if isinstance(obj, list):
        obj = obj[0] if obj else {}
    if not isinstance(obj, dict):
        return default
    for k in keys:
        v = obj.get(k)
        if v is not None:
            return v
    return default


def _as_bool(value: Any) -> Optional[bool]:
    """Coerce a controller flag to bool: bool, 0/1, or "true"/"false"; else ``None`` (absent)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    return None


# ---------------------------------------------------------------------------
# Public factory helpers — SnmpSettings
# ---------------------------------------------------------------------------


def snmp_from_controller(raw: Any) -> SnmpSettings:
    """Build a SnmpSettings from a controller API response.

    The controller returns SNMP settings as a list; this unwraps the first element.

    The community string is carried verbatim — redaction is a response-boundary
    concern applied by the serving surface, not the domain model.
    """
    if isinstance(raw, list):
        raw = raw[0] if raw else {}
    return SnmpSettings(
        enabled=_get(raw, "enabled"),
        community=_get(raw, "community"),
        enabled_v3=_get(raw, "enabledV3", "enabled_v3"),
        username=_get(raw, "username"),
        x_password=_get(raw, "x_password"),
        port=_get(raw, "port"),
        version=_get(raw, "version"),
    )


# Model field -> controller key, where the spellings differ (reverse of wlans._CONTROLLER_ALIASES).
_SNMP_CONTROLLER_ALIASES = {"enabled_v3": "enabledV3"}


def snmp_to_controller_update(fields: Dict[str, Any]) -> Dict[str, Any]:
    """Filter a partial dict to only SNMP mutable keys, in the controller's spelling.

    Read-only fields and unrecognised keys are dropped.
    ``None`` values are dropped; boolean ``False`` is preserved.
    """
    return {
        _SNMP_CONTROLLER_ALIASES.get(k, k): v
        for k, v in fields.items()
        if k in SNMPSETTINGS_MUTABLE_FIELDS and v is not None
    }


# ---------------------------------------------------------------------------
# Public factory helpers — MgmtSettings
# ---------------------------------------------------------------------------

# Presence flag -> the controller key it summarises. These keys are read for
# their truthiness only and never copied into the model.
_MGMT_STORED_SECRETS = {
    "ssh_password_set": "x_ssh_password",
    "ssh_password_hash_set": "x_ssh_sha512passwd",
    "mgmt_key_set": "x_mgmt_key",
    "api_token_set": "x_api_token",
}


def mgmt_from_controller(raw: Any) -> MgmtSettings:
    """Build a MgmtSettings from a ``mgmt`` settings record (list or dict).

    The model is the allowlist: only its fields leave here. Stored credentials
    are reduced to presence booleans and the authorised-key list to a
    presence flag plus a count.
    """
    if isinstance(raw, list):
        raw = raw[0] if raw else None
    if not isinstance(raw, dict):
        return MgmtSettings()
    values: Dict[str, Any] = {name: raw.get(name) for name in MgmtSettings.model_fields}
    for flag, secret_key in _MGMT_STORED_SECRETS.items():
        values[flag] = bool(raw.get(secret_key))
    keys = raw.get("x_ssh_keys")
    if isinstance(keys, list):
        values["ssh_keys_present"] = len(keys) > 0
        values["ssh_keys_count"] = len(keys)
    else:
        values["ssh_keys_present"] = None
        values["ssh_keys_count"] = None
    return MgmtSettings(**values)


# ---------------------------------------------------------------------------
# Public factory helpers — AutoBackupSettings
# ---------------------------------------------------------------------------


def autobackup_from_controller(raw: Any) -> AutoBackupSettings:
    """Build an AutoBackupSettings from a controller API response dict."""
    if not isinstance(raw, dict):
        return AutoBackupSettings()
    return AutoBackupSettings(
        autobackup_enabled=raw.get("autobackup_enabled")
        if raw.get("autobackup_enabled") is not None
        else raw.get("enabled"),
        autobackup_cron_expr=raw.get("autobackup_cron_expr") or raw.get("cron"),
        autobackup_days=raw.get("autobackup_days"),
        autobackup_max_files=raw.get("autobackup_max_files") or raw.get("max_backups"),
        autobackup_timezone=raw.get("autobackup_timezone") or raw.get("timezone"),
        autobackup_cloud_enabled=raw.get("autobackup_cloud_enabled"),
    )


def autobackup_to_controller_update(fields: Dict[str, Any]) -> Dict[str, Any]:
    """Filter a partial dict to only autobackup mutable keys.

    Read-only fields and unrecognised keys are dropped.
    ``None`` values are dropped; boolean ``False`` is preserved.
    """
    return {k: v for k, v in fields.items() if k in AUTOBACKUPSETTINGS_MUTABLE_FIELDS and v is not None}


_RETENTION_KEYS = ("autobackup_days", "autobackup_max_files")
_SECONDS_PER_DAY = 86400


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _backup_epoch_seconds(raw: Dict[str, Any]) -> Optional[float]:
    """A backup's creation time in epoch seconds; the controller reports milliseconds."""
    stamp = raw.get("time", raw.get("created_at", raw.get("timestamp")))
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or stamp <= 0:
        return None
    return stamp / 1000 if stamp > 1e11 else float(stamp)


def autobackup_prune_refusal(
    current: Dict[str, Any],
    updates: Dict[str, Any],
    backups: List[Dict[str, Any]],
    now: float,
) -> Optional[str]:
    """Why a retention change would delete existing auto backups, or ``None``.

    The controller prunes auto backups (files named ``autobackup_*``) beyond
    its retention: ``autobackup_days`` when above zero, and
    ``autobackup_max_files``. Lowering either below what is held now deletes
    the oldest ones, the same loss as deleting a backup, so callers refuse it
    unless the destructive gate is open. Both limits are applied, which may
    refuse a change the controller would keep, never the other way round.

    Only a change that touches a retention field is checked. A backup whose age
    is unknown counts as pruned by a day limit, so missing data refuses.

    Args:
        current: The current settings (:meth:`get_autobackup_settings`).
        updates: The fields being written.
        backups: The controller's backup list.
        now: Current time, epoch seconds.
    """
    if not any(key in updates for key in _RETENTION_KEYS):
        return None
    autos = [b for b in backups if isinstance(b, dict) and str(b.get("filename") or "").startswith("autobackup")]
    if not autos:
        return None

    merged = {**current, **updates}
    days = _as_int(merged.get("autobackup_days")) or 0
    max_files = _as_int(merged.get("autobackup_max_files"))
    stamps = [_backup_epoch_seconds(b) for b in autos]
    pruned = set()

    if max_files is not None and len(autos) > max(max_files, 0):
        newest_first = sorted(range(len(autos)), key=lambda i: stamps[i] or 0.0, reverse=True)
        pruned.update(newest_first[max(max_files, 0) :])
    if days > 0:
        cutoff = now - days * _SECONDS_PER_DAY
        pruned.update(i for i, stamp in enumerate(stamps) if stamp is None or stamp < cutoff)

    if not pruned:
        return None
    return (
        f"This retention change would make the controller delete {len(pruned)} of its {len(autos)} existing auto "
        "backups. Deleting backups needs the destructive gate: set UNIFI_POLICY_NETWORK_SYSTEM_DESTRUCTIVE=true "
        "(or UNIFI_POLICY_NETWORK_DESTRUCTIVE=true), or keep a retention that holds the current backups."
    )


# ===========================================================================
# Scope-B read-only models
# ===========================================================================


# ---------------------------------------------------------------------------
# SystemInfo
# ---------------------------------------------------------------------------


class SystemInfo(CoreModel):
    """Controller system information (read-only)."""

    name: Optional[str] = Field(
        default=None,
        description="Controller name",
        json_schema_extra={"mutable": False},
    )
    version: Optional[str] = Field(
        default=None,
        description="Controller software version",
        json_schema_extra={"mutable": False},
    )
    hostname: Optional[str] = Field(
        default=None,
        description="Hostname of the controller",
        json_schema_extra={"mutable": False},
    )
    uptime: Optional[int] = Field(
        default=None,
        description="Controller uptime in seconds",
        json_schema_extra={"mutable": False},
    )
    num_devices: Optional[int] = Field(
        default=None,
        description="Number of managed devices",
        json_schema_extra={"mutable": False},
    )
    num_clients: Optional[int] = Field(
        default=None,
        description="Number of connected clients",
        json_schema_extra={"mutable": False},
    )
    update_available: Optional[bool] = Field(
        default=None,
        description="Whether a Network application update is available",
        json_schema_extra={"mutable": False},
    )
    cpu_percent: Optional[float] = Field(
        default=None,
        description="Console CPU usage percent; null unless the console is itself a managed device",
        json_schema_extra={"mutable": False},
    )
    memory_percent: Optional[float] = Field(
        default=None,
        description="Console memory usage percent; null unless the console is itself a managed device",
        json_schema_extra={"mutable": False},
    )


SYSTEMINFO_MUTABLE_FIELDS: frozenset[str] = frozenset()
SYSTEMINFO_READ_ONLY_FIELDS: frozenset[str] = frozenset(SystemInfo.model_fields.keys())


def system_info_from_controller(raw: Any) -> SystemInfo:
    """Build a SystemInfo from a controller API response dict."""
    if not isinstance(raw, dict):
        return SystemInfo()
    return SystemInfo(
        name=_get(raw, "name", "controller_name"),
        version=_get(raw, "version", "build"),
        hostname=_get(raw, "hostname", "host"),
        uptime=_get(raw, "uptime"),
        num_devices=_get(raw, "num_devices"),
        num_clients=_get(raw, "num_clients"),
        update_available=_get(raw, "update_available"),
        cpu_percent=_get(raw, "cpu_percent"),
        memory_percent=_get(raw, "memory_percent"),
    )


# ---------------------------------------------------------------------------
# NetworkHealth
# ---------------------------------------------------------------------------


class WanMonitor(CoreModel):
    """One WAN connectivity monitor from a wan subsystem's ``uptime_stats`` (read-only)."""

    id: Optional[str] = Field(default=None, description="Monitor identifier", json_schema_extra={"mutable": False})
    target: Optional[str] = Field(
        default=None, description="Host or address the monitor probes", json_schema_extra={"mutable": False}
    )
    type: Optional[str] = Field(
        default=None, description="Probe type (e.g., 'icmp', 'dns')", json_schema_extra={"mutable": False}
    )
    availability: Optional[float] = Field(
        default=None,
        description="Percentage of this monitor's probes that succeeded over the stats period",
        json_schema_extra={"mutable": False},
    )
    latency_average: Optional[float] = Field(
        default=None, description="Average probe latency in milliseconds", json_schema_extra={"mutable": False}
    )
    health: Optional[str] = Field(
        default=None,
        description="Monitor health, reported for alerting monitors (e.g., 'good')",
        json_schema_extra={"mutable": False},
    )


class WanUptimeStats(CoreModel):
    """Connectivity-monitor summary for one WAN interface (read-only)."""

    availability: Optional[float] = Field(
        default=None,
        description="Percentage of monitor probes that succeeded over time_period",
        json_schema_extra={"mutable": False},
    )
    latency_average: Optional[float] = Field(
        default=None, description="Average monitor latency in milliseconds", json_schema_extra={"mutable": False}
    )
    time_period: Optional[int] = Field(
        default=None, description="Seconds these stats cover", json_schema_extra={"mutable": False}
    )
    uptime: Optional[int] = Field(
        default=None, description="WAN uptime in seconds within time_period", json_schema_extra={"mutable": False}
    )
    monitors: Optional[List[WanMonitor]] = Field(
        default=None, description="Per-target connectivity monitors", json_schema_extra={"mutable": False}
    )
    alerting_monitors: Optional[List[WanMonitor]] = Field(
        default=None, description="Monitors that drive WAN health alerts", json_schema_extra={"mutable": False}
    )


class NetworkHealth(CoreModel):
    """A network-health subsystem entry (read-only)."""

    subsystem: Optional[str] = Field(
        default=None,
        description="Subsystem name (e.g., 'wan', 'lan', 'wlan')",
        json_schema_extra={"mutable": False},
    )
    status: Optional[str] = Field(
        default=None,
        description="Subsystem health status",
        json_schema_extra={"mutable": False},
    )
    num_user: Optional[int] = Field(
        default=None,
        description="Number of user clients on this subsystem",
        json_schema_extra={"mutable": False},
    )
    num_guest: Optional[int] = Field(
        default=None,
        description="Number of guest clients on this subsystem",
        json_schema_extra={"mutable": False},
    )
    num_iot: Optional[int] = Field(
        default=None,
        description="Number of IoT clients on this subsystem",
        json_schema_extra={"mutable": False},
    )
    rx_bytes: Optional[int] = Field(
        default=None,
        description="Cumulative bytes received on this subsystem, when the controller sends a counter",
        json_schema_extra={"mutable": False},
    )
    tx_bytes: Optional[int] = Field(
        default=None,
        description="Cumulative bytes transmitted on this subsystem, when the controller sends a counter",
        json_schema_extra={"mutable": False},
    )
    rx_bytes_per_sec: Optional[float] = Field(
        default=None,
        description="Current receive rate on this subsystem in bytes per second (not a total)",
        json_schema_extra={"mutable": False},
    )
    tx_bytes_per_sec: Optional[float] = Field(
        default=None,
        description="Current transmit rate on this subsystem in bytes per second (not a total)",
        json_schema_extra={"mutable": False},
    )
    num_gw: Optional[int] = Field(
        default=None,
        description="Gateways on this subsystem (wan)",
        json_schema_extra={"mutable": False},
    )
    num_sw: Optional[int] = Field(
        default=None,
        description="Switches on this subsystem (lan)",
        json_schema_extra={"mutable": False},
    )
    num_ap: Optional[int] = Field(
        default=None,
        description="Access points on this subsystem (wlan)",
        json_schema_extra={"mutable": False},
    )
    num_adopted: Optional[int] = Field(
        default=None,
        description="Adopted devices on this subsystem",
        json_schema_extra={"mutable": False},
    )
    num_disconnected: Optional[int] = Field(
        default=None,
        description="Adopted devices on this subsystem that are disconnected; nonzero explains a non-ok status",
        json_schema_extra={"mutable": False},
    )
    num_pending: Optional[int] = Field(
        default=None,
        description="Devices on this subsystem waiting for adoption",
        json_schema_extra={"mutable": False},
    )
    num_disabled: Optional[int] = Field(
        default=None,
        description="Disabled devices on this subsystem",
        json_schema_extra={"mutable": False},
    )
    wan_ip: Optional[str] = Field(
        default=None,
        description="The gateway's WAN IP address (wan)",
        json_schema_extra={"mutable": False},
    )
    gateways: Optional[List[str]] = Field(
        default=None,
        description="Upstream gateway addresses the WAN uses (wan)",
        json_schema_extra={"mutable": False},
    )
    isp_name: Optional[str] = Field(
        default=None,
        description="Internet provider name, when the controller identifies it (wan)",
        json_schema_extra={"mutable": False},
    )
    latency: Optional[float] = Field(
        default=None,
        description="Internet latency in milliseconds from the controller's monitor (www)",
        json_schema_extra={"mutable": False},
    )
    uptime: Optional[int] = Field(
        default=None,
        description="Seconds the internet connection has been up (www)",
        json_schema_extra={"mutable": False},
    )
    drops: Optional[int] = Field(
        default=None,
        description="Internet connection drops the controller counted (www)",
        json_schema_extra={"mutable": False},
    )
    xput_up: Optional[float] = Field(
        default=None,
        description="Upload throughput of the last speed test in Mbps (www)",
        json_schema_extra={"mutable": False},
    )
    xput_down: Optional[float] = Field(
        default=None,
        description="Download throughput of the last speed test in Mbps (www)",
        json_schema_extra={"mutable": False},
    )
    uptime_stats: Optional[Dict[str, WanUptimeStats]] = Field(
        default=None,
        description="Connectivity-monitor availability and latency keyed by WAN interface, e.g. 'WAN', 'WAN2' (wan)",
        json_schema_extra={"mutable": False},
    )
    site_to_site_enabled: Optional[bool] = Field(
        default=None,
        description="Whether site-to-site VPN is enabled; false explains absent site-to-site counters",
        json_schema_extra={"mutable": False},
    )
    site_to_site_num_active: Optional[int] = Field(
        default=None,
        description="Number of active site-to-site VPN tunnels reported by the controller",
        json_schema_extra={"mutable": False},
    )
    site_to_site_num_inactive: Optional[int] = Field(
        default=None,
        description="Number of inactive site-to-site VPN tunnels reported by the controller",
        json_schema_extra={"mutable": False},
    )
    site_to_site_rx_bytes: Optional[int] = Field(
        default=None,
        description="Received bytes on site-to-site VPN tunnels",
        json_schema_extra={"mutable": False},
    )
    site_to_site_tx_bytes: Optional[int] = Field(
        default=None,
        description="Transmitted bytes on site-to-site VPN tunnels",
        json_schema_extra={"mutable": False},
    )
    remote_user_enabled: Optional[bool] = Field(
        default=None,
        description="Whether remote-access VPN is enabled; false explains absent remote-user counters",
        json_schema_extra={"mutable": False},
    )
    remote_user_num_active: Optional[int] = Field(
        default=None,
        description="Number of active remote-access VPN users reported by the controller",
        json_schema_extra={"mutable": False},
    )
    remote_user_num_inactive: Optional[int] = Field(
        default=None,
        description="Number of inactive remote-access VPN users reported by the controller",
        json_schema_extra={"mutable": False},
    )
    remote_user_rx_bytes: Optional[int] = Field(
        default=None,
        description="Received bytes for remote-access VPN users",
        json_schema_extra={"mutable": False},
    )
    remote_user_tx_bytes: Optional[int] = Field(
        default=None,
        description="Transmitted bytes for remote-access VPN users",
        json_schema_extra={"mutable": False},
    )


NETWORKHEALTH_MUTABLE_FIELDS: frozenset[str] = frozenset()
NETWORKHEALTH_READ_ONLY_FIELDS: frozenset[str] = frozenset(NetworkHealth.model_fields.keys())


def network_health_from_controller(raw: Any) -> NetworkHealth:
    """Build a NetworkHealth from a single subsystem dict."""
    if not isinstance(raw, dict):
        return NetworkHealth()
    gateways = raw.get("gateways")
    return NetworkHealth(
        subsystem=_get(raw, "subsystem"),
        status=_get(raw, "status"),
        num_user=_get(raw, "num_user"),
        num_guest=_get(raw, "num_guest"),
        num_iot=_get(raw, "num_iot"),
        # The controller's rx_bytes-r/tx_bytes-r are rates; they never stand in
        # for the cumulative counters, which are often absent here.
        rx_bytes=_get(raw, "rx_bytes"),
        tx_bytes=_get(raw, "tx_bytes"),
        rx_bytes_per_sec=_get(raw, "rx_bytes-r"),
        tx_bytes_per_sec=_get(raw, "tx_bytes-r"),
        num_gw=_get(raw, "num_gw"),
        num_sw=_get(raw, "num_sw"),
        num_ap=_get(raw, "num_ap"),
        num_adopted=_get(raw, "num_adopted"),
        num_disconnected=_get(raw, "num_disconnected"),
        num_pending=_get(raw, "num_pending"),
        num_disabled=_get(raw, "num_disabled"),
        wan_ip=_get(raw, "wan_ip"),
        gateways=[g for g in gateways if isinstance(g, str)] if isinstance(gateways, list) else None,
        isp_name=_get(raw, "isp_name"),
        latency=_get(raw, "latency"),
        uptime=_get(raw, "uptime"),
        drops=_get(raw, "drops"),
        xput_up=_get(raw, "xput_up"),
        xput_down=_get(raw, "xput_down"),
        uptime_stats=_wan_uptime_stats(raw.get("uptime_stats")),
        site_to_site_enabled=_as_bool(raw.get("site_to_site_enabled")),
        site_to_site_num_active=_get(raw, "site_to_site_num_active"),
        site_to_site_num_inactive=_get(raw, "site_to_site_num_inactive"),
        site_to_site_rx_bytes=_get(raw, "site_to_site_rx_bytes"),
        site_to_site_tx_bytes=_get(raw, "site_to_site_tx_bytes"),
        remote_user_enabled=_as_bool(raw.get("remote_user_enabled")),
        remote_user_num_active=_get(raw, "remote_user_num_active"),
        remote_user_num_inactive=_get(raw, "remote_user_num_inactive"),
        remote_user_rx_bytes=_get(raw, "remote_user_rx_bytes"),
        remote_user_tx_bytes=_get(raw, "remote_user_tx_bytes"),
    )


def _wan_monitors(raw: Any) -> Optional[List[WanMonitor]]:
    if not isinstance(raw, list):
        return None
    return [
        WanMonitor(
            id=m.get("id"),
            target=m.get("target"),
            type=m.get("type"),
            availability=m.get("availability"),
            latency_average=m.get("latency_average"),
            health=m.get("health"),
        )
        for m in raw
        if isinstance(m, dict)
    ]


def _wan_uptime_stats(raw: Any) -> Optional[Dict[str, WanUptimeStats]]:
    if not isinstance(raw, dict):
        return None
    return {
        wan: WanUptimeStats(
            availability=stats.get("availability"),
            latency_average=stats.get("latency_average"),
            time_period=stats.get("time_period"),
            uptime=stats.get("uptime"),
            monitors=_wan_monitors(stats.get("monitors")),
            alerting_monitors=_wan_monitors(stats.get("alerting_monitors")),
        )
        for wan, stats in raw.items()
        if isinstance(stats, dict)
    }


# ---------------------------------------------------------------------------
# Alarm
# ---------------------------------------------------------------------------


class Alarm(CoreModel):
    """A controller alarm entry (read-only)."""

    id: Optional[str] = Field(
        default=None,
        description="Alarm identifier",
        json_schema_extra={"mutable": False},
    )
    key: Optional[str] = Field(
        default=None,
        description="Alarm key / event type",
        json_schema_extra={"mutable": False},
    )
    msg: Optional[str] = Field(
        default=None,
        description="Human-readable alarm message",
        json_schema_extra={"mutable": False},
    )
    archived: bool = Field(
        default=False,
        description="Whether the alarm has been archived",
        json_schema_extra={"mutable": False},
    )
    time: Optional[int] = Field(
        default=None,
        description="Unix timestamp of the alarm",
        json_schema_extra={"mutable": False},
    )


ALARM_MUTABLE_FIELDS: frozenset[str] = frozenset()
ALARM_READ_ONLY_FIELDS: frozenset[str] = frozenset(Alarm.model_fields.keys())


def alarm_from_controller(raw: Any) -> Alarm:
    """Build an Alarm from a controller API response dict."""
    if not isinstance(raw, dict):
        return Alarm()
    return Alarm(
        id=_get(raw, "_id", "id"),
        key=_get(raw, "key", "event_type"),
        msg=_get(raw, "msg", "message"),
        archived=bool(raw.get("archived", False)),
        time=_get(raw, "time", "timestamp"),
    )


# ---------------------------------------------------------------------------
# Backup
# ---------------------------------------------------------------------------


class Backup(CoreModel):
    """A controller backup file metadata record (read-only)."""

    id: Optional[str] = Field(
        default=None,
        description="Backup identifier",
        json_schema_extra={"mutable": False},
    )
    filename: Optional[str] = Field(
        default=None,
        description="Backup filename",
        json_schema_extra={"mutable": False},
    )
    size: Optional[int] = Field(
        default=None,
        description="Backup file size in bytes",
        json_schema_extra={"mutable": False},
    )
    created_at: Optional[int] = Field(
        default=None,
        description="Unix timestamp of backup creation",
        json_schema_extra={"mutable": False},
    )


BACKUP_MUTABLE_FIELDS: frozenset[str] = frozenset()
BACKUP_READ_ONLY_FIELDS: frozenset[str] = frozenset(Backup.model_fields.keys())


def backup_from_controller(raw: Any) -> Backup:
    """Build a Backup from a controller API response dict."""
    if not isinstance(raw, dict):
        return Backup()
    return Backup(
        id=_get(raw, "_id", "id"),
        filename=_get(raw, "filename", "name"),
        size=_get(raw, "size"),
        created_at=_get(raw, "time", "created_at", "timestamp"),
    )


# ---------------------------------------------------------------------------
# SiteSettings
# ---------------------------------------------------------------------------


class SiteSettings(CoreModel):
    """Controller site settings (read-only)."""

    site_id: Optional[str] = Field(
        default=None,
        description="Site identifier",
        json_schema_extra={"mutable": False},
    )
    name: Optional[str] = Field(
        default=None,
        description="Site display name",
        json_schema_extra={"mutable": False},
    )
    role: Optional[str] = Field(
        default=None,
        description="Site role (e.g., 'master', 'slave')",
        json_schema_extra={"mutable": False},
    )
    country: Optional[int] = Field(
        default=None,
        description="Regulatory country code (numeric)",
        json_schema_extra={"mutable": False},
    )
    timezone: Optional[str] = Field(
        default=None,
        description="Site timezone (IANA name, from the locale section)",
        json_schema_extra={"mutable": False},
    )
    connectivity_enabled: Optional[bool] = Field(
        default=None,
        description="Whether the connectivity monitor is enabled",
        json_schema_extra={"mutable": False},
    )
    connectivity_uplink_type: Optional[str] = Field(
        default=None,
        description="Connectivity monitor uplink type (e.g., 'gateway')",
        json_schema_extra={"mutable": False},
    )
    ntp_servers: Optional[List[str]] = Field(
        default=None,
        description="Configured NTP servers, blank slots omitted",
        json_schema_extra={"mutable": False},
    )
    ntp_setting_preference: Optional[str] = Field(
        default=None,
        description="NTP setting preference ('auto' or 'manual')",
        json_schema_extra={"mutable": False},
    )


SITESETTINGS_MUTABLE_FIELDS: frozenset[str] = frozenset()
SITESETTINGS_READ_ONLY_FIELDS: frozenset[str] = frozenset(SiteSettings.model_fields.keys())


def site_settings_from_controller(raw: Any) -> SiteSettings:
    """Build a SiteSettings from a controller API response.

    The system manager returns ``{"raw": [...], "sections": {key: dict}}``.
    Pull display fields from the sections that own them: ``super_identity``
    owns the site display name and the controller's persisted ``_id``;
    ``country`` the regulatory code; ``locale`` the timezone; ``connectivity``
    the connectivity monitor; ``ntp`` the time servers. The model is the
    allowlist: a section's other keys (the connectivity section carries a mesh
    PSK) never reach the result.
    """
    if not isinstance(raw, dict):
        return SiteSettings()

    sections = raw.get("sections") if isinstance(raw.get("sections"), dict) else {}

    def section(key: str) -> Dict[str, Any]:
        value = sections.get(key)
        return value if isinstance(value, dict) else {}

    identity = section("super_identity")
    country_section = section("country")
    locale = section("locale")
    connectivity = section("connectivity")
    ntp = section("ntp")

    site_id = _get(identity, "_id", "site_id") or _get(raw, "_id", "site_id")
    name = _get(identity, "name") or _get(raw, "name")
    role = _get(identity, "role") or _get(raw, "role")
    country_raw = _get(country_section, "code") or _get(raw, "country")
    try:
        country = int(country_raw) if country_raw is not None else None
    except (TypeError, ValueError):
        country = None

    ntp_servers = [ntp.get(f"ntp_server_{i}") for i in range(1, 5)]
    ntp_servers = [server for server in ntp_servers if isinstance(server, str) and server]

    return SiteSettings(
        site_id=site_id,
        name=name,
        role=role,
        country=country,
        timezone=_get(locale, "timezone") or None,
        connectivity_enabled=_as_bool(connectivity.get("enabled")),
        connectivity_uplink_type=_get(connectivity, "uplink_type") or None,
        ntp_servers=ntp_servers if ntp else None,
        ntp_setting_preference=_get(ntp, "setting_preference") or None,
    )


# ---------------------------------------------------------------------------
# EventTypes
# ---------------------------------------------------------------------------


class EventTypes(CoreModel):
    """Wrapper for exact event-key descriptors (read-only).

    The catalog of observed event keys is unstructured (varies by firmware),
    so each descriptor passes through as a plain list exposed as JSON.
    """

    event_types: Optional[List[Any]] = Field(
        default=None,
        description="List of event-type descriptor dicts",
        json_schema_extra={"mutable": False},
    )


EVENTTYPES_MUTABLE_FIELDS: frozenset[str] = frozenset()
EVENTTYPES_READ_ONLY_FIELDS: frozenset[str] = frozenset(EventTypes.model_fields.keys())


def event_types_from_controller(raw: Any) -> EventTypes:
    """Build an EventTypes from a controller API response."""
    if isinstance(raw, list):
        return EventTypes(event_types=[e for e in raw if isinstance(e, dict)])
    if isinstance(raw, dict):
        inner = raw.get("event_types")
        if isinstance(inner, list):
            return EventTypes(event_types=list(inner))
        return EventTypes(event_types=[raw])
    return EventTypes(event_types=[])


# ---------------------------------------------------------------------------
# TopClient
# ---------------------------------------------------------------------------


class TopClient(CoreModel):
    """A top-traffic client entry (read-only)."""

    mac: Optional[str] = Field(
        default=None,
        description="Client MAC address",
        json_schema_extra={"mutable": False},
    )
    hostname: Optional[str] = Field(
        default=None,
        description="Client hostname or display name",
        json_schema_extra={"mutable": False},
    )
    tx_bytes: Optional[int] = Field(
        default=None,
        description="Bytes the network transmitted to this client (the client's download)",
        json_schema_extra={"mutable": False},
    )
    rx_bytes: Optional[int] = Field(
        default=None,
        description="Bytes the network received from this client (the client's upload)",
        json_schema_extra={"mutable": False},
    )
    upload_bytes: Optional[int] = Field(
        default=None,
        description="Bytes uploaded by this client (same value as rx_bytes)",
        json_schema_extra={"mutable": False},
    )
    download_bytes: Optional[int] = Field(
        default=None,
        description="Bytes downloaded by this client (same value as tx_bytes)",
        json_schema_extra={"mutable": False},
    )
    total_bytes: Optional[int] = Field(
        default=None,
        description="Total bytes (upload + download) for this client",
        json_schema_extra={"mutable": False},
    )
    source: Optional[str] = Field(
        default=None,
        description=(
            "Where the totals came from: 'report' (summed over the requested window) or "
            "'live_counters' (cumulative since association, not scoped to the window)"
        ),
        json_schema_extra={"mutable": False},
    )


TOPCLIENT_MUTABLE_FIELDS: frozenset[str] = frozenset()
TOPCLIENT_READ_ONLY_FIELDS: frozenset[str] = frozenset(TopClient.model_fields.keys())


def top_client_from_controller(raw: Any) -> TopClient:
    """Build a TopClient from a controller API response dict."""
    if not isinstance(raw, dict):
        return TopClient()
    return TopClient(
        mac=_get(raw, "mac"),
        hostname=_get(raw, "name", "hostname"),
        tx_bytes=_get(raw, "tx_bytes"),
        rx_bytes=_get(raw, "rx_bytes"),
        upload_bytes=_get(raw, "upload_bytes"),
        download_bytes=_get(raw, "download_bytes"),
        total_bytes=_get(raw, "total_bytes", "bytes"),
        source=_get(raw, "source"),
    )


# ---------------------------------------------------------------------------
# SpeedtestResult
# ---------------------------------------------------------------------------


class SpeedtestResult(CoreModel):
    """A speedtest result entry (read-only)."""

    timestamp: Optional[int] = Field(
        default=None,
        description="Unix timestamp of the speedtest",
        json_schema_extra={"mutable": False},
    )
    download_mbps: Optional[float] = Field(
        default=None,
        description="Download speed in Mbps",
        json_schema_extra={"mutable": False},
    )
    upload_mbps: Optional[float] = Field(
        default=None,
        description="Upload speed in Mbps",
        json_schema_extra={"mutable": False},
    )
    latency_ms: Optional[float] = Field(
        default=None,
        description="Measured latency in milliseconds",
        json_schema_extra={"mutable": False},
    )
    wan_networkgroup: Optional[str] = Field(
        default=None,
        description="WAN the test ran on (e.g. WAN, WAN2); null when the controller does not say",
        json_schema_extra={"mutable": False},
    )
    interface_name: Optional[str] = Field(
        default=None,
        description="Gateway interface the test ran on (e.g. eth8)",
        json_schema_extra={"mutable": False},
    )


SPEEDTESTRESULT_MUTABLE_FIELDS: frozenset[str] = frozenset()
SPEEDTESTRESULT_READ_ONLY_FIELDS: frozenset[str] = frozenset(SpeedtestResult.model_fields.keys())


def speedtest_result_from_controller(raw: Any) -> SpeedtestResult:
    """Build a SpeedtestResult from a controller API response dict."""
    if not isinstance(raw, dict):
        return SpeedtestResult()
    return SpeedtestResult(
        timestamp=_get(raw, "time", "timestamp"),
        download_mbps=_get(raw, "xput_download", "download_mbps"),
        upload_mbps=_get(raw, "xput_upload", "upload_mbps"),
        latency_ms=_get(raw, "latency", "latency_ms"),
        wan_networkgroup=_get(raw, "wan_networkgroup"),
        interface_name=_get(raw, "interface_name"),
    )
