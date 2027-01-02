"""API keys, which UniFi asks for on top of a login for a few things."""

from __future__ import annotations

import re
from dataclasses import dataclass

from unifi_mcp_home.answers import App, Place


@dataclass(frozen=True)
class Key:
    """What an optional API key adds for bots that look, for bots allowed more, and where to make one."""

    looks: str
    # What else it adds at each level that gets something from it.
    more: dict[str, str]
    where: str


KEYS = {
    "network": Key(
        "app names in traffic reports and the order of firewall rules",
        {
            "change": "adding and renaming firewall zones",
            "disrupt": "adding, renaming and deleting firewall zones",
        },
        "In UniFi Network, as an administrator: Settings > Control Plane > Integrations.",
    ),
    "protect": Key(
        "full-quality camera snapshots",
        {
            "change": "more viewer, light and chime settings",
            "disrupt": "more camera, sensor, viewer, light and chime settings, and alarms that start a webhook",
        },
        "In UniFi Protect, as an administrator: Settings > Control Plane > Integrations.",
    ),
    "access": Key(
        "visitors and live door events",
        {"disrupt": "making visitor passes"},
        "In UniFi Access, as an administrator: Settings > General > API Token.\n"
        "A key from the console's own Integrations page does not work for Access.",
    ),
}


def takes_key(app: App, place: Place) -> bool:
    """Whether a key can be added here. A login of only a key, or one that does not say which console it is for,
    was not made by this container: it is left as it is."""
    console = place.console
    password = place.login.get("PASSWORD") or place.password_in_vault
    return bool(app.name in KEYS and console and console.runs_unifi_os and password)


def looks_like_key(text: str) -> bool:
    """Anything else could not be sent as it is, or read back the same."""
    return re.fullmatch(r"[\x21\x23-\x26\x28-\x7e]+", text) is not None


def can_be_key(text: str) -> bool:
    """Whether to offer this as a key, of all that an entry of a vault holds."""
    return looks_like_key(text) and len(text) >= 16 and "://" not in text


def what_it_adds(app: App) -> str:
    about = KEYS[app.name]
    return about.looks + (f", and {about.more[app.limit]}" if app.limit in about.more else "")


def what_it_must_allow(app: App) -> list[str]:
    """An Access key has permissions of its own, and its server uses it in place of the login."""
    if app.name != "access":
        return []
    edits = app.limit in KEYS[app.name].more
    more = (", edit visitors" if edits else "") + (", unlock doors" if app.doors else "")
    said = [
        f"The key must be allowed to view doors, devices and visitors{more}.",
        "With a key, bots no longer use the login for those.",
    ]
    if edits:
        said.append("Only viewing is tried here. If a bot is refused a change, check what the key allows.")
    return said
