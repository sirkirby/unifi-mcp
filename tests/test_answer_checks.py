"""The live check must notice an answer that differs from the console, as each of these once did unnoticed."""

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest
from unifi_core.redaction import REDACTED

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "answer_checks.py"
_spec = importlib.util.spec_from_file_location("answer_checks", _SCRIPT)
answer_checks = importlib.util.module_from_spec(_spec)
sys.modules["answer_checks"] = answer_checks
_spec.loader.exec_module(answer_checks)

CLIENTS = [
    {"_id": "c1", "mac": "02:00:00:00:00:01", "ip": "192.0.2.10", "last_ip": "192.0.2.99", "signal": -50},
    {"_id": "c2", "mac": "02:00:00:00:00:02", "ip": "192.0.2.11", "last_ip": "192.0.2.11", "signal": -60},
]


def check(tool):
    return next(one for checks in answer_checks.CHECKS.values() for one in checks if one.tool == tool)


def clients(*rows, **totals):
    return {"success": True, "count": len(rows), **totals, "clients": list(rows)}


def test_a_matching_answer_passes_though_measurements_moved():
    rows = [{"mac": row["mac"], "ip": row["ip"], "signal": row["signal"] - 3, "status": "online"} for row in CLIENTS]
    assert answer_checks.differences(check("unifi_list_clients"), clients(*rows), CLIENTS) == []


def test_a_first_page_that_says_how_many_there_are_passes():
    row = {"mac": CLIENTS[0]["mac"], "ip": CLIENTS[0]["ip"]}
    assert answer_checks.differences(check("unifi_list_clients"), clients(row, total_count=2, limit=1), CLIENTS) == []


FIRST = {"mac": CLIENTS[0]["mac"], "ip": CLIENTS[0]["ip"]}


@pytest.mark.parametrize(
    "answer",
    [
        clients(FIRST, FIRST),
        clients(FIRST, FIRST, total_count=2, limit=50),
        clients(total_count=2, limit=50),
        clients(total_count=2),
        clients(FIRST, total_count=2, limit=50),
    ],
    ids=["one twice", "one twice with a total", "empty page", "empty page without a limit", "half a page"],
)
def test_a_page_that_lacks_records_is_named_though_the_total_is_right(answer):
    [wrong] = answer_checks.differences(check("unifi_list_clients"), answer, CLIENTS)
    assert "should list 2 records" in wrong


DOOR, FLOOR, GROUP, TIMES = "door-1", "floor-1", "group-1", [{"id": "b", "start_time": "08:00", "end_time": "18:00"}]
CARDS = [
    {
        "token": "secret",
        "display_id": "0A1B2C",
        "status": 1,
        "card_status": "assigned",
        "user_id": "u1",
        "user": {"name": "Sam"},
    }
]
CARD = {
    "id": "own-id",
    "display_id": "0A1B2C",
    "type": "nfc",
    "status": "assigned",
    "user_id": "u1",
    "user_name": "Sam",
    "token": REDACTED,
}
POLICIES = [
    {
        "unique_id": "p1",
        "name": "Team",
        "configs": {"is_active": False},
        "objects": [{"object_type": "users_in_group", "object_value": GROUP}],
        "rules": [{"rule_type": "schedule_id", "rule_value": "s1"}],
        "resources": [
            {
                "resource_type": "floor",
                "resource_value": FLOOR,
                "sub_resources": [{"resource_type": "door", "resource_value": DOOR}],
            }
        ],
    }
]
POLICY = {
    "id": "p1",
    "name": "Team",
    "enabled": False,
    "opens": [{"type": "door", "id": DOOR}],
    "door_ids": [DOOR],
    "all_users": False,
    "user_group_ids": [GROUP],
    "schedule_id": "s1",
}
SCHEDULES = [{"unique_id": "s1", "name": "Weekdays", "week_schedule": {"week_schedule": {"1": TIMES, "2": []}}}]


