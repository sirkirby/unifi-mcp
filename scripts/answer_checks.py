"""Compares what list tools answer with the console's own records. Part of ``live_smoke.py --phase readonly``.

A tool that answers without an error can still be wrong: a missing ID, an old address, a list that stops early.
Each check reads the same records straight from the console and compares them by ID. What the console nests is read
here a second time on purpose: our own models cannot show that they are wrong. It reports names of fields and
numbers of records, never their values.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

IDENTIFIERS = ("_id", "id", "unique_id", "mac", "display_id", "card_id")
# Live measurements move between two reads.
MOVING = frozenset(
    "last_seen first_seen uptime signal rssi noise satisfaction channel tx_rate rx_rate tx_bytes rx_bytes state "
    "is_motion_detected is_pir_motion_detected battery stats lastSeen".split()
)


@dataclass(frozen=True)
class Check:
    """One list tool and the console read that holds the same records."""

    tool: str
    #: With ``{page}`` in it, all pages are read.
    path: str
    #: Further addresses whose records belong to the same list.
    also: tuple[str, ...] = ()
    v2: bool = False
    #: Which of the console's records the tool means to list with its default arguments.
    lists: Callable[[dict[str, Any]], bool] = lambda record: True
    #: The console's name for a field of the answer, where the two differ.
    named: tuple[tuple[str, str], ...] = ()
    #: Fields of the answer that the console keeps nested, as a record of its holds them.
    nested: Callable[[dict[str, Any]], dict[str, Any]] = lambda record: {}


def _policy(record: dict[str, Any]) -> dict[str, Any]:
    areas = record.get("resources") or []
    doors = [door["resource_value"] for area in areas if area["resource_type"] == "floor" for door in _inside(area)]
    whole = [area["resource_value"] for area in areas if area["resource_type"] != "floor" or not _inside(area)]
    people = {kind: [] for kind in ("user", "users_in_group", "all_users")}
    for one in record.get("objects") or []:
        people.setdefault(one["object_type"], []).append(one["object_value"])
    times = [rule["rule_value"] for rule in record.get("rules") or [] if rule["rule_type"] == "schedule_id"]
    return {
        "enabled": record["configs"]["is_active"],
        "opens": doors + whole,
        "door_ids": doors,
        "all_users": bool(people["all_users"]),
        "user_ids": people["user"],
        "user_group_ids": people["users_in_group"],
        "schedule_id": times[0] if times else None,
    }


def _inside(area: dict[str, Any]) -> list[dict[str, Any]]:
    return area.get("sub_resources") or []


def _schedule(record: dict[str, Any]) -> dict[str, Any]:
    week = (record.get("week_schedule") or {}).get("week_schedule") or {}
    return {
        "weekly_pattern": {
            day: [{"start_time": block["start_time"], "end_time": block["end_time"]} for block in blocks or []]
            for day, blocks in week.items()
        }
    }


def _credential(record: dict[str, Any]) -> dict[str, Any]:
    from unifi_core.redaction import REDACTED

    card = "card_status" in record
    return {
        "type": "nfc" if card else "mobile",
        "status": record["card_status"] if card else record["status"],
        "user_id": record["user_id"],
        "user_name": (record["user"] or {}).get("name") if card else record["user_name"],
        "token": REDACTED if card else None,
    }


CHECKS: dict[str, tuple[Check, ...]] = {
    "network": (
        Check("unifi_list_clients", "/stat/sta"),
        Check("unifi_list_devices", "/stat/device"),
        Check("unifi_list_networks", "/rest/networkconf"),
        Check("unifi_list_wlans", "/rest/wlanconf"),
        Check("unifi_list_port_forwards", "/rest/portforward"),
        Check("unifi_list_port_profiles", "/rest/portconf"),
        Check("unifi_list_usergroups", "/rest/usergroup"),
        Check("unifi_list_firewall_groups", "/rest/firewallgroup"),
        Check("unifi_list_blocked_clients", "/rest/user", lists=lambda record: record.get("blocked") is True),
        Check(
            "unifi_list_routes",
            "/rest/routing",
            named=(
                ("target_subnet", "static-route_network"),
                ("gateway", "static-route_nexthop"),
                ("interface", "static-route_interface"),
                ("route_type", "static-route_type"),
                ("distance", "static-route_distance"),
            ),
        ),
        Check(
            "unifi_list_firewall_policies",
            "/firewall-policies",
            v2=True,
            lists=lambda record: not record.get("predefined"),
        ),
        Check("unifi_list_firewall_zones", "/firewall/zone", v2=True),
        Check("unifi_list_ap_groups", "/apgroups", v2=True),
        Check("unifi_list_dns_records", "/static-dns", v2=True),
        Check("unifi_list_nat_rules", "/nat", v2=True),
        Check("unifi_list_content_filters", "/content-filtering", v2=True),
        Check("unifi_list_qos_rules", "/qos-rules", v2=True),
        Check("unifi_list_traffic_routes", "/trafficroutes", v2=True),
    ),
    "protect": tuple(
        Check(f"protect_list_{kind}", kind) for kind in ("cameras", "lights", "sensors", "chimes", "liveviews")
    ),
    "access": (
        Check("access_list_policies", "access_policies?expand[]=schedule", nested=_policy),
        Check("access_list_schedules", "schedules?expand[]=week_schedule", nested=_schedule),
        Check("access_list_door_groups", "access_groups"),
        Check(
            "access_list_credentials",
            "nfcs/by_page?page_size=100&page_num={page}",
            also=("wallet_nfc?page_size=100&page_num={page}",),
            nested=_credential,
        ),
    ),
}


async def read_console(server: str, connection: Any, check: Check) -> list[dict[str, Any]]:
    """The console's own records, past every model of ours."""
    if server == "network":
        from aiounifi.models.api import ApiRequest, ApiRequestV2

        reply = await connection.request((ApiRequestV2 if check.v2 else ApiRequest)(method="get", path=check.path))
        reply = reply.get("data", reply) if isinstance(reply, dict) else reply
    elif server == "protect":
        reply = await connection.client.api_request(check.path)
    else:
        reply = []
        for path in (check.path, *check.also):
            read, page = [], 1
            while True:
                answer = await connection.proxy_request("GET", path.format(page=page))
                rows = connection.extract_data(answer)
                read, page = read + rows, page + 1
                if "{page}" not in path or not rows or len(read) >= answer["total"]:
                    break
            reply += read
    if not isinstance(reply, list):
        raise TypeError(f"the console did not answer with a list of records, but with {type(reply).__name__}")
    return [record for record in reply if isinstance(record, dict) and check.lists(record)]


