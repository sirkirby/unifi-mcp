"""Shared field model for Network event log entries.

Mirrors the Strawberry type in
``unifi_api.graphql.types.network.event``:

- ``EventLog`` — list_events + recent_events

Read-only domain: no create/update/delete tools exist for event records.

Factory helper:
- ``event_log_from_controller`` — normalise raw dict → EventLog

MUTABLE_FIELDS = frozenset() (all fields are read-only).
"""

from __future__ import annotations

import ipaddress
import re
from itertools import chain, islice
from typing import Any, Callable, Iterator, Optional

from pydantic import Field

from unifi_core.core_model import CoreModel

# ---------------------------------------------------------------------------
# EventLog
# ---------------------------------------------------------------------------


class EventLog(CoreModel):
    """Canonical event-log entry model (read-only)."""

    id: Optional[str] = Field(
        default=None,
        description="Event record ID (_id or id)",
        json_schema_extra={"mutable": False},
    )
    key: Optional[str] = Field(
        default=None,
        description="Event type key (e.g., 'EVT_WU_Disconnected')",
        json_schema_extra={"mutable": False},
    )
    msg: Optional[str] = Field(
        default=None,
        description="Human-readable event description",
        json_schema_extra={"mutable": False},
    )
    time: Optional[int] = Field(
        default=None,
        description="Unix epoch timestamp of the event",
        json_schema_extra={"mutable": False},
    )
    mac: Optional[str] = Field(
        default=None,
        description="Associated client or device MAC address",
        json_schema_extra={"mutable": False},
    )
    ip: Optional[str] = Field(
        default=None,
        description="Associated IP address (alerts / IPS events)",
        json_schema_extra={"mutable": False},
    )
    severity: Optional[str] = Field(
        default=None,
        description="Severity level when present (alerts / IPS events)",
        json_schema_extra={"mutable": False},
    )


class ThreatEventLog(EventLog):
    """Extended event projection; legacy consumers retain the original seven fields."""

    category: Optional[str] = Field(
        default=None, description="V2 event category; null when absent.", json_schema_extra={"mutable": False}
    )
    subcategory: Optional[str] = Field(
        default=None, description="V2 event subcategory; null when absent.", json_schema_extra={"mutable": False}
    )
    event: Optional[str] = Field(
        default=None, description="V2 event code; null when absent.", json_schema_extra={"mutable": False}
    )
    src_ip: Optional[str] = Field(
        default=None,
        description=(
            "V2 SRC_IP.id address; distinct from ip, which describes the associated MAC actor. Null if unknown."
        ),
        json_schema_extra={"mutable": False},
    )
    dst_ip: Optional[str] = Field(
        default=None,
        description=(
            "V2 DST_IP.id address; distinct from ip, which describes the associated MAC actor. Null if unknown."
        ),
        json_schema_extra={"mutable": False},
    )
    initiator_id: Optional[str] = Field(
        default=None,
        description="V2 INITIATOR_ID.id Network alarm resource ID; not a device ID. Null if unknown.",
        json_schema_extra={"mutable": False},
    )


MUTABLE_FIELDS: frozenset[str] = frozenset()
READ_ONLY_FIELDS: frozenset[str] = frozenset(EventLog.model_fields.keys())


# Kept separate from EventLog and ThreatEventLog: API consumers unpack their
# model dumps directly into constructors with a fixed set of fields.
AFFECTED_DEVICE_LIMIT = 25
_GROUP_SCAN_LIMIT = 1000


class AffectedDevice(CoreModel):
    """Only display fields from one grouped outage member."""

    mac: str = Field(json_schema_extra={"mutable": False})
    name: str | None = Field(default=None, json_schema_extra={"mutable": False})
    ip: str | None = Field(default=None, json_schema_extra={"mutable": False})
    model: str | None = Field(default=None, json_schema_extra={"mutable": False})


class AffectedDevices(CoreModel):
    """Distinct devices in one controller row, never across views or event IDs."""

    affected_device_count: int = Field(json_schema_extra={"mutable": False})
    affected_device_count_partial: bool = Field(json_schema_extra={"mutable": False})
    affected_devices: list[AffectedDevice] | None = Field(default=None, json_schema_extra={"mutable": False})
    affected_devices_truncated: bool | None = Field(default=None, json_schema_extra={"mutable": False})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get(obj: Any, *keys: str) -> Any:
    """Return the first non-None value among the listed keys."""
    if not isinstance(obj, dict):
        return None
    for k in keys:
        v = obj.get(k)
        if v is not None:
            return v
    return None


