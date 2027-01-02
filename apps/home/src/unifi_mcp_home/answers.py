"""What a person chose: which apps, on which consoles, and what bots may do there. ``read`` makes this record from the
saved settings, the page changes it, and ``write`` makes the settings from it."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from unifi_mcp_home import settings as home
from unifi_mcp_home.console import ACCESS_API_PORT, Console


@dataclass
class Place:
    """One app on one console."""

    handle: str
    # Everything that reaches the console, by the short names of its settings. The API key has fields of its own.
    login: dict[str, str] = field(repr=False)
    key: str = field(default="", repr=False)
    # Whether ``key`` is the address of the key in a vault, and not the key.
    key_in_vault: bool = False
    # The certificate the person trusts on the port that takes the key, for an app that has such a port.
    key_certificate: str = ""

    @property
    def password_in_vault(self) -> str:
        """The address of the password, when that is in a vault."""
        return self.login.get("PASSWORD_REF", "")

    @property
    def console_id(self) -> str:
        """Which console this is. A login made by hand may not say, and then only its address does."""
        return self.login.get("CONSOLE_IDENTITY") or self.address

    @property
    def address(self) -> str:
        return f"{self.login.get('HOST', '')}:{self.login.get('PORT') or 443}"

    def is_on(self, identity: str, address: str) -> bool:
        """Whether this is on the console with that identity that is reached at that address."""
        return self.console_id in (identity, address)

    @property
    def console(self) -> Console | None:
        """Its console, when the login says which one that is."""
        host, port, fingerprint, identity = (
            self.login.get(name, "") for name in ("HOST", "PORT", "SSL_FINGERPRINT", "CONSOLE_IDENTITY")
        )
        access_port = self.login.get("API_PORT", "") or str(ACCESS_API_PORT)
        if not (host and fingerprint and identity and (port or "443").isdecimal() and access_port.isdecimal()):
            return None
        return Console(host, int(port or 443), fingerprint, identity, self.handle, "", int(access_port))


@dataclass
class App:
    """One application, the consoles that run it, and what bots may do there."""

    name: str
    places: list[Place] = field(default_factory=list)
    limit: str = "look"
    doors: bool = False
    # Turned off on the control page. What is saved for it stays, so it can be turned on again.
    off: bool = False

    @property
    def title(self) -> str:
        return TITLES[self.name]


Answers = dict[str, App]

TITLES = {
    "network": "Network",
    "protect": "Protect",
    "access": "Access",
    "drive": "Drive",
    "innerspace": "InnerSpace",
}


def read(data: dict) -> Answers:
    """The record that saved settings came from."""

    def place(name: str, handle: str, given: dict[str, str]) -> Place:
        product = home.PRODUCTS[name]
        # As for its server: an app's own name for a setting counts over the shared one, and a blank one not at all.
        login = {home.short_name(key, product): given[key] for key in sorted(given, key=len) if given[key]}
        handle = login.pop("CONSOLE_NAME", handle)
        key, address = login.pop("API_KEY", ""), login.pop("API_KEY_REF", "")
        return Place(handle, login, key or address, bool(address), login.pop("API_SSL_FINGERPRINT", ""))

    return {
        name: App(
            name,
            [
                place(name, "", options["login"]),
                *(place(name, handle, login) for handle, login in options.get("consoles", {}).items()),
            ],
            limit=home.limit_of(name, options),
            doors=options["doors"],
            off=group == "off",
        )
        for group in ("products", "off")
        for name, options in data.get(group, {}).items()
    }


def write(answers: Answers) -> dict[str, dict]:
    """The settings for what was chosen, and for what is turned off. Each app's main console comes first."""

    def login(prefix: str, place: Place) -> dict[str, str]:
        name = "API_KEY_REF" if place.key_in_vault else "API_KEY"
        key = {name: place.key, "API_SSL_FINGERPRINT": place.key_certificate} if place.key else {}
        return {prefix + name: value for name, value in {**place.login, **key}.items() if value}

    groups = {"products": {}, "off": {}}
    for name, app in answers.items():
        main, *others = app.places
        prefix = home.PRODUCTS[name].prefix
        groups["off" if app.off else "products"][name] = {
            "limit": app.limit,
            # For a container from before there were three levels: it allows less then, never more.
            "changes": app.limit == "disrupt",
            "doors": app.doors,
            "login": {**login(prefix, main), **({f"{prefix}CONSOLE_NAME": main.handle} if main.handle else {})},
            "consoles": {other.handle: login("UNIFI_", other) for other in others},
        }
    return groups


