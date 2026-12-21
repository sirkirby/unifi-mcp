"""Versioned Network firewall configuration snapshots and deterministic comparisons.

Snapshots are reconstruction and change-verification artifacts, not native UniFi
backup files. They contain the public configuration models rather than opaque
controller state, and collection is fresh but not atomic across the four reads.

A snapshot holds private network details (addresses, subnets, MACs, rule and
group names) and the console's identity. Anyone saving one to disk should treat
the file like any other private configuration.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import ConfigDict, Field, model_validator

from unifi_core.core_model import CoreModel
from unifi_core.network.models.firewall import (
    FirewallGroup,
    FirewallRule,
    FirewallZone,
    LegacyFirewallRule,
    firewall_group_from_controller,
    firewall_zone_from_controller,
    from_controller,
    legacy_firewall_rule_from_controller,
)
from unifi_core.targeting.model import ConsoleIdentity

FIREWALL_SNAPSHOT_SCHEMA_VERSION = 1
_SNAPSHOT_COLLECTIONS = ("policies", "zones", "firewall_groups", "legacy_rules")


class FirewallSnapshotCounts(CoreModel):
    """Retrieved record counts for every snapshot collection."""

    model_config = ConfigDict(extra="forbid")

    policies: int = Field(default=0, ge=0)
    zones: int = Field(default=0, ge=0)
    firewall_groups: int = Field(default=0, ge=0)
    legacy_rules: int = Field(default=0, ge=0)


class FirewallSnapshot(CoreModel):
    """A complete, versioned view of the firewall configuration reads.

    Holds private network details; see the module docstring. Every load checks
    record IDs and counts, whether the snapshot was just collected or read back
    from a file.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = FIREWALL_SNAPSHOT_SCHEMA_VERSION
    captured_at: datetime
    console: ConsoleIdentity
    site: str = Field(min_length=1)
    engine: Literal["zone-based", "legacy", "indeterminate"]
    policies: list[FirewallRule] = Field(default_factory=list)
    zones: list[FirewallZone] = Field(default_factory=list)
    firewall_groups: list[FirewallGroup] = Field(default_factory=list)
    legacy_rules: list[LegacyFirewallRule] = Field(default_factory=list)
    counts: FirewallSnapshotCounts = Field(default_factory=FirewallSnapshotCounts)
    unmodeled_keys: dict[Literal["policies", "zones", "firewall_groups", "legacy_rules"], list[str]] = Field(
        default_factory=dict,
        description=(
            "Controller keys, per collection, that the snapshot does not keep (such as hit counters); "
            "changes to them are not compared"
        ),
    )

    @model_validator(mode="after")
    def _check_records(self) -> FirewallSnapshot:
        for collection in _SNAPSHOT_COLLECTIONS:
            records = getattr(self, collection)
            _check_ids(collection, records)
            if getattr(self.counts, collection) != len(records):
                raise ValueError(
                    f"Firewall snapshot counts {collection} as {getattr(self.counts, collection)}, "
                    f"but holds {len(records)}"
                )
        missing = sorted(zone.id for zone in self.zones if zone.networks is None)
        if missing:
            raise ValueError(f"Firewall snapshot zones without a known membership: {', '.join(missing)}")
        return self


def _policy_sort_key(policy: FirewallRule) -> tuple[Any, ...]:
    source = policy.source or {}
    destination = policy.destination or {}
    return (
        source.get("zone_id") or "",
        destination.get("zone_id") or "",
        policy.index is None,
        policy.index if policy.index is not None else 0,
        policy.id or "",
    )


def _legacy_sort_key(rule: LegacyFirewallRule) -> tuple[Any, ...]:
    return (
        rule.ruleset or "",
        rule.rule_index is None,
        rule.rule_index if rule.rule_index is not None else 0,
        rule.id or "",
    )


def _check_ids(collection: str, records: list[Any]) -> None:
    ids = [record.id for record in records]
    if any(not record_id for record_id in ids):
        raise ValueError(f"Firewall snapshot {collection} contains a record without an ID")
    if len(set(ids)) != len(ids):
        raise ValueError(f"Firewall snapshot {collection} contains duplicate IDs")


class _ReadKeys(dict):
    """A controller record that remembers which keys its model read."""

    def __init__(self, record: dict[str, Any]) -> None:
        super().__init__(record)
        self.read: set[str] = set()

    def get(self, key: Any, default: Any = None) -> Any:
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key: Any) -> Any:
        self.read.add(key)
        return super().__getitem__(key)


def _shape(records: list[Any], shaper: Any, unmodeled: set[str]) -> list[Any]:
    shaped = []
    for record in records:
        raw = record if isinstance(record, dict) else getattr(record, "raw", record)
        tracked = _ReadKeys(raw) if isinstance(raw, dict) else raw
        shaped.append(shaper(tracked))
        if isinstance(tracked, _ReadKeys):
            unmodeled.update(str(key) for key in tracked.keys() - tracked.read)
    return shaped


