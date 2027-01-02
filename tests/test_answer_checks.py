"""The live check must notice an answer that differs from the console, as each of these once did unnoticed."""

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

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
    assert answer_checks.differences(check("unifi_list_clients"), clients(row, total_count=2), CLIENTS) == []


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
