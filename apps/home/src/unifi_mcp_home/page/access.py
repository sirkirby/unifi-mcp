"""How the page is opened: the names it answers to, its certificate, its password and one-time codes.

The first start makes ``/config/page.json`` with a certificate. The password joins it when someone chooses one. The
file never holds the password or a code, only what checks them::

    {"certificate": "...", "key": "...", "address": "unifi.example.com:8443",
     "password": {"salt": "...", "hash": "..."}, "code": {"hash": "...", "until": 0}}

``address`` is there only when the person gave the page a name of its own.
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
RENEW_BEFORE = datetime.timedelta(days=14)
# Names that only a home network or a tailnet gives out. Any other could be pointed at this device by a stranger's page.
HOME_NAMES = (".local", ".lan", ".home", ".internal", ".home.arpa", ".localdomain", ".localhost", ".ts.net")
ANYWHERE = f"https://<this device's address>:{PORT}"
SOMEONE_ELSE = (
    "Then someone else opened the page first, and may have changed things here. Start again with nothing.\n"
    "This deletes everything saved on this device:\n"
    "  docker rm -f unifi-mcp\n"
    "  docker volume rm unifi-mcp\n"
    "Then run the install command again, and choose the password right away."
)
# 32 MB for each guess, so a stolen file is slow to search and a small device can still keep up.
SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}


class PageProblem(home.SettingsError):
    """Something the person can put right, in words they can use."""


@dataclass(frozen=True)
class PageSettings:
    """How the page is opened now."""

    certificate: str
    key: str = field(repr=False)
    # None until someone chose one.
    password: dict[str, str] | None = field(repr=False, default=None)
    code: dict | None = field(repr=False, default=None)
    address: str | None = None

    @property
    def url(self) -> str:
        """Where to open it, as far as this container can know."""
        return f"https://{self.address.removesuffix(':443')}" if self.address else ANYWHERE

    def answers_to(self, host: str) -> bool:
        """Whether a browser that opened the page at *host* did so at this device, and not at a name someone else
        pointed here. An address or a home network's own name cannot be that."""
        name = re.sub(r":\d{1,5}$", "", host)
        if self.address and name == re.sub(r":\d+$", "", self.address):
            return True
        try:
            ipaddress.ip_address(name[1:-1] if name.startswith("[") and name.endswith("]") else name)
        except ValueError:
            return bool(re.fullmatch(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*", name)) and (
                "." not in name or name.endswith(HOME_NAMES)
            )
        return True

    @property
    def fingerprint(self) -> str:
        return x509.load_pem_x509_certificate(self.certificate.encode()).fingerprint(hashes.SHA256()).hex()

    @property
    def ends(self) -> datetime.datetime:
        return x509.load_pem_x509_certificate(self.certificate.encode()).not_valid_after_utc

    @property
    def listens_as(self) -> tuple[str | None, str]:
        """What the running page has to be started again for. A new password or code is not that."""
        return self.address, self.certificate

    def is_password(self, given: str) -> bool:
        """Slow on purpose: call it outside the event loop."""
        return self.password is not None and hmac.compare_digest(
            _hash(given, self.password["salt"]), self.password["hash"]
        )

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
    """The page's settings. NotSetUp before the first start made them."""
    data = home.read_json(config_dir / PAGE_FILE)
    password, code, address = data.get("password"), data.get("code"), data.get("address")
    texts = [data.get(name) for name in ("certificate", "key")]
    # Only a password that is not there at all may be chosen by whoever comes first. A damaged one is still one.
    if "password" in data:
        texts += [password.get("salt"), password.get("hash")] if isinstance(password, dict) else [None]
    if address is not None:
        texts.append(address)
    if not all(isinstance(text, str) and text for text in texts):
        raise home.SettingsError(f"{PAGE_FILE} is not complete; run: docker exec -it unifi-mcp page")
    if code is not None and not (
        isinstance(code, dict) and isinstance(code.get("hash"), str) and isinstance(code.get("until"), int)
    ):
        code = None
    page = PageSettings(*texts[:2], password=password, code=code, address=address)
    try:
        page.fingerprint, bytes.fromhex(password["salt"] if password else "")
    except ValueError:
        raise home.SettingsError(f"{PAGE_FILE} cannot be used; run: docker exec -it unifi-mcp page") from None
    return page


def _change(config_dir: Path, instead_of: PageSettings | None = None, **changes: object) -> PageSettings:
    """The page's settings with *changes*. With *instead_of*, only while its password is still the one in use."""
    with home.locked(config_dir):
        if instead_of and load(config_dir).password != instead_of.password:
            raise home.SavedElsewhere("The password was changed somewhere else in the meantime.")
        before = home.read_json(config_dir / PAGE_FILE)
        data, away = {**before, **changes}, before.get("away")
        # Access from away ends with the password it was turned on with. Whoever knew that one takes it along to the
        # next. It is gone for good after any other, also one that an older version of this container set.
        if isinstance(away, dict) and data.get("password") != before.get("password"):
            if instead_of and away.get("password") == before["password"]["salt"]:
                data["away"] = {**away, "password": data["password"]["salt"]}
            else:
                del data["away"]
        home.write_private(config_dir / PAGE_FILE, data)
        return load(config_dir)


# -- the first start and the first password --------------------------------------


def prepare(config_dir: Path) -> PageSettings:
    """The page's settings, with a certificate that is still good. The first start makes one."""

    def good() -> PageSettings | None:
        try:
            page = load(config_dir)
        except home.NotSetUp:
            return None
        return page if page.ends - datetime.datetime.now(datetime.UTC) > RENEW_BEFORE else None

    if page := good():
        return page
    with home.locked(config_dir):
        if page := good():
            return page
        try:
            before = home.read_json(config_dir / PAGE_FILE)
        except home.NotSetUp:
            before = {}
        home.write_private(config_dir / PAGE_FILE, {**before, **_certificate(before.get("address"))})
        return load(config_dir)


def holds_something(config_dir: Path) -> bool:
    """Whether there is a login or a relay's token here, readable or not, that a stranger must not get to use."""
    return any((config_dir / name).exists() for name in (home.HOME_FILE, home.LINK_FILE))


def first_password(config_dir: Path, password: str) -> PageSettings | None:
    """Set the first password for whoever came first, or None when there is something here for a stranger to take."""
    made = _password(password)
    with home.locked(config_dir):
        if load(config_dir).password is not None:
            raise home.SavedElsewhere("Someone chose a password already. Reload the page and sign in with it.")
        if holds_something(config_dir):
            return None
        home.write_private(config_dir / PAGE_FILE, {**home.read_json(config_dir / PAGE_FILE), **made})
        return load(config_dir)


# -- another name, password or code ---------------------------------------------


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
    """Whether an IP address is one on the internet."""
    try:
        return ipaddress.ip_address(address).is_global
    except ValueError:
        return False


def _certificate(address: str | None) -> dict[str, str]:
    """A new one. This container cannot see the address its device has, so the name in it is only right when the
    person gave one. A browser warns about the certificate either way, because nobody else signed it."""
    host = host_and_port(address)[0] if address else "localhost"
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
        **({"address": address} if address else {}),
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


def start_over(config_dir: Path, password: str) -> None:
    """Replace a file that cannot be used."""
    with home.locked(config_dir):
        home.write_private(config_dir / PAGE_FILE, {**_certificate(None), **_password(password)})


def move(config_dir: Path, address: str) -> None:
    """Answer to another name or address too, with a certificate for it."""
    _change(config_dir, **_certificate(address))


def set_password(config_dir: Path, password: str, instead_of: PageSettings | None = None) -> PageSettings:
    """A new password. It ends every session and any code, because both came from someone who knew the old way in.

    One from the terminal is for whoever lost their page to someone else, so it also turns off access from away: a
    device that was added there would still get in.
    """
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
