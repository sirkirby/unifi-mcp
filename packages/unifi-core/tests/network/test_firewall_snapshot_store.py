"""The in-memory firewall snapshot store and the compact comparison."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.network.firewall_snapshot_store import FirewallSnapshotStore
from unifi_core.network.models.firewall_snapshot import (
    compact_firewall_diff,
    diff_firewall_snapshots,
    firewall_snapshot_from_controller,
)
from unifi_core.targeting.model import ConsoleIdentity

CONSOLE = ConsoleIdentity(kind="mac", value="00:00:5e:00:53:01")


def _policy(policy_id, **fields):
    return {
        "_id": policy_id,
        "name": f"rule {policy_id}",
        "action": "ALLOW",
        "enabled": True,
        "index": 10000,
        "source": {"zone_id": "zone-a", "matching_target": "ANY"},
        "destination": {"zone_id": "zone-b", "matching_target": "ANY"},
        **fields,
    }


def _snapshot(*policies):
    return firewall_snapshot_from_controller(
        console=CONSOLE,
        site="default",
        policies=list(policies),
        zones=[{"_id": "zone-a", "name": "a", "network_ids": []}, {"_id": "zone-b", "name": "b", "network_ids": []}],
        firewall_groups=[],
        legacy_rules=[],
        captured_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_a_saved_snapshot_comes_back_by_its_id():
    store = FirewallSnapshotStore()
    snapshot = _snapshot(_policy("p1"))

    stored = store.save(snapshot)

    assert stored.snapshot_id.startswith("fws_")
    assert store.get(stored.snapshot_id).snapshot == snapshot
    assert stored.kept_until > datetime.now(timezone.utc)


def test_changing_a_saved_or_read_snapshot_leaves_the_baseline_alone():
    store = FirewallSnapshotStore()
    snapshot = _snapshot(_policy("p1"))
    stored = store.save(snapshot)

    snapshot.policies.clear()
    stored.snapshot.policies.clear()
    store.get(stored.snapshot_id).snapshot.policies[0].action = "BLOCK"

    baseline = store.get(stored.snapshot_id).snapshot
    assert [(policy.id, policy.action) for policy in baseline.policies] == [("p1", "ALLOW")]


def test_ids_are_not_reused():
    store = FirewallSnapshotStore()
    ids = {store.save(_snapshot()).snapshot_id for _ in range(20)}

    assert len(ids) == 20


def test_an_expired_snapshot_is_gone():
    clock = _Clock()
    store = FirewallSnapshotStore(ttl_seconds=60, clock=clock)
    stored = store.save(_snapshot())

    clock.now += 59
    assert store.get(stored.snapshot_id).snapshot_id == stored.snapshot_id
    clock.now += 1
    with pytest.raises(UniFiNotFoundError, match="it expired"):
        store.get(stored.snapshot_id)


def test_saving_past_the_limit_drops_the_oldest():
    store = FirewallSnapshotStore(max_snapshots=2)
    first, second, third = (store.save(_snapshot()) for _ in range(3))

    with pytest.raises(UniFiNotFoundError):
        store.get(first.snapshot_id)
    assert store.get(second.snapshot_id).snapshot_id == second.snapshot_id
    assert store.get(third.snapshot_id).snapshot_id == third.snapshot_id


@pytest.mark.parametrize("snapshot_id", ["fws_unknown", "", None, 7])
def test_an_unknown_id_is_not_found(snapshot_id):
    with pytest.raises(UniFiNotFoundError, match="not found"):
        FirewallSnapshotStore().get(snapshot_id)


@pytest.mark.parametrize(("limit", "ttl"), [(0, 60), (1, 0)])
def test_the_store_refuses_a_useless_size_or_lifetime(limit, ttl):
    with pytest.raises(ValueError):
        FirewallSnapshotStore(max_snapshots=limit, ttl_seconds=ttl)


def test_the_compact_comparison_keeps_only_the_fields_that_changed():
    before = _snapshot(_policy("p1"), _policy("p2"))
    after = _snapshot(_policy("p1", action="BLOCK", description="now blocked"), _policy("p3"))

    result = compact_firewall_diff(diff_firewall_snapshots(before, after))

    assert result["has_changes"] is True
    assert result["changed"] == [
        {
            "collection": "policies",
            "id": "p1",
            "name": "rule p1",
            "fields": {
                "action": {"before": "ALLOW", "after": "BLOCK"},
                "description": {"before": None, "after": "now blocked"},
            },
        }
    ]
    assert [(item["id"], item["name"]) for item in result["added"]] == [("p3", "rule p3")]
    assert result["removed"][0]["id"] == "p2"
    assert result["removed"][0]["value"]["action"] == "ALLOW"


def test_the_compact_comparison_of_identical_snapshots_is_empty():
    snapshot = _snapshot(_policy("p1"))

    assert compact_firewall_diff(diff_firewall_snapshots(snapshot, snapshot)) == {
        "has_changes": False,
        "engine_change": None,
        "added": [],
        "removed": [],
        "changed": [],
    }