def records_of(answer: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The longest list of records in a tool's answer; an empty one when it has only empty lists, None without any."""
    found: list[dict[str, Any]] | None = None
    for value in answer.values():
        inner = records_of(value) if isinstance(value, dict) else value
        if isinstance(inner, list) and all(isinstance(item, dict) for item in inner):
            if found is None or len(inner) > len(found):
                found = inner
    return found


def _total_and_page(answer: dict[str, Any], listed: int) -> tuple[int, int]:
    """How many records the answer says there are in all, and how many of them it should then list."""
    body = answer["data"] if isinstance(answer.get("data"), dict) else answer
    total, limit = body.get("total_count", body.get("total")), body.get("limit")
    total = total if isinstance(total, int) else listed
    return total, min(total, limit) if isinstance(limit, int) else total


def _plain(value: Any) -> Any:
    """IDs say which, not in what order."""
    if isinstance(value, list):
        value = sorted(str(one.get("id") if isinstance(one, dict) else one) for one in value)
    return None if value in ("", [], {}) else value


def differences(check: Check, answer: dict[str, Any], console: list[dict[str, Any]]) -> list[str]:
    """What the answer gets wrong about the console's records, without naming any of them."""
    listed = records_of(answer)
    if listed is None:
        return ["the answer has no list of records"]
    wrong = []
    total, page = _total_and_page(answer, len(listed))
    if total != len(console):
        wrong.append(f"the answer speaks of {total} records, the console has {len(console)}")
    by_id = {str(record[key]).lower(): record for record in console for key in IDENTIFIERS if record.get(key)}
    unknown, differing, found = 0, {}, set()
    for entry in listed:
        ids = [str(entry[key]).lower() for key in IDENTIFIERS if entry.get(key)]
        record = next((by_id[one] for one in ids if one in by_id), None)
        if record is None:
            unknown += 1
            continue
        found.add(id(record))
        nested = check.nested(record)
        for field, held in nested.items():
            if _plain(entry.get(field)) != _plain(held):
                differing[field] = differing.get(field, 0) + 1
        named = dict(check.named)
        for field, value in entry.items():
            source = named.get(field, field)
            if field in MOVING or field in IDENTIFIERS or field in nested or isinstance(value, (dict, list)):
                continue
            held = record.get(source)
            if isinstance(held, (dict, list)) or (field not in named and source not in record):
                continue  # A summary of a nested value, or a field of our own.
            if value != held and str(value) != str(held) and not (value in (None, "") and held in (None, "")):
                differing[field] = differing.get(field, 0) + 1
    if (different := len(found) + unknown) != page:
        wrong.append(f"the answer should list {page} records, but has {different} different ones")
    if unknown:
        wrong.append(f"{unknown} of {len(listed)} entries carry no ID that the console knows")
    wrong += [f"{field} differs in {count} of {len(listed)} entries" for field, count in sorted(differing.items())]
    return wrong


async def compare(
    server: str, connection: Any, check: Check, call: Callable[[str], Awaitable[dict[str, Any]]]
) -> list[str]:
    """Ask the tool and the console, and ask both once more when they differ: records may change in between."""
    wrong: list[str] = []
    for _ in range(2):
        wrong = differences(check, await call(check.tool), await read_console(server, connection, check))
        if not wrong:
            break
    return wrong
