"""What was saved in the volume, read back strictly.

``/config/home.json`` holds everything, so it can only change as a whole::

    {"id": "...",                       a new one for every save
     "relay": {"url", "token", "location_name"},
     "products": {"network": {"limit": "look", "changes": false, "doors": false,
                              "login": {"UNIFI_NETWORK_HOST": ...},
                              "consoles": {"cabin": {"UNIFI_HOST": ...}}}}}

``off`` can stand beside ``products``, with apps in the same form: turned off on the control page, and
kept so they can be turned on again. Nothing runs from it.

A login can hold a secret's address in place of the secret: ``UNIFI_NETWORK_PASSWORD_REF`` or ``..._API_KEY_REF``, such
as ``op://home/console/password``. ``vaults`` then stands beside ``products`` with what signs in to the vault, by the
scheme of its addresses: ``{"op": {"token": "ops_..."}}``. A container from before this refuses such a login, so going
back to one takes typed secrets.

``limit`` is the most bots may do in an app. ``changes`` is what it was before there were three levels:
true only when everything is allowed, so an older container allows less with these settings, never more.

``/config/link.json`` is a relay link that was not finished; nothing runs from it. It is
written before the home code is used, so a lost answer can be asked for again.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType

from unifi_core.targeting import is_console_handle, normalize_console_host
from unifi_core.tls import parse_fingerprint
from unifi_core.vault import Vault, scheme_of
from unifi_core.vault.onepassword import OnePasswordVault
from unifi_mcp_shared.console_settings import ConsoleSettingsError, load_console_registry
from unifi_mcp_shared.settings_file import SETTINGS_FILE_VAR, apply_settings_file

CONFIG_DIR = Path("/config")
MEMORY = Path("/dev/shm")
HOME_FILE = "home.json"
LINK_FILE = "link.json"
RELAY_KEYS = ("url", "token", "location_name")
# What stays when this home is linked again. Everything else in the file is about the link.
KEPT_WHEN_LINKED = ("products", "off", "vaults")

# The most bots may do in an app, least first, and the effect its server is limited to for it.
LEVELS = {"look": "read", "change": "change", "disrupt": "disrupt"}


@dataclass(frozen=True)
class Product:
    name: str
    module: str
    port: int
    # Whether an API key can stand in for a username and password.
    key_alone: bool = False
    # Settings its server also takes from another console's file.
    console_keys: frozenset[str] = frozenset()

    @property
    def lookup_tool(self) -> str:
        return "unifi_read" if self.name == "network" else f"{self.name}_read"

    @property
    def prefix(self) -> str:
        return f"UNIFI_{self.name.upper()}_"


PRODUCTS = {
    product.name: product
    for product in (
        Product("network", "unifi_network_mcp.main", 3000, True, frozenset({"UNIFI_CONTROLLER_TYPE"})),
        Product("protect", "unifi_protect_mcp.main", 3001),
        Product("access", "unifi_access_mcp.main", 3002, True, frozenset({"UNIFI_API_SSL_FINGERPRINT"})),
        Product("drive", "unifi_drive_mcp.main", 3004),
        Product("innerspace", "unifi_innerspace_mcp.main", 3005),
    )
}

# The vaults this container can read, by the scheme of their addresses.
VAULTS: dict[str, Callable[[str], Vault]] = {OnePasswordVault.scheme: OnePasswordVault}

# A login may say how to reach a console and nothing else. What bots may do in a
# product is its own setting, so nothing in a login can raise it.
_CONNECTION = re.compile(
    r"(?:HOST|PORT|API_PORT|USERNAME|PASSWORD|PASSWORD_REF|API_KEY|API_KEY_REF|SITE|VERIFY_SSL|SSL_FINGERPRINT|API_SSL_FINGERPRINT"
    r"|CONTROLLER_TYPE|CONSOLE_NAME|CONSOLE_IDENTITY)"
)

# The secrets that can be in a vault, and what a person calls them.
VAULT_KINDS = {"PASSWORD": "password", "API_KEY": "API key"}
REF = "_REF"


class SettingsError(Exception):
    """The saved settings cannot be used. The message never holds a saved value."""


class NotSetUp(SettingsError):
    """Nothing was saved yet."""


class SavedElsewhere(SettingsError):
    """Someone else saved these settings, so a save from here would undo theirs."""


class CannotSave(SettingsError):
    """The disk does not take it, such as one that is full. What was saved before is still there."""


class Busy(SettingsError):
    """Someone else is saving right now. The same thing works in a moment."""


@dataclass(frozen=True)
class RelaySettings:
    url: str
    location_name: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class ProductSettings:
    """One product's checked settings. The servers get these values, never the live files."""

    product: Product
    limit: str
    doors: bool
    login: dict[str, str] = field(repr=False)
    consoles: dict[str, dict[str, str]] = field(repr=False, default_factory=dict)

    @property
    def key(self) -> str:
        """Whether its consoles have an API key, in words."""
        logins = (self.login, *self.consoles.values())
        names = [_short_names(login, self.product) for login in logins]
        return key_words([bool(login.get("API_KEY") or login.get("API_KEY" + REF)) for login in names])

    @property
    def reached(self) -> list[tuple[str, str, int, bool]]:
        """Each console it logs in to: its name, host and port, and whether an API key works beside the login.

        The host is spelled as the server spells it, which finds its sign-ins by it: as given for the first console,
        in one canonical form for the others.
        """
        found = []
        for handle, login in (("", self.login), *self.consoles.items()):
            short = _short_names(login, self.product)
            if short.get("USERNAME"):
                port = short.get("PORT") or "443"
                name = handle or short.get("CONSOLE_NAME", "")
                key = bool(short.get("API_KEY") or short.get("API_KEY" + REF)) and self.product.key_alone
                host = short.get("HOST", "")
                with suppress(ValueError):
                    host = normalize_console_host(host) if handle else host
                found.append((name, host, int(port) if port.isdecimal() else 443, key))
        return found

    @property
    def references(self) -> dict[str, str]:
        """The address of every secret that is in a vault, and in words which secret that is."""
        found = {}
        for handle, login in (("", self.login), *self.consoles.items()):
            for key, value in login.items():
                if kind := _kind_at(key, self.product):
                    found.setdefault(value, f"the {self.product.name} {kind}{f' of {handle}' if handle else ''}")
        return found

    def with_secrets(self, secrets: Mapping[str, str]) -> ProductSettings:
        """The same with each address replaced by its secret, as the server takes it."""

        def filled(login: dict[str, str]) -> dict[str, str]:
            return {
                **{key: value for key, value in login.items() if not _kind_at(key, self.product)},
                **{
                    key.removesuffix(REF): secrets[value] for key, value in login.items() if _kind_at(key, self.product)
                },
            }

        others = {handle: filled(login) for handle, login in self.consoles.items()}
        return replace(self, login=filled(self.login), consoles=others)

    def write_to(self, folder: Path) -> None:
        """Save the login as the server reads it, and refuse whatever it would not read back the same."""
        (folder / "consoles").mkdir(mode=0o700, parents=True)
        for path, values in {
            folder / "login.env": self.login,
            **{folder / "consoles" / f"{name}.env": values for name, values in self.consoles.items()},
        }.items():
            path.touch(mode=0o600)
            # The reader takes off one pair of quotes and interprets nothing else.
            path.write_text("".join(f'{key}="{value}"\n' for key, value in values.items()), encoding="utf-8")
        read = {SETTINGS_FILE_VAR: str(folder / "login.env")}
        apply_settings_file(read)
        del read[SETTINGS_FILE_VAR]
        if read != self.login:
            raise SettingsError(f"the {self.product.name} login cannot be used")
        own = _short_names(self.login, self.product)
        try:
            _, consoles = load_console_registry(
                self.product.name,
                host=own["HOST"],
                port=own.get("PORT"),
                site=own.get("SITE"),
                environ={**self.login, f"{self.product.prefix}CONSOLES_DIR": str(folder / "consoles")},
                default_site="default",
                extra_keys=self.product.console_keys,
            )
        except ConsoleSettingsError as error:
            raise SettingsError(str(error)) from None
        if {console.path.stem: dict(console.values) for console in consoles} != self.consoles:
            raise SettingsError(f"another {self.product.name} console cannot be used")


