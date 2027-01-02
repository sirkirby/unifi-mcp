"""Tool contract tests for saving and comparing firewall snapshots."""

import os
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

os.environ.setdefault("UNIFI_HOST", "127.0.0.1")
os.environ.setdefault("UNIFI_USERNAME", "test")
os.environ.setdefault("UNIFI_PASSWORD", "test")

from unifi_core.network.firewall_snapshot_store import FirewallSnapshotStore  # noqa: E402
from unifi_core.network.models.firewall_snapshot import firewall_snapshot_from_controller  # noqa: E402
from unifi_core.targeting.model import ConsoleIdentity  # noqa: E402

CONSOLE = ConsoleIdentity(kind="mac", value="00:00:5e:00:53:01")


def _snapshot(*policies, console=CONSOLE, site="default"):
    return firewall_snapshot_from_controller(
        console=console,
        site=site,
        policies=[
            {
                "_id": policy_id,
                "name": f"rule {policy_id}",
                "action": action,
                "enabled": True,
                "index": 10000,
                "hits": 3,
                "source": {"zone_id": "zone-a", "matching_target": "ANY"},
                "destination": {"zone_id": "zone-b", "matching_target": "ANY"},
            }
            for policy_id, action in policies
        ],
        zones=[{"_id": "zone-a", "name": "a", "network_ids": []}, {"_id": "zone-b", "name": "b", "network_ids": []}],
        firewall_groups=[],
        legacy_rules=[],
        captured_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )


@pytest.fixture
def tools():
    from unifi_network_mcp.tools import firewall

    with (
        patch.object(firewall, "firewall_snapshots", FirewallSnapshotStore()),
        patch.object(firewall, "firewall_manager") as manager,
    ):
        manager.get_firewall_snapshot = AsyncMock()
        yield firewall, manager


@pytest.mark.asyncio
async def test_saving_returns_an_id_and_counts_but_no_records(tools):
    firewall, manager = tools
    manager.get_firewall_snapshot.return_value = _snapshot(("p1", "ALLOW"))

    result = await firewall.save_firewall_snapshot()

    assert result["success"] is True
    assert result["snapshot_id"].startswith("fws_")
    assert result["counts"] == {"policies": 1, "zones": 2, "firewall_groups": 0, "legacy_rules": 0}
    assert result["engine"] == "zone-based"
    assert result["not_compared"] == {"policies": ["hits"]}
    assert "policies" not in result and "console" not in result
    assert result["captured_at"] == "2026-01-02T00:00:00Z"


@pytest.mark.asyncio
async def test_comparing_against_the_firewall_now_saves_that_snapshot_too(tools):
    firewall, manager = tools
    manager.get_firewall_snapshot.return_value = _snapshot(("p1", "ALLOW"), ("p2", "ALLOW"))
    before = await firewall.save_firewall_snapshot()
    manager.get_firewall_snapshot.return_value = _snapshot(("p1", "BLOCK"), ("p3", "ALLOW"))

    result = await firewall.compare_firewall_snapshots(before["snapshot_id"])

    assert result["success"] is True
    assert result["has_changes"] is True
    assert result["changed"] == [
        {
            "collection": "policies",
            "id": "p1",
            "name": "rule p1",
            "fields": {"action": {"before": "ALLOW", "after": "BLOCK"}},
        }
    ]
    assert [item["id"] for item in result["added"]] == ["p3"]
    assert [item["id"] for item in result["removed"]] == ["p2"]
    again = await firewall.compare_firewall_snapshots(before["snapshot_id"], result["after_snapshot_id"])
    assert again["changed"] == result["changed"]


@pytest.mark.asyncio
async def test_two_saved_snapshots_compare_without_reading_the_controller(tools):
    firewall, manager = tools
    manager.get_firewall_snapshot.return_value = _snapshot(("p1", "ALLOW"))
    first = await firewall.save_firewall_snapshot()
    second = await firewall.save_firewall_snapshot()
    manager.get_firewall_snapshot.reset_mock()

    result = await firewall.compare_firewall_snapshots(first["snapshot_id"], second["snapshot_id"])

    manager.get_firewall_snapshot.assert_not_called()
    assert result["has_changes"] is False


@pytest.mark.asyncio
async def test_an_unknown_snapshot_id_is_refused_by_name(tools):
    firewall, _manager = tools

    result = await firewall.compare_firewall_snapshots("fws_gone")

    assert result == {
        "success": False,
        "error": (
            "Firewall snapshot 'fws_gone' not found: it was never saved, it expired, newer snapshots pushed it out, "
            "or the server restarted since."
        ),
    }


@pytest.mark.asyncio
async def test_snapshots_of_another_console_are_not_compared(tools):
    firewall, manager = tools
    manager.get_firewall_snapshot.return_value = _snapshot(("p1", "ALLOW"))
    first = await firewall.save_firewall_snapshot()
    manager.get_firewall_snapshot.return_value = _snapshot(
        ("p1", "ALLOW"), console=ConsoleIdentity(kind="mac", value="00:00:5e:00:53:02")
    )

    result = await firewall.compare_firewall_snapshots(first["snapshot_id"])

    assert result == {"success": False, "error": "Firewall snapshots from different consoles cannot be compared"}


@pytest.mark.asyncio
async def test_a_failed_read_saves_nothing(tools):
    firewall, manager = tools
    manager.get_firewall_snapshot.side_effect = RuntimeError("zones unavailable")

    result = await firewall.save_firewall_snapshot()

    assert result == {"success": False, "error": "Failed to save firewall snapshot: zones unavailable"}
