"""The page from away: through the owner's relay, with a passkey.

This process connects to the relay by itself, apart from the relay client that serves the bots. That one starts again
after every save, and only once every console answers, so a wrong password saved from a phone would shut its owner out.

Everything that lets someone in lives as long as one connection: the questions a passkey answers, the codes that add a
device, and the sessions. Whoever has this home's relay token could stand in for it and be handed one of those. They are
worth nothing once this home is connected again.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path

import aiohttp

from unifi_mcp_home import settings as home
from unifi_mcp_home.page import access, devices
from unifi_mcp_home.page.asks import Ask, Asks, as_given, problem
from unifi_mcp_home.page.door import Refused
from unifi_mcp_home.page.operations import BadRequest, Operations
from unifi_mcp_home.page.passkeys import Passkeys, origin_of
from unifi_mcp_home.page.sessions import Sessions

logger = logging.getLogger("unifi-mcp-home")

# What the page can count on here. The relay brings the page, so it can be newer than this home.
API = 1
CODE_LASTS = 10 * 60
LOOK_EVERY = 5
LONGEST_PAUSE = 60
PING_EVERY = 30
MOST_ASKED = 32
MOST_READ = 256 * 1024
MOST_SAID = 900 * 1024

# What the relay says while it does not connect this home, and how long to leave it alone then.
STATES = {
    401: ("refused", "Your relay does not accept this home. Link it again under Relay."),
    404: (
        "old",
        "Your relay does not know this yet. On the computer where you set it up, run: "
        "npx unifi-mcp-worker@latest upgrade",
    ),
    409: ("waiting", "Your relay still waits for you to confirm this home. Do that where you made the home code."),
    4000: (
        "replaced",
        "Another device connected to your relay as this home. If you did not set one up yourself, make a new home "
        "code and link this home again.",
    ),
}
OFFLINE = ("offline", "This home cannot reach your relay right now. It keeps trying.")


class FromAway(Asks):
    """What can be asked over one connection."""

    def __init__(
        self,
        config_dir: Path,
        relay: str,
        home_id: str,
        operations: Operations,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(Sessions(self._is_good_still, now), operations)
        self.url = f"{origin_of(relay)}/manage/{home_id}"
        self._config_dir, self._relay, self._now = config_dir, relay, now
        self._passkeys = Passkeys(relay, home_id, now)
        self._code: tuple[str, float] | None = None
        self._paths |= {
            "/way-in": self._way_in,
            "/sign-in": self._sign_in,
            "/device": self._start_adding,
            "/add-device": self._add,
        }

    def new_code(self) -> str:
        """What adds one more device, once."""
        code = secrets.token_urlsafe(16)
        self._code = (_hash(code), self._now() + CODE_LASTS)
        return code

    def _under(self, device: devices.Device) -> str:
        """What a session ends with: this device, and the page's password as it is."""
        password = access.load(self._config_dir).password
        return f"{password['salt'] if password else ''} {device.id}"

    def _devices(self) -> tuple[devices.Device, ...]:
        away = devices.load(self._config_dir)
        return away.devices if away and away.relay == self._relay else ()

    def _is_good_still(self, under: str) -> bool:
        try:
            return any(self._under(device) == under for device in self._devices())
        except home.SettingsError:
            return False

    async def _way_in(self, _ask: Ask) -> dict:
        return {"way": "passkey", "api": API, "nonce": self._passkeys.nonce()}

    async def _sign_in(self, ask: Ask) -> dict:
        nonce, answer = _signed(await ask.given())

        async def entering() -> str:
            device = self._passkeys.known(nonce, answer, self._devices())
            return self._sessions.start(self._under(device))

        return await self._let_in(entering(), "passkey, through the relay")

    async def _start_adding(self, ask: Ask) -> dict:
        """Before the device makes its passkey: one made for a link that does not work could replace a good one."""
        self._must_be_code(*await ask.texts("code"))
        location = home.read_json(self._config_dir / home.HOME_FILE).get("relay", {}).get("location_name")
        return {
            "nonce": self._passkeys.nonce(),
            "name": str(location or "Home"),
            "known": [device.id for device in self._devices()],
        }

    async def _add(self, ask: Ask) -> dict:
        given = await ask.given()
        code, name = given.pop("code", None), given.pop("name", None)
        if not isinstance(code, str) or not isinstance(name, str):
            raise BadRequest("This takes a code and a name.")
        nonce, answer = _signed(given)

        async def entering() -> str:
            used = self._must_be_code(code)
            passkey = self._passkeys.new(nonce, answer)
            # Gone before it is saved, so two that come at once cannot both use it.
            self._code = None
            try:
                device = await asyncio.to_thread(devices.add, self._config_dir, self._relay, passkey, name)
            except home.SettingsError:
                self._code = self._code or used
                raise
            logger.info("A device was added that can open the control page through the relay")
            return self._sessions.start(self._under(device))

        return await self._let_in(entering(), "new device, through the relay")

    def _must_be_code(self, given: str) -> tuple[str, float]:
        if self._code is None or self._now() >= self._code[1] or not hmac.compare_digest(_hash(given), self._code[0]):
            raise Refused(
                "This link does not work any more. Each one adds one device, within 10 minutes. If you did not use it "
                "yourself, look at the devices on your home's page, under Sign-in, and remove what is not yours."
            )
        return self._code


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode(errors="replace")).hexdigest()


def _signed(given: dict) -> tuple[str, dict]:
    if (
        set(given) != {"nonce", "answer"}
        or not isinstance(given["nonce"], str)
        or not isinstance(given["answer"], dict)
    ):
        raise BadRequest("This takes what a passkey signed.")
    return given["nonce"], given["answer"]