@dataclass(frozen=True)
class HomeSettings:
    id: str
    # None until the home is linked, which is the last step of setting it up.
    relay: RelaySettings | None
    products: tuple[ProductSettings, ...]
    # What signs in to each vault, by the scheme of its addresses.
    vaults: dict[str, str] = field(repr=False, default_factory=dict)

    @property
    def references(self) -> dict[str, str]:
        """Every address, and in words the first secret that uses it."""
        found = {}
        for item in self.products:
            found = {**item.references, **found}
        return found


def _read_private(path: Path) -> str:
    """Read a saved file, once sure nobody else on the machine can read or change it."""
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), encoding="utf-8") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise SettingsError(f"{path.name} can be opened by others; chmod 600 it")
            return file.read()
    except FileNotFoundError:
        raise NotSetUp(f"{path.name} is not there yet") from None
    except (OSError, UnicodeDecodeError) as error:
        raise SettingsError(f"{path.name} cannot be read ({type(error).__name__})") from None


def read_json(path: Path) -> dict:
    """One saved file. It holds secrets, so it must be private, and no error quotes it."""
    try:
        data = json.loads(_read_private(path))
    except (ValueError, RecursionError) as error:
        raise SettingsError(f"{path.name} cannot be read ({type(error).__name__})") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path.name} is not a JSON object")
    return data


