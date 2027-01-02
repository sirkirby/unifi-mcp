"""Unit tests for the Access Policy read/update domain model."""

from __future__ import annotations

from unifi_core.access.models.policies import (
    MUTABLE_FIELDS,
    READ_ONLY_FIELDS,
    Policy,
    to_controller_update,
)


class TestFieldSets:
    def test_mutable_fields_contains_expected(self) -> None:
        for field in ("name", "schedule_id", "door_ids", "user_group_ids", "all_users", "enabled"):
            assert field in MUTABLE_FIELDS, f"Expected {field!r} in MUTABLE_FIELDS"

    def test_mutable_fields_excludes_id(self) -> None:
        assert "id" not in MUTABLE_FIELDS, "'id' should NOT be in MUTABLE_FIELDS"

    def test_read_only_fields_contains_id(self) -> None:
        assert "id" in READ_ONLY_FIELDS, "Expected 'id' in READ_ONLY_FIELDS"

    def test_mutable_and_read_only_are_disjoint(self) -> None:
        overlap = MUTABLE_FIELDS & READ_ONLY_FIELDS
        assert not overlap, f"Fields in both sets: {overlap}"

    def test_mutable_and_read_only_cover_all_model_fields(self) -> None:
        all_fields = frozenset(Policy.model_fields.keys())
        assert MUTABLE_FIELDS | READ_ONLY_FIELDS == all_fields


class TestToControllerUpdate:
    def test_filters_out_read_only_id(self) -> None:
        changes = {"id": "should-be-stripped", "name": "New Name"}
        result = to_controller_update(changes)
        assert "id" not in result
        assert result["name"] == "New Name"

    def test_drops_none_values(self) -> None:
        changes = {"name": None, "schedule_id": "sched-1"}
        result = to_controller_update(changes)
        assert "name" not in result
        assert result["schedule_id"] == "sched-1"

    def test_preserves_boolean_false(self) -> None:
        """``False`` must not be treated as None and silently dropped."""
        changes = {"enabled": False, "name": "Still Active"}
        result = to_controller_update(changes)
        assert result["enabled"] is False
        assert result["name"] == "Still Active"

    def test_drops_unrecognised_keys(self) -> None:
        changes = {"unknown_field": "value", "name": "Valid"}
        result = to_controller_update(changes)
        assert "unknown_field" not in result
        assert result["name"] == "Valid"

    def test_full_mutable_dict_passes_through(self) -> None:
        changes = {
            "name": "Full Update",
            "schedule_id": "sched-99",
            "door_ids": ["d1", "d2"],
            "user_group_ids": ["g1"],
            "enabled": True,
        }
        result = to_controller_update(changes)
        assert result == changes

    def test_empty_list_is_preserved(self) -> None:
        """An explicit empty list is a valid payload (clears all doors)."""
        changes = {"door_ids": []}
        result = to_controller_update(changes)
        assert result["door_ids"] == []

    def test_returns_empty_dict_when_no_mutable_fields(self) -> None:
        changes = {"id": "read-only-only"}
        result = to_controller_update(changes)
        assert result == {}
