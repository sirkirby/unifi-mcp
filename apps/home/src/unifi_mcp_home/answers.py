"""What the person has answered so far. Questions change this record, and the settings are made from it at the end.

A key or a console is never taken out of the record, only marked as not used. So nothing that goes wrong
while asking can lose one, and answering again starts from the answers before.
"""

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
    # What the person calls the console, while its app is being chosen.
    label: str = ""
    used: bool = True
    key: str = field(default="", repr=False)
    use_key: bool = True
    # The certificate the person trusts on the port that takes the key, for an app that has such a port.
    key_certificate: str = ""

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

    @property
    def has_key(self) -> bool:
        return bool(self.key and self.use_key)


@dataclass
class App:
    """One application, the consoles that run it, and what bots may do there."""

    name: str
    places: list[Place] = field(default_factory=list)
    used: bool = True
    limit: str = "look"
    doors: bool = False
    # Turned off on the control page. What is saved for it stays, so it can be turned on again.
    off: bool = False

    @property
    def title(self) -> str:
        return TITLES[self.name]

    @property
    def chosen(self) -> list[Place]:
        """Where it is used. An app on one console has no other place to be used, so yes to it means there."""
        if not self.used or len(self.places) == 1:
            return self.places if self.used else []
        return [place for place in self.places if place.used]


Answers = dict[str, App]

TITLES = {
    "network": "Network",
    "protect": "Protect",
    "access": "Access",
    "drive": "Drive",
    "innerspace": "InnerSpace",
}


def read(data: dict) -> Answers:
    """The answers that saved settings came from."""

    def place(name: str, handle: str, given: dict[str, str]) -> Place:
        product = home.PRODUCTS[name]
        # As for its server: an app's own name for a setting counts over the shared one, and a blank one not at all.
        login = {home.short_name(key, product): given[key] for key in sorted(given, key=len) if given[key]}
        handle = login.pop("CONSOLE_NAME", handle)
        return Place(handle, login, key=login.pop("API_KEY", ""), key_certificate=login.pop("API_SSL_FINGERPRINT", ""))

    return {
        name: App(
            name,
            [
                place(name, "", options["login"]),
                *(place(name, handle, login) for handle, login in options.get("consoles", {}).items()),
            ],
            used=group == "products",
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
        key = {"API_KEY": place.key, "API_SSL_FINGERPRINT": place.key_certificate} if place.has_key else {}
        return {prefix + name: value for name, value in {**place.login, **key}.items() if value}

    groups = {"products": {}, "off": {}}
    for name, app in answers.items():
        off = app.off and not app.used
        places = app.places if off else app.chosen
        if not places:
            continue
        main, *others = places
        prefix = home.PRODUCTS[name].prefix
        groups["off" if off else "products"][name] = {
            "limit": app.limit,
            # For a container from before there were three levels: it allows less then, never more.
            "changes": app.limit == "disrupt",
            "doors": app.doors,
            "login": {**login(prefix, main), **({f"{prefix}CONSOLE_NAME": main.handle} if main.handle else {})},
            "consoles": {other.handle: login("UNIFI_", other) for other in others},
        }
    return groups


def start(saved: Answers, suggested: dict[str, bool]) -> Answers:
    """Answers for a new set of consoles. What was chosen before is the suggestion."""
    return {name: App(name, used=name in saved and saved[name].used if saved else suggested[name]) for name in TITLES}


def consoles_in(answers: Answers) -> dict[str, str]:
    """The short name of every console, by its identity."""
    return {place.login.get("CONSOLE_IDENTITY", ""): place.handle for app in answers.values() for place in app.places}


def add_console(
    answers: Answers, saved: Answers, console: Console, username: str, password: str, applications: list[str]
) -> None:
    """Put a console the person signed in to on every app it runs, with what was saved for that very console."""
    names = {**consoles_in(saved), **consoles_in(answers)}
    known = place_on(saved, console)
    handle = _handle_for(console, names, known)
    for name in applications:
        before = saved.get(name)
        old = _place_in(before, console) if before else None
        place = _signed_in(old, handle, console, username, password)
        place.label = console.label
        if old:
            answers[name].limit, answers[name].doors, answers[name].off = before.limit, before.doors, before.off
        # A console that was there before and not used for this app was left out.
        place.used = bool(old) or not before or known is None
        answers[name].places.append(place)


def _login_to(console: Console, username: str, password: str) -> dict[str, str]:
    return {
        "HOST": console.host,
        "PORT": str(console.port),
        "USERNAME": username,
        "PASSWORD": password,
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


def _signed_in(old: Place | None, handle: str, console: Console, username: str, password: str) -> Place:
    """The place for the login the person just gave, with what else was saved for that console.

    A key is kept only while the console is reached the same way. A console says itself which one it is, so
    without that a device that claims to be this one would be sent the key.
    """
    login = _login_to(console, username, password)
    if old is None:
        return Place(handle, login)
    kept = {} if moved(old, console) else {"key": old.key, "key_certificate": old.key_certificate}
    return Place(handle, {**old.login, **login}, **kept)


def moved(place: Place, console: Console) -> bool:
    """Whether the console is reached another way than before, so a saved key would go somewhere new."""
    before = (place.login.get("HOST"), place.login.get("PORT") or "443", place.login.get("SSL_FINGERPRINT"))
    return before != (console.host, str(console.port), console.fingerprint)


def put_console(answers: Answers, console: Console, username: str, password: str, applications: list[str]) -> None:
    """Use a console for exactly *applications*, with the login the person just gave."""
    handle = _handle_for(console, consoles_in(answers), place_on(answers, console))
    for name in TITLES:
        app = answers.get(name) or App(name)
        old = _place_in(app, console)
        new = [_signed_in(old, handle, console, username, password)] if name in applications else []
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
