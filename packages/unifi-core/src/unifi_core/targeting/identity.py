"""Reading and checking who a console is, before any credentials are sent.

A UniFi OS console answers ``GET /api/system`` without a session and includes
its own MAC address. A self-hosted Network application answers ``GET /status``
with ``meta.uuid``. :func:`read_console_identity` asks both, in that order,
over the profile's own TLS settings, so a pinned certificate is checked first.

Setup records the identity once (trust on first use), and only setup may change
it. :func:`verify_console_identity` runs on every connection and fails closed:
a console that reports another identity, or none, is never logged in to.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

import aiohttp

from unifi_core.exceptions import UniFiConnectionError
from unifi_core.support_transport import no_retry_support_request
from unifi_core.targeting.model import ConsoleIdentity, ConsoleProfile, normalize_console_host, url_host
from unifi_core.tls import CertificateVerificationError, certificate_safe_middleware, ssl_setting

logger = logging.getLogger(__name__)

__all__ = [
    "IDENTITY_ATTEMPTS",
    "IDENTITY_RETRY_DELAY_SECONDS",
    "ConsoleIdentityMismatch",
    "ConsoleIdentityUnavailable",
    "ConsoleIdentityUnreachable",
    "confirm_console_identity",
    "identity_from_status",
    "identity_from_system",
    "read_console_identity",
    "verify_console_identity",
]

SYSTEM_PATH = "/api/system"
STATUS_PATH = "/status"
# Both answers are small; a larger body is not one of these endpoints.
_MAX_BODY_BYTES = 256 * 1024

# How often a console that did not answer is asked again before a login, for a
# connection manager without a retry schedule of its own. Some consoles stall
# briefly on an unauthenticated request; a stall is not a refusal.
IDENTITY_ATTEMPTS = 3
IDENTITY_RETRY_DELAY_SECONDS = 1.0

_INVALID_HOST = "The console's host is not a hostname or IP address, so its identity cannot be checked."


class ConsoleIdentityUnavailable(UniFiConnectionError):
    """The console did not report an identity, so it cannot be checked."""


class ConsoleIdentityUnreachable(ConsoleIdentityUnavailable):
    """The console could not be reached or did not answer in time; asking again may succeed.

    A console that answers without an identity, or with another one, is not
    this: asking again gets the same answer.
    """


class ConsoleIdentityMismatch(UniFiConnectionError):
    """The console at a profile's address reports a different identity from the one recorded."""


def identity_from_system(body: Any) -> ConsoleIdentity | None:
    """A UniFi OS console's identity from a ``GET /api/system`` body, or None."""
    if not isinstance(body, dict):
        return None
    mac = body.get("mac")
    if not isinstance(mac, str):
        return None
    try:
        return ConsoleIdentity(kind="mac", value=mac)
    except ValueError:
        return None


def identity_from_status(body: Any) -> ConsoleIdentity | None:
    """A self-hosted Network application's identity from a ``GET /status`` body, or None."""
    meta = body.get("meta") if isinstance(body, dict) else None
    uuid = meta.get("uuid") if isinstance(meta, dict) else None
    if not isinstance(uuid, str) or not uuid.strip():
        return None
    try:
        return ConsoleIdentity(kind="controller", value=uuid)
    except ValueError:
        return None


async def read_console_identity(
    host: str,
    port: int = 443,
    *,
    verify_ssl: bool = False,
    ssl_fingerprint: str | None = None,
    timeout: float = 10.0,
) -> ConsoleIdentity:
    """Ask the console at *host* who it is. Sends no credentials.

    *timeout* bounds the whole probe, both requests together. Every error is
    raised outside the handler that caught its cause, so none carries the
    transport error (and with it the address) as its context.

    Raises:
        ValueError: *host* is not a hostname or IP address.
        CertificateVerificationError: The TLS check failed (pin or CA).
        ConsoleIdentityUnavailable: Neither endpoint reported an identity, or the console could not be reached.
    """
    base = f"https://{url_host(normalize_console_host(host))}:{int(port)}"
    ssl_context = ssl_setting(verify_ssl, ssl_fingerprint)
    failure: Exception | None = None
    try:
        async with asyncio.timeout(timeout):
            identity = await _probe(base, ssl_context)
    except CertificateVerificationError as error:
        failure = error
    except _ProbeFailed as error:
        failure = ConsoleIdentityUnreachable(f"The console could not be reached to read its identity ({error.reason}).")
    except TimeoutError:
        failure = ConsoleIdentityUnreachable("The console did not answer in time to read its identity.")
    if failure is not None:
        raise failure from None
    if identity is None:
        raise ConsoleIdentityUnavailable(
            "The console did not report an identity on /api/system or /status, so it cannot be told apart from "
            "another console."
        )
    return identity


