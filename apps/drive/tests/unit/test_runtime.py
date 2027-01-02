"""Runtime singletons, manifest contents and categories."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

from unifi_drive_mcp import runtime
from unifi_drive_mcp.bootstrap import load_config
from unifi_drive_mcp.categories import DRIVE_CATEGORY_MAP, TOOL_MODULE_MAP

MANIFEST = json.loads((Path(runtime.__file__).parent / "tools_manifest.json").read_text(encoding="utf-8"))

READ_TOOLS = {
    "drive_get_system_info",
    "drive_list_storage_pools",
    "drive_list_disks",
    "drive_list_shared_drives",
    "drive_get_shared_drive",
    "drive_get_file_services",
    "drive_list_nfs_connections",
    "drive_list_logs",
    "drive_get_storage_usage",
    "drive_get_smb_advanced_settings",
    "drive_get_rsync_settings",
    "drive_get_network_throughput",
    "drive_get_fan_profile",
    "drive_get_disk_stats",
    "drive_get_snapshot_overview",
    "drive_list_snapshots",
    "drive_list_users",
    "drive_list_groups",
}
WRITE_TOOLS = {
    "drive_set_file_service",
    "drive_add_nfs_connection",
    "drive_update_nfs_connection",
    "drive_remove_nfs_connection",
    "drive_create_shared_drive",
}


def test_test_session_runs_unconfigured():
    assert runtime.connection_manager.configured is False


def test_bundled_config_carries_no_credential_or_host():
    assert runtime.config.unifi.host == ""
    assert runtime.config.unifi.username == ""
    assert runtime.config.unifi.password == ""


def test_gateway_credentials_and_pin_are_not_used_for_the_nas(monkeypatch):
    monkeypatch.delenv("CONFIG_PATH", raising=False)
    monkeypatch.setenv("UNIFI_HOST", "192.0.2.1")
    monkeypatch.setenv("UNIFI_USERNAME", "gateway-admin")
    monkeypatch.setenv("UNIFI_PASSWORD", "gateway-password")
    monkeypatch.setenv("UNIFI_PORT", "8443")
    monkeypatch.setenv("UNIFI_SSL_FINGERPRINT", "AA" * 32)

    cfg = load_config()

    assert (cfg.unifi.host, cfg.unifi.username, cfg.unifi.password) == ("", "", "")
    assert int(cfg.unifi.port) == 443
    assert runtime._ssl_fingerprint(cfg.unifi) is None


def test_drive_level_credentials_and_pin_are_used(monkeypatch):
    monkeypatch.delenv("CONFIG_PATH", raising=False)
    monkeypatch.setenv("UNIFI_DRIVE_HOST", "192.0.2.10")
    monkeypatch.setenv("UNIFI_DRIVE_USERNAME", "nas-user")
    monkeypatch.setenv("UNIFI_DRIVE_PASSWORD", "nas-password")
    monkeypatch.setenv("UNIFI_DRIVE_SSL_FINGERPRINT", "BB" * 32)

    cfg = load_config()

    assert (cfg.unifi.host, cfg.unifi.username, cfg.unifi.password) == ("192.0.2.10", "nas-user", "nas-password")
    assert runtime._ssl_fingerprint(cfg.unifi) == "BB" * 32


def test_manifest_lists_exactly_the_drive_tools():
    assert set(TOOL_MODULE_MAP) == READ_TOOLS | WRITE_TOOLS
    assert "drive_get_support_bundle" not in {tool["name"] for tool in MANIFEST["tools"]}


def test_read_tools_are_read_only_and_categorized():
    tools = {tool["name"]: tool for tool in MANIFEST["tools"]}
    for name in READ_TOOLS:
        assert tools[name]["annotations"] == {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False}
        assert tools[name]["permission_action"] == "read"
        assert tools[name]["permission_category"] in DRIVE_CATEGORY_MAP


def test_write_tools_preview_first_and_only_a_new_empty_share_is_ordinary():
    tools = {tool["name"]: tool for tool in MANIFEST["tools"]}
    for name in WRITE_TOOLS:
        tool = tools[name]
        assert tool["annotations"]["readOnlyHint"] is False, name
        assert "confirm" in tool["schema"]["input"]["properties"], name
        assert tool["permission_category"] in DRIVE_CATEGORY_MAP, name
        # Every other write changes who can reach stored data, or cuts someone off from it.
        expected = name != "drive_create_shared_drive"
        assert tool["annotations"]["destructiveHint"] is expected, name


def test_no_tool_erases_or_deletes_storage():
    names = {tool["name"] for tool in MANIFEST["tools"]}
    assert not any(word in name for name in names for word in ("erase", "delete", "format", "wipe"))


def test_titles_spell_acronyms():
    titles = {tool["name"]: tool["title"] for tool in MANIFEST["tools"]}
    assert titles["drive_list_nfs_connections"] == "List NFS Connections"


def test_unverified_nas_warning_names_only_drives_own_pin(monkeypatch, caplog):
    # UNIFI_SSL_FINGERPRINT pins the gateway; telling the operator to set it for the NAS would not work.
    cfg = SimpleNamespace(unifi={"host": "192.0.2.10", "verify_ssl": False, "username": "u", "password": "p"})
    monkeypatch.setattr(runtime, "get_config", lambda: cfg)
    monkeypatch.setattr(runtime, "_ssl_fingerprint", lambda _cfg: None)

    with caplog.at_level(logging.WARNING):
        runtime.get_connection_manager.__wrapped__()

    assert "UNIFI_DRIVE_SSL_FINGERPRINT" in caplog.text
    assert "UNIFI_SSL_FINGERPRINT" not in caplog.text.replace("UNIFI_DRIVE_SSL_FINGERPRINT", "")
