"""``docker exec -it unifi-mcp page``: turn the page on or off, and get back in when the password is lost."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from unifi_mcp_home import settings as home
from unifi_mcp_home.page import access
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
            page = access.load(self.config_dir)
        except home.NotSetUp:
            return self._turn_on()
        except home.SettingsError as problem:
            ui.say(f"{problem}")
            if ui.yes("Turn the page off, so it can be turned on again?", True):
                return self._turn_off()
            return 1
        ui.say(f"The control page is on at {page.url}")
        ui.say(f"  Certificate:  {two_lines(page.fingerprint)}\n")
        choice = ui.choose(
            "What would you like to do?",
            {
                "nothing": "Leave it as it is",
                "code": "Get a one-time code to sign in with, if the password is lost or refused",
                "password": "Set a new password, and sign everyone out",
                "address": "Change its address, or make a new certificate",
                "off": "Turn it off",
            },
            "nothing",
        )
        return {
            "nothing": lambda: 0,
            "code": self._code,
            "password": self._new_password,
            "address": self._move,
            "off": self._turn_off,
        }[choice]()

    def _turn_on(self) -> int:
        ui = self.terminal
        try:
            home.usable(self.config_dir)
        except home.SettingsError:
            ui.say("Set up this device first: docker exec -it unifi-mcp setup")
            return 1
        ui.say("The control page lets you see and change what bots may do, your consoles and your API keys, in a")
        ui.say("browser on your home network. It has its own password. No bot can open it.\n")
        if not ui.yes("Turn it on?", False):
            ui.say("It stays off.")
            return 0
        if (address := self._address()) is None or (password := self._password()) is None:
            ui.say("It stays off.")
            return 0
        access.turn_on(self.config_dir, address, password)
        self._show_made(password)
        self._how_to_open(started=True)
        return 0

    def _address(self) -> str | None:
        ui = self.terminal
        ui.say("\nWhich address will you open it at? Use this device's own address on your home network,")
        ui.say("such as 192.168.1.50. Give it a fixed address in your router, so it does not change.")
        while given := ui.ask("This device's address (Enter alone goes back)"):
            try:
                address = access.parse_address(given)
            except access.PageProblem as problem:
                ui.say(str(problem))
                continue
            if access.is_public(address):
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

    def _how_to_open(self, started: bool) -> None:
        ui, page = self.terminal, access.load(self.config_dir)
        host, port = access.host_and_port(page.address)
        if not host.replace(".", "").isdecimal():
            host = f"[{host}]" if ":" in host else "<this device's IP address>"
        ui.say("\nThe page is on." if started else "\nThe page has moved.")
        ui.say("If you have not made the container with this port before, make it again now. Your settings stay:\n")
        ui.say("  docker rm -f unifi-mcp")
        ui.say(f"  docker run -d --name unifi-mcp --restart unless-stopped -p {host}:{port}:{access.PORT} \\")
        ui.say(f"    -v unifi-mcp:/config {IMAGE}\n")
        ui.say(f"Then open  {page.url}")
        ui.say("Your browser warns you the first time, because this container signs its own certificate.")
        ui.say("Before you go on, look at the certificate there. Its SHA-256 fingerprint must be this:")
        ui.say(f"  Certificate:  {two_lines(page.fingerprint)}")

    def _code(self) -> int:
        ui = self.terminal
        ui.say(f"\n  One-time code:  {access.new_code(self.config_dir)}\n")
        ui.say("On the sign-in screen, choose to use a one-time code. It works once, for 10 minutes.")
        return 0

    def _new_password(self) -> int:
        if (password := self._password()) is None:
            self.terminal.say("The password stays as it is.")
            return 0
        access.set_password(self.config_dir, password)
        self._show_made(password)
        self.terminal.say("The new password works now. Everyone who was signed in is signed out.")
        return 0

    def _move(self) -> int:
        now = access.load(self.config_dir).address.removesuffix(f":{access.PORT}")
        self.terminal.say(f"\nThe address is {now} now. Type the same one to get a new certificate for it.")
        if (address := self._address()) is None:
            self.terminal.say("The address and certificate stay as they are.")
            return 0
        access.move(self.config_dir, address)
        self._how_to_open(started=False)
        return 0

    def _turn_off(self) -> int:
        access.turn_off(self.config_dir)
        self.terminal.say("The page is off. Its password and certificate are gone.")
        self.terminal.say("To close the port too, make the container again without the -p part.")
        return 0
