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
from typing import Any

import aiohttp

from unifi_core.exceptions import UniFiConnectionError
from unifi_core.support_transport import no_retry_support_request
from unifi_core.targeting.model import ConsoleIdentity, ConsoleProfile, normalize_console_host, url_host
from unifi_core.tls import CertificateVerificationError, certificate_safe_middleware, ssl_setting

logger = logging.getLogger(__name__)

__all__ = [
    "ConsoleIdentityMismatch",
    "ConsoleIdentityUnavailable",
    "identity_from_status",
    "identity_from_system",
    "read_console_identity",
    "verify_console_identity",
]

SYSTEM_PATH = "/api/system"
STATUS_PATH = "/status"
# Both answers are small; a larger body is not one of these endpoints.
_MAX_BODY_BYTES = 256 * 1024


class ConsoleIdentityUnavailable(UniFiConnectionError):
    """The console did not report an identity, so it cannot be checked."""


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
        failure = ConsoleIdentityUnavailable(f"The console could not be reached to read its identity ({error.reason}).")
    except TimeoutError:
        failure = ConsoleIdentityUnavailable("The console did not answer in time to read its identity.")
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
    async with aiohttp.ClientSession(trust_env=False) as session:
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


def main(argv: list[str] | None = None) -> int:
    """``python -m unifi_core.targeting.identity --host H [--port P] [--verify-ssl] [--ssl-fingerprint F]``.

    Prints the console's identity (``mac:...`` or ``controller:...``) on stdout
    for setup to record. On failure prints why on stderr, without the address,
    and exits 1; an invalid host exits 2. Sends no credentials.
    """
    import argparse
    import sys

    parser = argparse.ArgumentParser(prog="python -m unifi_core.targeting.identity", description=main.__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=443)
    parser.add_argument("--verify-ssl", action="store_true")
    parser.add_argument("--ssl-fingerprint")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args(argv)
    try:
        identity = asyncio.run(
            read_console_identity(
                args.host,
                args.port,
                verify_ssl=args.verify_ssl,
                ssl_fingerprint=args.ssl_fingerprint,
                timeout=args.timeout,
            )
        )
    except (ConsoleIdentityUnavailable, CertificateVerificationError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except ValueError:
        print("The host is not a hostname or IP address, or the fingerprint is malformed.", file=sys.stderr)
        return 2
    print(identity.token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
