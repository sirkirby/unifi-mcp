"""The failure text a manager keeps for later callers must point at the real cause."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from aiounifi.errors import BadGateway, Forbidden, LoginRequired, RequestError, ResponseError, ServiceUnavailable
from unifi_core.auth import UniFiAuth
from unifi_core.connection_failure import (
    ControllerAuthFailed,
    ControllerConnectionFailed,
    ControllerConnectTimeout,
    ControllerPermissionDenied,
)
from unifi_core.network.managers import connection_manager as cm_module
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.tls import CertificateVerificationError


def _without_reason(attempt: dict) -> dict:
    """The attempt record without its transport reason, which has its own tests."""
    return {key: value for key, value in attempt.items() if key != "transport_reason"}


def _guidance(error: BaseException) -> str:
    return ConnectionManager("192.0.2.1", "admin", "secret")._sanitize_connection_error(error)


def _raised_from(error: BaseException, cause: BaseException) -> BaseException:
    try:
        raise error from cause
    except type(error) as raised:
        return raised


@pytest.mark.parametrize(
    "cause",
    [
        aiohttp.ClientConnectionError("Cannot connect to host"),
        ConnectionRefusedError(),
        asyncio.TimeoutError(),
    ],
    ids=["client-connection", "refused", "timeout"],
)
def test_unreachable_controller_does_not_blame_credentials(cause):
    message = _guidance(_raised_from(RequestError("Error requesting data"), cause))

    assert message.startswith("RequestError: cannot reach the controller")
    assert "host and port" in message
    assert "credentials" not in message
    assert "MFA" not in message


@pytest.mark.parametrize(
    "error",
    [LoginRequired("login required"), RequestError("SSO MFA required but no totp_secret configured")],
    ids=["login-required", "mfa-required"],
)
def test_terminal_auth_failure_keeps_the_credentials_guidance(error):
    message = _guidance(error)

    assert "credentials and MFA/TOTP configuration" in message
    assert "reach the controller" not in message


@pytest.mark.parametrize(
    ("error", "expected_category", "expected_status", "expected_remediation", "expected_failure_cls"),
    [
        (
            _raised_from(
                RequestError("Error requesting data from https://192.0.2.1/api/auth/login"), asyncio.TimeoutError()
            ),
            "timeout",
            None,
            "check_connectivity",
            ControllerConnectTimeout,
        ),
        (
            _raised_from(
                RequestError("Error requesting data from https://192.0.2.1/api/auth/login"),
                aiohttp.ClientConnectionError("Cannot connect"),
            ),
            "connection",
            None,
            "check_connectivity",
            ControllerConnectionFailed,
        ),
        (
            RequestError("Error requesting data from https://192.0.2.1/api/auth/login: Connection refused"),
            "connection",
            None,
            "check_connectivity",
            ControllerConnectionFailed,
        ),
        (
            RequestError("Login Failed: Host starting up"),
            "connection",
            None,
            "check_connectivity",
            ControllerConnectionFailed,
        ),
        (
            RequestError("SSO MFA required but no totp_secret configured"),
            "authentication",
            None,
            "check_credentials",
            ControllerAuthFailed,
        ),
        (
            CertificateVerificationError("TLS check failed"),
            "connection",
            None,
            "check_connectivity",
            ControllerConnectionFailed,
        ),
        (
            ResponseError("Call https://192.0.2.1/api/auth/login received 401 Unauthorized"),
            "authentication",
            401,
            "check_credentials",
            ControllerAuthFailed,
        ),
        (
            ResponseError("Call https://192.0.2.1/api/auth/login received 403 Forbidden"),
            "permission",
            403,
            "check_permissions",
            ControllerPermissionDenied,
        ),
        (
            Forbidden("Call https://192.0.2.1/api/auth/login received 403 Forbidden"),
            "permission",
            403,
            "check_permissions",
            ControllerPermissionDenied,
        ),
        (
            ResponseError("Call https://192.0.2.1/api/auth/login received 429 Too Many Requests"),
            "rate_limited",
            429,
            "wait_and_retry",
            ControllerConnectionFailed,
        ),
        (
            BadGateway("Call https://192.0.2.1/api/auth/login received 502 bad gateway"),
            "connection",
            502,
            "check_connectivity",
            ControllerConnectionFailed,
        ),
        (
            ServiceUnavailable("Call https://192.0.2.1/api/auth/login received 503 service unavailable"),
            "connection",
            503,
            "check_connectivity",
            ControllerConnectionFailed,
        ),
        (
            ResponseError("Call https://192.0.2.1/api/auth/login received 500 Internal Server Error"),
            "connection",
            500,
            "check_connectivity",
            ControllerConnectionFailed,
        ),
        (
            ResponseError("Call https://192.0.2.1/api/auth/login received 404 Not Found"),
            "invalid_response",
            404,
            "update_dependencies",
            ControllerConnectionFailed,
        ),
        (
            ResponseError("Call https://192.0.2.1/api/auth/login received 302 Found"),
            "invalid_response",
            302,
            "update_dependencies",
            ControllerConnectionFailed,
        ),
    ],
)
def test_record_connection_error_classifies_status_and_failure_type(
    error: BaseException,
    expected_category: str,
    expected_status: int | None,
    expected_remediation: str,
    expected_failure_cls: type[ControllerConnectionFailed],
) -> None:
    cm = ConnectionManager("192.0.2.1", "admin", "secret")
    cm._record_connection_error(error)

    attempt = cm.support_status()["last_attempt"]
    assert _without_reason(attempt) == {
        "status": "failed",
        "error_category": expected_category,
        "http_status": expected_status,
        "remediation": expected_remediation,
    }
    failure = cm.initialization_failure
    assert type(failure) is expected_failure_cls
    assert failure.status == expected_status


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("probe_error", "expected_category", "expected_failure_cls"),
    [
        (aiohttp.ClientConnectionError("cannot reach host"), "connection", ControllerConnectionFailed),
        (asyncio.TimeoutError(), "timeout", ControllerConnectTimeout),
    ],
    ids=["client-connection", "timeout"],
)
async def test_key_only_probe_failure_preserves_class_name_and_syncs_status(
    monkeypatch: pytest.MonkeyPatch,
    probe_error: BaseException,
    expected_category: str,
    expected_failure_cls: type[ControllerConnectionFailed],
) -> None:
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "proxy")
    cm = ConnectionManager("192.0.2.1", "", "", auth=UniFiAuth(api_key="synthetic-key"))
    session = MagicMock()
    session.closed = False
    session.get.side_effect = probe_error
    session.close = AsyncMock()

    with patch.object(cm.unifi_auth, "get_api_key_session", new=AsyncMock(return_value=session)):
        assert await cm.initialize() is False

    assert cm.last_connection_error == (
        f"API-key capability probe failed ({type(probe_error).__name__}); verify controller connectivity and API key."
    )
    assert _without_reason(cm.support_status()["last_attempt"]) == {
        "status": "failed",
        "error_category": expected_category,
        "http_status": None,
        "remediation": "check_connectivity",
    }
    assert type(cm.initialization_failure) is expected_failure_cls


@pytest.mark.asyncio
async def test_key_only_public_probe_certificate_failure_syncs_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "direct")
    cm = ConnectionManager("192.0.2.1", "", "", auth=UniFiAuth(api_key="synthetic-key"), tls_env_prefix="NETWORK")
    legacy_response = AsyncMock()
    legacy_response.status = 403
    legacy_ctx = AsyncMock()
    legacy_ctx.__aenter__.return_value = legacy_response
    legacy_ctx.__aexit__.return_value = None
    session = MagicMock()
    session.closed = False
    session.get.return_value = legacy_ctx
    session.close = AsyncMock()

    with (
        patch.object(cm.unifi_auth, "get_api_key_session", new=AsyncMock(return_value=session)),
        patch.object(cm, "request_integration", new=AsyncMock(side_effect=CertificateVerificationError("cert failed"))),
    ):
        assert await cm.initialize() is False

    assert cm.last_connection_error is not None
    assert cm.last_connection_error.startswith("CertificateVerificationError:")
    assert _without_reason(cm.support_status()["last_attempt"]) == {
        "status": "failed",
        "error_category": "connection",
        "http_status": None,
        "remediation": "check_connectivity",
    }
    assert type(cm.initialization_failure) is ControllerConnectionFailed


@pytest.mark.asyncio
async def test_dual_auth_when_mocked_session_records_no_error_keeps_key_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "direct")
    cm = ConnectionManager("192.0.2.1", "admin", "secret", auth=UniFiAuth(api_key="synthetic-key"))
    session = MagicMock()
    session.closed = False
    session.get.side_effect = aiohttp.ClientConnectionError("down")
    session.close = AsyncMock()

    with (
        patch.object(cm, "_initialize_session", new=AsyncMock(return_value=False)),
        patch.object(cm.unifi_auth, "get_api_key_session", new=AsyncMock(return_value=session)),
    ):
        assert await cm.initialize() is False

    assert cm.last_connection_error == (
        "API-key capability probe failed (ClientConnectionError); verify controller connectivity and API key."
    )
    assert cm.support_status()["last_attempt"]["error_category"] == "connection"
    assert cm.support_status()["last_attempt"]["remediation"] == "check_connectivity"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("login_error", "expected_category", "expected_status", "expected_error_prefix"),
    [
        (
            RequestError("Error requesting data from https://192.0.2.1:443/api/auth/login: Connection refused"),
            "connection",
            None,
            "RequestError: cannot reach the controller",
        ),
        (
            _raised_from(
                RequestError("Error requesting data from https://192.0.2.1:443/api/auth/login: Timeout"),
                asyncio.TimeoutError(),
            ),
            "timeout",
            None,
            "RequestError: cannot reach the controller",
        ),
        (
            BadGateway("Call https://192.0.2.1:443/api/auth/login received 502 bad gateway"),
            "connection",
            502,
            "BadGateway:",
        ),
        (
            ServiceUnavailable("Call https://192.0.2.1:443/api/auth/login received 503 service unavailable"),
            "connection",
            503,
            "ServiceUnavailable:",
        ),
        (
            aiohttp.ServerDisconnectedError("server closed connection"),
            "connection",
            None,
            "ServerDisconnectedError: cannot reach the controller",
        ),
    ],
    ids=["unreachable-request", "timeout-request", "bad-gateway", "service-unavailable", "server-disconnected"],
)
async def test_dual_auth_failure_preserves_session_classification_over_key_probe(
    monkeypatch: pytest.MonkeyPatch,
    login_error: BaseException,
    expected_category: str,
    expected_status: int | None,
    expected_error_prefix: str,
) -> None:
    """Reproduces #1206: dual-auth fallback failure must not mask the session failure as unknown."""
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "proxy")
    cm = ConnectionManager(
        "192.0.2.1",
        "private-user",
        "private-password",
        auth=UniFiAuth(api_key="private-api-key"),
        max_retries=1,
    )
    controller = MagicMock()
    controller.connectivity = MagicMock(is_unifi_os=True)
    controller.login = AsyncMock(side_effect=login_error)

    probe_session = MagicMock()
    probe_session.closed = False
    probe_session.get.side_effect = aiohttp.ClientConnectionError("probe refused")
    probe_session.close = AsyncMock()

    with (
        patch.object(cm_module, "Controller", return_value=controller),
        patch.object(cm.unifi_auth, "get_api_key_session", new=AsyncMock(return_value=probe_session)),
    ):
        try:
            assert await cm.initialize() is False
            status = cm.support_status()
            last_error = cm.last_connection_error
            failure = cm.initialization_failure
        finally:
            await cm.cleanup()

    assert _without_reason(status["last_attempt"]) == {
        "status": "failed",
        "error_category": expected_category,
        "http_status": expected_status,
        "remediation": "check_connectivity",
    }
    assert last_error is not None
    assert last_error.startswith(expected_error_prefix)
    # The key probe's cause follows the login's, so its exception class survives.
    assert last_error.endswith(
        "API-key fallback also failed: API-key capability probe failed (ClientConnectionError); "
        "verify controller connectivity and API key."
    )
    expected_failure_cls = ControllerConnectTimeout if expected_category == "timeout" else ControllerConnectionFailed
    assert type(failure) is expected_failure_cls
    assert failure.status == expected_status
    for secret in ("private-user", "private-password", "private-api-key", "192.0.2.1"):
        assert secret not in repr(status)
        assert secret not in last_error


