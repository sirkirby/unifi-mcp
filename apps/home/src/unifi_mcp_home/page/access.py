"""How the page is opened: its address, its certificate, its password and one-time codes.

``/config/page.json`` exists only while the page is on. It never holds the password or a code, only what
checks them::

    {"address": "192.168.1.50:8443", "certificate": "...", "key": "...",
     "password": {"salt": "...", "hash": "..."}, "code": {"hash": "...", "until": 0}}
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import ipaddress
import re
import secrets
import ssl
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from unifi_mcp_home import settings as home

PAGE_FILE = "page.json"
# Inside the container. The person can publish it on another one.
PORT = 8443
SHORTEST = 12
CODE_LASTS = 10 * 60
# Browsers on Apple devices refuse a certificate that is valid for longer than 825 days.
CERTIFICATE_LASTS = datetime.timedelta(days=820)
# 32 MB for each guess, so a stolen file is slow to search and a small device can still keep up.
SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}


class PageProblem(home.SettingsError):
    """Something the person can put right, in words they can use."""


@dataclass(frozen=True)
class PageSettings:
    """The page as it is turned on now."""

    address: str
    certificate: str
    key: str = field(repr=False)
    password: dict[str, str] = field(repr=False)
    code: dict | None = field(repr=False, default=None)

    @property
    def url(self) -> str:
        return f"https://{self.address.removesuffix(':443')}"

    @property
    def fingerprint(self) -> str:
        return x509.load_pem_x509_certificate(self.certificate.encode()).fingerprint(hashes.SHA256()).hex()

    @property
    def ends(self) -> datetime.datetime:
        return x509.load_pem_x509_certificate(self.certificate.encode()).not_valid_after_utc

    @property
    def listens_as(self) -> tuple[str, str]:
        """What the running page has to be started again for. A new password or code is not that."""
        return self.address, self.certificate

    def is_password(self, given: str) -> bool:
        """Slow on purpose: call it outside the event loop."""
        return hmac.compare_digest(_hash(given, self.password["salt"]), self.password["hash"])

    def tls(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        # Python reads a key only from a file, so it stands in memory for a moment, private to this user.
        with tempfile.NamedTemporaryFile("w", dir=home.MEMORY if home.MEMORY.is_dir() else None) as file:
            file.write(self.certificate + self.key)
            file.flush()
            context.load_cert_chain(file.name)
        return context


def _hash(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **SCRYPT).hex()


def _code_hash(code: str) -> str:
    # 128 random bits cannot be searched for, so this one need not be slow.
    return hashlib.sha256(code.encode()).hexdigest()


def load(config_dir: Path = home.CONFIG_DIR) -> PageSettings:
    """The page's settings. NotSetUp when it is off."""
    data = home.read_json(config_dir / PAGE_FILE)
    password, code = data.get("password"), data.get("code")
    texts = [data.get(name) for name in ("address", "certificate", "key")]
    if isinstance(password, dict):
        texts += [password.get("salt"), password.get("hash")]
    if not isinstance(password, dict) or not all(isinstance(text, str) and text for text in texts):
        raise home.SettingsError(f"{PAGE_FILE} is not complete; run: docker exec -it unifi-mcp page")
    if code is not None and not (
        isinstance(code, dict) and isinstance(code.get("hash"), str) and isinstance(code.get("until"), int)
    ):
        code = None
    page = PageSettings(*texts[:3], password=password, code=code)
    try:
        page.fingerprint, bytes.fromhex(password["salt"])
    except ValueError:
        raise home.SettingsError(f"{PAGE_FILE} cannot be used; run: docker exec -it unifi-mcp page") from None
    return page


def _change(config_dir: Path, instead_of: PageSettings | None = None, **changes: object) -> PageSettings:
    """The page's settings with *changes*. With *instead_of*, only while its password is still the one in use."""
    with home.locked(config_dir):
        if instead_of and load(config_dir).password != instead_of.password:
            raise home.SavedElsewhere("The password was changed somewhere else in the meantime.")
        home.write_private(config_dir / PAGE_FILE, {**home.read_json(config_dir / PAGE_FILE), **changes})
        return load(config_dir)


# -- turning it on and off ----------------------------------------------------