def consoles_in(answers: Answers) -> dict[str, str]:
    """The short name of every console, by its identity."""
    return {place.login.get("CONSOLE_IDENTITY", ""): place.handle for app in answers.values() for place in app.places}


def _login_to(console: Console, username: str, password: str, in_vault: bool) -> dict[str, str]:
    return {
        "HOST": console.host,
        "PORT": str(console.port),
        "USERNAME": username,
        "PASSWORD_REF" if in_vault else "PASSWORD": password,
        "SSL_FINGERPRINT": console.fingerprint,
        "CONSOLE_IDENTITY": console.identity,
    }


def _handle_for(console: Console, names: dict[str, str], before: Place | None) -> str:
    """Bots know a console by its short name, so it keeps the one it had, and no other console gets it."""
    if before and before.handle:
        return before.handle
    return _handle(console, {name for identity, name in names.items() if identity != console.identity})


def _place_in(app: App, console: Console) -> Place | None:
    return next((place for place in app.places if place.is_on(console.identity, console.address)), None)


def place_on(answers: Answers, console: Console) -> Place | None:
    """Something saved for that console."""
    return next((place for app in answers.values() if (place := _place_in(app, console))), None)


def _signed_in(old: Place | None, handle: str, login: dict[str, str], console: Console) -> Place:
    """The place for the login the person just gave, with what else was saved for that console.

    A key is kept only while the console is reached the same way. A console says itself which one it is, so
    without that a device that claims to be this one would be sent the key.
    """
    if old is None:
        return Place(handle, login)
    kept = (
        {}
        if moved(old, console)
        else {"key": old.key, "key_in_vault": old.key_in_vault, "key_certificate": old.key_certificate}
    )
    # The password they gave takes the place of the one before, wherever either is kept.
    before = {name: value for name, value in old.login.items() if name not in ("PASSWORD", "PASSWORD_REF")}
    return Place(handle, {**before, **login}, **kept)


def moved(place: Place, console: Console) -> bool:
    """Whether the console is reached another way than before, so a saved key would go somewhere new."""
    before = (place.login.get("HOST"), place.login.get("PORT") or "443", place.login.get("SSL_FINGERPRINT"))
    return before != (console.host, str(console.port), console.fingerprint)


def put_console(
    answers: Answers,
    console: Console,
    username: str,
    password: str,
    applications: list[str],
    in_vault: bool = False,
) -> None:
    """Use a console for exactly *applications*, with the login the person just gave.

    *password* is its address when it is *in_vault*.
    """
    login = _login_to(console, username, password, in_vault)
    handle = _handle_for(console, consoles_in(answers), place_on(answers, console))
    for name in TITLES:
        app = answers.get(name) or App(name)
        old = _place_in(app, console)
        new = [_signed_in(old, handle, login, console)] if name in applications else []
        # In the same position: the first one is the app's main console.
        at = app.places.index(old) if old else len(app.places)
        app.places[at : at + bool(old)] = new
        if app.places:
            answers[name] = app
        else:
            answers.pop(name, None)


def take_out(answers: Answers, console_id: str) -> None:
    """Stop using a console, and forget its login and keys."""
    for name, app in list(answers.items()):
        app.places = [place for place in app.places if place.console_id != console_id]
        if not app.places:
            del answers[name]


def _handle(console: Console, taken: set[str]) -> str:
    """A short name for a console: its own name where that works, and never one in use."""
    plain = re.sub(r"[^a-z0-9]+", "-", console.name.lower()).strip("-")[:28].strip("-")
    if not re.fullmatch(r"[a-z][a-z0-9-]*", plain) or plain in ("all", "any", "default", "none"):
        plain = "home"
    handle, number = plain, 2
    while handle in taken:
        handle, number = f"{plain}-{number}", number + 1
    return handle


def removed(saved: Answers, data: dict) -> list[str]:
    """Everything in *saved* that the settings in *data* no longer have, whatever the reason."""
    now, gone = read(data), []
    for name, app in saved.items():
        left = now[name].places if name in now else []
        for place in app.places:
            on = f" on {place.handle}" if place.handle else ""
            same = [new for new in left if place.is_on(new.login.get("CONSOLE_IDENTITY", ""), new.address)]
            kept = next((new for new in same if new.handle == place.handle), same[0] if same else None)
            if kept is None:
                gone.append(f"{app.title}{on}" + (" and its API key" if place.key else ""))
            elif place.key and not kept.key:
                gone.append(f"The {app.title} API key{on}")
    return gone