async def verify_console_identity(
    profile: ConsoleProfile,
    *,
    verify_ssl: bool = False,
    ssl_fingerprint: str | None = None,
    timeout: float = 10.0,
) -> None:
    """Check that *profile*'s address still answers as the console recorded for it.

    A profile without a recorded identity is not checked (a single console set
    up before identities were recorded); a registry with more than one console
    cannot hold such a profile.

    Raises:
        ConsoleIdentityMismatch: The console reports another identity.
        ConsoleIdentityUnavailable: The identity could not be read; the console is not trusted.
        CertificateVerificationError: The TLS check failed.
    """
    if profile.identity is None:
        return
    observed = await read_console_identity(
        profile.host, profile.port, verify_ssl=verify_ssl, ssl_fingerprint=ssl_fingerprint, timeout=timeout
    )
    if observed != profile.identity:
        # Names the handle only: the identities are the console's own addresses.
        raise ConsoleIdentityMismatch(
            f"Console {profile.console!r} now answers as a different console than the one recorded when it was "
            "added. Its address may have moved to another device. Check the console, then re-run setup for it "
            "to record the new identity if the change is expected."
        )


async def confirm_console_identity(
    host: str,
    port: int,
    expected: ConsoleIdentity | None,
    *,
    verify_ssl: bool = False,
    ssl_fingerprint: str | None = None,
    attempts: int | None = None,
    retry_delay: float | None = None,
    product: str,
    console_name: str | None = None,
    verify: Callable[..., Awaitable[None]] | None = None,
) -> str | None:
    """Confirm, before a login, that *host* still answers as the console recorded for it. Sends no credentials.

    Returns ``None`` when the console is confirmed, or when no identity is
    recorded (nothing to check, and no request is made). Otherwise returns a
    fixed failure text with no address in it, for the caller to record as its
    connection error before refusing the login, and logs it under *product*.

    A console that could not be reached is asked again, up to *attempts* times
    *retry_delay* seconds apart (by default :data:`IDENTITY_ATTEMPTS` and
    :data:`IDENTITY_RETRY_DELAY_SECONDS`). Every other answer is final: another
    identity, no identity, a failed TLS check, or a host that is not one.

    *verify* replaces :func:`verify_console_identity`, for a caller that resolves
    it from its own module.
    """
    if expected is None:
        return None
    check = verify or verify_console_identity
    failure: str | None = None
    attempts = max(1, IDENTITY_ATTEMPTS if attempts is None else attempts)
    retry_delay = IDENTITY_RETRY_DELAY_SECONDS if retry_delay is None else retry_delay
    for attempt in range(attempts):
        failure = None
        try:
            await check(
                ConsoleProfile(console="console", host=host, port=port, identity=expected),
                verify_ssl=verify_ssl,
                ssl_fingerprint=ssl_fingerprint,
            )
        except ConsoleIdentityUnreachable as error:
            failure = str(error)
            if attempt < attempts - 1:
                logger.warning("[%s] Identity check did not get an answer; asking again.", product)
                await asyncio.sleep(retry_delay)
                continue
        except (ConsoleIdentityMismatch, ConsoleIdentityUnavailable, CertificateVerificationError) as error:
            # The handle is a placeholder; the caller's log names the console.
            failure = str(error).replace("Console 'console'", "The console")
        except ValueError:
            failure = _INVALID_HOST
        break
    if failure is None:
        return None
    if console_name:
        logger.error("[%s] Not logging in to console %r: %s", product, console_name, failure)
    else:
        logger.error("[%s] Not logging in: %s", product, failure)
    return failure


class _ProbeFailed(Exception):
    """A probe request failed; carries the failure's class name only."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def _probe(base: str, ssl_context: Any) -> ConsoleIdentity | None:
    # Request middlewares replace the session's, so both are passed per request.
    # The no-retry middleware is outermost: the certificate middleware has to see
    # aiohttp's certificate error before it is reduced to a plain connection error.
    middlewares = (no_retry_support_request, certificate_safe_middleware())
    # No cookie jar: a cookie set by the first answer must not make the second
    # request carry a credential.
    async with aiohttp.ClientSession(trust_env=False, cookie_jar=aiohttp.DummyCookieJar()) as session:
        for path, parse in ((SYSTEM_PATH, identity_from_system), (STATUS_PATH, identity_from_status)):
            identity = parse(await _get_json(session, f"{base}{path}", ssl_context, middlewares))
            if identity is not None:
                return identity
    return None


async def _get_json(session: aiohttp.ClientSession, url: str, ssl_context: Any, middlewares: tuple) -> Any:
    reason: str | None = None
    try:
        async with session.get(url, ssl=ssl_context, allow_redirects=False, middlewares=middlewares) as response:
            if response.status != 200:
                return None
            raw = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                raw.extend(chunk)
                if len(raw) > _MAX_BODY_BYTES:
                    return None
    except CertificateVerificationError:
        raise
    except aiohttp.ClientError as error:
        reason = type(error).__name__
    if reason is not None:
        logger.debug("[targeting] Identity probe failed: %s", reason)
        raise _ProbeFailed(reason) from None
    try:
        return json.loads(bytes(raw))
    except ValueError:
        return None
