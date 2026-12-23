"""What the person has answered so far. Questions change this record, and the settings are made from it at the end.

A key or a console is never taken out of the record, only marked as not used. So nothing that goes wrong
while asking can lose one, and answering again starts from the answers before.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from unifi_mcp_home import settings as home
from unifi_mcp_home.console import Console


@dataclass
class Place:
    """One app on one console."""

    handle: str
    # Everything that reaches the console, by the short names of its settings. The API key has fields of its own.
    login: dict[str, str] = field(repr=False)
    # What the person calls the console, while its app is being chosen.
    label: str = ""
    used: bool = True
    key: str = field(default="", repr=False)
    use_key: bool = True
    # The certificate the person trusts on the port that takes the key, for an app that has such a port.
    key_port: str = ""

    @property
    def console(self) -> Console | None:
        """Its console, when the login says which one that is."""
        host, port, fingerprint, identity = (
            self.login.get(name, "") for name in ("HOST", "PORT", "SSL_FINGERPRINT", "CONSOLE_IDENTITY")
        )
        if not (host and fingerprint and identity and (port or "443").isdecimal()):
            return None
        return Console(host, int(port or 443), fingerprint, identity, self.handle, "")

    @property
    def has_key(self) -> bool:
        return bool(self.key and self.use_key)


@dataclass
class App:
    """One application, the consoles that run it, and what bots may do there."""

    name: str
    places: list[Place] = field(default_factory=list)
    used: bool = True
    changes: bool = False
    doors: bool = False

    @property
    def title(self) -> str:
        return TITLES[self.name]

    @property
    def chosen(self) -> list[Place]:
        return [place for place in self.places if place.used] if self.used else []


Answers = dict[str, App]

TITLES = {
    "network": "Network",
    "protect": "Protect",
    "access": "Access",
    "drive": "Drive",
    "innerspace": "InnerSpace",
}


def read(products: dict[str, dict]) -> Answers:
    """The answers that saved settings came from."""

    def place(name: str, handle: str, given: dict[str, str]) -> Place:
        product = home.PRODUCTS[name]
        # An app's own name for a setting counts over the shared one, as it does for its server.
        login = {home.short_name(key, product): given[key] for key in sorted(given, key=len)}
        handle = login.pop("CONSOLE_NAME", handle)
        return Place(handle, login, key=login.pop("API_KEY", ""), key_port=login.pop("API_SSL_FINGERPRINT", ""))

    return {
        name: App(
            name,
            [
                place(name, "", options["login"]),
                *(place(name, handle, login) for handle, login in options.get("consoles", {}).items()),
            ],
            changes=options["changes"],
            doors=options["doors"],
        )
        for name, options in products.items()
    }


def write(answers: Answers) -> dict[str, dict]:
    """The settings for what was chosen, each app's main console first."""

    def login(prefix: str, place: Place) -> dict[str, str]:
        key = {"API_KEY": place.key, "API_SSL_FINGERPRINT": place.key_port} if place.has_key else {}
        return {prefix + name: value for name, value in {**place.login, **key}.items() if value or name in place.login}

    products = {}
    for name, app in answers.items():
        if not app.chosen:
            continue
        main, *others = app.chosen
        prefix = home.PRODUCTS[name].prefix
        products[name] = {
            "changes": app.changes,
            "doors": app.doors,
            "login": {**login(prefix, main), **({f"{prefix}CONSOLE_NAME": main.handle} if main.handle else {})},
            "consoles": {other.handle: login("UNIFI_", other) for other in others},
        }
    return products


def keys_not_used(before: Answers, now: Answers) -> list[tuple[str, str]]:
    """The app and console of every key in *before* that *now* leaves without one, for whatever reason."""

    def having(answers: Answers) -> dict[tuple[str, str], str]:
        return {
            (name, place.login.get("CONSOLE_IDENTITY", "")): place.handle
            for name, app in answers.items()
            for place in app.chosen
            if place.has_key
        }

    kept = having(now)
    return [(name, handle) for (name, identity), handle in having(before).items() if (name, identity) not in kept]