def parse_address(text: str) -> str:
    """The address the page is opened at, exactly as a browser names it: ``192.168.1.50:8443``."""
    given = text.strip().lower()
    if "://" not in given:
        given = f"https://[{given}]" if given.count(":") > 1 and not given.startswith("[") else f"https://{given}"
    wrong = PageProblem("Type the address of this device on your home network, such as 192.168.1.50")
    try:
        parts = urlsplit(given)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise wrong from None
    if parts.scheme != "https" or parts.username is not None or parts.path.strip("/") or parts.query or port == 0:
        raise wrong
    try:
        number = ipaddress.ip_address(host)
        host = f"[{number}]" if number.version == 6 else str(number)
    except ValueError:
        # Only digits and dots is a mistyped number, never a name.
        if not re.fullmatch(r"(?=.*[a-z])[a-z0-9-]+(\.[a-z0-9-]+)*", host):
            raise wrong from None
    return f"{host}:{port or PORT}"


def host_and_port(address: str) -> tuple[str, int]:
    host, _, port = address.rpartition(":")
    return host.strip("[]"), int(port)


def is_public(address: str) -> bool:
    """Whether the address is one on the internet. A name does not say."""
    try:
        return ipaddress.ip_address(host_and_port(address)[0]).is_global
    except ValueError:
        return False


def _certificate(address: str) -> dict[str, str]:
    host = host_and_port(address)[0]
    try:
        names = [x509.IPAddress(ipaddress.ip_address(host))]
    except ValueError:
        names = [x509.DNSName(host)]
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "UniFi MCP home")])
    # A clock that is a little behind on the other device must not make it invalid.
    start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + CERTIFICATE_LASTS)
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return {
        "address": address,
        "certificate": made.public_bytes(serialization.Encoding.PEM).decode(),
        "key": private.decode(),
    }


def _password(password: str) -> dict[str, dict[str, str]]:
    salt = secrets.token_hex(16)
    return {"password": {"salt": salt, "hash": _hash(password, salt)}}


def password_problem(password: str) -> str:
    """Why a password cannot be used, or nothing."""
    if len(password) < SHORTEST:
        return f"Use at least {SHORTEST} characters."
    if len(password) > 200 or not password.isprintable():
        return "Use at most 200 ordinary characters."
    return ""


def new_password() -> str:
    """One to write down: 80 random bits, in letters and numbers that are not mistaken for each other."""
    letters = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(letters) for _ in range(4)) for _ in range(4))


def turn_on(config_dir: Path, address: str, password: str) -> None:
    with home.locked(config_dir):
        home.write_private(config_dir / PAGE_FILE, {**_certificate(address), **_password(password)})


def turn_off(config_dir: Path) -> None:
    with home.locked(config_dir):
        (config_dir / PAGE_FILE).unlink(missing_ok=True)


def move(config_dir: Path, address: str) -> None:
    """Another address, with a certificate for it."""
    _change(config_dir, **_certificate(address))


def set_password(config_dir: Path, password: str, instead_of: PageSettings | None = None) -> PageSettings:
    """A new password. It ends every session and any code, because both came from someone who knew the old way in."""
    return _change(config_dir, instead_of, **_password(password), code=None)


def new_code(config_dir: Path) -> str:
    code = secrets.token_hex(16)
    _change(config_dir, code={"hash": _code_hash(code), "until": int(time.time()) + CODE_LASTS})
    return "-".join(code[i : i + 4] for i in range(0, len(code), 4))


def use_code(config_dir: Path, given: str) -> PageSettings | None:
    """The page's settings that *given* is the code for. It is gone after that, however many ask at once."""
    hashed = _code_hash(re.sub(r"[^0-9a-f]", "", given.lower()))

    def is_for(page: PageSettings) -> bool:
        return page.code is not None and hmac.compare_digest(hashed, page.code["hash"])

    # Anyone can send a wrong one, so those never stand in line with whoever is saving.
    if not is_for(load(config_dir)):
        return None
    with home.locked(config_dir):
        page = load(config_dir)
        if not is_for(page):
            return None
        home.write_private(config_dir / PAGE_FILE, {**home.read_json(config_dir / PAGE_FILE), "code": None})
        return page if time.time() < page.code["until"] else None
