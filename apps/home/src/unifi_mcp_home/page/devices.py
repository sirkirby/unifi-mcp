"""Access to the page from away: whether it is on, and the passkeys that open it.

It is part of ``/config/page.json``, and on while it is there::

    "away": {"relay": "https://...", "home": "...", "password": "<its salt>",
             "devices": [{"passkey": "...", "name": "iPhone", "added": 0}]}

It belongs to the relay it was turned on for, and the devices to the home (the relay's id for it) they were added to.
It ends with the page's password, unless that was changed on the page. A passkey is only its public half, so it opens
nothing by itself.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from fido2.utils import websafe_decode, websafe_encode
from fido2.webauthn import AttestedCredentialData

from unifi_mcp_home import settings as home
from unifi_mcp_home.page.access import PAGE_FILE

MOST_DEVICES = 20
LONGEST_NAME = 60


class DeviceProblem(home.SettingsError):
    """Something the person can put right, in words they can use."""


@dataclass(frozen=True)
class Device:
    passkey: AttestedCredentialData = field(repr=False)
    name: str
    added: int

    @property
    def id(self) -> str:
        return websafe_encode(self.passkey.credential_id)


@dataclass(frozen=True)
class Away:
    relay: str
    home: str = ""
    devices: tuple[Device, ...] = ()


def load(config_dir: Path) -> Away | None:
    """Access from away, or None while it is off. One that is damaged is off, and never keeps the page at home shut."""
    data = home.read_json(config_dir / PAGE_FILE)
    try:
        away = data["away"]
        if away["password"] != data["password"]["salt"]:
            return None
        devices = tuple(
            Device(AttestedCredentialData(websafe_decode(one["passkey"])), str(one["name"]), int(one["added"]))
            for one in away["devices"]
        )
        return Away(str(away["relay"]), str(away["home"]), devices)
    except Exception:
        return None


def turn_on(config_dir: Path, relay: str) -> None:
    _change(config_dir, lambda away: away if away and away.relay == relay else Away(relay))


def turn_off(config_dir: Path, unless_for: str | None = None) -> None:
    """Forget the devices too: turning it on again, or linking this relay again, must not let an old one back in."""
    _change(config_dir, lambda away: away if away and unless_for and away.relay == unless_for else None)


def only_for(config_dir: Path, relay: str, home_id: str) -> None:
    """Forget devices that were added to another home on this relay: their address and passkeys name that one."""
    away = load(config_dir)
    if away and away.relay == relay and away.home != home_id:
        _change(config_dir, lambda now: Away(relay, home_id) if now == away else now)


def add(
    config_dir: Path,
    relay: str,
    home_id: str,
    passkey: AttestedCredentialData,
    name: str,
    still: Callable[[], bool] = lambda: True,
) -> Device:
    """One more, if *still* says so while nobody else can change anything here."""
    name = " ".join(name.split())[:LONGEST_NAME]
    device = Device(passkey, name if name and name.isprintable() else "Device", int(time.time()))

    def with_it(away: Away | None) -> Away:
        if away is None or (away.relay, away.home) != (relay, home_id) or not still():
            raise DeviceProblem("Access from away was changed in the meantime. Make a new link.")
        others = tuple(one for one in away.devices if one.id != device.id)
        if len(others) >= MOST_DEVICES:
            raise DeviceProblem("There are too many devices. Remove one you no longer use first.")
        return Away(relay, home_id, (*others, device))

    _change(config_dir, with_it)
    return device


def remove(config_dir: Path, device_id: str) -> None:
    _change(
        config_dir,
        lambda away: away and replace(away, devices=tuple(one for one in away.devices if one.id != device_id)),
    )


def _change(config_dir: Path, change: Callable[[Away | None], Away | None]) -> None:
    with home.locked(config_dir):
        away = change(load(config_dir))
        data = home.read_json(config_dir / PAGE_FILE)
        data.pop("away", None)
        if away:
            devices = [
                {"passkey": websafe_encode(one.passkey), "name": one.name, "added": one.added} for one in away.devices
            ]
            data["away"] = {
                "relay": away.relay,
                "home": away.home,
                "password": data["password"]["salt"],
                "devices": devices,
            }
        home.write_private(config_dir / PAGE_FILE, data)
