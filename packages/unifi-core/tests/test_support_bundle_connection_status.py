"""Safe support-status contracts for each product connection manager."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from aiounifi.errors import BadGateway, RequestError
from unifi_core.access.managers.connection_manager import AccessConnectionManager
from unifi_core.auth import UniFiAuth
from unifi_core.exceptions import UniFiAuthError
from unifi_core.network.managers import connection_manager as network_cm_module
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager


def test_network_support_status_never_exposes_connection_error_text() -> None:
    manager = ConnectionManager("controller.example.invalid", "private-user", "private-password")
    manager._record_connection_error(ConnectionError("private-user private-password https://private.invalid"))
    status = manager.support_status()
    assert status["last_attempt"]["error_category"] == "connection"
    serialized = repr(status)
    assert "private-user" not in serialized
    assert "private-password" not in serialized
    assert "private.invalid" not in serialized


def test_protect_support_status_is_local_and_safe() -> None:
    manager = ProtectConnectionManager(
        "controller.example.invalid",
        "private-user",
        "private-password",
        verify_ssl=True,
        api_key="private-api-key",
    )
    status = manager.support_status()
    assert status == {
        "initialized": False,
        "connected": False,
        "tls_verification_enabled": True,
        "last_attempt": {
            "status": "not_attempted",
            "error_category": None,
            "http_status": None,
            "remediation": None,
        },
        "session_available": False,
        "bootstrap_available": False,
        "public_api_key_configured": True,
        "websocket_state": "unknown",
    }


def test_access_support_status_tracks_unconfigured_paths_without_credentials() -> None:
    manager = AccessConnectionManager("controller.example.invalid", "", "", api_key=None)
    status = manager.support_status()
    assert status["initialized"] is False
    assert status["connected"] is False
    assert status["api_token_configured"] is False
    assert status["developer_api_attempt"]["status"] == "not_configured"
    assert status["proxy_session_attempt"]["status"] == "not_configured"
    assert "controller.example.invalid" not in repr(status)


@pytest.mark.asyncio
async def test_protect_initialize_captures_failure_category_at_failure_time(monkeypatch: pytest.MonkeyPatch) -> None:
    from unifi_core.protect.managers import connection_manager as connection_module

    class PermissionFailure(Exception):
        status = 403

    class FailingClient:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def request(self, method: str, url: str, **kwargs: object) -> None:
            raise AssertionError("no request expected")

        async def authenticate(self) -> None:
            raise AssertionError("no login expected")

        async def update(self) -> None:
            raise PermissionFailure("private host and credential text")

    async def run_once(operation, *, policy):
        del policy
        await operation()

    monkeypatch.setattr(connection_module, "ProtectApiClient", FailingClient)
    monkeypatch.setattr(connection_module, "retry_with_backoff", run_once)
    manager = ProtectConnectionManager("controller.example.invalid", "private-user", "private-password")

    assert await manager.initialize() is False
    status = manager.support_status()
    assert status["last_attempt"]["error_category"] == "permission"
    assert status["last_attempt"]["http_status"] == 403
    assert "private host" not in repr(status)


@pytest.mark.asyncio
async def test_access_proxy_path_captures_failure_without_message(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = AccessConnectionManager("controller.example.invalid", "private-user", "private-password")

    async def fail_login() -> None:
        raise UniFiAuthError("private-user private-password https://private.invalid")

    monkeypatch.setattr(manager, "_proxy_login", fail_login)
    await manager._try_proxy_session()

    status = manager.support_status()
    assert status["proxy_session_attempt"]["error_category"] == "authentication"
    assert "private-user" not in repr(status)
    assert "private-password" not in repr(status)


@pytest.mark.asyncio
async def test_network_dual_auth_support_status_reports_connection_not_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When dual-auth login and key fallback both fail, support status keeps connectivity remediation."""
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "proxy")
    manager = ConnectionManager(
        "controller.example.invalid",
        "private-user",
        "private-password",
        auth=UniFiAuth(api_key="private-api-key"),
        max_retries=1,
    )
    controller = MagicMock()
    controller.connectivity = MagicMock(is_unifi_os=True)
    controller.login = AsyncMock(
        side_effect=BadGateway("Call https://controller.example.invalid/api/auth/login received 502 bad gateway")
    )
    probe_session = MagicMock()
    probe_session.closed = False
    probe_session.get.side_effect = aiohttp.ClientConnectionError("probe failed")
    probe_session.close = AsyncMock()

    with (
        patch.object(network_cm_module, "Controller", return_value=controller),
        patch.object(manager.unifi_auth, "get_api_key_session", new=AsyncMock(return_value=probe_session)),
    ):
        try:
            assert await manager.initialize() is False
            status = manager.support_status()
            last_error = manager.last_connection_error
        finally:
            await manager.cleanup()

    assert status["last_attempt"] == {
        "status": "failed",
        "error_category": "connection",
        "http_status": 502,
        "remediation": "check_connectivity",
    }
    assert last_error is not None
    assert last_error.startswith("BadGateway:")
    serialized = repr(status)
    for canary in ("private-user", "private-password", "private-api-key", "controller.example.invalid"):
        assert canary not in serialized
        assert canary not in last_error


@pytest.mark.asyncio
async def test_network_dual_auth_public_key_fallback_marks_attempt_succeeded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When session fails but public Integration API succeeds, last_attempt is succeeded."""
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "direct")
    manager = ConnectionManager(
        "controller.example.invalid",
        "private-user",
        "private-password",
        auth=UniFiAuth(api_key="private-api-key"),
        max_retries=1,
    )
    controller = MagicMock()
    controller.connectivity = MagicMock(is_unifi_os=False)
    controller.login = AsyncMock(
        side_effect=RequestError("Error requesting data from https://controller.example.invalid/api/login: refused")
    )
    legacy_response = AsyncMock()
    legacy_response.status = 403
    legacy_ctx = AsyncMock()
    legacy_ctx.__aenter__.return_value = legacy_response
    legacy_ctx.__aexit__.return_value = None
    probe_session = MagicMock()
    probe_session.closed = False
    probe_session.get.return_value = legacy_ctx
    probe_session.close = AsyncMock()

    with (
        patch.object(network_cm_module, "Controller", return_value=controller),
        patch.object(manager.unifi_auth, "get_api_key_session", new=AsyncMock(return_value=probe_session)),
        patch.object(manager, "request_integration", new=AsyncMock(return_value={"data": [], "totalCount": 0})),
    ):
        try:
            assert await manager.initialize() is True
            assert manager.support_status()["last_attempt"] == {
                "status": "succeeded",
                "error_category": None,
                "http_status": None,
                "remediation": None,
            }
            assert manager.last_connection_error is None
        finally:
            await manager.cleanup()
