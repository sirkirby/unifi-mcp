"""A retention change that would make the controller delete auto backups is detected."""

from __future__ import annotations

from unifi_core.network.models.system import autobackup_prune_refusal

NOW = 1_800_000_000.0
DAY = 86400


def _autos(*ages_in_days: float, unit_ms: bool = True) -> list[dict]:
    backups = []
    for i, age in enumerate(ages_in_days):
        stamp = NOW - age * DAY
        backups.append({"filename": f"autobackup_{i}.unf", "time": int(stamp * 1000) if unit_ms else int(stamp)})
    return backups


CURRENT = {"autobackup_days": 0, "autobackup_max_files": 10}


def test_lowering_max_files_below_the_count_is_refused():
    reason = autobackup_prune_refusal(CURRENT, {"autobackup_max_files": 3}, _autos(1, 2, 3, 4, 5), NOW)
    assert reason and "delete 2 of its 5" in reason
    assert "UNIFI_POLICY_NETWORK_SYSTEM_DESTRUCTIVE" in reason


def test_max_files_at_or_above_the_count_passes():
    assert autobackup_prune_refusal(CURRENT, {"autobackup_max_files": 5}, _autos(1, 2, 3, 4, 5), NOW) is None


def test_zero_max_files_prunes_everything():
    reason = autobackup_prune_refusal(CURRENT, {"autobackup_max_files": 0}, _autos(1, 2), NOW)
    assert reason and "delete 2 of its 2" in reason


def test_a_day_limit_that_drops_old_backups_is_refused():
    reason = autobackup_prune_refusal(CURRENT, {"autobackup_days": 7}, _autos(1, 3, 10, 30), NOW)
    assert reason and "delete 2 of its 4" in reason


def test_a_day_limit_that_keeps_every_backup_passes():
    assert autobackup_prune_refusal(CURRENT, {"autobackup_days": 60}, _autos(1, 3, 10, 30), NOW) is None


def test_second_resolution_timestamps_are_read_too():
    reason = autobackup_prune_refusal(CURRENT, {"autobackup_days": 7}, _autos(1, 10, unit_ms=False), NOW)
    assert reason and "delete 1 of its 2" in reason


def test_an_unknown_age_counts_as_pruned_by_a_day_limit():
    backups = [{"filename": "autobackup_x.unf"}]
    assert autobackup_prune_refusal(CURRENT, {"autobackup_days": 30}, backups, NOW) is not None


def test_turning_off_the_day_limit_falls_back_to_max_files():
    current = {"autobackup_days": 30, "autobackup_max_files": 2}
    reason = autobackup_prune_refusal(current, {"autobackup_days": 0}, _autos(1, 2, 3), NOW)
    assert reason and "delete 1 of its 3" in reason


def test_manual_backups_are_not_counted():
    backups = [{"filename": "backup_manual.unf", "time": 1}, *_autos(1)]
    assert autobackup_prune_refusal(CURRENT, {"autobackup_max_files": 1}, backups, NOW) is None


def test_a_change_that_does_not_touch_retention_is_not_checked():
    current = {"autobackup_days": 1, "autobackup_max_files": 1}
    assert autobackup_prune_refusal(current, {"autobackup_enabled": False}, _autos(5, 6, 7), NOW) is None


def test_no_auto_backups_means_nothing_to_prune():
    assert autobackup_prune_refusal(CURRENT, {"autobackup_max_files": 1}, [], NOW) is None