# ---------------------------------------------------------------------------
# v2 ``/system-log/all`` support
# ---------------------------------------------------------------------------
#
# Modern controllers (Network 9.x+) serve events from the v2 system-log API,
# which does not carry the flat ``user``/``msg``/``ip`` keys the legacy
# ``/stat/event`` API used. Instead each event has a ``parameters`` map keyed
# by the actor's *role*, and a ``message_raw`` template referencing those roles:
#
#     {
#       "key": "TRAFFIC_BLOCKED_KNOWN_SOURCE_CLIENT",
#       "message_raw": "{SRC_CLIENT} was blocked from accessing {DST_IP} ...",
#       "parameters": {
#         "SRC_CLIENT": {"id": "aa:bb:...", "ip": "10.0.0.5", "name": "camera"},
#         "DST_IP":     {"id": "52.70.82.252", "name": "52.70.82.252"},
#         "TRIGGER":    {"id": "...", "name": "block cameras to external"}
#       }
#     }
#
# ``id`` holds a MAC for client/device roles but an IP for address roles such
# as ``DST_IP``, so MAC extraction is both role-scoped and shape-validated.

#: Actor roles that carry a MAC in ``id``, most-specific first.
_MAC_ACTOR_ROLES: tuple[str, ...] = (
    "SRC_CLIENT",
    "CLIENT",
    "DST_CLIENT",
    "SRC_DEVICE",
    "DEVICE",
    "AP",
    "GATEWAY",
)

_MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
_PLACEHOLDER_RE = re.compile(r"\{([A-Z0-9_]+)\}")


def _parameters(record: Any) -> dict[str, Any]:
    """Return the v2 ``parameters`` map, or an empty dict."""
    if not isinstance(record, dict):
        return {}
    params = record.get("parameters")
    return params if isinstance(params, dict) else {}


def _role_id(parameters: dict[str, Any], role: str) -> Optional[str]:
    value = parameters.get(role)
    candidate = value.get("id") if isinstance(value, dict) else None
    return candidate if isinstance(candidate, str) else None


def affected_devices_from_controller(record: Any, *, include_devices: bool = False) -> AffectedDevices | None:
    """Count a v2 DEVICES group once per MAC, including its DEVICE if absent.

    A missing group says nothing about the number affected. A malformed member
    or an oversized group makes the count a lower bound. Never count a client
    actor or copy arbitrary parameters into the public list.
    """
    params = _parameters(record)
    group = params.get("DEVICES")
    members = group.get("devices") if isinstance(group, dict) else None
    if not isinstance(members, list):
        return None

    primary = [params["DEVICE"]] if "DEVICE" in params else []
    seen: set[str] = set()
    partial = len(members) > _GROUP_SCAN_LIMIT
    devices: dict[str, AffectedDevice] = {}
    for member in chain(primary, islice(members, _GROUP_SCAN_LIMIT)):
        mac = _get(member, "mac", "id")
        if not isinstance(mac, str) or not _MAC_RE.fullmatch(mac):
            partial = True
            continue
        identity = mac.lower()
        fields = {key: member[key] for key in ("name", "ip", "model") if isinstance(member.get(key), str)}
        if identity in devices:
            # The primary is often in the group too, each entry with details the other lacks.
            known = devices[identity]
            devices[identity] = known.model_copy(update={k: v for k, v in fields.items() if getattr(known, k) is None})
        elif identity not in seen and include_devices and len(devices) < AFFECTED_DEVICE_LIMIT:
            devices[identity] = AffectedDevice(mac=mac, **fields)
        seen.add(identity)

    return AffectedDevices(
        affected_device_count=len(seen),
        affected_device_count_partial=partial,
        affected_devices=list(devices.values()) if include_devices else None,
        affected_devices_truncated=(partial or len(seen) > len(devices)) if include_devices else None,
    )


def _actors(record: Any) -> Iterator[dict[str, Any]]:
    """Yield MAC-bearing actor dicts in role-priority order."""
    params = _parameters(record)
    for role in _MAC_ACTOR_ROLES:
        actor = params.get(role)
        if isinstance(actor, dict):
            yield actor


def _primary_actor(record: Any) -> Optional[dict[str, Any]]:
    """Return the highest-priority actor whose ``id`` is shaped like a MAC.

    ``mac`` and ``ip`` are both read from this single actor so they always
    describe the *same* device. Reading them independently would happily
    pair a client's MAC with the reporting console's IP — e.g. a
    ``THREAT_DETECTED`` event, where ``SRC_CLIENT`` is the offender but only
    the ``DEVICE`` (gateway) carries an ``ip``.
    """
    for actor in _actors(record):
        candidate = actor.get("id")
        if isinstance(candidate, str) and _MAC_RE.match(candidate):
            return actor
    return None


