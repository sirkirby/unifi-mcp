"""``docker exec -it unifi-mcp page``: a way back into the control page, for when a browser alone will not do."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_home import settings as home
from unifi_mcp_home.page import access, devices
from unifi_mcp_home.terminal import Terminal, two_lines

IMAGE = "ghcr.io/sirkirby/unifi-mcp"


@dataclass
class PageQuestions:
    terminal: Terminal
    config_dir: Path = home.CONFIG_DIR
    _made: str = field(default="", repr=False)

    def run(self) -> int:
        ui = self.terminal
        try:
            page = access.prepare(self.config_dir)
        except (home.Busy, home.CannotSave):
            raise
        except home.SettingsError as problem:
            ui.say(f"{problem}")
            return self._start_over()
        self._how_to_open(page)
        choices = {
            "nothing": "Nothing",
            "code": "Get a one-time code to sign in with, if the password is lost or refused",
            "password": "Set a new password, and sign everyone out" if page.password else "Choose the page's password",
            "address": "Open it at a name of your own, or make a new certificate",
        }
        if not page.password:
            set_up = access.holds_something(self.config_dir)
            ui.say(
                "Its password has not been chosen yet. This home is set up already, so choose it here.\n"
                if set_up
                else "Nobody has chosen its password yet. The page asks for one when you open it.\n"
            )
            del choices["code"]
        choice = ui.choose(
            "What would you like to do?", choices, "password" if not page.password and set_up else "nothing"
        )
        return {
            "nothing": lambda: 0,
            "code": self._code,
            "password": lambda: self._new_password(page),
            "address": self._move,
        }[choice]()

    def _how_to_open(self, page: access.PageSettings) -> None:
        ui = self.terminal
        ui.say(f"Open  {page.url}  in a browser on your home network.")
        ui.say("Your browser warns you the first time, because this container signs its own certificate. The SHA-256")
        ui.say("fingerprint your browser shows for it must be this:")
        ui.say(f"  {two_lines(page.fingerprint)}\n")
        ui.say("If nothing answers there, make the container again with its port open. Your settings stay:")
        ui.say("  docker rm -f unifi-mcp")
        ui.say(f"  docker run -d --name unifi-mcp --restart unless-stopped -p {access.PORT}:{access.PORT} \\")
        ui.say(f"    -v unifi-mcp:/config {IMAGE}\n")

    def _start_over(self) -> int:
        """The file holds only what opens the page, so nothing else is lost with it."""
        ui = self.terminal
        ui.say("It can be made new, with another password and certificate. Your settings stay.")
        if (password := self._password()) is None:
            return 1
        access.start_over(self.config_dir, password)
        self._show_made(password)
        self._how_to_open(access.load(self.config_dir))
        return 0

    def _address(self) -> str | None:
        ui = self.terminal
        ui.say(
            "\nThe page answers at any address this device has, and at home names such as nas.local. A name from your"
        )
        ui.say("own domain, such as unifi.example.com, has to be added here.")
        while given := ui.ask("The name or address you open it at (Enter alone goes back)"):
            try:
                address = access.parse_address(given)
            except access.PageProblem as problem:
                ui.say(str(problem))
                continue
            if access.is_public(access.host_and_port(address)[0]):
                ui.say("That is an address on the internet, so anyone there could reach the sign-in screen.")
                if not ui.yes("Use it anyway?", False):
                    continue
            return address
        return None

    def _password(self) -> str | None:
        ui = self.terminal
        if ui.yes("\nMake a strong password for you?", True):
            self._made = access.new_password()
            return self._made
        while password := ui.secret("Password (Enter alone goes back)"):
            if problem := access.password_problem(password):
                ui.say(problem)
            elif ui.secret("The same password again") != password:
                ui.say("Those were not the same.")
            else:
                return password
        return None

    def _show_made(self, password: str) -> None:
        """Only once it is saved: one that is shown and then not saved would be written down for nothing."""
        if password == self._made:
            self.terminal.say(f"\n  Password:  {password}\n\nSave it in your password manager. It is not shown again.")

    def _code(self) -> int:
        ui = self.terminal
        ui.say(f"\n  One-time code:  {access.new_code(self.config_dir)}\n")
        ui.say("On the sign-in screen, choose to use a one-time code. It works once, for 10 minutes.")
        return 0

    def _new_password(self, page: access.PageSettings) -> int:
        if (password := self._password()) is None:
            self.terminal.say("Nothing was changed.")
            return 0
        was_on = devices.load(self.config_dir) is not None
        access.set_password(self.config_dir, password)
        self._show_made(password)
        if not page.password:
            self.terminal.say("It works now. Sign in with it on the page.")
        else:
            self.terminal.say("It works now, and everyone who was signed in is signed out.")
            if was_on:
                self.terminal.say("Access from away is off now. Turn it on again on the page, under Sign-in.")
            self.terminal.say(f"\nYou never chose the password before this one? {access.SOMEONE_ELSE}")
        return 0

    def _move(self) -> int:
        if (address := self._address()) is None:
            self.terminal.say("The page stays as it is.")
            return 0
        access.move(self.config_dir, address)
        self.terminal.say("\nThe page has a new certificate, and starts again with it now.")
        self._how_to_open(access.load(self.config_dir))
        return 0