def short_name(key: str, product: Product) -> str:
    return key.removeprefix(product.prefix) if key.startswith(product.prefix) else key.removeprefix("UNIFI_")


def _kind_at(key: str, product: Product) -> str | None:
    """What a person calls the secret whose address *key* holds, or None when it holds no address."""
    name = short_name(key, product)
    return VAULT_KINDS.get(name.removesuffix(REF)) if name.endswith(REF) else None


def _short_names(login: dict[str, str], product: Product) -> dict[str, str]:
    return {short_name(key, product): value for key, value in login.items()}


def _login(given: object, product: Product, where: str) -> dict[str, str]:
    """Allow only connection settings, and require enough of them to log in."""
    if not isinstance(given, dict) or not all(
        isinstance(value, str) and value.isprintable() for item in given.items() for value in item
    ):
        raise SettingsError(f"{where} is not a login")
    for key in given:
        if not key.startswith("UNIFI_") or not _CONNECTION.fullmatch(short_name(key, product)):
            raise SettingsError(f"{where} sets {key}, which is not a connection setting")
    names = _short_names(given, product)
    for pin in ("SSL_FINGERPRINT", "API_SSL_FINGERPRINT"):
        try:
            parse_fingerprint(names.get(pin))
        except ValueError:
            raise SettingsError(f"{where} has a certificate fingerprint its server cannot use") from None
    for name, kind in VAULT_KINDS.items():
        if names.get(name) and names.get(name + REF):
            raise SettingsError(f"{where} has its {kind} twice, typed and as an address")
        if names.get(name + REF) and not scheme_of(names[name + REF]):
            raise SettingsError(f"{where} has an address for its {kind} that is not one")
        names[name] = names.get(name) or names.get(name + REF, "")
    needed = ["HOST"] if product.key_alone and names.get("API_KEY") else ["HOST", "USERNAME", "PASSWORD"]
    if missing := [name.lower() for name in needed if not names.get(name)]:
        raise SettingsError(f"{where} has no {' or '.join(missing)}")
    return dict(given)


def relay_from(given: object) -> RelaySettings:
    if not isinstance(given, dict) or not all(isinstance(given.get(key), str) and given[key] for key in RELAY_KEYS):
        raise SettingsError("the relay link needs url, token and location_name")
    if not given["url"].startswith("https://"):
        raise SettingsError("the relay link must start with https://")
    return RelaySettings(given["url"], given["location_name"], given["token"])


def vault_tokens(data: dict) -> dict[str, str]:
    """What signs in to each vault, by the scheme of its addresses."""
    given = data.get("vaults", {})
    if not isinstance(given, dict) or not all(
        scheme in VAULTS and isinstance(vault, dict) and isinstance(vault.get("token"), str) and vault["token"]
        for scheme, vault in given.items()
    ):
        raise SettingsError(f"{HOME_FILE} has a vault this container cannot use; update the container")
    return {scheme: vault["token"] for scheme, vault in given.items()}


def parse(data: dict) -> HomeSettings:
    """Check everything that was saved, or say what is wrong."""
    if not isinstance(data.get("id"), str):
        raise SettingsError(f"{HOME_FILE} is not complete")
    products = parse_products(data.get("products"))
    off = parse_products(data["off"]) if data.get("off") else ()
    if off:
        both = {item.product.name for item in off} & {item.product.name for item in products}
        if both:
            raise SettingsError(f"{HOME_FILE} has {' and '.join(sorted(both))} both on and off")
    vaults = vault_tokens(data)
    for item in (*products, *off):
        for reference, which in item.references.items():
            if scheme_of(reference) not in vaults:
                raise SettingsError(f"{which} is in a vault this home is not signed in to")
    relay = relay_from(data["relay"]) if data.get("relay") is not None else None
    return HomeSettings(data["id"], relay, products, vaults)


def limit_of(name: str, options: dict) -> str:
    """The app's level. Settings saved before there were three only say whether changes are allowed."""
    changes = options["changes"]
    limit = options.get("limit", "disrupt" if changes else "look")
    if limit not in tuple(LEVELS) or changes is not (limit == "disrupt"):
        raise SettingsError(f"{name} has a limit this container does not know; update the container")
    return limit


