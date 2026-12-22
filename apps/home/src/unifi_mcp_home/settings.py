"""What setup saved in the volume, read back strictly.

``/config`` holds::

    relay.json            where the relay connects: url, token, location_name
    products.json         {"network": {"changes": false}, ...}: the products that run
    <product>.env         that product's console login, in the plugins' settings format
    <product>.d/*.env     its other consoles, one file each
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_shared.settings_file import SettingsFileReport, parse_settings

CONFIG_DIR = Path("/config")


@dataclass(frozen=True)
class Product:
    name: str
    module: str
    port: int

    @property
    def prefix(self) -> str:
        return f"UNIFI_{self.name.upper()}_"


PRODUCTS = {
    product.name: product
    for product in (
        Product("network", "unifi_network_mcp.main", 3000),
        Product("protect", "unifi_protect_mcp.main", 3001),
        Product("access", "unifi_access_mcp.main", 3002),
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
    product: Product
    file: Path
    consoles_dir: Path
    changes: bool


@dataclass(frozen=True)
class HomeSettings:
    relay: RelaySettings
    products: tuple[ProductSettings, ...]


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise NotSetUp(f"{path.name} is not there yet") from None
    except (OSError, ValueError) as error:
        raise SettingsError(f"{path.name} cannot be read ({type(error).__name__})") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path.name} is not a JSON object")
    return data


def _check_login_file(path: Path, product: Product) -> None:
    try:
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        raise NotSetUp(f"{path.name} is not there yet") from None
    except (OSError, UnicodeDecodeError) as error:
        raise SettingsError(f"{path.name} cannot be read ({type(error).__name__})") from None
    for key in parse_settings(text, SettingsFileReport(), path.name):
        name = key.removeprefix(product.prefix) if key.startswith(product.prefix) else key.removeprefix("UNIFI_")
        if not _CONNECTION.fullmatch(name):
            raise SettingsError(f"{path.name} sets {key}, which is not a connection setting")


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
        login, consoles = config_dir / f"{name}.env", config_dir / f"{name}.d"
        _check_login_file(login, product)
        for extra in sorted(consoles.glob("*.env")) if consoles.is_dir() else ():
            _check_login_file(extra, product)
        products.append(ProductSettings(product, login, consoles, options["changes"]))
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
