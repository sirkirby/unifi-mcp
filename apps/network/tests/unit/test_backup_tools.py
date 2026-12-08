"""Tests for backup management tools in SystemManager.

Tests list, create, delete backups and auto-backup settings.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from unifi_core.redaction import REDACTED


class TestBackupTools:
    """Tests for backup-related SystemManager methods."""

    @pytest.fixture
    def mock_connection(self):
        """Create a mock ConnectionManager."""
        conn = MagicMock()
        conn.site = "default"
        conn.request = AsyncMock()
        conn.get_cached = MagicMock(return_value=None)
        conn._update_cache = MagicMock()
        conn._invalidate_cache = MagicMock()
        conn.ensure_connected = AsyncMock(return_value=True)
        return conn

    @pytest.fixture
    def system_manager(self, mock_connection):
        """Create a SystemManager with mocked connection."""
        from unifi_core.network.managers.system_manager import SystemManager

        mgr = SystemManager(mock_connection)
        return mgr

    # ---- Create Backup ----

    @pytest.mark.asyncio
    async def test_create_backup_list_response(self, system_manager, mock_connection):
        """Test create_backup handles list response with URL."""
        mock_connection.request.return_value = [{"url": "/dl/backup/10.1.89.unf"}]

        result = await system_manager.create_backup()

        assert result is not None
        assert result["url"] == "/dl/backup/10.1.89.unf"

    @pytest.mark.asyncio
    async def test_create_backup_dict_response(self, system_manager, mock_connection):
        """Test create_backup handles dict response with URL."""
        mock_connection.request.return_value = {"url": "/dl/backup/10.1.89.unf"}

        result = await system_manager.create_backup()

        assert result is not None
        assert result["url"] == "/dl/backup/10.1.89.unf"

    @pytest.mark.asyncio
    async def test_create_backup_unexpected_response(self, system_manager, mock_connection):
        """Test create_backup returns None on unexpected response."""
        mock_connection.request.return_value = {"no_url": True}

        result = await system_manager.create_backup()

        assert result is None

    # ---- List Backups ----

    @pytest.mark.asyncio
    async def test_list_backups_handles_dict_response(self, system_manager, mock_connection):
        """Test list_backups handles dict with data key."""
        mock_connection.request.return_value = {"data": [{"filename": "backup.unf"}]}

        result = await system_manager.list_backups()

        assert len(result) == 1

    # ---- Delete Backup ----

    @pytest.mark.asyncio
    async def test_delete_backup_success(self, system_manager, mock_connection):
        """Test delete_backup sends correct command."""
        mock_connection.request.return_value = {}

        result = await system_manager.delete_backup("autobackup_1.unf")

        assert result is True
        call_args = mock_connection.request.call_args
        api_req = call_args[0][0]
        assert api_req.path == "/cmd/backup"
        assert api_req.data["cmd"] == "delete-backup"
        assert api_req.data["filename"] == "autobackup_1.unf"

    # ---- Auto-Backup Settings ----

    @pytest.mark.asyncio
    async def test_get_autobackup_settings(self, system_manager, mock_connection):
        """Test get_autobackup_settings returns filtered settings."""
        mock_connection.request.return_value = [
            {
                "_id": "abc123",
                "autobackup_enabled": True,
                "autobackup_cron_expr": "0 2 * * *",
                "autobackup_days": 30,
                "autobackup_max_files": 10,
                "autobackup_timezone": "America/Denver",
                "autobackup_cloud_enabled": True,
                "other_field": "ignored",
            }
        ]

        result = await system_manager.get_autobackup_settings()

        assert result["autobackup_enabled"] is True
        assert result["autobackup_cron_expr"] == "0 2 * * *"
        assert result["autobackup_max_files"] == 10
        assert result["autobackup_cloud_enabled"] is True
        assert "other_field" not in result

    @pytest.mark.asyncio
    async def test_get_autobackup_settings_empty(self, system_manager, mock_connection):
        """Test get_autobackup_settings returns empty dict when no settings."""
        mock_connection.request.return_value = []

        result = await system_manager.get_autobackup_settings()

        assert result == {}

    @pytest.mark.asyncio
    async def test_update_autobackup_settings_success(self, system_manager, mock_connection):
        """Test update_autobackup_settings calls update_settings."""
        # First call: get_settings (for update_settings internal fetch-merge)
        # Second call: the actual PUT (returns list = success)
        mock_connection.request.side_effect = [
            [{"_id": "abc123", "autobackup_enabled": False}],
            [{"_id": "abc123", "autobackup_enabled": True}],
        ]

        result = await system_manager.update_autobackup_settings({"autobackup_enabled": True})

        assert result is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method, args",
        [
            ("create_backup", ()),
            ("list_backups", ()),
            ("delete_backup", ("nonexistent.unf",)),
            ("update_autobackup_settings", ({"autobackup_enabled": True},)),
        ],
    )
    async def test_controller_errors_propagate(self, system_manager, mock_connection, method, args):
        mock_connection.request.side_effect = Exception("Connection failed")

        with pytest.raises(Exception):
            await getattr(system_manager, method)(*args)

    # ---- API Path Verification ----

    @pytest.mark.asyncio
    async def test_list_backups_uses_correct_path(self, system_manager, mock_connection):
        """Test list_backups uses POST /cmd/backup with list-backups command and returns the backups."""
        mock_connection.request.return_value = [
            {"filename": "autobackup_1.unf", "datetime": "2026-03-28", "size": 28000000},
            {"filename": "autobackup_2.unf", "datetime": "2026-03-27", "size": 27500000},
        ]

        result = await system_manager.list_backups()

        assert len(result) == 2
        assert result[0]["filename"] == "autobackup_1.unf"
        api_req = mock_connection.request.call_args[0][0]
        assert api_req.path == "/cmd/backup"
        assert api_req.method == "post"
        assert api_req.data["cmd"] == "list-backups"


class TestAutoBackupTools:
    """Tests for the auto-backup update preview."""

    @pytest.mark.asyncio
    async def test_update_autobackup_settings_preview_shows_current_values(self, monkeypatch):
        """The preview must diff against the live settings, not against an empty dict."""
        from unifi_network_mcp.tools import system

        mock_mgr = MagicMock()
        mock_mgr._connection.site = "default"
        mock_mgr.get_autobackup_settings = AsyncMock(
            return_value={
                "autobackup_enabled": True,
                "autobackup_cron_expr": "0 2 * * *",
                "autobackup_days": 30,
                "autobackup_max_files": 10,
                "autobackup_timezone": "America/Denver",
                "autobackup_cloud_enabled": False,
            }
        )
        mock_mgr.check_autobackup_retention = AsyncMock()
        monkeypatch.setattr(system, "system_manager", mock_mgr)

        result = await system.update_autobackup_settings(
            update_data={"autobackup_max_files": 5, "autobackup_cron_expr": "30 0 * * 0"},
            confirm=False,
        )

        mock_mgr.check_autobackup_retention.assert_awaited_once()
        assert result["success"] is True
        assert result["requires_confirmation"] is True
        assert result["preview"]["current"]["autobackup_max_files"] == 10
        assert result["preview"]["current"]["autobackup_cron_expr"] == "0 2 * * *"
        assert result["preview"]["proposed"]["autobackup_max_files"] == 5
        assert result["preview"]["proposed"]["autobackup_cron_expr"] == "30 0 * * 0"

    @pytest.mark.asyncio
    async def test_a_pruning_retention_is_refused_in_the_preview(self, monkeypatch):
        from unifi_core.exceptions import UniFiValidationError
        from unifi_network_mcp.tools import system

        mock_mgr = MagicMock()
        mock_mgr.check_autobackup_retention = AsyncMock(side_effect=UniFiValidationError("would delete 3 of 5"))
        mock_mgr.get_autobackup_settings = AsyncMock()
        monkeypatch.setattr(system, "system_manager", mock_mgr)

        result = await system.update_autobackup_settings(update_data={"autobackup_max_files": 2}, confirm=False)

        assert result == {"success": False, "error": "would delete 3 of 5"}
        mock_mgr.get_autobackup_settings.assert_not_awaited()


class TestAutoBackupRetentionRefusal:
    """Core refuses a retention change that would prune backups unless the destructive gate is open."""

    @pytest.fixture(autouse=True)
    def _no_policy_env(self, monkeypatch):
        import os

        for key in list(os.environ):
            if key.startswith(("UNIFI_POLICY_", "UNIFI_READ_ONLY", "UNIFI_NETWORK_READ_ONLY")):
                monkeypatch.delenv(key)

    @pytest.fixture
    def manager(self):
        from unifi_core.network.managers.system_manager import SystemManager

        conn = MagicMock()
        conn.site = "default"
        conn.request = AsyncMock()
        mgr = SystemManager(conn)
        mgr.get_autobackup_settings = AsyncMock(return_value={"autobackup_days": 0, "autobackup_max_files": 10})
        mgr.list_backups = AsyncMock(
            return_value=[{"filename": f"autobackup_{i}.unf", "time": 1_700_000_000_000 + i} for i in range(5)]
        )
        mgr.update_settings = AsyncMock(return_value=True)
        return mgr

    @pytest.mark.asyncio
    async def test_lowering_max_files_below_the_backups_held_is_refused(self, manager):
        from unifi_core.exceptions import UniFiValidationError

        with pytest.raises(UniFiValidationError, match="delete 3 of its 5"):
            await manager.update_autobackup_settings({"autobackup_max_files": 2})
        manager.update_settings.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_destructive_gate_allows_it(self, manager, monkeypatch):
        monkeypatch.setenv("UNIFI_POLICY_NETWORK_SYSTEM_DESTRUCTIVE", "true")

        assert await manager.update_autobackup_settings({"autobackup_max_files": 2}) is True
        manager.list_backups.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_action_gate_does_not(self, manager, monkeypatch):
        from unifi_core.exceptions import UniFiValidationError

        monkeypatch.setenv("UNIFI_POLICY_NETWORK_SYSTEM_UPDATE", "true")
        monkeypatch.setenv("UNIFI_POLICY_NETWORK_SYSTEM_DELETE", "true")

        with pytest.raises(UniFiValidationError):
            await manager.update_autobackup_settings({"autobackup_max_files": 2})

    @pytest.mark.asyncio
    async def test_a_retention_that_keeps_every_backup_passes(self, manager):
        assert await manager.update_autobackup_settings({"autobackup_max_files": 5}) is True

    @pytest.mark.asyncio
    async def test_other_fields_are_not_checked(self, manager):
        assert await manager.update_autobackup_settings({"autobackup_enabled": False}) is True
        manager.list_backups.assert_not_awaited()


class TestSnmpTools:
    """Tests for SNMP tool response redaction."""

    @pytest.mark.asyncio
    async def test_get_snmp_settings_redacts_community(self, monkeypatch):
        from unifi_network_mcp.tools import system

        mock_mgr = MagicMock()
        mock_mgr._connection.site = "default"
        mock_mgr.get_settings = AsyncMock(return_value=[{"enabled": True, "community": "public", "port": 161}])
        monkeypatch.setattr(system, "system_manager", mock_mgr)

        result = await system.get_snmp_settings()

        assert result["success"] is True
        assert result["snmp_settings"]["community"] == REDACTED

    @pytest.mark.asyncio
    async def test_update_snmp_settings_preview_redacts_community(self, monkeypatch):
        from unifi_network_mcp.tools import system

        mock_mgr = MagicMock()
        mock_mgr._connection.site = "default"
        mock_mgr.get_settings = AsyncMock(return_value=[{"enabled": False, "community": "public", "port": 161}])
        monkeypatch.setattr(system, "system_manager", mock_mgr)

        result = await system.update_snmp_settings(enabled=True, community="private", confirm=False)

        assert result["success"] is True
        assert result["preview"]["current"]["enabled"] is False
        assert result["preview"]["current"]["community"] == REDACTED
        assert result["preview"]["proposed"]["community"] == REDACTED

    @pytest.mark.asyncio
    async def test_get_snmp_settings_policy_disabled_returns_community(self, monkeypatch):
        from unifi_network_mcp.tools import system

        mock_mgr = MagicMock()
        mock_mgr._connection.site = "default"
        mock_mgr.get_settings = AsyncMock(return_value=[{"enabled": True, "community": "public", "port": 161}])
        monkeypatch.setattr(system, "system_manager", mock_mgr)
        monkeypatch.setenv("UNIFI_NETWORK_REDACT_SENSITIVE_FIELDS", "false")

        result = await system.get_snmp_settings()

        assert result["snmp_settings"]["community"] == "public"

    # Redaction-marker write-back (community="***REDACTED***") is rejected
    # centrally at the MCP dispatch boundary (StrictKwargFastMCP.call_tool),
    # covered in the unifi-mcp-shared strict_dispatch tests.

    @pytest.mark.asyncio
    async def test_update_snmp_settings_confirm_redacts_community(self, monkeypatch):
        from unifi_network_mcp.tools import system

        mock_mgr = MagicMock()
        mock_mgr._connection.site = "default"
        mock_mgr.update_settings = AsyncMock(return_value=True)
        monkeypatch.setattr(system, "system_manager", mock_mgr)

        result = await system.update_snmp_settings(enabled=True, community="private", confirm=True)

        assert result["success"] is True
        assert result["snmp_settings"]["community"] == REDACTED


class TestSnmpV3Tools:
    """SNMPv3 is a second service on the same record; the tools must show it
    and set it, and the v3 password must never come back in clear."""

    RECORD = [
        {"enabled": True, "community": "public", "enabledV3": True, "username": "monitor", "x_password": "v3-secret"}
    ]

    def _manager(self, monkeypatch, *, update_ok=True):
        from unifi_network_mcp.tools import system

        mgr = MagicMock()
        mgr._connection.site = "default"
        mgr.get_settings = AsyncMock(return_value=self.RECORD)
        mgr.update_settings = AsyncMock(return_value=update_ok)
        monkeypatch.setattr(system, "system_manager", mgr)
        return system, mgr

    @pytest.mark.asyncio
    async def test_get_surfaces_v3_and_redacts_the_password(self, monkeypatch):
        system, _ = self._manager(monkeypatch)

        result = await system.get_snmp_settings()

        settings = result["snmp_settings"]
        assert settings["enabled_v3"] is True
        assert settings["username"] == "monitor"
        assert settings["x_password"] == REDACTED
        assert "v3-secret" not in repr(result)

    @pytest.mark.asyncio
    async def test_get_policy_disabled_returns_raw_password(self, monkeypatch):
        system, _ = self._manager(monkeypatch)
        monkeypatch.setenv("UNIFI_NETWORK_REDACT_SENSITIVE_FIELDS", "false")

        result = await system.get_snmp_settings()

        assert result["snmp_settings"]["x_password"] == "v3-secret"

    @pytest.mark.asyncio
    async def test_preview_shows_current_v3_state_and_redacts_both_passwords(self, monkeypatch):
        system, _ = self._manager(monkeypatch)

        result = await system.update_snmp_settings(enabled_v3=False, username="ro", x_password="new", confirm=False)

        assert result["requires_confirmation"] is True
        assert result["preview"]["current"]["enabled_v3"] is True
        assert result["preview"]["current"]["x_password"] == REDACTED
        assert result["preview"]["proposed"] == {"enabled_v3": False, "username": "ro", "x_password": REDACTED}
        assert "new" not in repr(result["preview"]) and "v3-secret" not in repr(result)

    @pytest.mark.asyncio
    async def test_preview_policy_disabled_shows_the_proposed_password(self, monkeypatch):
        system, _ = self._manager(monkeypatch)
        monkeypatch.setenv("UNIFI_NETWORK_REDACT_SENSITIVE_FIELDS", "false")

        result = await system.update_snmp_settings(x_password="new", confirm=False)

        assert result["preview"]["proposed"]["x_password"] == "new"

    @pytest.mark.asyncio
    async def test_confirm_sends_controller_keys_and_echoes_model_keys(self, monkeypatch):
        system, mgr = self._manager(monkeypatch)

        result = await system.update_snmp_settings(enabled_v3=True, username="ro", x_password="new", confirm=True)

        mgr.update_settings.assert_awaited_once_with("snmp", {"enabledV3": True, "username": "ro", "x_password": "new"})
        assert result["success"] is True
        assert result["snmp_settings"] == {"enabled_v3": True, "username": "ro", "x_password": REDACTED}

    @pytest.mark.asyncio
    async def test_no_fields_is_rejected(self, monkeypatch):
        system, mgr = self._manager(monkeypatch)

        result = await system.update_snmp_settings(confirm=True)

        assert result["success"] is False
        mgr.update_settings.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_controller_error_text_is_not_echoed_or_logged(self, monkeypatch, caplog):
        """The PUT body carries a password; a controller validation error can
        quote the document it rejected."""
        import logging

        system, mgr = self._manager(monkeypatch)
        mgr.update_settings = AsyncMock(side_effect=RuntimeError("invalid document: x_password=hunter2"))

        with caplog.at_level(logging.DEBUG, logger="unifi-network-mcp"):
            result = await system.update_snmp_settings(x_password="hunter2", confirm=True)

        assert result["success"] is False
        assert "hunter2" not in result["error"]
        assert "RuntimeError" in result["error"]
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert errors and "hunter2" not in caplog.text
        assert all(r.exc_info is None for r in caplog.records)

    @pytest.mark.asyncio
    async def test_controller_error_code_is_reported(self, monkeypatch):
        """A controller api.err.* answer is the actionable part; the body (which
        can quote the rejected document) is not."""
        from aiounifi.errors import AiounifiException

        system, mgr = self._manager(monkeypatch)
        mgr.update_settings = AsyncMock(
            side_effect=AiounifiException(
                {"meta": {"rc": "error", "msg": "api.err.InvalidPayload"}, "data": [{"x_password": "hunter2"}]}
            )
        )

        result = await system.update_snmp_settings(x_password="hunter2", confirm=True)

        assert result["error"] == "Failed to update SNMP settings: api.err.InvalidPayload"

    @pytest.mark.asyncio
    async def test_preview_failure_leaks_nothing(self, monkeypatch, caplog):
        import logging

        system, mgr = self._manager(monkeypatch)
        mgr.get_settings = AsyncMock(side_effect=RuntimeError("bad doc x_password=v3-secret"))

        with caplog.at_level(logging.DEBUG, logger="unifi-network-mcp"):
            result = await system.update_snmp_settings(x_password="new", confirm=False)

        assert result["success"] is False
        assert "RuntimeError" in result["error"] and "v3-secret" not in result["error"]
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert errors and "v3-secret" not in caplog.text
        assert all(r.exc_info is None for r in caplog.records)

    @pytest.mark.asyncio
    async def test_get_failure_leaks_nothing(self, monkeypatch, caplog):
        """A non-string password from the controller makes pydantic quote the
        input value; the getter must not echo or log it."""
        import logging

        system, mgr = self._manager(monkeypatch)
        mgr.get_settings = AsyncMock(return_value=[{"enabled": True, "x_password": {"v": "hunter2"}}])

        with caplog.at_level(logging.DEBUG, logger="unifi-network-mcp"):
            result = await system.get_snmp_settings()

        assert result["success"] is False
        assert "ValidationError" in result["error"] and "hunter2" not in result["error"]
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert errors and "hunter2" not in caplog.text
        assert all(r.exc_info is None for r in caplog.records)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kwargs, payload",
        [
            pytest.param({"enabled_v3": False}, {"enabledV3": False}, id="v3-off-does-not-require-v1-state"),
            pytest.param({"enabled": False}, {"enabled": False}, id="enabled-false-alone-is-sent"),
        ],
    )
    async def test_single_flag_update_sends_only_that_key(self, monkeypatch, kwargs, payload):
        system, mgr = self._manager(monkeypatch)

        result = await system.update_snmp_settings(confirm=True, **kwargs)

        mgr.update_settings.assert_awaited_once_with("snmp", payload)
        assert result["success"] is True

    @pytest.mark.asyncio
    async def test_mixed_v1_and_v3_update(self, monkeypatch):
        system, mgr = self._manager(monkeypatch)

        result = await system.update_snmp_settings(
            enabled=False, community="c", enabled_v3=True, x_password="p", confirm=True
        )

        mgr.update_settings.assert_awaited_once_with(
            "snmp", {"enabled": False, "community": "c", "enabledV3": True, "x_password": "p"}
        )
        assert result["snmp_settings"]["community"] == REDACTED
        assert result["snmp_settings"]["x_password"] == REDACTED

    @pytest.mark.asyncio
    async def test_controller_rejecting_the_write_is_reported(self, monkeypatch):
        system, _ = self._manager(monkeypatch, update_ok=False)

        result = await system.update_snmp_settings(enabled_v3=True, confirm=True)

        assert result == {"success": False, "error": "Failed to update SNMP settings."}


class TestMgmtTools:
    RECORD = [
        {
            "_id": "m1",
            "key": "mgmt",
            "x_ssh_enabled": True,
            "x_ssh_username": "ubnt",
            "x_ssh_auth_password_enabled": True,
            "x_ssh_password": "clear",
            "x_ssh_sha512passwd": "$6$hash",
            "x_ssh_keys": [{"name": "laptop", "type": "ssh-ed25519", "key": "AAAA"}],
            "x_ssh_bcrypt_passwd": "$2y$unknown-spelling",
            "debug_tools_enabled": False,
            "auto_upgrade": True,
            "auto_upgrade_hour": 3,
            "x_api_token": "tok-3f9a",
            "x_mgmt_key": "0123456789abcdef",
        }
    ]
    SECRETS = ("$6$hash", "0123456789abcdef", "tok-3f9a", "clear", "$2y$unknown-spelling", "AAAA", "laptop")

    def _manager(self, monkeypatch, *, record=None, error=None):
        from unifi_network_mcp.tools import system

        mgr = MagicMock()
        mgr._connection.site = "default"
        mgr.get_settings = AsyncMock(return_value=self.RECORD if record is None else record, side_effect=error)
        monkeypatch.setattr(system, "system_manager", mgr)
        return system, mgr

    @pytest.mark.asyncio
    async def test_get_reports_posture_and_presence_only(self, monkeypatch):
        system, _ = self._manager(monkeypatch)

        result = await system.get_mgmt_settings()

        settings = result["mgmt_settings"]
        assert result["success"] is True
        assert settings["x_ssh_enabled"] is True
        assert settings["x_ssh_username"] == "ubnt"
        assert settings["x_ssh_auth_password_enabled"] is True
        assert settings["ssh_keys_present"] is True and settings["ssh_keys_count"] == 1
        assert settings["ssh_password_set"] is True and settings["ssh_password_hash_set"] is True
        assert settings["mgmt_key_set"] is True and settings["api_token_set"] is True
        assert settings["auto_upgrade_hour"] == 3
        for secret in self.SECRETS:
            assert secret not in repr(result)

    @pytest.mark.asyncio
    async def test_get_without_keys_reports_absent_and_zero(self, monkeypatch):
        record = [{"_id": "m1", "key": "mgmt", "x_ssh_enabled": False, "x_ssh_keys": []}]
        system, _ = self._manager(monkeypatch, record=record)

        settings = (await system.get_mgmt_settings())["mgmt_settings"]

        assert settings["ssh_keys_present"] is False and settings["ssh_keys_count"] == 0
        assert settings["ssh_password_set"] is False and settings["mgmt_key_set"] is False

    @pytest.mark.asyncio
    async def test_get_failure_is_reported(self, monkeypatch):
        system, _ = self._manager(monkeypatch, error=RuntimeError("controller unreachable"))

        result = await system.get_mgmt_settings()

        assert result["success"] is False
        assert result["error"] == "Failed to get management settings: controller unreachable"


class TestAutoBackupErrors:
    """A failed auto-backup read says why, through the real transport."""

    @staticmethod
    def _system_manager(error):
        from unifi_core.network.managers.connection_manager import ConnectionManager
        from unifi_core.network.managers.system_manager import SystemManager

        class _Session:
            closed = False

            async def close(self):
                return None

        controller = MagicMock()
        controller.connectivity.config.session = _Session()
        controller.connectivity.is_unifi_os = True

        async def _request(_api_request):
            raise error

        controller.request = _request
        connection = ConnectionManager("controller-host-sentinel.example", "admin", "secret")
        connection.controller = controller
        connection._aiohttp_session = controller.connectivity.config.session
        connection._initialized = True
        return SystemManager(connection)

    @pytest.mark.asyncio
    async def test_permission_failure_is_distinguishable_from_an_outage(self, monkeypatch):
        from aiounifi.errors import Forbidden

        from unifi_network_mcp.tools import system

        url = "https://controller-host-sentinel.example:443/proxy/network/api/s/default/get/setting/super_mgmt"
        monkeypatch.setattr(
            system, "system_manager", self._system_manager(Forbidden(f"Call {url} received 403 Forbidden"))
        )

        result = await system.get_autobackup_settings()

        assert result["success"] is False
        assert result["error"].startswith(
            "Failed to get auto-backup settings: Controller settings request failed (Forbidden, HTTP 403)."
        )
        assert "Full Admin" in result["error"]
        assert "controller-host-sentinel" not in result["error"]


class TestBackupCommandFailuresLeakNothing:
    """A failed /cmd/backup call reaches no response or tool log with its exception text.

    The controller's error quotes the request URL (and so its address); core's
    connection sanitizes settings paths but passes backup-command errors through.
    """

    SENTINEL = "controller-host-sentinel.example"
    URL = f"https://{SENTINEL}:443/proxy/network/api/s/default/cmd/backup"

    def _system_manager(self, backup_error):
        from unifi_core.network.managers.connection_manager import ConnectionManager
        from unifi_core.network.managers.system_manager import SystemManager

        class _Session:
            closed = False

            async def close(self):
                return None

        controller = MagicMock()
        controller.connectivity.config.session = _Session()
        controller.connectivity.is_unifi_os = True

        async def _request(_api_request):
            raise backup_error

        controller.request = _request
        connection = ConnectionManager(self.SENTINEL, "admin", "secret")
        connection.controller = controller
        connection._aiohttp_session = controller.connectivity.config.session
        connection._initialized = True
        manager = SystemManager(connection)
        # The settings read is not under test; the backup command goes through the real transport.
        manager.get_settings = AsyncMock(
            return_value=[{"key": "super_mgmt", "autobackup_enabled": True, "autobackup_max_files": 10}]
        )
        return manager

    def _system(self, monkeypatch, error=None):
        from aiounifi.errors import RequestError

        from unifi_network_mcp.tools import system

        error = error or RequestError(f"Call {self.URL} received 500 Internal Server Error: token=abc123")
        monkeypatch.setattr(system, "system_manager", self._system_manager(error))
        monkeypatch.delenv("UNIFI_POLICY_NETWORK_SYSTEM_DESTRUCTIVE", raising=False)
        monkeypatch.delenv("UNIFI_POLICY_NETWORK_DESTRUCTIVE", raising=False)
        return system

    def _assert_clean(self, result, caplog):
        import logging

        assert result["success"] is False
        for leaked in (self.SENTINEL, "token=abc123", "/cmd/backup"):
            assert leaked not in result["error"]
        tool_records = [r for r in caplog.records if r.name == "unifi_network_mcp.tools.system"]
        assert any(r.levelno >= logging.ERROR for r in tool_records)
        for record in tool_records:
            assert record.exc_info is None
            assert self.SENTINEL not in record.getMessage() and "abc123" not in record.getMessage()

    @pytest.mark.asyncio
    async def test_a_retention_preview_whose_backup_list_fails(self, monkeypatch, caplog):
        import logging

        system = self._system(monkeypatch)
        with caplog.at_level(logging.DEBUG):
            result = await system.update_autobackup_settings(update_data={"autobackup_max_files": 2}, confirm=False)

        self._assert_clean(result, caplog)
        assert result["error"].startswith("Failed to prepare auto-backup settings preview")
        assert "RequestError, HTTP 500" in result["error"] and "backup list" in result["error"]

    @pytest.mark.asyncio
    async def test_a_retention_confirm_whose_backup_list_fails(self, monkeypatch, caplog):
        import logging

        system = self._system(monkeypatch)
        with caplog.at_level(logging.DEBUG):
            result = await system.update_autobackup_settings(update_data={"autobackup_max_files": 2}, confirm=True)

        self._assert_clean(result, caplog)
        assert "run the preview again" in result["error"]

    @pytest.mark.asyncio
    async def test_listing_backups(self, monkeypatch, caplog):
        import logging

        system = self._system(monkeypatch)
        with caplog.at_level(logging.DEBUG):
            result = await system.list_backups()

        self._assert_clean(result, caplog)
        assert result["error"].startswith("Failed to list backups")
        assert "RequestError, HTTP 500" in result["error"] and "then retry" in result["error"]

    @pytest.mark.asyncio
    async def test_a_forbidden_backup_command_names_the_role(self, monkeypatch, caplog):
        import logging

        from aiounifi.errors import Forbidden

        system = self._system(monkeypatch, Forbidden(f"Call {self.URL} received 403 Forbidden"))
        with caplog.at_level(logging.DEBUG):
            result = await system.list_backups()

        self._assert_clean(result, caplog)
        assert "HTTP 403" in result["error"] and "Full Admin" in result["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", ["create", "delete"])
    async def test_creating_or_deleting_a_backup(self, monkeypatch, caplog, call):
        import logging

        system = self._system(monkeypatch)
        with caplog.at_level(logging.DEBUG):
            if call == "create":
                result = await system.create_backup(confirm=True)
            else:
                result = await system.delete_backup("autobackup.unf", confirm=True)

        self._assert_clean(result, caplog)
        assert "unifi_list_backups" in result["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "Controller backup request failed (Forbidden, HTTP 403). The Network account lacks permission for this "
        "operation; some operations, such as backups, need the Full Admin role.",
        "Controller backup request failed (RequestError, HTTP 500).",
    ],
)
async def test_cores_fixed_backup_failure_text_passes_through(monkeypatch, text):
    """Core's sanitized backup error already carries the status and the role hint; keep them."""
    from aiounifi.errors import RequestError

    from unifi_network_mcp.tools import system

    manager = MagicMock()
    manager.list_backups = AsyncMock(side_effect=RequestError(text))
    monkeypatch.setattr(system, "system_manager", manager)

    result = await system.list_backups()

    assert result["success"] is False
    assert result["error"].startswith(f"Failed to list backups: {text}")


@pytest.mark.asyncio
async def test_text_that_only_starts_like_cores_is_not_passed_through(monkeypatch):
    from aiounifi.errors import RequestError

    from unifi_network_mcp.tools import system

    manager = MagicMock()
    manager.list_backups = AsyncMock(
        side_effect=RequestError("Controller backup request failed (RequestError). Call https://host-x/cmd/backup")
    )
    monkeypatch.setattr(system, "system_manager", manager)

    result = await system.list_backups()

    assert "host-x" not in result["error"]
    assert result["error"].startswith("Failed to list backups (RequestError).")