def parse_products(given: object) -> tuple[ProductSettings, ...]:
    """The apps alone."""
    if not isinstance(given, dict) or not given:
        raise SettingsError(f"{HOME_FILE} is not complete")
    products = []
    for name, options in given.items():
        product = PRODUCTS.get(name)
        if product is None:
            raise SettingsError(f"{HOME_FILE} names a product this container does not have")
        flags = [options.get(flag) for flag in ("changes", "doors")] if isinstance(options, dict) else []
        if not flags or not all(isinstance(flag, bool) for flag in flags):
            raise SettingsError(f"{name} needs changes and doors set to true or false")
        others = options.get("consoles", {})
        if not isinstance(others, dict) or not all(is_console_handle(handle) for handle in others):
            raise SettingsError(f"{name} has a console without a usable name")
        login = _login(options.get("login"), product, f"the {name} login")
        consoles = {handle: _login(values, product, f"{name} console {handle}") for handle, values in others.items()}
        products.append(ProductSettings(product, limit_of(name, options), options["doors"], login, consoles))
    return tuple(products)


def check_products(given: object, secrets: Mapping[str, str] = MappingProxyType({})) -> None:
    """Refuse whatever a server would not take, before anything is done that cannot be undone.

    *secrets* is what was just read from a vault. For any other address, any password will do to check the rest.
    """
    # Logins only touch the disk where the container keeps them anyway.
    with tempfile.TemporaryDirectory(dir=MEMORY if MEMORY.is_dir() else None) as folder:
        for item in parse_products(given):
            filled = {**dict.fromkeys(item.references, "x"), **secrets}
            item.with_secrets(filled).write_to(Path(folder) / item.product.name)


def load(config_dir: Path = CONFIG_DIR) -> HomeSettings:
    return parse(read_json(config_dir / HOME_FILE))


def used_vaults(data: dict) -> dict:
    """What signs in to the vaults that some login still uses. Any other sign-in is not worth keeping."""
    logins = (*parse_products(data["products"]), *(parse_products(data["off"]) if data.get("off") else ()))
    used = {scheme_of(reference) for item in logins for reference in item.references}
    return {scheme: vault for scheme, vault in data.get("vaults", {}).items() if scheme in used}


def usable(config_dir: Path = CONFIG_DIR) -> dict:
    """The saved settings as they are in the file, once they are known to be whole."""
    data = read_json(config_dir / HOME_FILE)
    parse(data)
    return data


@contextmanager
def locked(config_dir: Path, wait: float = 5) -> Iterator[None]:
    """Hold while a saved file is read and replaced. The page and the ``page`` command are two processes."""
    # The folder itself is the lock, so no file has to be made or cleaned up for it.
    descriptor = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        until = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise Busy("Someone else is saving settings right now. Try again in a moment.") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(descriptor)


@contextmanager
def saving(config_dir: Path, base: str | None, wait: float = 5) -> Iterator[None]:
    """Hold while replacing the settings named *base*, or None when there were none that could be used."""
    with locked(config_dir, wait):
        try:
            now = usable(config_dir)["id"]
        except SettingsError:
            now = None
        if now != base:
            raise SavedElsewhere("The settings were changed somewhere else in the meantime. Start again from those.")
        yield


def write_private(path: Path, data: dict) -> None:
    """Replace a file in one step: a crash or a full disk leaves the one before it."""
    with room_for(path) as write:
        write(data)


@contextmanager
def room_for(path: Path, size: int = 0) -> Iterator[Callable[[dict], None]]:
    """What replaces *path* in one step, once the disk has *size* bytes for it.

    Whoever does something in between that cannot be undone learns of a full disk before it, not after.
    """
    staged = None
    try:
        # A name of its own for every write, private from the start: two at once cannot mix.
        descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        staged = Path(name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:

            def put(text: str) -> None:
                file.seek(0)
                file.write(text)
                file.truncate()
                file.flush()
                os.fsync(file.fileno())

            def write(data: dict) -> None:
                put(json.dumps(data, indent=2))
                staged.replace(path)

            if size:
                put(" " * size)
            yield write
    except OSError as error:
        raise CannotSave(f"{path.name} cannot be saved: {error.strerror or type(error).__name__}.") from None
    finally:
        if staged:
            staged.unlink(missing_ok=True)


MAY = {
    "look": "can only look",
    "change": "can look and make ordinary changes",
    "disrupt": "can do everything, including what can disrupt or delete",
}


def allowed(name: str, *, limit: str, doors: bool, key: str) -> str:
    """What bots may do in one app, in the words of ``status``."""
    text = MAY[limit]
    if name == "access" and limit == "disrupt":
        text += ", and unlock doors" if doors else ", but not unlock doors"
    return text + (f", with {key}" if key else "")


def key_words(having: list[bool]) -> str:
    """Which of an app's consoles have an API key, one entry each."""
    return "an API key" if all(having) else "an API key on some consoles" if any(having) else ""


def fingerprint(config_dir: Path = CONFIG_DIR) -> tuple:
    """Changes whenever the saved settings do."""
    try:
        info = (config_dir / HOME_FILE).stat()
    except OSError:
        return ()
    return info.st_ino, info.st_mtime_ns, info.st_size, info.st_mode