class AwayLink:
    """Keeps this home connected to its relay for the page, while its owner has that turned on."""

    def __init__(self, config_dir: Path, connector: Callable[[], aiohttp.BaseConnector | None] = lambda: None) -> None:
        self.state, self.detail = "off", ""
        self._connector = connector
        self.door: FromAway | None = None
        self._config_dir = config_dir
        self._look = asyncio.Event()
        self._last: tuple[str, str] | None = None
        self._answering: set[asyncio.Task] = set()

    def look_again(self) -> None:
        """Something was changed here, so do not wait to notice."""
        self._look.set()

    async def run(self, operations: Operations) -> None:
        """Until it is cancelled. Whatever goes wrong here must not take the page at home along."""
        tries = 0
        while True:
            pause = LOOK_EVERY
            try:
                wanted = await asyncio.to_thread(self._wanted)
                if wanted is None:
                    self._say("off")
                    tries = 0
                else:
                    was_on = await self._hold(wanted, operations)
                    tries = 0 if was_on else tries + 1
                    pause = min(LONGEST_PAUSE, 2**tries) if self.state != "replaced" else LONGEST_PAUSE
            except Exception as error:
                # Its text could hold an address or a token.
                logger.warning("The connection for the control page failed (%s)", type(error).__name__)
                self._say(*OFFLINE)
                pause = LONGEST_PAUSE
            if await self._changed_within(pause):
                tries = 0

    async def _changed_within(self, seconds: float) -> bool:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self._look.wait()
        changed = self._look.is_set()
        self._look.clear()
        return changed

    def _say(self, state: str, detail: str = "") -> None:
        if state != self.state and state not in ("off", "connecting"):
            logger.info("The control page through the relay: %s", state)
        self.state, self.detail = state, detail

    def _wanted(self) -> tuple[str, str] | None:
        """The relay to be connected to and this home's token for it, or None while access from away is off."""
        away = devices.load(self._config_dir)
        if away is None:
            return None
        try:
            relay = home.read_json(self._config_dir / home.HOME_FILE).get("relay")
            linked = home.relay_from(relay) if relay is not None else None
        except home.SettingsError:
            # Not readable just now. That says nothing about the relay.
            return self._last if self._last and self._last[0] == away.relay else None
        if linked is None or linked.url != away.relay:
            devices.turn_off(self._config_dir, unless_for=linked.url if linked else None)
            logger.warning("Access to the control page from away was turned off, because this home has another relay")
            return None
        self._last = (linked.url, linked.token)
        return self._last

    async def _hold(self, wanted: tuple[str, str], operations: Operations) -> bool:
        """Stay connected for as long as it lasts and is wanted. Whether there was a connection at all."""
        relay, token = wanted
        if self.state in ("off", "on"):
            self._say("connecting")
        try:
            async with (
                aiohttp.ClientSession(
                    connector=self._connector(), trust_env=False, timeout=aiohttp.ClientTimeout(total=20)
                ) as http,
                http.ws_connect(
                    f"{origin_of(relay)}/manage/link",
                    headers={"Authorization": f"Bearer {token}"},
                    heartbeat=PING_EVERY,
                    max_msg_size=MOST_READ,
                ) as socket,
            ):
                hello = as_given(await socket.receive_str(timeout=20))
                home_id = hello.get("location_id")
                if not isinstance(home_id, str) or not re.fullmatch(r"[0-9a-f-]{36}", home_id):
                    raise BadRequest("The relay did not say which home this is.")
                self.door = FromAway(self._config_dir, relay, home_id, operations)
                self._say("on")
                watching = asyncio.create_task(self._watch(wanted, socket))
                try:
                    async for message in socket:
                        if message.type is aiohttp.WSMsgType.TEXT:
                            self._take(message.data, self.door, socket)
                finally:
                    self.door = None
                    watching.cancel()
                self._say(*STATES.get(socket.close_code or 0, OFFLINE))
                return True
        except aiohttp.WSServerHandshakeError as error:
            self._say(*STATES.get(error.status, OFFLINE))
        except (aiohttp.ClientError, OSError, TimeoutError, TypeError, BadRequest):
            self._say(*OFFLINE)
        return False

    async def _watch(self, wanted: tuple[str, str], socket: aiohttp.ClientWebSocketResponse) -> None:
        """Close the connection once it is no longer wanted."""
        while True:
            await self._changed_within(LOOK_EVERY)
            if await asyncio.to_thread(self._wanted) != wanted:
                self.door = None
                self.look_again()
                await socket.close()
                return

    def _take(self, text: str, door: FromAway, socket: aiohttp.ClientWebSocketResponse) -> None:
        try:
            asked = as_given(text)
        except BadRequest:
            return
        if not all(isinstance(asked.get(name), str) for name in ("id", "path", "session", "body")):
            return
        if len(self._answering) >= MOST_ASKED:
            return
        # Never cancelled when the connection ends: it may be in the middle of a save.
        answering = asyncio.create_task(self._answer(asked, door, socket))
        self._answering.add(answering)
        answering.add_done_callback(self._answering.discard)

    async def _answer(self, asked: dict, door: FromAway, socket: aiohttp.ClientWebSocketResponse) -> None:
        async def given() -> dict:
            return as_given(asked["body"])

        status, body = await door.answer(asked["path"], Ask(asked["session"], given))
        said = json.dumps({"type": "answer", "id": asked["id"], "status": status, "body": body})
        if len(said) > MOST_SAID:
            status, body = problem(500, "failed", "That is more than the relay can carry.")
            said = json.dumps({"type": "answer", "id": asked["id"], "status": status, "body": body})
        # The connection may be gone. Then the page asks again.
        with contextlib.suppress(aiohttp.ClientError, ConnectionError, RuntimeError):
            await socket.send_str(said)
