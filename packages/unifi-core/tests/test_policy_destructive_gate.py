"""Tests for the destructive gate that data-erasing tools need on top of their action gate."""

import logging
import os

import pytest
from unifi_core.policy_gate import (
    DESTRUCTIVE_GATE_ACTION,
    PolicyGateChecker,
    check_unknown_policy_env_vars,
    log_destructive_gates,
)

LOGGER = logging.getLogger("unifi_core.policy_gate")
DRIVE_MAP = {"storage": "storage", "nfs_connection": "nfs_connections"}


@pytest.fixture(autouse=True)
def _clear_policy_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("UNIFI_POLICY_", "UNIFI_PERMISSIONS_")) or key.endswith("READ_ONLY"):
            monkeypatch.delenv(key)


@pytest.fixture
def checker():
    return PolicyGateChecker("drive", DRIVE_MAP)


def test_unset_denies(checker):
    assert checker.check_destructive("storage") is False


def test_server_level_true_allows(checker, monkeypatch):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    assert checker.check_destructive("storage") is True


def test_category_level_true_allows(checker, monkeypatch):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_STORAGE_DESTRUCTIVE", "true")
    assert checker.check_destructive("storage") is True


def test_category_false_overrides_server_true(checker, monkeypatch):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_STORAGE_DESTRUCTIVE", "false")
    assert checker.check_destructive("storage") is False


def test_empty_category_value_falls_through_to_server(checker, monkeypatch):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_STORAGE_DESTRUCTIVE", "  ")
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    assert checker.check_destructive("storage") is True


@pytest.mark.parametrize("var", ["UNIFI_READ_ONLY", "UNIFI_DRIVE_READ_ONLY"])
def test_read_only_wins(checker, monkeypatch, var):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    monkeypatch.setenv(var, "true")
    assert checker.check_destructive("storage") is False
    assert "read-only mode" in checker.destructive_denial_message("storage")


@pytest.mark.parametrize("value", ["ture", "enabled", "2"])
def test_unrecognized_value_denies_and_warns(checker, monkeypatch, caplog, value):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", value)
    with caplog.at_level(logging.WARNING, logger="unifi_core.policy_gate"):
        assert checker.check_destructive("storage") is False
    assert "UNIFI_POLICY_DRIVE_DESTRUCTIVE" in caplog.text


def test_there_is_no_global_level(checker, monkeypatch):
    monkeypatch.setenv("UNIFI_POLICY_DESTRUCTIVE", "true")
    assert checker.check_destructive("storage") is False


@pytest.mark.parametrize(
    "var",
    [
        "UNIFI_POLICY_DRIVE_CREATE",
        "UNIFI_POLICY_DRIVE_UPDATE",
        "UNIFI_POLICY_DRIVE_STORAGE_CREATE",
        "UNIFI_POLICY_CREATE",
        "UNIFI_PERMISSIONS_STORAGE_DESTRUCTIVE",
    ],
)
def test_action_and_legacy_gates_never_enable_it(checker, monkeypatch, var):
    monkeypatch.setenv(var, "true")
    assert checker.check_destructive("storage") is False


def test_other_server_does_not_enable_it(checker, monkeypatch):
    monkeypatch.setenv("UNIFI_POLICY_NETWORK_DESTRUCTIVE", "true")
    assert checker.check_destructive("storage") is False


def test_env_var_names_resolve_the_category():
    checker = PolicyGateChecker("drive", {"shared_drive": "shared_drives"})
    assert checker.destructive_env_var_names("shared_drive") == [
        "UNIFI_POLICY_DRIVE_SHARED_DRIVES_DESTRUCTIVE",
        "UNIFI_POLICY_DRIVE_DESTRUCTIVE",
    ]


def test_denial_message_names_both_variables(checker):
    message = checker.destructive_denial_message("storage")
    assert "UNIFI_POLICY_DRIVE_DESTRUCTIVE=true" in message
    assert "UNIFI_POLICY_DRIVE_STORAGE_DESTRUCTIVE=true" in message
    assert "erases data" in message


def test_startup_scan_accepts_destructive_names_for_a_category_with_an_erasing_tool(monkeypatch, caplog):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "false")
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_STORAGE_DESTRUCTIVE", "false")
    gates = [("storage", "create"), ("storage", DESTRUCTIVE_GATE_ACTION)]
    with caplog.at_level(logging.WARNING, logger="unifi_core.policy_gate"):
        unknown = check_unknown_policy_env_vars("drive", LOGGER, gates, DRIVE_MAP)
    assert unknown == []


def test_startup_scan_flags_destructive_names_where_no_tool_erases(monkeypatch, caplog):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_NFS_CONNECTIONS_DESTRUCTIVE", "true")
    monkeypatch.setenv("UNIFI_POLICY_DESTRUCTIVE", "true")
    gates = [("storage", "create"), ("nfs_connection", "create"), ("storage", DESTRUCTIVE_GATE_ACTION)]
    with caplog.at_level(logging.WARNING, logger="unifi_core.policy_gate"):
        unknown = check_unknown_policy_env_vars("drive", LOGGER, gates, DRIVE_MAP)
    assert unknown == ["UNIFI_POLICY_DESTRUCTIVE", "UNIFI_POLICY_DRIVE_NFS_CONNECTIONS_DESTRUCTIVE"]


def test_startup_scan_with_no_erasing_tool_flags_the_server_variable(monkeypatch, caplog):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    with caplog.at_level(logging.WARNING, logger="unifi_core.policy_gate"):
        unknown = check_unknown_policy_env_vars("drive", LOGGER, [("storage", "create")], DRIVE_MAP)
    assert unknown == ["UNIFI_POLICY_DRIVE_DESTRUCTIVE"]


def test_startup_logs_once_when_enabled(monkeypatch, caplog):
    monkeypatch.setenv("UNIFI_POLICY_DRIVE_DESTRUCTIVE", "true")
    with caplog.at_level(logging.INFO, logger="unifi_core.policy_gate"):
        enabled = log_destructive_gates("drive", ["storage", "storage"], LOGGER, DRIVE_MAP)
    assert enabled == ["storage"]
    assert caplog.text.count("Data-erasing tools are enabled for drive") == 1


def test_startup_is_silent_when_disabled(caplog):
    with caplog.at_level(logging.INFO, logger="unifi_core.policy_gate"):
        assert log_destructive_gates("drive", ["storage"], LOGGER, DRIVE_MAP) == []
    assert "Data-erasing" not in caplog.text
