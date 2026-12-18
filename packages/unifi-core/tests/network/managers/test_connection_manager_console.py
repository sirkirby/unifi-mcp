"""Network ConnectionManager settings that belong to one console: its controller type and its name in logs."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiounifi.errors import RequestError
from unifi_core.network.managers.connection_manager import ConnectionManager

MODULE = "unifi_core.network.managers.connection_manager"
HOST = "192.0.2.77"


async def _first_login(manager: ConnectionManager) -> AsyncMock:
    """Run one login that stops after detection; return the detection mock."""
    controller = MagicMock()
    controller.connectivity = MagicMock(is_unifi_os=False)
    controller.login = AsyncMock(side_effect=RequestError("stop after detection"))
    detect = AsyncMock(return_value=False)
    with patch(f"{MODULE}.Controller", return_value=controller), patch(f"{MODULE}.detect_with_retry", detect):
        assert await manager.initialize() is False
    await manager.cleanup()
    return detect


class TestControllerType:
    def test_an_unknown_type_fails_at_construction(self):
        with pytest.raises(ValueError, match="auto, proxy or direct"):
            ConnectionManager(HOST, "admin", "secret", controller_type="udmpro")

    def test_unset_reads_the_environment_each_time(self, monkeypatch):
        manager = ConnectionManager(HOST, "admin", "secret")
        monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "proxy")
        assert manager._resolved_controller_type() == "proxy"
        monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "direct")
        assert manager._resolved_controller_type() == "direct"

    def test_a_console_type_wins_over_the_environment(self, monkeypatch):
        monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "proxy")
        manager = ConnectionManager(HOST, "admin", "secret", controller_type="direct")
        assert manager._resolved_controller_type() == "direct"

    @pytest.mark.parametrize("forced", ["proxy", "direct"])
    async def test_a_forced_type_skips_detection_whatever_the_environment_says(self, monkeypatch, forced):
        monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "auto")
        manager = ConnectionManager(HOST, "admin", "secret", max_retries=1, controller_type=forced)
        detect = await _first_login(manager)
        detect.assert_not_awaited()
        assert manager._unifi_os_override is (forced == "proxy")

    async def test_auto_on_the_console_detects_even_when_the_environment_forces_a_type(self, monkeypatch):
        monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "proxy")
        manager = ConnectionManager(HOST, "admin", "secret", max_retries=1, controller_type="auto")
        detect = await _first_login(manager)
        detect.assert_awaited()


class TestLogsNameTheConsoleNotItsAddress:
    @pytest.mark.parametrize(("name", "expected"), [("unas", "console 'unas'"), (None, "the UniFi Network controller")])
    async def test_connect_attempt(self, caplog, monkeypatch, name, expected):
        monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "direct")
        manager = ConnectionManager(HOST, "admin", "secret", max_retries=1, console_name=name)
        with caplog.at_level(logging.DEBUG):
            await _first_login(manager)
        assert f"Attempting to connect to {expected}..." in caplog.text
        assert HOST not in caplog.text
