"""Look at a console before trusting it, sign in to see which applications it runs, and try an API key."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp
from unifi_core import sign_ins
from unifi_core.targeting.identity import (
    ConsoleIdentityUnavailable,
    ConsoleIdentityUnreachable,
    identity_from_status,
    identity_from_system,
    read_console_identity,
)
from unifi_core.tls import CertificateVerificationError, ssl_setting

from unifi_mcp_home.web import plain, read_object

logger = logging.getLogger("unifi-mcp-home")

TIMEOUT = 15
SYSTEM_PATH, STATUS_PATH = "/api/system", "/status"
MAX_BODY = 4 * 1024 * 1024
# Small reads that only a working key gets. Access answers on a port of its own, and its keys can be allowed some
# things and not others. Its server uses a key that can view doors in place of the login, so it must do the rest too.
KEY_PATHS = {
    "network": ("/proxy/network/integration/v1/info",),
    "protect": ("/proxy/protect/integration/v1/meta/info",),
    "access": tuple(f"/api/v1/developer/{what}" for what in ("doors", "devices", "visitors?page_num=1&page_size=100")),
}
ACCESS_API_PORT = 12445
# How UniFi names the reason for an answer, such as AUTHENTICATION_FAILED_INVALID_CREDENTIALS.
_REASON = re.compile(r"[A-Z_]{1,80}")


class ConsoleProblem(Exception):
    """Something the person can act on, in words they can use. Holds no login."""


class SignInRefused(ConsoleProblem):
    """The console answered and did not accept the login."""


class SignInPaused(ConsoleProblem):
    """The console is refusing every sign-in for now, so asking for another password would only make it worse."""


class ConsoleFull(ConsoleProblem):
    """The console takes no more sign-ins for now, which says nothing about this login. *seconds* is how long."""

    def __init__(self, seconds: int) -> None:
        super().__init__(
            f"UniFi takes only {sign_ins.PER_MINUTE} sign-ins a minute, and this console just had that many. "
            f"That is not about your login. Try again in {seconds} seconds."
        )
        self.seconds = seconds


class KeyRefused(ConsoleProblem):
    """The console answered and will not take this key, so trying it again would not help."""


class PortNotTrusted(ConsoleProblem):
    """The port that takes the key shows a certificate nobody has agreed to yet. Nothing was sent."""

    def __init__(self, certificate: str) -> None:
        super().__init__("Nobody has confirmed the certificate on the port where Access takes its keys.")
        self.certificate = certificate


@dataclass(frozen=True)
class Console:
    host: str
    port: int
    fingerprint: str
    identity: str
    name: str
    model: str
    # Where Access takes its keys. A saved setting can name another port, and its server uses that one.
    access_port: int = ACCESS_API_PORT

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"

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


class _Reconnected(ConsoleProblem):
    """A second connection was about to open, and it could reach another console."""


def _one_connection() -> aiohttp.TraceConfig:
    """Let a session open one connection and no other: the next would not be the one that was checked."""
    opened = []

    async def opening(*_: object) -> None:
        if opened:
            raise _Reconnected("The console closed the connection during the sign-in. Try again.")
        opened.append(True)

    trace = aiohttp.TraceConfig()
    trace.on_connection_create_start.append(opening)
    return trace


def _session(*, one_connection: bool = False) -> aiohttp.ClientSession:
    return aiohttp.ClientSession(
        trace_configs=[_one_connection()] if one_connection else [],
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
        name = plain(body["name"])
    if isinstance(body.get("hardware"), dict) and isinstance(body["hardware"].get("shortname"), str):
        model = plain(body["hardware"]["shortname"])
    return Console(host, port, fingerprint, identity.token, name, model)


def _url(host: str) -> str:
    return f"[{host}]" if ":" in host else host


async def _still_the_same(session: aiohttp.ClientSession, base: str, pin: object, console: Console) -> None:
    """Ask who answers on the very connection the password is about to use."""
    for path, parse in ((SYSTEM_PATH, identity_from_system), (STATUS_PATH, identity_from_status)):
        async with session.get(base + path, ssl=pin, allow_redirects=False) as answer:
            # Read whatever it says, so the connection can be used again.
            body = await read_object(answer, MAX_BODY)
            now = parse(body) if answer.status == 200 else None
        if now is not None:
            if now.token != console.identity:
                raise ConsoleProblem("Another console answers at that address now. Nothing was sent.")
            return
    raise ConsoleProblem("The console did not say who it is this time. Nothing was sent.")


async def sign_in(console: Console, username: str, password: str) -> list[str]:
    """The applications running on *console*, once the login works. The login is not kept."""
    base = f"https://{_url(console.host)}:{console.port}"
    pin = ssl_setting(False, console.fingerprint)
    login, logout = ("/api/auth/login", "/api/auth/logout") if console.runs_unifi_os else ("/api/login", "/api/logout")
    try:
        async with _session(one_connection=True) as session:
            await _still_the_same(session, base, pin, console)
            async with session.post(
                base + login, ssl=pin, allow_redirects=False, json={"username": username, "password": password}
            ) as answer:
                status, headers = answer.status, answer.headers
                reason = str((await read_object(answer, MAX_BODY)).get("code"))
            if status != 200:
                known = reason if _REASON.fullmatch(reason) else "no reason"
                logger.warning("The console at %s answered a sign-in with %s (%s)", console.host, status, known)
            if status == 499:
                raise SignInRefused("That account asks for a second step at sign-in, which this container cannot do.")
            if status == 429:
                raise ConsoleFull(round(sign_ins.WINDOW_SECONDS))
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
            except (aiohttp.ClientError, TimeoutError, _Reconnected):
                pass  # The session ends by itself.
    except aiohttp.ServerFingerprintMismatch:
        raise ConsoleProblem(
            "The certificate at that address is not the one you confirmed. Nothing was sent. If you did not just "
            "update or replace the console, find out why before you go on."
        ) from None
    except (aiohttp.ClientError, OSError, TimeoutError):
        raise ConsoleProblem("The console stopped answering during the sign-in. Try again.") from None
    return applications


async def check_key(console: Console, application: str, key: str, trusted: str) -> str:
    """Try *key*. Returns the certificate of the port it is used on, when an app has one of its own.

    *trusted* is the certificate the person agreed to for that port: nothing is sent to another one.
    """
    base, pin = f"https://{_url(console.host)}:{console.port}", ssl_setting(False, console.fingerprint)
    try:
        async with _session(one_connection=True) as session:
            await _still_the_same(session, base, pin, console)
            if application != "access":
                for path in KEY_PATHS[application]:
                    status, body = await _try_key(session, base + path, pin, {"X-API-Key": key})
                    _accept(status, isinstance(body.get("applicationVersion"), str), application)
                return ""
        # That port cannot say which console it is, so only its certificate counts.
        certificate = await _certificate(console.host, console.access_port)
        if certificate != trusted:
            raise PortNotTrusted(certificate)
        base, pin = f"https://{_url(console.host)}:{console.access_port}", ssl_setting(False, certificate)
        async with _session() as session:
            for path in KEY_PATHS[application]:
                status, body = await _try_key(session, base + path, pin, {"Authorization": f"Bearer {key}"})
                _accept(status, body.get("code") == "SUCCESS", application, path.split("/")[-1].partition("?")[0])
        return certificate
    except aiohttp.ServerFingerprintMismatch:
        raise ConsoleProblem(
            "The certificate at that address is not the one this container knows. Nothing was sent. If you just "
            "updated or replaced the console, enter its address and login again."
        ) from None
    except (aiohttp.ClientError, OSError, TimeoutError):
        port = f" on port {console.access_port}, where Access takes its keys" if application == "access" else ""
        raise ConsoleProblem(f"The console did not answer{port}.") from None


def _accept(status: int, expected: bool, application: str, what: str = "") -> None:
    """Return if the answer is what a working key gets, and otherwise say what is wrong."""
    if status == 200 and expected:
        return
    if application == "access" and status in (401, 403):
        raise KeyRefused(
            f"Access did not let that key view {what}. It must be made in Access, still be valid, and be allowed to."
        )
    if status in (401, 403):
        raise KeyRefused(
            f"The console did not accept that key. It must be made in {application.capitalize()} on this console."
        )
    if status == 404:
        raise ConsoleProblem(
            "The console does not take API keys right now. If it just restarted, wait a minute. "
            "If not, update it in UniFi."
        )
    if status == 429:
        raise ConsoleProblem("The console is refusing requests for now. Wait a minute.")
    raise ConsoleProblem(f"The console gave an answer this container does not understand ({status}).")


async def _try_key(session: aiohttp.ClientSession, url: str, pin: object, headers: dict[str, str]) -> tuple[int, dict]:
    async with session.get(url, ssl=pin, allow_redirects=False, headers=headers) as answer:
        return answer.status, await read_object(answer, MAX_BODY)
