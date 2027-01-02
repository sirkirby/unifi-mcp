"""The page from away: through the owner's relay, with a passkey.

This process connects to the relay by itself, apart from the relay client that serves the bots. That one starts again
after every save, and only once every console answers, so a wrong password saved from a phone would shut its owner out.

Everything that lets someone in ends when another device may have been connected as this home: the questions a passkey
answers, the codes that add a device, and the sessions. Whoever has this home's relay token could stand in for it and be
handed one of those. The relay gives each connection its own turn, and the home names the last one it had when it comes
back. Only if nobody had a turn in between do they go on, so nobody is signed out because the connection was gone for a
moment. Whatever leaves that open, such as an answer that got lost, ends them.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import math
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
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
# How long sign-ins wait for a lost connection. An older relay does not count turns, so the count is not trusted for
# longer than it takes to put one in place and take it back.
KEPT_FOR = 2 * 60
# How long a connection that is no longer wanted has to finish: answers on their way, then the relay's goodbye.
LAST_WORDS = 2
MOST_ASKED = 32
MOST_READ = 256 * 1024
MOST_SAID = 900 * 1024

REPLACED = 4000
# What the relay says while it does not connect this home.
STATES = {
    401: ("refused", "Your relay does not accept this home. Link it again under Relay."),
    404: (
        "old",
        "Your relay does not know this yet. On the computer where you set it up, run: "
        "npx unifi-mcp-worker@latest upgrade",
    ),
    409: ("waiting", "Your relay still waits for you to confirm this home. Do that where you made the home code."),
    REPLACED: (
        "replaced",
        "Another device connected to your relay as this home. If you did not set one up yourself, make a new home "
        "code and link this home again.",
    ),
}
OFFLINE = ("offline", "This home cannot reach your relay right now. It keeps trying.")


@dataclass(frozen=True)
class _Wanted:
    """What a connection is for. Turned off and on again it is another one, also when nobody saw it off: the home's id
    is not known yet then."""

    relay: str
    token: str
    home_id: str


@dataclass(frozen=True)
class _Kept:
    """What goes on in the next connection, if nobody else had one in between."""

    wanted: _Wanted
    # The relay's name for the last connection.
    turn: str
    door: FromAway
    until: float = math.inf


@dataclass(frozen=True)
class _Code:
    hash: str
    until: float
    made_with: tuple[str, ...]


class FromAway(Asks):
    """What can be asked through the relay, for as long as nobody else was connected as this home."""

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
        self._config_dir, self._relay, self._home_id, self._now = config_dir, relay, home_id, now
        self._passkeys = Passkeys(relay, home_id, now)
        self._code: _Code | None = None
        self._paths |= {
            "/way-in": self._way_in,
            "/sign-in": self._sign_in,
            "/device": self._start_adding,
            "/add-device": self._add,
        }

    def new_code(self) -> str:
        """What adds one more device, once."""
        code = secrets.token_urlsafe(16)
        self._code = _Code(_hash(code), self._now() + CODE_LASTS, self._as_it_is())
        return code

    def _as_it_is(self) -> tuple[str, ...]:
        """The password and devices now. Whoever removes a device or changes the password also ends any link made
        before that: the device could have made one to come back with."""
        return (self._password(), *(device.id for device in self._devices()))

    def _password(self) -> str:
        password = access.load(self._config_dir).password
        return password["salt"] if password else ""

    def _under(self, device: devices.Device) -> str:
        """What a session ends with: this device, and the page's password as it is."""
        return f"{self._password()} {device.id}"

    def _devices(self) -> tuple[devices.Device, ...]:
        away = devices.load(self._config_dir)
        return away.devices if away and (away.relay, away.home) == (self._relay, self._home_id) else ()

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
        """Before the device makes its passkey: one made for a link that does not work opens nothing."""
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
                device = await asyncio.to_thread(
                    devices.add,
                    self._config_dir,
                    self._relay,
                    self._home_id,
                    passkey,
                    name,
                    lambda: used.made_with == self._as_it_is(),
                )
            except home.SettingsError:
                self._code = self._code or used
                raise
            logger.info("A device was added that can open the control page through the relay")
            return self._sessions.start(self._under(device))

        return await self._let_in(entering(), "new device, through the relay")

    def _must_be_code(self, given: str) -> _Code:
        code = self._code
        if (
            code is None
            or self._now() >= code.until
            or not hmac.compare_digest(_hash(given), code.hash)
            or code.made_with != self._as_it_is()
        ):
            raise Refused(
                "This link does not work any more. Each one adds one device, within 10 minutes. If you did not use it "
                "yourself, look at the devices on your home's page, under Sign-in, and remove what is not yours."
            )
        return code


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
        self._lost: _Wanted | None = None
        self._kept: _Kept | None = None
        self._answering: set[asyncio.Task] = set()

    def look_again(self) -> None:
        """Something was changed here, so do not wait to notice."""
        self._look.set()

    def take_back(self) -> None:
        """Its owner wants it here, not on the device that took its place."""
        self._lost = None
        self.look_again()

    async def run(self, operations: Operations) -> None:
        """Until it is cancelled. Whatever goes wrong here must not take the page at home along."""
        tries = 0
        while True:
            pause = LOOK_EVERY
            try:
                wanted = await asyncio.to_thread(self._wanted)
                if wanted is None:
                    self._say("off")
                    tries, self._lost, self._kept = 0, None, None
                elif wanted == self._lost:
                    # Connecting again would push the other device out, and it would do the same.
                    tries = 0
                else:
                    was_on = await self._hold(wanted, operations)
                    tries = 0 if was_on else tries + 1
                    pause = min(LONGEST_PAUSE, 2**tries)
            except Exception as error:
                # Its text could hold an address or a token.
                logger.warning("The connection for the control page failed (%s)", type(error).__name__)
                self._say(*OFFLINE)
                tries += 1
                pause = min(LONGEST_PAUSE, 2**tries)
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

    def _wanted(self) -> _Wanted | None:
        """What to be connected to, or None while access from away is off."""
        away = devices.load(self._config_dir)
        if away is None:
            return None
        try:
            relay = home.read_json(self._config_dir / home.HOME_FILE).get("relay")
            linked = home.relay_from(relay) if relay is not None else None
        except home.SettingsError:
            # Not readable just now. That says nothing about the relay.
            return _Wanted(*self._last, away.home) if self._last and self._last[0] == away.relay else None
        if linked is None or linked.url != away.relay:
            devices.turn_off(self._config_dir, unless_for=linked.url if linked else None)
            logger.warning("Access to the control page from away was turned off, because this home has another relay")
            return None
        self._last = (linked.url, linked.token)
        return _Wanted(*self._last, away.home)

    async def _hold(self, wanted: _Wanted, operations: Operations) -> bool:
        """Stay connected for as long as it lasts and is wanted. Whether there was a connection at all."""
        relay = wanted.relay
        if self._kept and (self._kept.wanted != wanted or time.monotonic() >= self._kept.until):
            self._kept = None
        last = {"X-Last-Turn": self._kept.turn} if self._kept else {}
        if self.state in ("off", "on", "replaced"):
            self._say("connecting")
        try:
            async with (
                aiohttp.ClientSession(
                    connector=self._connector(), trust_env=False, timeout=aiohttp.ClientTimeout(total=20)
                ) as http,
                http.ws_connect(
                    f"{origin_of(relay)}/manage/link",
                    headers={"Authorization": f"Bearer {wanted.token}", **last},
                    heartbeat=PING_EVERY,
                    max_msg_size=MOST_READ,
                    timeout=aiohttp.ClientWSTimeout(ws_close=LAST_WORDS),
                ) as socket,
            ):
                hello = as_given(await socket.receive_str(timeout=20))
                home_id = hello.get("location_id")
                if not isinstance(home_id, str) or not re.fullmatch(r"[0-9a-f-]{36}", home_id):
                    raise BadRequest("The relay did not say which home this is.")
                await asyncio.to_thread(devices.only_for, self._config_dir, relay, home_id)
                wanted = replace(wanted, home_id=home_id)
                goes_on = self._kept and self._kept.wanted == wanted and hello.get("same") is True
                self.door = self._kept.door if goes_on else FromAway(self._config_dir, relay, home_id, operations)
                # An older relay does not give one, and then everyone signs in again next time.
                turn = hello.get("turn")
                self._kept = _Kept(wanted, turn, self.door) if isinstance(turn, str) and turn else None
                self._say("on")
                watching = asyncio.create_task(self._watch(wanted, socket))
                try:
                    ended = await self._listen(socket)
                finally:
                    self.door = None
                    if self._kept:
                        self._kept = replace(self._kept, until=time.monotonic() + KEPT_FOR)
                    watching.cancel()
                if ended == REPLACED:
                    self._lost, self._kept = wanted, None
                self._say(*STATES.get(ended, OFFLINE))
                return True
        except aiohttp.WSServerHandshakeError as error:
            self._say(*STATES.get(error.status, OFFLINE))
        except (aiohttp.ClientError, OSError, TimeoutError, TypeError, BadRequest):
            self._say(*OFFLINE)
        return False

    async def _listen(self, socket: aiohttp.ClientWebSocketResponse) -> int:
        """Take what is asked until the connection ends. Why the relay ended it, or 0."""
        while True:
            message = await socket.receive()
            if message.type is aiohttp.WSMsgType.TEXT:
                if self.door:
                    self._take(message.data, self.door, socket)
            elif message.type is aiohttp.WSMsgType.CLOSE:
                # Not the socket's own code: that is another one when the relay was gone before our goodbye.
                return message.data or 0
            elif message.type is not aiohttp.WSMsgType.BINARY:
                return 0

    async def _watch(self, wanted: _Wanted, socket: aiohttp.ClientWebSocketResponse) -> None:
        """Close the connection once it is no longer wanted, or nobody can tell whether it is."""
        still = True
        while still:
            await self._changed_within(LOOK_EVERY)
            try:
                still = await asyncio.to_thread(self._wanted) == wanted
            except Exception as error:
                logger.warning("The connection for the control page was closed (%s)", type(error).__name__)
                still = False
        self.door = None
        self.look_again()
        # Whoever turned it off from away gets to hear that it worked.
        if self._answering:
            await asyncio.wait(self._answering, timeout=LAST_WORDS)
        await socket.close()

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
        try:
            said = json.dumps(body)
        except (TypeError, ValueError) as error:
            logger.warning("An answer of the control page could not be sent (%s)", type(error).__name__)
            status, said = 500, json.dumps(problem(500, "failed", "Something went wrong. Reload the page.")[1])
        if len(said) > MOST_SAID:
            status, said = 500, json.dumps(problem(500, "failed", "That is more than the relay can carry.")[1])
        said = f'{{"type": "answer", "id": {json.dumps(asked["id"])}, "status": {status}, "body": {said}}}'
        # The connection may be gone. Then the page asks again.
        with contextlib.suppress(aiohttp.ClientError, ConnectionError, RuntimeError):
            await socket.send_str(said)