@pytest.mark.asyncio
async def test_dual_auth_both_failed_reports_both_exception_classes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Login and API key both configured, both fail at transport level: neither cause is dropped."""
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "proxy")
    cm = ConnectionManager(
        "192.0.2.1", "private-user", "private-password", auth=UniFiAuth(api_key="private-api-key"), max_retries=1
    )
    controller = MagicMock()
    controller.connectivity = MagicMock(is_unifi_os=True)
    controller.login = AsyncMock(
        side_effect=RequestError("Error requesting data from https://192.0.2.1:443/api/auth/login: Connection refused")
    )
    probe_session = MagicMock()
    probe_session.closed = False
    probe_session.get.side_effect = aiohttp.ServerDisconnectedError("handshake dropped")
    probe_session.close = AsyncMock()

    with (
        patch.object(cm_module, "Controller", return_value=controller),
        patch.object(cm.unifi_auth, "get_api_key_session", new=AsyncMock(return_value=probe_session)),
    ):
        try:
            assert await cm.initialize() is False
            last_error = cm.last_connection_error
            failure = cm.initialization_failure
            not_connected = cm.not_connected_message()
        finally:
            await cm.cleanup()

    assert last_error.startswith("RequestError: cannot reach the controller")
    assert "API-key fallback also failed: API-key capability probe failed (ServerDisconnectedError)" in last_error
    # The typed failure keeps the login's category, and its text carries both causes.
    assert type(failure) is ControllerConnectionFailed
    assert "RequestError" in str(failure) and "ServerDisconnectedError" in str(failure)
    assert "ServerDisconnectedError" in not_connected
    for secret in ("private-user", "private-password", "private-api-key", "192.0.2.1"):
        assert secret not in last_error


@pytest.mark.asyncio
async def test_dual_auth_both_rejected_states_the_auth_hint_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "proxy")
    hint = "UNIFI_PASSWORD is set but not used; set UNIFI_NETWORK_PASSWORD."
    cm = ConnectionManager(
        "192.0.2.1",
        "user",
        "password",
        auth=UniFiAuth(api_key="synthetic-key"),
        max_retries=1,
        auth_failure_hint=hint,
    )
    controller = MagicMock()
    controller.connectivity = MagicMock(is_unifi_os=True)
    controller.login = AsyncMock(side_effect=LoginRequired("login required"))
    rejected = MagicMock(status=401)
    probe_context = MagicMock()
    probe_context.__aenter__ = AsyncMock(return_value=rejected)
    probe_context.__aexit__ = AsyncMock(return_value=False)
    probe_session = MagicMock()
    probe_session.closed = False
    probe_session.get.return_value = probe_context
    probe_session.close = AsyncMock()

    with (
        patch.object(cm_module, "Controller", return_value=controller),
        patch.object(cm.unifi_auth, "get_api_key_session", new=AsyncMock(return_value=probe_session)),
        patch.object(cm, "request_integration", new=AsyncMock(side_effect=cm_module.UniFiAuthError("rejected"))),
    ):
        try:
            assert await cm.initialize() is False
            last_error = cm.last_connection_error
        finally:
            await cm.cleanup()

    assert "API-key fallback also failed: No usable Network authentication path." in last_error
    assert last_error.count(hint) == 1, last_error
    assert last_error.index(hint) < last_error.index("API-key fallback")


@pytest.mark.asyncio
async def test_a_wrapped_no_route_to_host_is_named_in_the_log_and_the_bundle(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """aiounifi drops the socket error from its message chain; its reason still reaches the log."""
    import errno
    from types import SimpleNamespace

    monkeypatch.setenv("UNIFI_CONTROLLER_TYPE", "proxy")
    try:
        try:
            raise aiohttp.ClientConnectorError(
                SimpleNamespace(host="192.0.2.1", port=443, ssl=False), OSError(errno.EHOSTUNREACH, "No route to host")
            )
        except aiohttp.ClientError as err:
            raise RequestError(f"Error requesting data from https://192.0.2.1:443: {err}") from None
    except RequestError as exc:
        login_error = exc
    cm = ConnectionManager("192.0.2.1", "private-user", "private-password", max_retries=1)
    controller = MagicMock()
    controller.connectivity = MagicMock(is_unifi_os=True)
    controller.login = AsyncMock(side_effect=login_error)

    with patch.object(cm_module, "Controller", return_value=controller), caplog.at_level("WARNING"):
        try:
            assert await cm.initialize() is False
            attempt = cm.support_status()["last_attempt"]
        finally:
            await cm.cleanup()

    assert attempt["transport_reason"] == "host_unreachable"
    messages = [record.getMessage() for record in caplog.records]
    assert any("RequestError: host_unreachable" in message for message in messages)
    assert not any("192.0.2.1:443" in message or "No route to host" in message for message in messages)