@pytest.mark.parametrize(
    "tool, console, right, field, value",
    [
        *(
            ("access_list_policies", POLICIES, POLICY, field, value)
            for field, value in [
                ("enabled", True),
                ("enabled", None),
                ("opens", [{"type": "floor", "id": FLOOR}]),
                ("door_ids", []),
                ("all_users", True),
                ("user_group_ids", []),
                ("schedule_id", None),
            ]
        ),
        *(
            ("access_list_credentials", CARDS, CARD, field, value)
            for field, value in [("user_id", None), ("user_name", "Alex"), ("status", "1"), ("token", "secret")]
        ),
        (
            "access_list_schedules",
            SCHEDULES,
            {
                "id": "s1",
                "name": "Weekdays",
                "weekly_pattern": {"1": [{"start_time": "08:00", "end_time": "18:00"}], "2": []},
            },
            "weekly_pattern",
            {},
        ),
    ],
)
def test_a_wrong_value_that_the_console_keeps_nested_is_named(tool, console, right, field, value):
    def said(entry):
        return answer_checks.differences(check(tool), {"data": {"rows": [entry], "count": 1}}, console)

    assert said(right) == []
    assert said({**right, field: value}) == [f"{field} differs in 1 of 1 entries"]


@pytest.mark.parametrize(
    "tool, answer, console, said",
    [
        (
            "unifi_list_clients",
            clients(*({"mac": row["mac"], "ip": row["last_ip"]} for row in CLIENTS)),
            CLIENTS,
            "ip differs in 1 of 2 entries",
        ),
        (
            "unifi_list_clients",
            clients({"mac": CLIENTS[0]["mac"], "ip": CLIENTS[0]["ip"]}),
            CLIENTS,
            "the answer speaks of 1 records, the console has 2",
        ),
        ("unifi_list_clients", {"success": True, "count": 0, "clients": []}, CLIENTS, "speaks of 0 records"),
        (
            "access_list_schedules",
            {"success": True, "data": {"schedules": [{"name": "Weekdays"}], "count": 1}},
            [{"unique_id": "s1", "name": "Weekdays"}],
            "1 of 1 entries carry no ID that the console knows",
        ),
        (
            "unifi_list_routes",
            {"success": True, "count": 1, "routes": [{"id": "r1", "name": "WAN 2", "interface": None}]},
            [{"_id": "r1", "name": "WAN 2", "static-route_interface": "n2"}],
            "interface differs in 1 of 1 entries",
        ),
        ("unifi_list_clients", {"success": False, "error": "no"}, CLIENTS, "no list of records"),
    ],
    ids=["old address", "silently shortened", "empty", "no ID", "left out", "no answer"],
)
def test_a_wrong_answer_is_named(tool, answer, console, said):
    [wrong] = answer_checks.differences(check(tool), answer, console)
    assert said in wrong


def test_the_report_names_no_value_from_the_console():
    answer = clients({"mac": "02:00:00:00:00:09", "ip": "192.0.2.50"}, {"mac": CLIENTS[0]["mac"], "ip": "192.0.2.51"})
    said = " ".join(answer_checks.differences(check("unifi_list_clients"), answer, CLIENTS))
    assert said and not any(value in said for value in ("02:00", "192.0.2"))


def test_a_record_that_changed_between_the_two_reads_is_asked_for_again():
    answers = [clients(), clients(*({"mac": row["mac"], "ip": row["ip"]} for row in CLIENTS))]

    class Console:
        async def request(self, _request):
            return CLIENTS

    async def call(_tool):
        return answers.pop(0)

    asked = answer_checks.compare("network", Console(), check("unifi_list_clients"), call)
    assert asyncio.run(asked) == []
    assert answers == []


def test_every_page_of_the_console_is_read_also_where_a_page_too_many_starts_over():
    cards = [{"display_id": f"card-{n}"} for n in range(150)]
    passes = [{"card_id": f"pass-{n}"} for n in range(200)]

    class Console:
        async def proxy_request(self, _method, path):
            rows, page = (cards if path.startswith("nfcs") else passes), int(path.rpartition("=")[2])
            return {"data": rows[(page - 1) * 100 : page * 100] or list(rows), "total": len(rows)}

        extract_data = staticmethod(lambda answer: answer["data"])

    read = asyncio.run(answer_checks.read_console("access", Console(), check("access_list_credentials")))
    assert read == [*cards, *passes]