def _actor_mac(record: Any) -> Optional[str]:
    """Return the primary actor's MAC."""
    actor = _primary_actor(record)
    return actor.get("id") if actor else None


def _actor_ip(record: Any) -> Optional[str]:
    """Return the primary actor's IP.

    Falls back to the first actor carrying an IP only when no MAC-bearing
    actor exists, since with no MAC there is no pairing to get wrong.
    """
    actor = _primary_actor(record)
    if actor is not None:
        candidate = actor.get("ip")
        return candidate if isinstance(candidate, str) and candidate else None

    for other in _actors(record):
        candidate = other.get("ip")
        if isinstance(candidate, str) and candidate:
            return candidate
    return None


def _actor_label(actor: Any) -> Optional[str]:
    """Best human-readable label for an actor dict."""
    if not isinstance(actor, dict):
        return None
    for key in ("name", "hostname", "id"):
        value = actor.get(key)
        if value:
            return str(value)
    return None


def _identifier_label(actor: Any) -> Optional[str]:
    """An actor's MAC- or IP-shaped ``id``; names, and IDs that are names, stay unfilled."""
    value = actor.get("id") if isinstance(actor, dict) else None
    if not isinstance(value, str):
        return None
    if _MAC_RE.match(value):
        return value
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return None
    return value


def _render_message(record: Any, label: Callable[[Any], Optional[str]] = _actor_label) -> Optional[str]:
    """Interpolate a v2 ``message_raw`` template against ``parameters``.

    Unknown placeholders are left intact rather than blanked, so an
    unrecognised role degrades to the raw template instead of a sentence
    with holes in it. Falls back to ``title_raw`` when no template exists.
    """
    if not isinstance(record, dict):
        return None

    template = _get(record, "message_raw", "messageRaw")
    if not isinstance(template, str) or not template:
        title = _get(record, "title_raw", "titleRaw")
        return title if isinstance(title, str) and title else None

    params = _parameters(record)

    def _substitute(match: re.Match[str]) -> str:
        text = label(params.get(match.group(1)))
        return text if text is not None else match.group(0)

    return _PLACEHOLDER_RE.sub(_substitute, template)


def identifier_message(record: Any) -> Optional[str]:
    """A v2 ``message_raw`` with only MAC and IP identifiers filled in.

    Client, device, console and policy names keep their placeholders, so
    renaming one never changes the text. Evidence identity hashes this
    instead of the display rendering the tools return.
    """
    return _render_message(record, label=_identifier_label)


# ---------------------------------------------------------------------------
# Factory helper
# ---------------------------------------------------------------------------


def event_log_from_controller(record: Any) -> EventLog:
    """Build an EventLog from a controller API response dict.

    Handles both the legacy ``/stat/event`` flat shape and the v2
    ``/system-log/all`` nested shape. Legacy keys win when present so
    older controllers are unaffected.
    """
    if not isinstance(record, dict):
        return EventLog()
    return EventLog(
        id=_get(record, "_id", "id"),
        key=_get(record, "key", "event_type", "type"),
        msg=_get(record, "msg", "message", "description") or _render_message(record),
        time=_get(record, "time", "timestamp", "ts"),
        mac=_get(record, "user", "mac", "ap", "ap_mac", "device_mac") or _actor_mac(record),
        ip=_get(record, "ip", "src_ip") or _actor_ip(record),
        severity=_get(record, "severity", "level"),
    )


def threat_event_log_from_controller(record: Any) -> ThreatEventLog:
    """Opt into threat roles without expanding the legacy projector's constructor contract."""
    base = event_log_from_controller(record)
    if not isinstance(record, dict):
        return ThreatEventLog(**base.model_dump())
    parameters = _parameters(record)
    return ThreatEventLog(
        **base.model_dump(),
        category=record.get("category") if isinstance(record.get("category"), str) else None,
        subcategory=record.get("subcategory") if isinstance(record.get("subcategory"), str) else None,
        event=record.get("event") if isinstance(record.get("event"), str) else None,
        src_ip=_role_id(parameters, "SRC_IP"),
        dst_ip=_role_id(parameters, "DST_IP"),
        initiator_id=_role_id(parameters, "INITIATOR_ID"),
    )
