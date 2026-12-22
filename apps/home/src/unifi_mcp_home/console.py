"""Look at a console before trusting it, then sign in and see which applications it runs."""

from __future__ import annotations

import asyncio
import hashlib
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp
from unifi_core.targeting.identity import (
    ConsoleIdentityUnavailable,
    ConsoleIdentityUnreachable,
    read_console_identity,
)
from unifi_core.tls import CertificateVerificationError, ssl_setting

from unifi_mcp_home.web import read_object

TIMEOUT = 15
MAX_BODY = 4 * 1024 * 1024


class ConsoleProblem(Exception):
    """Something the person can act on, in words they can use. Holds no login."""


class SignInRefused(ConsoleProblem):
    """The console answered and did not accept the login."""


class SignInPaused(ConsoleProblem):
    """The console is refusing every sign-in for now, so asking for another password would only make it worse."""


@dataclass(frozen=True)
class Console:
    host: str
    port: int
    fingerprint: str
    identity: str
    name: str
    model: str

    @property
    def runs_unifi_os(self) -> bool:
        return self.identity.startswith("mac:")

    @property
    def label(self) -> str:
        return self.name or self.model or self.host


def parse_address(text: str) -> tuple[str, int]:
    """``192.168.1.1``, ``unifi.home:8443`` or a pasted ``https://...`` address."""
    plain = text.strip()
    if "://" not in plain:
        # A bare IPv6 address has no place for a port, so it needs its brackets back.
        plain = f"https://[{plain}]" if plain.count(":") > 1 and not plain.startswith("[") else f"https://{plain}"
    try:
        parts = urlsplit(plain)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ConsoleProblem("The part after : must be a port number, such as 8443") from None
    if parts.scheme != "https" or not host or parts.username is not None or port == 0:
        raise ConsoleProblem("Type the address you open UniFi with, such as 192.168.1.1")
    return host, port or 443


async def _certificate(host: str, port: int) -> str:
    """The SHA-256 fingerprint of the certificate the address shows. Checks nothing and sends nothing."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # A console signs its own; the person confirms it, and it is pinned.
    async with asyncio.timeout(TIMEOUT):
        _, writer = await asyncio.open_connection(host, port, ssl=context)
    try:
        return hashlib.sha256(writer.get_extra_info("ssl_object").getpeercert(binary_form=True)).hexdigest()
    finally:
        writer.close()


def _session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(
        trust_env=False,
        cookie_jar=aiohttp.CookieJar(unsafe=True),
        timeout=aiohttp.ClientTimeout(total=TIMEOUT),
    )


async def look_at(address: str) -> Console:
    """Who answers at *address*. Every request after the first look is bound to the certificate it showed."""
    host, port = parse_address(address)
    try:
        fingerprint = await _certificate(host, port)
        identity = await read_console_identity(host, port, ssl_fingerprint=fingerprint, timeout=TIMEOUT)
    except (OSError, TimeoutError, ConsoleIdentityUnreachable):
        raise ConsoleProblem(
            f"Nothing answered at {host}. Check the address, and that this device is on the same network."
        ) from None
    except (ConsoleIdentityUnavailable, CertificateVerificationError, ValueError):
        raise ConsoleProblem(f"Something answered at {host}, but it does not look like a UniFi console.") from None
    if not identity.token.isprintable() or not set(identity.token).isdisjoint("\"' "):
        raise ConsoleProblem(f"What answered at {host} gave an identity this container cannot trust.")
    name = model = ""
    try:
        async with _session() as session:
            pin = ssl_setting(False, fingerprint)
            async with session.get(f"https://{_url(host)}:{port}/api/system", ssl=pin, allow_redirects=False) as answer:
                body = await read_object(answer, MAX_BODY)
    except (aiohttp.ClientError, TimeoutError):
        body = {}
    if isinstance(body.get("name"), str):
        name = _plain(body["name"])
    if isinstance(body.get("hardware"), dict) and isinstance(body["hardware"].get("shortname"), str):
        model = _plain(body["hardware"]["shortname"])
    return Console(host, port, fingerprint, identity.token, name, model)


def _url(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _plain(text: str) -> str:
    """A console's own text, safe to print: no control characters, and short."""
    return "".join(char for char in text if char.isprintable())[:60].strip()


async def _still_the_same(console: Console) -> None:
    """Right before a password is sent: a certificate can be shared, so the identity is asked for again."""
    try:
        now = await read_console_identity(
            console.host, console.port, ssl_fingerprint=console.fingerprint, timeout=TIMEOUT
        )
    except (ConsoleIdentityUnavailable, CertificateVerificationError, OSError, TimeoutError):
        raise ConsoleProblem("The console stopped answering, or shows another certificate. Nothing was sent.") from None
    if now.token != console.identity:
        raise ConsoleProblem("Another console answers at that address now. Nothing was sent.")


async def sign_in(console: Console, username: str, password: str) -> list[str]:
    """The applications running on *console*, once the login works. The login is not kept."""
    base = f"https://{_url(console.host)}:{console.port}"
    pin = ssl_setting(False, console.fingerprint)
    login, logout = ("/api/auth/login", "/api/auth/logout") if console.runs_unifi_os else ("/api/login", "/api/logout")
    await _still_the_same(console)
    try:
        async with _session() as session:
            async with session.post(
                base + login, ssl=pin, allow_redirects=False, json={"username": username, "password": password}
            ) as answer:
                status, headers = answer.status, answer.headers
            if status == 499:
                raise SignInRefused("That account asks for a second step at sign-in, which this container cannot do.")
            if status == 429:
                raise SignInPaused("The console is refusing sign-ins for now. Wait 15 minutes, then run setup again.")
            if status in (400, 401, 403):
                raise SignInRefused("The console did not accept that username and password.")
            if status != 200:
                raise ConsoleProblem(
                    f"The console answered the sign-in with an error ({status}). Try again in a minute."
                )
            if not console.runs_unifi_os:
                applications = ["network"]
            else:
                async with session.get(base + "/api/apps", ssl=pin, allow_redirects=False) as answer:
                    listed = (await read_object(answer, MAX_BODY)).get("controllers")
                applications = [
                    str(app.get("name"))
                    for app in (listed if isinstance(listed, list) else [])
                    if isinstance(app, dict) and app.get("isInstalled") and app.get("isConfigured")
                ]
            token = headers.get("X-Updated-CSRF-Token") or headers.get("X-CSRF-Token")
            try:
                async with session.post(
                    base + logout, ssl=pin, allow_redirects=False, headers={"X-CSRF-Token": token} if token else {}
                ):
                    pass
            except (aiohttp.ClientError, TimeoutError):
                pass  # The session ends by itself.
    except (aiohttp.ClientError, OSError, TimeoutError):
        raise ConsoleProblem("The console stopped answering during the sign-in. Try again.") from None
    return applications
