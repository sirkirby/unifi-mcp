"""A failed backup command leaves no controller detail in logs or in the raised error.

aiounifi's error text quotes the request URL, and with it the controller's
address. ``SystemManager``'s backup commands log the operation and the
exception class only, and raise a fresh error of the same aiounifi class (so
callers that map a 403 or a 503 still can) carrying fixed text.
"""

import logging

import pytest
from aiounifi.errors import Forbidden, RequestError, ServiceUnavailable
from unifi_core.connection_failure import ControllerAuthFailed
from unifi_core.exceptions import UniFiAuthError
from unifi_core.network.managers.connection_manager import (
    SANITIZED_CORE_ERRORS,
    ConnectionManager,
    SettingsControllerRejection,
)
from unifi_core.network.managers.system_manager import SystemManager
from unifi_core.operation_gate import ControllerBusyError, WriteRequestTimeout
from unifi_core.request_budget import RequestBudgetSpent
from unifi_core.tls import CertificateVerificationError

HOST = "controller-host-sentinel.example"
URL = f"https://{HOST}:443/proxy/network/api/s/default/cmd/backup"
SECRET = "session=SENTINEL-backup-cookie-5d1e"


class _Session:
    closed = False

    async def close(self):
        return None


class _Config:
    def __init__(self):
        self.session = _Session()


class _Connectivity:
    def __init__(self):
        self.can_retry_login = True
        self.config = _Config()
        self.is_unifi_os = True


class _Controller:
    """Fake aiounifi controller whose request always fails with the given error."""

    def __init__(self, error):
        self.connectivity = _Connectivity()
        self._error = error

    async def login(self):
        self.connectivity.can_retry_login = False

    async def request(self, api_request):
        raise self._error


def _system_manager(error) -> SystemManager:
    connection = ConnectionManager(HOST, "admin", "password")
    connection.controller = _Controller(error)
    connection._aiohttp_session = connection.controller.connectivity.config.session
    connection._initialized = True
    connection._auth_generation = 1
    return SystemManager(connection)


_CALLS = {
    "list": lambda manager: manager.list_backups(),
    "create": lambda manager: manager.create_backup(),
    "delete": lambda manager: manager.delete_backup("autobackup_2026-12-08.unf"),
}

_ERRORS = {
    "request_error_500": (RequestError(f"Call {URL} received 500 Internal Server Error: {SECRET}"), RequestError, 500),
    "forbidden_403": (Forbidden(f"Call {URL} received 403 Forbidden: {SECRET}"), Forbidden, 403),
    "unavailable_503": (
        ServiceUnavailable(f"Call {URL} received 503 Service Unavailable: {SECRET}"),
        ServiceUnavailable,
        503,
    ),
    "unexpected": (RuntimeError(f"unexpected failure talking to {URL}: {SECRET}"), RequestError, None),
}


@pytest.mark.parametrize("call", sorted(_CALLS))
@pytest.mark.parametrize("case", sorted(_ERRORS))
async def test_a_failed_backup_command_keeps_controller_detail_out(caplog, call, case):
    error, expected_type, status = _ERRORS[case]
    manager = _system_manager(error)
    caplog.set_level(logging.DEBUG)

    with pytest.raises(Exception) as excinfo:
        await _CALLS[call](manager)

    raised = excinfo.value
    assert type(raised) is expected_type
    assert raised.__cause__ is None and raised.__suppress_context__
    message = str(raised)
    assert message.startswith("Controller backup request failed (")
    if status is not None:
        assert f"HTTP {status}" in message
    if status == 403:
        assert "Full Admin" in message
    for leaked in (HOST, "SENTINEL-backup-cookie", "/cmd/backup"):
        assert leaked not in message
        assert leaked not in caplog.text
    assert all(record.exc_info is None for record in caplog.records if record.name == "unifi-network-mcp")
    await manager._connection.cleanup()


@pytest.mark.parametrize("call", sorted(_CALLS))
@pytest.mark.parametrize("request_sent", [True, False], ids=["sent", "not_sent"])
async def test_a_backup_command_cut_off_by_its_write_budget_keeps_the_timeout(call, request_sent):
    """The timeout's fixed text and ``request_sent`` decide what the caller reports.

    Converted to a ``RequestError`` it would lose both: the API action route
    would no longer report ``mutation_applied``, and a caller would lose the
    read-back-before-retrying guidance.
    """
    timeout = WriteRequestTimeout("Write request ran past its hold budget.", request_sent=request_sent)
    manager = _system_manager(timeout)

    with pytest.raises(WriteRequestTimeout) as excinfo:
        await _CALLS[call](manager)

    assert excinfo.value is timeout
    assert excinfo.value.request_sent is request_sent
    await manager._connection.cleanup()


def _sanitized_core_errors() -> dict[str, BaseException]:
    errors = {
        "write_request_timeout": WriteRequestTimeout("fixed", request_sent=False),
        "certificate": CertificateVerificationError("fixed"),
        "settings_rejection": SettingsControllerRejection("api.err.Invalid"),
        "auth_failed": ControllerAuthFailed("fixed"),
        "auth": UniFiAuthError("fixed"),
        "budget_spent": RequestBudgetSpent("fixed"),
        "busy": ControllerBusyError("fixed", reason="write_held", retry_after=5),
    }
    # Every class the connection manager names is exercised here.
    assert all(any(isinstance(error, cls) for error in errors.values()) for cls in SANITIZED_CORE_ERRORS)
    return errors


@pytest.mark.parametrize("call", sorted(_CALLS))
@pytest.mark.parametrize("case", sorted(_sanitized_core_errors()))
async def test_an_already_sanitized_core_error_passes_through_unchanged(call, case):
    error = _sanitized_core_errors()[case]
    manager = _system_manager(RuntimeError("unused"))

    async def request(_api_request):
        raise error

    manager._connection.request = request
    with pytest.raises(type(error)) as excinfo:
        await _CALLS[call](manager)

    assert excinfo.value is error
    await manager._connection.cleanup()
