"""The page from away: which passkey opens it, what ends that, and staying connected to the relay for it."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fido2.cose import ES256
from fido2.utils import websafe_encode as b64
from fido2.webauthn import AttestationObject, AttestedCredentialData, AuthenticatorData
from unifi_mcp_home import answers
from unifi_mcp_home import settings as home
from unifi_mcp_home.console import Console
from unifi_mcp_home.page import access, away, devices
from unifi_mcp_home.page.asks import Ask, AtHome
from unifi_mcp_home.page.away import AwayLink, FromAway
from unifi_mcp_home.page.door import Door
from unifi_mcp_home.page.operations import Operations, Problem
from unifi_mcp_home.page.sessions import Session

RELAY = "https://relay.example"
HOME = "6d1f0a52-0f5e-4c5e-9a51-3f1f0e2d7c11"
OTHER_HOME = "11111111-0f5e-4c5e-9a51-3f1f0e2d7c11"
PASSWORD = "correct horse battery"
CONSOLE = Console("192.0.2.1", 443, "a" * 64, "mac:02:00:00:00:00:0a", "Cabin", "UCG")


def _save_home(folder, relay=RELAY, token="SENTINEL-token") -> None:
    linked = {"url": relay, "token": token, "location_name": "Cabin"}
    saved: dict = {}
    answers.put_console(saved, CONSOLE, "bot", "SENTINEL-password", ["network"])
    home.write_private(folder / "home.json", {"id": uuid.uuid4().hex, "relay": linked, **answers.write(saved)})


@pytest.fixture
def folder(tmp_path):
    access.prepare(tmp_path)
    access.first_password(tmp_path, PASSWORD)
    _save_home(tmp_path)
    devices.turn_on(tmp_path, RELAY)
    devices.only_for(tmp_path, RELAY, HOME)
    return tmp_path


class Phone:
    """Signs as a phone or computer does, in the browser at *origin* that has the page of *home_id* open."""

    def __init__(self, origin=RELAY, home_id=HOME, flags=None) -> None:
        self.origin, self.home_id = origin, home_id
        self.rp = origin.removeprefix("https://").split(":")[0]
        self.key, self.id = ec.generate_private_key(ec.SECP256R1()), uuid.uuid4().bytes
        self.flags = AuthenticatorData.FLAG.UP | AuthenticatorData.FLAG.UV if flags is None else flags

    def _client(self, kind: str, purpose: str, nonce: str, more: dict) -> bytes:
        challenge = hashlib.sha256(f"unifi-mcp-home|{purpose}|{self.home_id}|{nonce}".encode()).digest()
        said = {"type": f"webauthn.{kind}", "challenge": b64(challenge), "origin": self.origin, **more}
        return json.dumps(said).encode()

    def _about(self, **more) -> AuthenticatorData:
        flags = self.flags | (AuthenticatorData.FLAG.AT if more else 0)
        return AuthenticatorData.create(hashlib.sha256(self.rp.encode()).digest(), flags, 0, **more)

    def _answer(self, **response) -> dict:
        own = {"id": b64(self.id), "rawId": b64(self.id), "type": "public-key", "clientExtensionResults": {}}
        return {**own, "response": {name: b64(value) for name, value in response.items()}}

    def make(self, nonce: str, **more) -> dict:
        passkey = AttestedCredentialData.create(bytes(16), self.id, ES256.from_cryptography_key(self.key.public_key()))
        made = AttestationObject.create("none", self._about(credential_data=passkey), {})
        return self._answer(clientDataJSON=self._client("create", "add", nonce, more), attestationObject=made)

    def sign(self, nonce: str, purpose="sign-in", **more) -> dict:
        about, client = self._about(), self._client("get", purpose, nonce, more)
        signed = self.key.sign(about + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return self._answer(clientDataJSON=client, authenticatorData=about, signature=signed)


class Relay:
    """Asks the home as the page does, over one connection."""

    def __init__(self, folder, now=lambda: 1000.0, home_id=HOME) -> None:
        self.now = now
        self.door = FromAway(folder, RELAY, home_id, Operations(folder), lambda: self.now())

    async def ask(self, path: str, body: dict | None = None, token="") -> tuple[int, dict]:
        async def given() -> dict:
            return dict(body or {})

        return await self.door.answer(path, Ask(token, given))

    async def nonce(self) -> str:
        return (await self.ask("/way-in"))[1]["nonce"]

    async def add(self, phone: Phone, code: str | None = None, name="Phone", **more) -> tuple[int, dict]:
        code = code or self.door.new_code()
        status, start = await self.ask("/device", {"code": code})
        if status != 200:
            return status, start
        answer = phone.make(start["nonce"], **more)
        return await self.ask("/add-device", {"code": code, "name": name, "nonce": start["nonce"], "answer": answer})

    async def sign_in(self, phone: Phone, nonce: str | None = None, **more) -> tuple[int, dict]:
        nonce = await self.nonce() if nonce is None else nonce
        return await self.ask("/sign-in", {"nonce": nonce, "answer": phone.sign(nonce, **more)})


@pytest.fixture
def relay(folder) -> Relay:
    return Relay(folder)


async def test_a_device_is_added_once_and_then_signs_in(relay, folder, caplog):
    caplog.set_level(logging.DEBUG)
    phone, code = Phone(), relay.door.new_code()

    status, start = await relay.ask("/device", {"code": code})
    assert (status, start["name"], start["known"]) == (200, "Cabin", [])
    status, made = await relay.add(phone, code, "  My\u00a0 phone ")
    assert status == 200 and (await relay.ask("/call/status_now", token=made["session"]))[0] == 200
    assert [one.name for one in devices.load(folder).devices] == ["My phone"]

    status, said = await relay.add(Phone(), code)
    assert status == 403 and "remove what is not yours" in said["message"]
    status, signed_in = await relay.sign_in(phone)
    assert status == 200
    # A second device is told of the first, so its browser does not replace that passkey.
    assert (await relay.ask("/device", {"code": relay.door.new_code()}))[1]["known"] == [b64(phone.id)]
    for secret in (code, made["session"], signed_in["session"], phone.id.hex(), b64(phone.id)):
        assert secret not in caplog.text


async def test_only_what_a_known_device_signed_for_this_home_just_now_gets_in(relay, folder):
    phone = Phone()
    assert (await relay.add(phone))[0] == 200
    up = AuthenticatorData.FLAG.UP

    def twin(**changes) -> Phone:
        other = Phone(**changes)
        other.key, other.id = phone.key, phone.id
        return other

    used = await relay.nonce()
    assert (await relay.sign_in(phone, used))[0] == 200
    stranger, own_key = Phone(), Phone()
    own_key.id = phone.id
    for wrong, nonce, more in [
        (phone, used, {}),
        (phone, used + "=", {}),
        (phone, await Relay(folder).nonce(), {}),
        (phone, "", {}),
        (phone, "é", {}),
        (stranger, None, {}),
        (own_key, None, {}),
        (twin(home_id=OTHER_HOME), None, {}),
        (twin(origin="https://relay.example.evil.example"), None, {}),
        (twin(origin="https://relay.example:8443"), None, {}),
        (twin(origin="http://relay.example"), None, {}),
        (twin(flags=up), None, {}),
        (phone, None, {"purpose": "add"}),
        (phone, None, {"crossOrigin": True, "topOrigin": "https://evil.example"}),
    ]:
        assert (await relay.sign_in(wrong, nonce, **more))[0] == 403, (vars(wrong), nonce, more)
    for answer in ({}, {"id": 1}, {"id": "a", "rawId": "b"}, {"response": []}, phone.make(await relay.nonce())):
        assert (await relay.ask("/sign-in", {"nonce": await relay.nonce(), "answer": answer}))[0] == 403
    for body in ({}, {"nonce": 1, "answer": {}}, {"nonce": "a", "answer": "b"}, {"nonce": "a", "answer": {}, "x": 1}):
        assert (await relay.ask("/sign-in", body))[0] == 400


async def test_a_question_and_a_code_can_be_too_old(relay):
    phone = Phone()
    assert (await relay.add(phone))[0] == 200
    nonce, code = await relay.nonce(), relay.door.new_code()
    relay.now = lambda: 1000.0 + 10 * 60 - 1
    assert (await relay.ask("/device", {"code": code}))[0] == 200
    relay.now = lambda: 1000.0 + 10 * 60
    assert (await relay.sign_in(phone, nonce))[0] == 403
    assert (await relay.add(Phone(), code))[0] == 403


async def test_a_passkey_made_wrong_is_not_added_and_leaves_the_code(relay, folder):
    code, up = relay.door.new_code(), AuthenticatorData.FLAG.UP
    for phone in (Phone(flags=up), Phone(home_id=OTHER_HOME), Phone(origin="https://evil.example")):
        assert (await relay.add(phone, code))[0] == 403
    assert devices.load(folder).devices == ()
    results = await asyncio.gather(relay.add(Phone(), code), relay.add(Phone(), code), relay.add(Phone(), code))
    assert sorted(status for status, _ in results) == [200, 403, 403]
    assert len(devices.load(folder).devices) == 1


async def test_nothing_that_lets_someone_in_is_good_at_another_door(relay, folder):
    """Whoever stood in for this home at the relay for a moment may have been handed all of these."""
    phone, code = Phone(), relay.door.new_code()
    session = (await relay.add(phone))[1]["session"]
    nonce = await relay.nonce()
    code = relay.door.new_code()
    after = Relay(folder)
    assert (await after.ask("/call/settings", token=session))[0] == 401
    assert (await after.sign_in(phone, nonce))[0] == 403
    assert (await after.ask("/device", {"code": code}))[0] == 403
    assert (await after.sign_in(phone))[0] == 200


@pytest.mark.parametrize("end", ["removed", "off", "password at home", "password in the terminal", "other relay"])
async def test_what_ends_a_session_from_away(relay, folder, end):
    phone, other = Phone(), Phone()
    session = (await relay.add(phone))[1]["session"]
    stays = (await relay.add(other))[1]["session"]
    if end == "removed":
        devices.remove(folder, b64(phone.id))
    elif end == "off":
        devices.turn_off(folder)
    elif end == "password at home":
        access.set_password(folder, "another long password", access.load(folder))
    elif end == "password in the terminal":
        access.set_password(folder, "another long password")
    else:
        devices.turn_on(folder, "https://other.example")
    assert (await relay.ask("/call/settings", token=session))[0] == 401
    assert (await relay.ask("/call/status_now", token=stays))[0] == (200 if end == "removed" else 401)
    still_opens = {"removed": [False, True], "password at home": [True, True]}.get(end, [False, False])
    assert [(await relay.sign_in(one))[0] == 200 for one in (phone, other)] == still_opens


async def test_each_way_in_is_nothing_to_the_other(relay, folder):
    at_home = AtHome(Door(folder), Operations(folder))
    from_away = (await relay.add(Phone()))[1]["session"]
    from_home = await Door(folder).with_password(PASSWORD)

    async def nothing() -> dict:
        return {}

    assert (await at_home.answer("/call/settings", Ask(from_away, nothing)))[0] == 401
    assert (await relay.ask("/call/settings", token=from_home))[0] == 401
    for path in ("/first-password", "/sign-in-with-code", "/password", "/", "/call", "way-in"):
        assert (await relay.ask(path, {"password": PASSWORD}, from_away))[0] == 404
    assert (await relay.ask("/sign-in", {"password": PASSWORD}))[0] == 400
    for path in ("/device", "/add-device"):
        assert (await at_home.answer(path, Ask(from_away, nothing)))[0] == 404


@pytest.mark.parametrize("change", ["device removed", "password at home", "password in the terminal"])
async def test_a_link_does_not_outlive_what_should_shut_out_its_maker(relay, folder, change):
    thief, owner = Phone(), Phone()
    session = (await relay.add(thief))[1]["session"]
    assert (await relay.add(owner))[0] == 200
    assert (await relay.ask("/call/settings", token=session))[0] == 200
    code = relay.door.new_code()
    assert (await relay.ask("/device", {"code": code}))[0] == 200
    if change == "device removed":
        devices.remove(folder, b64(thief.id))
    else:
        access.set_password(folder, "another long password", access.load(folder) if "home" in change else None)
    assert (await relay.add(Phone(), code))[0] == 403


async def test_an_add_under_way_does_not_outlast_the_removal(relay, folder, monkeypatch):
    thief, add = Phone(), devices.add
    assert (await relay.add(thief))[0] == 200

    def late(*given) -> devices.Device:
        devices.remove(folder, b64(thief.id))
        return add(*given)

    monkeypatch.setattr(devices, "add", late)
    assert (await relay.add(Phone()))[0] == 503
    assert devices.load(folder).devices == ()


@pytest.mark.parametrize("older", [False, True])
async def test_changing_the_password_on_the_page_brings_no_ended_access_back(relay, folder, older):
    phone = Phone()
    assert (await relay.add(phone))[0] == 200
    if older:
        page = home.read_json(folder / "page.json")
        home.write_private(folder / "page.json", {**page, **access._password("another long password")})
    else:
        access.set_password(folder, "another long password")
    assert devices.load(folder) is None

    access.set_password(folder, "a third long password", instead_of=access.load(folder))

    assert devices.load(folder) is None and "away" not in home.read_json(folder / "page.json")
    assert (await relay.sign_in(phone))[0] == 403


async def test_a_password_set_by_an_older_container_ends_it_too(relay, folder):
    phone = Phone()
    session = (await relay.add(phone))[1]["session"]
    page = home.read_json(folder / "page.json")
    home.write_private(folder / "page.json", {**page, **access._password("another long password")})
    assert devices.load(folder) is None
    assert (await relay.ask("/call/settings", token=session))[0] == 401 and (await relay.sign_in(phone))[0] == 403
    devices.turn_on(folder, RELAY)
    assert devices.load(folder).devices == ()


async def test_a_device_can_be_added_after_a_save_that_failed(relay, folder, monkeypatch):
    phone, code, add = Phone(), relay.door.new_code(), devices.add

    def full(*_) -> None:
        raise home.SettingsError("The disk is full.")

    monkeypatch.setattr(devices, "add", full)
    assert (await relay.add(phone, code))[0] == 503
    monkeypatch.setattr(devices, "add", add)
    assert (await relay.add(phone, code))[0] == 200


def test_devices_belong_to_the_home_they_were_added_to(folder):
    key = ES256.from_cryptography_key(ec.generate_private_key(ec.SECP256R1()).public_key())
    devices.add(folder, RELAY, HOME, AttestedCredentialData.create(bytes(16), b"x" * 16, key), "Phone")
    devices.only_for(folder, RELAY, HOME)
    assert len(devices.load(folder).devices) == 1
    devices.only_for(folder, RELAY, OTHER_HOME)
    assert devices.load(folder) == devices.Away(RELAY, OTHER_HOME)
    with pytest.raises(devices.DeviceProblem):
        devices.add(folder, RELAY, HOME, AttestedCredentialData.create(bytes(16), b"x" * 16, key), "Phone")


def test_damage_here_is_off_and_leaves_the_page_at_home(folder):
    page = home.read_json(folder / "page.json")
    for damaged in ("on", [], {}, {"relay": RELAY}, {"relay": RELAY, "devices": [{"passkey": "AA", "name": "x"}]}):
        home.write_private(folder / "page.json", {**page, "away": damaged})
        assert devices.load(folder) is None and access.load(folder).is_password(PASSWORD)


def test_there_is_an_end_to_how_many_devices(folder):
    def add() -> None:
        key = ES256.from_cryptography_key(ec.generate_private_key(ec.SECP256R1()).public_key())
        devices.add(folder, RELAY, HOME, AttestedCredentialData.create(bytes(16), uuid.uuid4().bytes, key), "\x00")

    for _ in range(devices.MOST_DEVICES):
        add()
    with pytest.raises(devices.DeviceProblem):
        add()
    assert {one.name for one in devices.load(folder).devices} == {"Device"}


# -- staying connected -----------------------------------------------------------


class StandIn:
    """A relay as the Worker is one, for a single home."""

    def __init__(self) -> None:
        self.refuse_with, self.sockets, self.tokens, self.lasts = 0, [], [], []
        self.counts, self.greets, self.turn = True, True, ""
        self.answers: asyncio.Queue = asyncio.Queue()

    async def link(self, request: web.Request) -> web.StreamResponse:
        self.tokens.append(request.headers["Authorization"])
        if self.refuse_with:
            return web.Response(status=self.refuse_with)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        last = request.headers.get("X-Last-Turn", "")
        self.lasts.append(last)
        same, self.turn = last != "" and last == self.turn, f"SENTINEL-turn-{len(self.lasts)}"
        if not self.greets:
            await socket.close()
            return socket
        await socket.send_json(
            {"type": "home", "location_id": HOME, **({"turn": self.turn, "same": same} if self.counts else {})}
        )
        self.sockets.append(socket)
        async for message in socket:
            await self.answers.put(json.loads(message.data))
        return socket


async def _until(true, seconds=5) -> None:
    async with asyncio.timeout(seconds):
        while not true():
            await asyncio.sleep(0.01)


@pytest.fixture
async def standing(folder, monkeypatch):
    """The link of a home to a relay that runs here."""
    monkeypatch.setattr(away, "LOOK_EVERY", 0.05)
    relay = StandIn()
    app = web.Application()
    app.router.add_get("/manage/link", relay.link)
    server = TestServer(app, scheme="https")
    page = access.load(folder)
    await server.start_server(ssl=page.tls())
    url = f"https://localhost:{server.port}"
    _save_home(folder, url)
    devices.turn_off(folder)
    link = AwayLink(folder, connector=lambda: aiohttp.TCPConnector(ssl=False))
    operations = Operations(folder, away=link)
    running = asyncio.create_task(link.run(operations))
    yield relay, link, operations, url
    running.cancel()
    await server.close()


async def test_it_is_connected_only_while_it_is_turned_on(standing, folder):
    relay, link, operations, url = standing
    someone = Session("", 0, 0)
    assert (await operations.call(someone, "status_now", {}))["away"] is None
    with pytest.raises(Problem):
        await operations.call(someone, "add_device", {})
    await asyncio.sleep(0.15)
    assert relay.tokens == []

    assert (await operations.call(someone, "turn_on_away", {}))["away"]["state"] == "connecting"
    await _until(lambda: link.state == "on")
    assert relay.tokens == ["Bearer SENTINEL-token"]
    shown = (await operations.call(someone, "status_now", {}))["away"]
    assert shown == {"state": "on", "detail": "", "url": f"{url}/manage/{HOME}", "devices": []}

    added = await operations.call(someone, "add_device", {})
    assert added["url"].startswith(f"{url}/manage/{HOME}#add=")
    assert len(added["picture"]) == len(added["picture"][0]) and set("".join(added["picture"])) == {"0", "1"}

    await relay.sockets[0].send_json({"type": "ask", "id": "1", "path": "/way-in", "session": "", "body": "{}"})
    answer = await relay.answers.get()
    assert (answer["id"], answer["status"], answer["body"]["way"]) == ("1", 200, "passkey")
    for nonsense in ("{", "[]", '{"id": 1}', '{"id":"2","path":"/way-in"}'):
        await relay.sockets[0].send_str(nonsense)
    await relay.sockets[0].send_json({"id": "3", "path": "/call/settings", "session": "x", "body": "nonsense"})
    assert (await relay.answers.get())["status"] == 401

    assert await operations.call(someone, "turn_off_away", {}) == {"away": None}
    await _until(lambda: link.state == "off" and relay.sockets[0].closed)
    assert "away" not in home.read_json(folder / "page.json")


async def test_turning_it_off_from_away_is_answered_before_the_connection_ends(standing, folder):
    relay, link, operations, url = standing
    await operations.call(Session("", 0, 0), "turn_on_away", {})
    await _until(lambda: link.state == "on")
    session = (await _over(link).add(Phone(origin=url)))[1]["session"]
    about = {"type": "ask", "id": "off", "path": "/call/turn_off_away", "session": session, "body": "{}"}
    started = asyncio.get_running_loop().time()
    await relay.sockets[0].send_json(about)
    async with asyncio.timeout(3):
        answer = await relay.answers.get()
    assert (answer["status"], answer["body"]) == (200, {"away": None})
    await _until(lambda: link.state == "off")
    assert asyncio.get_running_loop().time() - started < 2


def _over(link: AwayLink) -> Relay:
    """The same questions as on the real connection, asked right at the door."""
    asked = Relay.__new__(Relay)
    asked.door = link.door
    return asked


async def test_a_relay_is_let_go_when_nobody_can_tell_whether_it_is_still_wanted(standing, folder, monkeypatch):
    relay, link, operations, _ = standing
    await operations.call(Session("", 0, 0), "turn_on_away", {})
    await _until(lambda: link.state == "on")
    write = home.write_private

    def full(path, data) -> None:
        raise home.SettingsError("The disk is full.")

    _save_home(folder, "https://other.example")
    monkeypatch.setattr(home, "write_private", full)
    await _until(lambda: relay.sockets[0].closed and link.door is None)
    monkeypatch.setattr(home, "write_private", write)
    link.look_again()
    await _until(lambda: link.state == "off")
    assert devices.load(folder) is None and len(relay.sockets) == 1


async def _signed_in(link, operations, phone) -> str:
    await operations.call(Session("", 0, 0), "turn_on_away", {})
    await _until(lambda: link.state == "on")
    return (await _over(link).add(phone))[1]["session"]


async def _lost_and_back(relay, link) -> None:
    count = len(relay.sockets)
    await relay.sockets[-1].close()
    await _until(lambda: link.door is None)
    await _until(lambda: len(relay.sockets) == count + 1 and link.door is not None)


async def test_nobody_is_signed_out_by_a_connection_that_was_gone_for_a_moment(standing, caplog):
    relay, link, operations, url = standing
    caplog.set_level("DEBUG")
    phone = Phone(origin=url)
    session = await _signed_in(link, operations, phone)
    nonce = await _over(link).nonce()
    relay.refuse_with = 500
    await relay.sockets[-1].close()
    await _until(lambda: link.state == "offline")
    relay.refuse_with = 0
    link.look_again()
    await _until(lambda: link.state == "on")
    await _lost_and_back(relay, link)
    status, settings = await _over(link).ask("/call/settings", token=session)
    assert status == 200 and (await _over(link).sign_in(phone, nonce))[0] == 200
    assert relay.lasts == ["", "SENTINEL-turn-1", "SENTINEL-turn-2"]
    shown = json.dumps([settings, await operations.call(Session("", 0, 0), "status_now", {})])
    assert "SENTINEL-turn" not in shown + caplog.text


@pytest.mark.parametrize(
    "why",
    [
        "another device in between",
        "and the next greeting was lost",
        "an older relay",
        "it was replaced",
        "too long ago",
    ],
)
async def test_what_lets_someone_in_ends_when_another_device_may_have_been_this_home(standing, why, monkeypatch):
    """Whoever stood in for this home at the relay for a moment may have been handed all of it."""
    relay, link, operations, url = standing
    phone = Phone(origin=url)
    session = await _signed_in(link, operations, phone)
    nonce, code = await _over(link).nonce(), link.door.new_code()
    if why == "another device in between":
        relay.turn = "someone else's"
    elif why == "an older relay":
        relay.counts = False
    elif why == "too long ago":
        monkeypatch.setattr(away, "KEPT_FOR", 0)
    if why == "it was replaced":
        await relay.sockets[-1].close(code=4000)
        await _until(lambda: link.state == "replaced")
        # The turn it had is still the last one here, so only the home itself can end it.
        await operations.call(Session("", 0, 0), "turn_on_away", {})
        await _until(lambda: link.state == "on")
    elif why == "and the next greeting was lost":
        relay.turn, relay.greets = "someone else's", False
        await relay.sockets[-1].close()
        await _until(lambda: len(relay.lasts) == 2 and link.state == "offline")
        relay.greets = True
        link.look_again()
        await _until(lambda: link.state == "on")
    else:
        await _lost_and_back(relay, link)
    after = _over(link)
    assert (await after.ask("/call/settings", token=session))[0] == 401
    assert (await after.sign_in(phone, nonce))[0] == 403
    assert (await after.ask("/device", {"code": code}))[0] == 403
    assert (await after.sign_in(phone))[0] == 200


@pytest.mark.parametrize(
    ("status", "state"), [(401, "refused"), (404, "old"), (409, "waiting"), (500, "offline"), (302, "offline")]
)
async def test_it_says_why_the_relay_does_not_connect_it(standing, status, state):
    relay, link, operations, _ = standing
    relay.refuse_with = status
    await operations.call(Session("", 0, 0), "turn_on_away", {})
    await _until(lambda: link.state == state)
    assert link.detail and link.door is None
    relay.refuse_with = 0
    link.look_again()
    await _until(lambda: link.state == "on")


async def test_it_says_when_another_device_took_its_place(standing):
    relay, link, operations, _ = standing
    await operations.call(Session("", 0, 0), "turn_on_away", {})
    await _until(lambda: link.state == "on")
    await relay.sockets[0].close(code=4000)
    await _until(lambda: link.state == "replaced")
    for _ in range(5):
        link.look_again()
        await asyncio.sleep(0.05)
    assert len(relay.sockets) == 1 and link.state == "replaced", "two devices must not keep pushing each other out"

    # Its owner can say that this is the one.
    await operations.call(Session("", 0, 0), "turn_on_away", {})
    await _until(lambda: link.state == "on")
    assert len(relay.sockets) == 2


async def test_off_and_on_at_once_is_another_connection(standing, folder):
    relay, link, operations, url = standing
    await operations.call(Session("", 0, 0), "turn_on_away", {})
    await _until(lambda: link.state == "on")
    first = link.door
    devices.turn_off(folder)
    devices.turn_on(folder, url)
    link.look_again()
    await _until(lambda: link.door is not None and link.door is not first)
    assert (await _over(link).add(Phone(origin=url)))[0] == 200
    assert set(relay.lasts) == {""}


async def test_an_answer_that_cannot_be_sent_is_an_ordinary_failure(standing, monkeypatch, caplog):
    relay, link, operations, _ = standing
    await operations.call(Session("", 0, 0), "turn_on_away", {})
    await _until(lambda: link.state == "on")

    async def odd(*_) -> tuple[int, dict]:
        return 200, {"SENTINEL": {1}}

    monkeypatch.setattr(link.door, "answer", odd)
    said = []

    class Socket:
        async def send_str(self, text: str) -> None:
            said.append(json.loads(text))

    await link._answer({"id": 'a"b', "path": "/x", "session": "", "body": "{}"}, link.door, Socket())
    assert (said[0]["id"], said[0]["status"], said[0]["body"]["error"]) == ('a"b', 500, "failed")
    assert "TypeError" in caplog.text and "SENTINEL" not in caplog.text


async def test_another_relay_turns_it_off_for_good(standing, folder):
    _, link, operations, url = standing
    await operations.call(Session("", 0, 0), "turn_on_away", {})
    await _until(lambda: link.state == "on")
    _save_home(folder, "https://other.example")
    await _until(lambda: link.state == "off")
    _save_home(folder, url)
    await asyncio.sleep(0.2)
    assert link.state == "off" and devices.load(folder) is None


async def test_a_new_token_is_used_and_settings_that_cannot_be_read_change_nothing(standing, folder):
    relay, link, operations, url = standing
    await operations.call(Session("", 0, 0), "turn_on_away", {})
    await _until(lambda: link.state == "on")
    home.write_private(folder / "home.json", [])
    await asyncio.sleep(0.2)
    assert link.state == "on" and devices.load(folder)
    _save_home(folder, url, "SENTINEL-new")
    await _until(lambda: relay.tokens[-1] == "Bearer SENTINEL-new" and link.state == "on")
