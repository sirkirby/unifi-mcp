"""The OS-level reason behind a connection failure, read without message text."""

from __future__ import annotations

import errno
import socket
import ssl
from types import SimpleNamespace

import aiohttp
import pytest
from aiounifi.errors import RequestError
from unifi_core.support_bundle import (
    TransportReason,
    connection_attempt_failed,
    failure_label,
    transport_reason,
)

_KEY = SimpleNamespace(host="secret-host", port=443, ssl=False)


def _wrapped(os_error: OSError) -> RequestError:
    """What aiounifi raises: its own error, ``from None``, around aiohttp's."""
    try:
        try:
            raise aiohttp.ClientConnectorError(_KEY, os_error)
        except aiohttp.ClientError as err:
            raise RequestError(f"Error requesting data from https://secret-host:443: {err}") from None
    except RequestError as exc:
        return exc


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (errno.EHOSTUNREACH, TransportReason.HOST_UNREACHABLE),
        (errno.ENETUNREACH, TransportReason.NETWORK_UNREACHABLE),
        (errno.ECONNREFUSED, TransportReason.CONNECTION_REFUSED),
        (errno.ECONNRESET, TransportReason.CONNECTION_RESET),
        (errno.ETIMEDOUT, TransportReason.TIMED_OUT),
        (errno.EPERM, TransportReason.NOT_PERMITTED),
        (errno.EACCES, TransportReason.NOT_PERMITTED),
    ],
)
def test_suppressed_socket_error_behind_an_sdk_error_is_found(code, reason):
    exc = _wrapped(OSError(code, "secret-text"))

    assert exc.__cause__ is None and exc.__suppress_context__
    assert transport_reason(exc) is reason
    assert failure_label(exc) == f"RequestError: {reason.value}"


def test_resolver_failure_is_named_before_its_colliding_errno():
    # getaddrinfo codes reuse small numbers (EAI_NONAME is 8 on macOS, ENOEXEC too).
    exc = _wrapped(socket.gaierror(8, "secret-text"))

    assert transport_reason(exc) is TransportReason.NAME_NOT_RESOLVED


def test_tls_failures_are_tls():
    assert transport_reason(ssl.SSLCertVerificationError("secret-text")) is TransportReason.TLS_FAILED
    try:
        try:
            raise ssl.SSLError("secret-text")
        except ssl.SSLError as err:
            raise RequestError("secret-text") from err
    except RequestError as exc:
        assert transport_reason(exc) is TransportReason.TLS_FAILED


def test_a_bare_timeout_is_timed_out():
    assert transport_reason(TimeoutError()) is TransportReason.TIMED_OUT


@pytest.mark.parametrize("exc", [RuntimeError("No route to host"), OSError("No route to host"), RequestError("x")])
def test_message_text_is_never_read(exc):
    assert transport_reason(exc) is None
    assert failure_label(exc) == type(exc).__name__


def test_unmapped_errno_and_non_integer_errno_are_unknown():
    assert transport_reason(OSError(errno.ENOENT, "secret-text")) is None
    weird = OSError()
    weird.errno = "65"  # type: ignore[assignment]
    assert transport_reason(weird) is None


def test_a_cyclic_chain_ends():
    a, b = RuntimeError("a"), RuntimeError("b")
    a.__context__, b.__context__ = b, a

    assert transport_reason(a) is None


def test_the_support_bundle_attempt_carries_the_reason_and_no_text():
    attempt = connection_attempt_failed(_wrapped(OSError(errno.EHOSTUNREACH, "secret-text")))

    assert attempt["transport_reason"] == "host_unreachable"
    assert attempt["error_category"] == "connection"
    assert "secret" not in repr(attempt)


def test_an_attempt_without_a_reason_keeps_its_shape():
    assert "transport_reason" not in connection_attempt_failed(RuntimeError("secret-text"))
