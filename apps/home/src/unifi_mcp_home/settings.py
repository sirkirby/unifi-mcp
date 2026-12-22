"""What setup saved in the volume, read back strictly.

``/config`` holds::

    relay.json            where the relay connects: url, token, location_name
    products.json         {"network": {"changes": false}, ...}: the products that run, and whether bots may
                          change things. Access also has "doors": whether they may lock and unlock.
    <product>.env         that product's console login, in the plugins' settings format
    <product>.d/*.env     its other consoles, one file each
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_shared.console_settings import ConsoleSettingsError, load_console_registry
from unifi_mcp_shared.settings_file import SETTINGS_FILE_VAR, apply_settings_file

CONFIG_DIR = Path("/config")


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

# A login file may say how to reach a console and nothing else. Whether a product
# may change things is decided in products.json, so a line here cannot turn it on.
_CONNECTION = re.compile(
    r"(?:HOST|PORT|API_PORT|USERNAME|PASSWORD|API_KEY|SITE|VERIFY_SSL|SSL_FINGERPRINT|API_SSL_FINGERPRINT"
    r"|CONTROLLER_TYPE|CONSOLE_NAME|CONSOLE_IDENTITY)"
)


class SettingsError(Exception):
    """The saved settings cannot be used. The message never holds a saved value."""


class NotSetUp(SettingsError):
    """Setup has not finished yet."""


@dataclass(frozen=True)
class RelaySettings:
    url: str
    location_name: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class ProductSettings:
    """One product's checked settings. The servers get these values, never the live files."""

    product: Product
    changes: bool
    doors: bool
    login: dict[str, str] = field(repr=False)
    consoles: dict[str, dict[str, str]] = field(repr=False, default_factory=dict)

    def write_to(self, folder: Path) -> None:
        """Save the checked values as ``login.env`` and ``consoles/<name>.env`` for the server to read."""
        (folder / "consoles").mkdir(mode=0o700, parents=True)
        for path, values in {
            folder / "login.env": self.login,
            **{folder / "consoles" / f"{name}.env": values for name, values in self.consoles.items()},
        }.items():
            path.touch(mode=0o600)
            # The reader takes off one pair of quotes and interprets nothing else.
            path.write_text("".join(f'{key}="{value}"\n' for key, value in values.items()), encoding="utf-8")


@dataclass(frozen=True)
class HomeSettings:
    relay: RelaySettings
    products: tuple[ProductSettings, ...]


def _read_private(path: Path) -> str:
    """Read a saved file, once sure nobody else on the machine can read or change it."""
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), encoding="utf-8") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise SettingsError(f"{path.name} can be opened by others; run setup again, or chmod 600 it")
            return file.read()
    except FileNotFoundError:
        raise NotSetUp(f"{path.name} is not there yet") from None
    except (OSError, UnicodeDecodeError) as error:
        raise SettingsError(f"{path.name} cannot be read ({type(error).__name__})") from None


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(_read_private(path))
    except (OSError, ValueError) as error:
        raise SettingsError(f"{path.name} cannot be read ({type(error).__name__})") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path.name} is not a JSON object")
    return data


def _read_login(path: Path, product: Product) -> dict[str, str]:
    """Read one login file the way the servers do, and refuse anything but connection settings."""
    _read_private(path)
    values = {SETTINGS_FILE_VAR: str(path)}
    report = apply_settings_file(values)
    if report.state == "missing":
        raise NotSetUp(f"{path.name} is not there yet")
    if report.state != "loaded" or any(level >= logging.ERROR for level, *_ in report.messages):
        raise SettingsError(f"{path.name} cannot be used; it must be a regular file only this container can change")
    del values[SETTINGS_FILE_VAR]
    _check_login(path.name, values, product)
    return values


def _check_login(file: str, values: dict[str, str], product: Product) -> dict[str, str]:
    """Allow only connection settings, and require enough of them to log in. Returns them by short name."""
    names = {}
    for key, value in values.items():
        name = key.removeprefix(product.prefix) if key.startswith(product.prefix) else key.removeprefix("UNIFI_")
        if not _CONNECTION.fullmatch(name):
            raise SettingsError(f"{file} sets {key}, which is not a connection setting")
        names[name] = value
    needed = ["HOST"] if product.key_alone and names.get("API_KEY") else ["HOST", "USERNAME", "PASSWORD"]
    missing = [name.lower() for name in needed if not names.get(name)]
    if missing:
        raise SettingsError(f"{file} has no {' or '.join(missing)}")
    return names


def _read_consoles(folder: Path, login: dict[str, str], product: Product) -> dict[str, dict[str, str]]:
    """The other consoles, by the servers' own rules: a set they would refuse is refused here."""
    own = _check_login(f"{product.name}.env", login, product)
    for path in folder.glob("*.env"):
        _read_private(path)
    try:
        _, consoles = load_console_registry(
            product.name,
            host=own["HOST"],
            port=own.get("PORT"),
            site=own.get("SITE"),
            environ={**login, f"{product.prefix}CONSOLES_DIR": str(folder)},
            default_site="default",
            extra_keys=product.console_keys,
        )
    except ConsoleSettingsError as error:
        raise SettingsError(str(error)) from None
    for console in consoles:
        _check_login(console.path.name, dict(console.values), product)
    return {console.path.stem: dict(console.values) for console in consoles}


def load(config_dir: Path = CONFIG_DIR) -> HomeSettings:
    """Read every saved setting, or say what is missing or wrong."""
    relay = _load_json(config_dir / "relay.json")
    if not all(isinstance(relay.get(key), str) and relay[key] for key in ("url", "token", "location_name")):
        raise SettingsError("relay.json needs url, token and location_name")
    if not relay["url"].startswith("https://"):
        raise SettingsError("relay.json: url must start with https://")
    chosen = _load_json(config_dir / "products.json")
    if not chosen:
        raise NotSetUp("no product is chosen yet")
    products = []
    for name, options in chosen.items():
        product = PRODUCTS.get(name)
        if product is None:
            raise SettingsError("products.json names a product this container does not have")
        if not isinstance(options, dict) or not isinstance(options.get("changes"), bool):
            raise SettingsError(f"products.json: {name} needs changes set to true or false")
        doors = options.get("doors", False)
        if not isinstance(doors, bool):
            raise SettingsError(f"products.json: {name} needs doors set to true or false")
        login = _read_login(config_dir / f"{name}.env", product)
        consoles = _read_consoles(config_dir / f"{name}.d", login, product)
        products.append(ProductSettings(product, options["changes"], doors, login, consoles))
    return HomeSettings(RelaySettings(relay["url"], relay["location_name"], relay["token"]), tuple(products))


def fingerprint(config_dir: Path = CONFIG_DIR) -> tuple:
    """Changes whenever a saved setting does."""
    seen = []
    for path in sorted([*config_dir.glob("*.json"), *config_dir.glob("*.env"), *config_dir.glob("*.d/*.env")]):
        try:
            info = path.stat()
        except OSError:
            continue
        seen.append((str(path), info.st_ino, info.st_mtime_ns, info.st_size))
    return tuple(seen)