def firewall_snapshot_from_controller(
    *,
    console: ConsoleIdentity,
    site: str,
    policies: list[Any],
    zones: list[dict[str, Any]],
    firewall_groups: list[dict[str, Any]],
    legacy_rules: list[dict[str, Any]],
    captured_at: datetime | None = None,
) -> FirewallSnapshot:
    """Normalize and deterministically order one fresh set of controller reads."""
    unmodeled: dict[str, set[str]] = {collection: set() for collection in _SNAPSHOT_COLLECTIONS}
    shaped_policies = _shape(policies, from_controller, unmodeled["policies"])
    shaped_zones = _shape(zones, firewall_zone_from_controller, unmodeled["zones"])
    shaped_groups = _shape(firewall_groups, firewall_group_from_controller, unmodeled["firewall_groups"])
    shaped_legacy = _shape(legacy_rules, legacy_firewall_rule_from_controller, unmodeled["legacy_rules"])

    shaped_policies.sort(key=_policy_sort_key)
    shaped_zones.sort(key=lambda zone: zone.id or "")
    shaped_groups.sort(key=lambda group: group.id or "")
    shaped_legacy.sort(key=_legacy_sort_key)

    if shaped_policies and shaped_zones:
        engine = "zone-based"
    elif not shaped_policies and not shaped_zones and shaped_legacy:
        engine = "legacy"
    else:
        engine = "indeterminate"

    if captured_at is None:
        captured_at = datetime.now(timezone.utc)
    elif captured_at.tzinfo is None:
        raise ValueError("Firewall snapshot captured_at must be timezone-aware")

    return FirewallSnapshot(
        captured_at=captured_at.astimezone(timezone.utc),
        console=console,
        site=site,
        engine=engine,
        policies=shaped_policies,
        zones=shaped_zones,
        firewall_groups=shaped_groups,
        legacy_rules=shaped_legacy,
        counts=FirewallSnapshotCounts(
            policies=len(shaped_policies),
            zones=len(shaped_zones),
            firewall_groups=len(shaped_groups),
            legacy_rules=len(shaped_legacy),
        ),
        unmodeled_keys={collection: sorted(keys) for collection, keys in unmodeled.items() if keys},
    )


def _validated_snapshot(value: FirewallSnapshot | dict[str, Any]) -> FirewallSnapshot:
    return value if isinstance(value, FirewallSnapshot) else FirewallSnapshot.model_validate(value)


def _collection_map(snapshot: FirewallSnapshot, collection: str) -> dict[str, dict[str, Any]]:
    records = getattr(snapshot, collection)
    return {
        record.id: record.model_dump(mode="json", exclude_none=True)
        for record in records
        if isinstance(record.id, str) and record.id
    }


def diff_firewall_snapshots(
    before: FirewallSnapshot | dict[str, Any],
    after: FirewallSnapshot | dict[str, Any],
) -> dict[str, Any]:
    """Return added, removed and changed records, ignoring timestamps and counts.

    The two snapshots must describe the same site of the same console and use the
    supported schema. Collection and record order in the source documents does not
    affect the result. Keys listed in ``unmodeled_keys`` are not compared.
    """
    old = _validated_snapshot(before)
    new = _validated_snapshot(after)
    if old.console != new.console:
        raise ValueError("Firewall snapshots from different consoles cannot be compared")
    if old.site != new.site:
        raise ValueError("Firewall snapshots from different sites cannot be compared")

    result: dict[str, Any] = {
        "has_changes": False,
        "engine_change": None,
        "added": [],
        "removed": [],
        "changed": [],
    }
    if old.engine != new.engine:
        result["engine_change"] = {"before": old.engine, "after": new.engine}

    for collection in _SNAPSHOT_COLLECTIONS:
        old_records = _collection_map(old, collection)
        new_records = _collection_map(new, collection)
        for record_id in sorted(new_records.keys() - old_records.keys()):
            result["added"].append({"collection": collection, "id": record_id, "value": new_records[record_id]})
        for record_id in sorted(old_records.keys() - new_records.keys()):
            result["removed"].append({"collection": collection, "id": record_id, "value": old_records[record_id]})
        for record_id in sorted(old_records.keys() & new_records.keys()):
            if old_records[record_id] != new_records[record_id]:
                result["changed"].append(
                    {
                        "collection": collection,
                        "id": record_id,
                        "before": old_records[record_id],
                        "after": new_records[record_id],
                    }
                )

    result["has_changes"] = bool(result["engine_change"] or result["added"] or result["removed"] or result["changed"])
    return result


def _record_name(record: dict[str, Any]) -> str | None:
    name = record.get("name")
    return name if isinstance(name, str) and name else None


def compact_firewall_diff(diff: dict[str, Any]) -> dict[str, Any]:
    """Cut a :func:`diff_firewall_snapshots` result down to what changed.

    Added and removed records stay whole, since recreating a removed one needs
    all of it. A changed record keeps its name and only the top-level fields
    that differ, each as ``{"before": ..., "after": ...}`` (``None`` when the
    field is absent on that side).
    """
    changed = []
    for item in diff["changed"]:
        before, after = item["before"], item["after"]
        fields = {
            key: {"before": before.get(key), "after": after.get(key)}
            for key in sorted(before.keys() | after.keys())
            if before.get(key) != after.get(key)
        }
        entry: dict[str, Any] = {"collection": item["collection"], "id": item["id"]}
        name = _record_name(after) or _record_name(before)
        if name:
            entry["name"] = name
        entry["fields"] = fields
        changed.append(entry)

    def whole(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for item in items:
            entry: dict[str, Any] = {"collection": item["collection"], "id": item["id"]}
            name = _record_name(item["value"])
            if name:
                entry["name"] = name
            entry["value"] = item["value"]
            out.append(entry)
        return out

    return {
        "has_changes": diff["has_changes"],
        "engine_change": diff["engine_change"],
        "added": whole(diff["added"]),
        "removed": whole(diff["removed"]),
        "changed": changed,
    }
