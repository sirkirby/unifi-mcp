"""Tests for versioned firewall snapshots and deterministic comparisons."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError
from unifi_core.network.models.firewall_snapshot import (
    FirewallSnapshot,
    diff_firewall_snapshots,
    firewall_snapshot_from_controller,
)
from unifi_core.targeting.model import ConsoleIdentity

CONSOLE = ConsoleIdentity(kind="mac", value="00:00:5e:00:53:01")
OTHER_CONSOLE = ConsoleIdentity(kind="mac", value="00:00:5e:00:53:02")
CAPTURED_AT = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)


def _policy(policy_id="policy-b", *, action="ALLOW", index=10000, source="zone-b", destination="zone-a"):
    return {
        "_id": policy_id,
        "name": policy_id,
        "action": action,
        "enabled": True,
        "predefined": False,
        "index": index,
        "protocol": "all",
        "source": {"zone_id": source, "matching_target": "ANY"},
        "destination": {"zone_id": destination, "matching_target": "ANY"},
    }


def _zone(zone_id="zone-a"):
    return {"_id": zone_id, "name": zone_id, "network_ids": []}


def _group(group_id="group-a"):
    return {
        "_id": group_id,
        "name": group_id,
        "group_type": "address-group",
        "group_members": ["192.0.2.10"],
    }


def _legacy(rule_id="legacy-a"):
    return {
        "_id": rule_id,
        "name": rule_id,
        "ruleset": "LAN_IN",
        "rule_index": 2000,
        "action": "accept",
        "enabled": True,
    }


def _snapshot(**overrides):
    kwargs = {
        "console": CONSOLE,
        "site": "default",
        "policies": [_policy(), _policy("policy-a", source="zone-a", destination="zone-b")],
        "zones": [_zone("zone-b"), _zone()],
        "firewall_groups": [_group()],
        "legacy_rules": [],
        "captured_at": CAPTURED_AT,
    }
    kwargs.update(overrides)
    return firewall_snapshot_from_controller(**kwargs)


def test_snapshot_normalizes_sorts_and_counts_complete_zone_based_reads():
    snapshot = _snapshot()

    assert snapshot.schema_version == 1
    assert snapshot.engine == "zone-based"
    assert snapshot.captured_at == CAPTURED_AT
    assert [policy.id for policy in snapshot.policies] == ["policy-a", "policy-b"]
    assert [zone.id for zone in snapshot.zones] == ["zone-a", "zone-b"]
    assert snapshot.counts.model_dump() == {
        "policies": 2,
        "zones": 2,
        "firewall_groups": 1,
        "legacy_rules": 0,
    }
    dumped = snapshot.model_dump(mode="json", exclude_none=True)
    assert dumped["captured_at"] == "2026-01-02T03:04:00Z"
    assert dumped["firewall_groups"][0]["members"] == ["192.0.2.10"]


def test_legacy_engine_requires_empty_v2_reads_and_a_legacy_rule():
    snapshot = _snapshot(policies=[], zones=[], firewall_groups=[], legacy_rules=[_legacy()])

    assert snapshot.engine == "legacy"
    assert snapshot.counts.legacy_rules == 1
    assert snapshot.legacy_rules[0].id == "legacy-a"


@pytest.mark.parametrize(
    ("policies", "zones", "legacy_rules"),
    [
        ([], [], []),
        ([_policy()], [], []),
        ([], [_zone()], []),
    ],
    ids=["empty", "policies_without_zones", "zones_without_policies"],
)
def test_indeterminate_engine_is_not_misreported(policies, zones, legacy_rules):
    snapshot = _snapshot(policies=policies, zones=zones, legacy_rules=legacy_rules)

    assert snapshot.engine == "indeterminate"


def test_snapshot_requires_timezone_aware_collection_time():
    with pytest.raises(ValueError, match="timezone-aware"):
        _snapshot(captured_at=datetime(2026, 1, 2, 3, 4))


def test_snapshot_rejects_duplicate_record_ids():
    with pytest.raises(ValueError, match="policies contains duplicate IDs"):
        _snapshot(policies=[_policy("duplicate"), _policy("duplicate")])


def test_diff_ignores_timestamp_counts_and_controller_return_order():
    before = _snapshot()
    after = _snapshot(
        policies=[_policy("policy-a", source="zone-a", destination="zone-b"), _policy()],
        zones=[_zone(), _zone("zone-b")],
        captured_at=CAPTURED_AT + timedelta(minutes=5),
    )
    after = after.model_copy(update={"counts": after.counts.model_copy(update={"policies": 999})})

    assert diff_firewall_snapshots(before, after) == {
        "has_changes": False,
        "engine_change": None,
        "added": [],
        "removed": [],
        "changed": [],
    }


def test_diff_reports_added_removed_and_changed_records():
    before = _snapshot()
    after = _snapshot(
        policies=[_policy("policy-b", action="REJECT"), _policy("policy-c")],
        zones=[_zone("zone-a"), _zone("zone-b"), _zone("zone-c")],
        firewall_groups=[],
        legacy_rules=[_legacy()],
    )

    result = diff_firewall_snapshots(before, after)

    assert result["has_changes"] is True
    assert result["engine_change"] is None
    assert [(item["collection"], item["id"]) for item in result["added"]] == [
        ("policies", "policy-c"),
        ("zones", "zone-c"),
        ("legacy_rules", "legacy-a"),
    ]
    assert [(item["collection"], item["id"]) for item in result["removed"]] == [
        ("policies", "policy-a"),
        ("firewall_groups", "group-a"),
    ]
    assert len(result["changed"]) == 1
    assert result["changed"][0]["collection"] == "policies"
    assert result["changed"][0]["id"] == "policy-b"
    assert result["changed"][0]["before"]["action"] == "ALLOW"
    assert result["changed"][0]["after"]["action"] == "REJECT"


def test_diff_reports_an_engine_change():
    before = _snapshot()
    after = _snapshot(policies=[], zones=[], firewall_groups=[], legacy_rules=[_legacy()])

    result = diff_firewall_snapshots(before, after)

    assert result["has_changes"] is True
    assert result["engine_change"] == {"before": "zone-based", "after": "legacy"}


def test_diff_accepts_serialized_snapshots():
    snapshot = _snapshot().model_dump(mode="json", exclude_none=True)

    assert diff_firewall_snapshots(snapshot, snapshot)["has_changes"] is False


def test_diff_refuses_cross_site_comparison():
    with pytest.raises(ValueError, match="different sites"):
        diff_firewall_snapshots(_snapshot(), _snapshot(site="other"))


def test_diff_refuses_snapshots_of_two_consoles_with_the_same_site_name():
    with pytest.raises(ValueError, match="different consoles"):
        diff_firewall_snapshots(_snapshot(), _snapshot(console=OTHER_CONSOLE))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda payload: payload["policies"].append(dict(payload["policies"][0])), "policies contains duplicate IDs"),
        (lambda payload: payload["zones"][0].pop("id"), "zones contains a record without an ID"),
        (lambda payload: payload["counts"].update(firewall_groups=5), "counts firewall_groups as 5"),
    ],
    ids=["duplicate_id", "missing_id", "wrong_count"],
)
def test_a_snapshot_read_back_from_a_file_gets_the_same_checks(change, message):
    payload = _snapshot().model_dump(mode="json", exclude_none=True)
    change(payload)

    with pytest.raises(ValidationError, match=message):
        FirewallSnapshot.model_validate(payload)
    with pytest.raises(ValidationError, match=message):
        diff_firewall_snapshots(payload, _snapshot())


def test_a_zone_whose_membership_could_not_be_read_is_refused():
    with pytest.raises(ValueError, match="zones without a known membership: zone-b"):
        _snapshot(zones=[_zone(), {"_id": "zone-b", "name": "zone-b"}])


def test_keys_the_snapshot_does_not_keep_are_listed_and_left_out_of_the_comparison():
    def counted(hits):
        policy = _policy("policy-a", source="zone-a", destination="zone-b")
        return policy | {"hits": hits, "last_hit": hits, "match_ip_sec_type": "ANY", "report_flow": False}

    before = _snapshot(policies=[counted(1)], firewall_groups=[_group() | {"site_id": "s1"}])
    after = _snapshot(policies=[counted(250)], firewall_groups=[_group() | {"site_id": "s1"}])

    assert before.unmodeled_keys == {
        "policies": ["hits", "last_hit", "match_ip_sec_type", "report_flow"],
        "firewall_groups": ["site_id"],
    }
    assert diff_firewall_snapshots(before, after)["has_changes"] is False
    assert FirewallSnapshot.model_validate(before.model_dump(mode="json")).unmodeled_keys == before.unmodeled_keys


def test_snapshot_contract_rejects_unknown_top_level_fields():
    payload = _snapshot().model_dump(mode="json", exclude_none=True)
    payload["unexpected"] = "not part of the versioned contract"

    with pytest.raises(ValidationError):
        FirewallSnapshot.model_validate(payload)
