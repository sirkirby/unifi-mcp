"""The guided setup, answered by a scripted person, against real local TLS servers where it matters."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import pty
import random
import ssl
import subprocess
import sys
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from unifi_core.policy_gate import PolicyGateChecker
from unifi_mcp_home import answers, console, relay_link, setup
from unifi_mcp_home import settings as home
from unifi_mcp_home.console import Console, ConsoleProblem, KeyRefused, PortNotTrusted, SignInPaused, SignInRefused
from unifi_mcp_home.page import access
from unifi_mcp_home.relay_link import CodeRefused, LinkProblem
from unifi_mcp_home.supervisor import server_environment
from unifi_mcp_home.terminal import Terminal
from unifi_mcp_shared.effect_limit import effect_limit

CODE = "HOME-ABCD-EFGH-IJKL-MNOP"
LINKED = {"url": "https://relay.example", "token": "SENTINEL-token", "location_name": "Home"}


class Person(Terminal):
    """Answers each question by the first unused reply whose words are in it; others get the suggestion."""

    def __init__(self, *replies: tuple[str, str]) -> None:
        self.replies, self.heard, self.asked = list(replies), [], []

    def say(self, text: str = "") -> None:
        self.heard.append(text)

    def ask(self, question: str, default: str = "") -> str:
        self.asked.append(question)
        for reply in self.replies:
            if reply[0] in question:
                self.replies.remove(reply)
                return reply[1]
        assert default or "Username" not in question, f"no answer for: {question}"
        return default

    def secret(self, question: str) -> str:
        return self.ask(question)

    @property
    def screen(self) -> str:
        return "\n".join([*self.heard, *self.asked])


GATEWAY = Console("192.0.2.1", 443, "a" * 64, "mac:02:00:00:00:00:0a", "Main House", "UDMPROSE")
RECORDER = Console("192.0.2.2", 443, "b" * 64, "mac:02:00:00:00:00:0b", "Recorder", "UNVR")
RUNS = {GATEWAY: ["network", "innerspace", "talk"], RECORDER: ["protect", "access", "innerspace"]}


def _saved_files(folder) -> list:
    """Everything but the count of refused logins, which is no setting."""
    return [path for path in folder.iterdir() if path.name != "logins.json"]


def _setup(person: Person, folder, **parts) -> setup.Setup:
    async def look_at(address):
        return {"192.0.2.1": GATEWAY, "192.0.2.2": RECORDER}[address]

    async def sign_in(found, _username, _password):
        return RUNS[found]

    async def link(_relay, _code, _token):
        return dict(LINKED)

    async def check_key(_console, application, _key, _known):
        return "c" * 64 if application == "access" else ""

    parts = {"look_at": look_at, "sign_in": sign_in, "link": link, "check_key": check_key, "pause": 0, **parts}
    return setup.Setup(person, folder, **parts)


def _first(*more: tuple[str, str]) -> Person:
    return Person(
        ("Home code", f"https://relay.example/#{CODE}"),
        ("address", "192.0.2.1"),
        ("Username", "bot"),
        ("Password", 'p "a" #1\' ='),
        *more,
    )


async def test_the_shortest_path_only_looks(tmp_path):
    person = _first()
    assert await _setup(person, tmp_path).run() == 0
    saved = home.load(tmp_path)
    assert saved.relay == home.RelaySettings("https://relay.example", "Home", "SENTINEL-token")
    (network,) = saved.products
    assert (network.product.name, network.limit, network.consoles) == ("network", "look", {})
    assert network.login["UNIFI_NETWORK_PASSWORD"] == 'p "a" #1\' ='
    assert network.login["UNIFI_NETWORK_SSL_FINGERPRINT"] == "a" * 64
    assert network.login["UNIFI_NETWORK_CONSOLE_IDENTITY"] == GATEWAY.identity
    assert [path.name for path in _saved_files(tmp_path)] == ["home.json"]
    assert (tmp_path / "home.json").stat().st_mode & 0o077 == 0
    assert 'p "a"' not in person.screen and "SENTINEL" not in person.screen


async def test_apps_on_separate_consoles_and_one_on_both(tmp_path):
    person = _first(
        ("another console", "y"),
        ("address", "192.0.2.1"),  # the same one again is turned away
        ("another console", "y"),
        ("address", "192.0.2.2"),
        ("Password", "other"),
        ("InnerSpace", "y"),
        ("What may bots do in Access", "2"),
    )
    assert await _setup(person, tmp_path).run() == 0
    assert "You already added that console." in person.heard
    products = {item.product.name: item for item in home.load(tmp_path).products}
    assert list(products) == ["network", "protect", "access", "innerspace"]
    assert products["protect"].login["UNIFI_PROTECT_HOST"] == "192.0.2.2"
    assert products["protect"].login["UNIFI_PROTECT_USERNAME"] == "bot", "the last username is suggested"
    assert products["innerspace"].login["UNIFI_INNERSPACE_CONSOLE_NAME"] == "main-house"
    assert products["innerspace"].consoles["recorder"]["UNIFI_HOST"] == "192.0.2.2"
    assert (products["access"].limit, products["access"].doors) == ("disrupt", False)


def _choices(title: str) -> list[str]:
    """What setup offers for an app, in order. Access has nothing between looking and everything."""
    return [level for level in home.LEVELS if (title, level) != ("Access", "change")]


@pytest.mark.parametrize(("limit", "doors"), [("look", False), ("disrupt", False), ("disrupt", True)])
async def test_unlocking_doors_is_its_own_choice(tmp_path, monkeypatch, limit, doors):
    number = str(_choices("Access").index(limit) + 1)
    person = _first(("What may bots do in Access", number), ("unlocking doors", "y" if doors else "n"))
    person.replies[1] = ("address", "192.0.2.2")
    await _setup(person, tmp_path).run()
    assert ("lets someone into your home" in person.screen) is (limit == "disrupt")
    access = next(item for item in home.load(tmp_path).products if item.product.name == "access")
    for key, value in server_environment(access, "t", tmp_path).items():
        if key.startswith("UNIFI_"):
            monkeypatch.setenv(key, value)
    gate = PolicyGateChecker("ACCESS", {"door": "doors", "visitor": "visitors"})
    assert gate.check("door", "update") is doors
    assert gate.check("visitor", "create") is (limit != "look")
    assert effect_limit() == home.LEVELS[limit]


async def test_access_has_no_middle_choice(tmp_path):
    person = _first(("What may bots do in Access", "3"))
    person.replies[1] = ("address", "192.0.2.2")
    await _setup(person, tmp_path).run()
    assert "What may bots do in Access? (1-2)" in person.screen
    assert "Please answer with a number from 1 to 2." in person.screen


async def test_a_level_is_picked_by_its_number(tmp_path):
    person = _first(*[("What may bots do in Network", answer) for answer in ("y", "4", "2")])
    assert await _setup(person, tmp_path).run() == 0
    assert person.heard.count("Please answer with a number from 1 to 3.") == 2
    assert home.load(tmp_path).products[0].limit == "change"
    saved = home.read_json(tmp_path / "home.json")["products"]["network"]
    assert (saved["limit"], saved["changes"]) == ("change", False), "an older container only looks with these"


@pytest.mark.parametrize(("changes", "limit"), [(False, "look"), (True, "disrupt")])
async def test_settings_from_before_there_were_levels_keep_what_they_allowed(tmp_path, changes, limit):
    await _setup(_first(), tmp_path).run()
    data = home.read_json(tmp_path / "home.json")
    del data["products"]["network"]["limit"]
    data["products"]["network"]["changes"] = changes
    home.write_private(tmp_path / "home.json", data)
    assert home.load(tmp_path).products[0].limit == limit
    await _setup(Person(), tmp_path).run()
    assert home.load(tmp_path).products[0].limit == limit, "it is the suggestion when setup runs again"


async def test_a_wrong_login_can_be_tried_again(tmp_path):
    async def sign_in(_console, _username, password):
        if password != "right":
            raise SignInRefused("The console did not accept that username and password.")
        return ["network"]

    person = Person(
        ("Home code", CODE),
        ("relay's address", "relay.example"),
        ("address", "192.0.2.1"),
        *[("Username", "bot"), ("Password", "wrong"), ("Username", "bot"), ("Password", "right")],
    )
    assert await _setup(person, tmp_path, sign_in=sign_in).run() == 0
    assert home.load(tmp_path).products[0].login["UNIFI_NETWORK_PASSWORD"] == "right"


@pytest.mark.parametrize("between", [None, "a console that stops answering"])
async def test_it_stops_before_a_console_locks_you_out(tmp_path, between):
    tries = []

    async def sign_in(_console, _username, password):
        tries.append(password)
        if between and len(tries) == 2:
            raise ConsoleProblem("The console stopped answering.")
        raise SignInRefused("The console did not accept that username and password.")

    person = Person(
        ("Home code", f"relay.example/{CODE}"),
        *[("address", "192.0.2.1")] * 2,
        *[("Username", "bot"), ("Password", "wrong")] * 9,
    )
    assert await _setup(person, tmp_path, sign_in=sign_in).run() == 1
    assert len(tries) == (4 if between else 3), "three refusals, however often the address is typed"
    assert "wait 15 minutes" in person.screen


async def test_it_asks_for_no_more_passwords_once_the_console_refuses_them_all(tmp_path):
    tries = []

    async def sign_in(*_):
        tries.append(1)
        raise SignInPaused("The console is refusing sign-ins for now. Wait 15 minutes, then run setup again.")

    assert await _setup(_first(), tmp_path, sign_in=sign_in).run() == 1
    assert len(tries) == 1


async def test_stopping_halfway_changes_nothing_and_spends_no_code(tmp_path):
    await _setup(_first(), tmp_path).run()
    before = (tmp_path / "home.json").read_bytes()

    async def stop(*_):
        raise KeyboardInterrupt

    async def never(*_):
        raise AssertionError("the code cuts off the running home, so it must wait for the last answer")

    again = Person(
        ("Link it again", "y"), ("Home code", f"relay.example/{CODE}"), ("logins again", "y"), ("address", "x")
    )
    with pytest.raises(KeyboardInterrupt):
        await _setup(again, tmp_path, link=never, look_at=stop).run()
    assert [(path.name, path.read_bytes()) for path in _saved_files(tmp_path)] == [("home.json", before)]


async def test_a_code_that_was_spent_is_kept_when_the_save_after_it_fails(tmp_path, monkeypatch):
    real, new = os.fsync, {**LINKED, "token": "SENTINEL-new", "location_name": "New\x1b[2J"}
    await _setup(_first(), tmp_path).run()
    before, saves = (tmp_path / "home.json").read_bytes(), []

    async def link(*_):
        saves.append("the code is spent")
        return new

    def broken(file):
        if saves:
            saves.append("a save after that")
        if len(saves) == 3:
            raise OSError(5, "Input/output error")
        real(file)

    monkeypatch.setattr(home.os, "fsync", broken)
    again = Person(("Link it again", "y"), ("Home code", f"relay.example/{CODE}"))
    assert await _setup(again, tmp_path, link=link).run() == 1
    assert "home.json cannot be saved: Input/output error" in again.screen and "\x1b" not in again.screen
    assert (tmp_path / "home.json").read_bytes() == before
    monkeypatch.setattr(home.os, "fsync", real)

    third = Person()
    assert await _setup(third, tmp_path).run() == 0
    assert "Carrying on" in third.screen and "\x1b" not in third.screen
    assert home.load(tmp_path).relay == home.RelaySettings("https://relay.example", new["location_name"], new["token"])
    assert not (tmp_path / "link.json").exists()


@pytest.mark.parametrize("room", [0, 1, 2])
async def test_a_code_is_not_used_when_the_disk_has_no_room_for_what_comes_after(tmp_path, monkeypatch, room):
    """The code cuts off the running home, so a full disk has to be noticed before it."""
    await _setup(_first(), tmp_path).run()
    before, real, taken = (tmp_path / "home.json").read_bytes(), os.fsync, []

    async def never(*_):
        raise AssertionError("the code was used")

    def full(file):
        taken.append(os.fstat(file).st_size)
        if len(taken) > room:
            raise OSError(28, "No space left on device")
        real(file)

    monkeypatch.setattr(home.os, "fsync", full)
    again = Person(("Link it again", "y"), ("Home code", f"relay.example/{CODE}"))
    assert await _setup(again, tmp_path, link=never).run() == 1
    assert "No space left on device" in again.screen and "were not changed" in again.screen
    assert (tmp_path / "home.json").read_bytes() == before and taken[0] > len(before)
    assert {path.name for path in _saved_files(tmp_path)} <= {"home.json", "link.json"}


async def test_a_linked_home_can_forget_a_code_that_was_not_finished(tmp_path):
    await _setup(_first(), tmp_path).run()
    before = home.load(tmp_path)
    left = {"url": "https://relay.example", "code": CODE, "token": "SENTINEL-other"}

    async def never(*_):
        raise AssertionError("the code was used")

    home.write_private(tmp_path / "link.json", left)
    person = Person(("Carry on with that code?", "n"), ("Link it again", "n"))
    assert await _setup(person, tmp_path, link=never).run() == 0
    assert home.load(tmp_path).relay == before.relay and not (tmp_path / "link.json").exists()


@pytest.mark.parametrize("when", ["before", "during"])
async def test_setup_stops_when_someone_else_chose_the_password_of_a_new_home(tmp_path, when):
    access.prepare(tmp_path)

    def stranger():
        access.first_password(tmp_path, "a stranger's password", False)

    async def look_at(_address):
        if when == "during":
            stranger()
        return GATEWAY

    if when == "before":
        stranger()
    person = _first(("Was that you?", "n"))
    assert await _setup(person, tmp_path, look_at=look_at).run() == 1
    assert "docker volume rm unifi-mcp" in person.screen
    assert not (tmp_path / "home.json").exists() and not (tmp_path / "link.json").exists()


async def test_a_stranger_who_comes_while_setup_waits_for_another_code_is_noticed(tmp_path):
    """A refused code leaves the device empty again, so anyone can choose the password without the log's code."""
    access.prepare(tmp_path)
    sent = []

    async def link(relay, _code, token):
        sent.append(token)
        if len(sent) == 1:
            raise CodeRefused("The relay did not accept that code.")
        return {"url": relay, "token": token, "location_name": "Home"}

    class Slow(Person):
        def ask(self, question, default=""):
            if sent and "Home code" in question:
                access.first_password(tmp_path, "a stranger's password", False)
            return super().ask(question, default)

    again = ("Home code", "relay.example/HOME-BBBB-EFGH-IJKL-MNOP")
    person = Slow(*_first(again, ("Was that you?", "n")).replies)
    assert await _setup(person, tmp_path, link=link).run() == 1
    assert "docker volume rm unifi-mcp" in person.screen and len(sent) == 1
    assert not (tmp_path / "home.json").exists()


async def test_setup_says_which_relay_a_home_is_linked_to(tmp_path):
    await _setup(_first(), tmp_path).run()
    person = Person()
    await _setup(person, tmp_path).run()
    assert any("linked to relay.example as" in question for question in person.asked)


async def test_a_code_is_forgotten_only_once_everything_is_saved(tmp_path):
    await _setup(_first(), tmp_path).run()
    left = {"url": "https://relay.example", "code": CODE, "token": "SENTINEL-other"}
    home.write_private(tmp_path / "link.json", left)

    class Leaves(Person):
        def ask(self, question, default=""):
            if "consoles and logins again" in question:
                raise KeyboardInterrupt
            return super().ask(question, default)

    with pytest.raises(KeyboardInterrupt):
        await _setup(Leaves(("Carry on with that code?", "n"), ("Link it again", "n")), tmp_path).run()
    assert home.read_json(tmp_path / "link.json") == left


async def test_whoever_chose_the_password_themselves_is_asked_once(tmp_path):
    access.prepare(tmp_path)
    access.first_password(tmp_path, "a password of my own", False)
    person = _first(("Was that you?", "y"))
    assert await _setup(person, tmp_path).run() == 0
    assert sum("Was that you" in question for question in person.asked) == 1
    again = Person()
    assert await _setup(again, tmp_path).run() == 0
    assert not any("Was that you" in question for question in again.asked)


async def test_a_lost_answer_can_be_asked_for_again(tmp_path):
    asked = []

    async def lost(*given):
        asked.append(given)
        raise KeyboardInterrupt if len(asked) == 3 else LinkProblem("Could not reach the relay.")

    first = _first()
    with pytest.raises(KeyboardInterrupt):
        await _setup(first, tmp_path, link=lost).run()

    async def link(*given):
        asked.append(given)
        return dict(LINKED)

    second = Person(("address", "192.0.2.1"), ("Username", "bot"), ("Password", "x"))
    assert await _setup(second, tmp_path, link=link).run() == 0
    assert "Carrying on with the home code" in second.screen
    assert len(asked) == 4 and len(set(asked)) == 1, "always the same relay, code and token"
    assert len(asked[0][2]) >= 40


async def test_a_code_that_does_not_work_is_asked_for_again_without_losing_the_answers(tmp_path):
    codes = []

    async def link(_relay, code, _token):
        codes.append(code)
        if len(codes) == 1:
            raise CodeRefused("The relay did not accept that code.")
        return dict(LINKED)

    other = CODE.replace("A", "Z")
    person = _first(("Home code", f"relay.example/{other}"))
    assert await _setup(person, tmp_path, link=link).run() == 0
    assert codes == [CODE, other]


async def test_choosing_nothing_can_be_put_right(tmp_path):
    person = _first(
        ("  Network", "n"), ("  InnerSpace", "n"), ("list again", "y"), ("  Network", "n"), ("  InnerSpace", "y")
    )
    assert await _setup(person, tmp_path).run() == 0
    assert [item.product.name for item in home.load(tmp_path).products] == ["innerspace"]


async def test_a_console_that_is_not_yours_is_not_signed_in_to(tmp_path):
    async def sign_in(found, *_):
        assert found is RECORDER, "the first console was declined"
        return ["protect"]

    person = _first()
    person.replies[2:2] = [("your console", "n"), ("address", "192.0.2.2")]
    await _setup(person, tmp_path, sign_in=sign_in).run()
    assert [item.product.name for item in home.load(tmp_path).products] == ["protect"]


async def test_running_it_again_keeps_what_you_do_not_change(tmp_path):
    await _setup(_first(), tmp_path).run()
    before = home.load(tmp_path).products[0].login

    async def never(*_):
        raise AssertionError("nothing should be asked of the relay or the console")

    again = Person(("What may bots do in Network", "3"))
    assert await _setup(again, tmp_path, link=never, look_at=never, sign_in=never).run() == 0
    assert home.load(tmp_path).products[0].login == before
    assert home.load(tmp_path).products[0].limit == "disrupt"
    third = Person()
    await _setup(third, tmp_path, link=never, look_at=never, sign_in=never).run()
    assert home.load(tmp_path).products[0].limit == "disrupt", "the current choice is the suggestion"


async def test_a_new_set_of_consoles_replaces_the_old_one(tmp_path):
    first = _first(("another console", "y"), ("address", "192.0.2.2"), ("Password", "x"), ("InnerSpace", "y"))
    await _setup(first, tmp_path).run()
    assert len(home.load(tmp_path).products) == 4
    again = Person(("logins again", "y"), ("address", "192.0.2.1"), ("Username", "bot"), ("Password", "x"))
    await _setup(again, tmp_path).run()
    products = _products(tmp_path)
    assert list(products) == ["network", "innerspace"], "what was chosen before is the suggestion"
    assert products["innerspace"].consoles == {}
    gone = [line.strip() for line in again.heard if "will be removed" in line]
    assert gone == [f"{app} on recorder will be removed." for app in ("Protect", "Access", "InnerSpace")]


@pytest.mark.parametrize(
    ("state", "detail", "words", "code"),
    [
        ("connected", "", "Connected.", 0),
        ("offline", "your relay cannot be reached", "Not connected yet: your relay", 1),
        ("refused", "run setup again", "run setup again", 1),
        (None, "", "not running yet", 0),
    ],
)
async def test_it_says_whether_it_worked(tmp_path, state, detail, words, code):
    def status():
        saved = home.load(tmp_path).id
        return state and {"state": state, "detail": detail, "settings": saved}

    person = _first()
    assert await _setup(person, tmp_path, status=status).run() == code
    assert words in person.screen


async def test_the_old_settings_being_connected_does_not_count(tmp_path):
    looks = []

    def status():
        looks.append(1)
        try:
            saved = home.load(tmp_path).id
        except home.SettingsError:
            return None
        return {"state": "connected", "detail": "", "settings": saved if len(looks) > 20 else "the one before"}

    person = _first()
    assert await _setup(person, tmp_path, status=status).run() == 0
    assert len(looks) == 21


# -- API keys and the summary --------------------------------------------------


def _products(folder) -> dict:
    return {item.product.name: item for item in home.load(folder).products}


async def _never(*_):
    raise AssertionError("nothing should be asked of the relay or a console")


async def test_a_key_is_optional_and_belongs_to_its_app_and_console(tmp_path):
    asked = []

    async def check_key(found, application, key, _known):
        asked.append((found.host, found.fingerprint, found.identity, application, key))
        return "c" * 64 if application == "access" else ""

    person = _first(
        *[("another console", "y"), ("address", "192.0.2.2"), ("Password", "x"), ("InnerSpace", "y")],
        *[("Add a Network API key?", "y"), ("Network API key", " SENTINEL-n ")],
        *[("Add an Access API key?", "y"), ("Access API key", "SENTINEL-a")],
    )
    assert await _setup(person, tmp_path, check_key=check_key).run() == 0
    products = _products(tmp_path)
    assert products["network"].login["UNIFI_NETWORK_API_KEY"] == "SENTINEL-n"
    assert products["access"].login["UNIFI_ACCESS_API_KEY"] == "SENTINEL-a"
    assert products["access"].login["UNIFI_ACCESS_API_SSL_FINGERPRINT"] == "c" * 64
    assert [name for name, item in products.items() if item.key] == ["network", "access"]
    assert not [key for name in ("protect", "innerspace") for key in products[name].login if "API" in key]
    assert asked == [
        ("192.0.2.1", GATEWAY.fingerprint, GATEWAY.identity, "network", "SENTINEL-n"),
        ("192.0.2.2", RECORDER.fingerprint, RECORDER.identity, "access", "SENTINEL-a"),
    ]
    assert "SENTINEL" not in person.screen
    assert "InnerSpace API key" not in person.screen, "it takes none"


async def test_the_servers_can_read_what_was_saved_with_keys(tmp_path, monkeypatch):
    """An app on two consoles keeps a key for each, in the names its server reads."""
    monkeypatch.setitem(RUNS, GATEWAY, ["protect", "access"])
    monkeypatch.setitem(RUNS, RECORDER, ["protect", "access"])
    person = _first(
        *[("another console", "y"), ("address", "192.0.2.2"), ("Password", "x")],
        *[("Protect API key for main-house?", "y"), ("Protect API key for main-house", "one")],
        *[("Protect API key for recorder?", "y"), ("Protect API key for recorder", "two")],
        *[("Access API key for recorder?", "y"), ("Access API key for recorder", "three")],
    )
    await _setup(person, tmp_path).run()
    products = _products(tmp_path)
    assert products["protect"].login["UNIFI_PROTECT_API_KEY"] == "one"
    assert products["protect"].consoles["recorder"]["UNIFI_API_KEY"] == "two"
    assert products["access"].consoles["recorder"]["UNIFI_API_SSL_FINGERPRINT"] == "c" * 64
    assert (products["protect"].key, products["access"].key) == ("an API key", "an API key on some consoles")
    assert "  Access on main-house and recorder: can only look, with an API key on some consoles" in person.heard
    for item in products.values():
        item.write_to(tmp_path / "run" / item.product.name)


async def test_a_key_that_does_not_work_can_be_tried_again_or_left_out(tmp_path):
    tried = []

    async def check_key(_console, _application, key, _known):
        tried.append(key)
        raise KeyRefused("The console did not accept that key.")

    person = _first(
        ("Add a Network API key?", "y"),
        *[("Network API key", key) for key in ("wrong", "two words", 'quo"te', "wrong-too", "")],
    )
    assert await _setup(person, tmp_path, check_key=check_key).run() == 0
    assert tried == ["wrong", "wrong-too"], "what cannot be a key is not sent"
    assert "UNIFI_NETWORK_API_KEY" not in _products(tmp_path)["network"].login


async def test_a_key_can_be_added_changed_and_removed_without_the_password(tmp_path):
    await _setup(_first(), tmp_path).run()
    before = _products(tmp_path)["network"].login

    async def again(*replies, **parts):
        person = Person(*replies)
        assert await _setup(person, tmp_path, look_at=_never, sign_in=_never, link=_never, **parts).run() == 0
        return _products(tmp_path)["network"].login

    added = {**before, "UNIFI_NETWORK_API_KEY": "one"}
    assert await again(("Add a Network API key?", "y"), ("Network API key", "one")) == added
    assert await again() == added
    changed = await again(
        *[("Keep your Network API key?", "n"), ("Add a Network API key?", "y"), ("Network API key", "two")]
    )
    assert changed == {**before, "UNIFI_NETWORK_API_KEY": "two"}
    assert await again(("Keep your Network API key?", "n")) == before


async def test_new_logins_keep_a_key_only_for_the_same_console_and_try_it_again(tmp_path):
    first = _first(("Add a Network API key?", "y"), ("Network API key", "one"))
    await _setup(first, tmp_path).run()
    tried = []

    async def check_key(found, _application, key, _known):
        tried.append((found, key))
        return ""

    login = [("Username", "bot"), ("Password", "new")]
    again = Person(("logins again", "y"), ("address", "192.0.2.1"), *login)
    await _setup(again, tmp_path, check_key=check_key).run()
    assert [key for _, key in tried] == ["one"]
    assert _products(tmp_path)["network"].login["UNIFI_NETWORK_API_KEY"] == "one"

    elsewhere = Console("192.0.2.1", 443, "d" * 64, "mac:02:00:00:00:00:0c", "Other", "UDM")

    async def look_at(_address):
        return elsewhere

    async def sign_in(*_):
        return ["network"]

    third = Person(("logins again", "y"), ("address", "192.0.2.1"), *login)  # its key is not offered, and it is told
    await _setup(third, tmp_path, look_at=look_at, sign_in=sign_in, check_key=_never).run()
    assert "UNIFI_NETWORK_API_KEY" not in _products(tmp_path)["network"].login
    assert "Network on main-house and its API key will be removed." in third.screen


async def _with_an_access_key(folder, *more) -> None:
    person = _first(("Add an Access API key?", "y"), ("Access API key", "one"), *more)
    person.replies[1] = ("address", "192.0.2.2")
    await _setup(person, folder).run()
    assert _products(folder)["access"].login["UNIFI_ACCESS_API_KEY"] == "one"


REDO = [("logins again", "y"), ("address", "192.0.2.2"), ("Username", "bot"), ("Password", "new")]


async def test_answering_again_never_costs_a_key(tmp_path):
    await _with_an_access_key(tmp_path)
    mistakes = [("  Access", "n"), ("Is that right?", "n"), ("  Access", "y"), ("Keep your Access API key?", "n")]
    again = Person(*REDO, *mistakes, ("Is that right?", "n"), ("Keep your Access API key?", "y"))
    await _setup(again, tmp_path).run()
    assert _products(tmp_path)["access"].login["UNIFI_ACCESS_API_KEY"] == "one"


async def test_a_console_that_is_away_for_a_moment_does_not_cost_a_key(tmp_path):
    await _with_an_access_key(tmp_path)
    before = _products(tmp_path)["access"].login
    answers = ["away", "works"]

    async def check_key(*_):
        if not answers or answers.pop(0) == "away":
            raise ConsoleProblem("The console did not answer.")
        return "c" * 64

    await _setup(Person(*REDO), tmp_path, check_key=check_key).run()
    assert answers == [] and _products(tmp_path)["access"].login["UNIFI_ACCESS_API_KEY"] == "one"

    stays = Person(*REDO, ("same key again?", "n"))
    await _setup(stays, tmp_path, check_key=check_key).run()
    assert "Your saved key stays in use." in stays.screen
    saved = _products(tmp_path)["access"].login
    assert {key: saved[key] for key in saved if "API" in key} == {key: before[key] for key in before if "API" in key}


@pytest.mark.parametrize("trusted", [False, True])
async def test_a_kept_key_is_not_sent_to_a_new_certificate_unasked(tmp_path, trusted):
    await _with_an_access_key(tmp_path)
    sent = []

    async def check_key(_console, _application, key, agreed):
        if agreed != "d" * 64:
            assert agreed == "c" * 64, "the saved certificate, not the console's"
            raise PortNotTrusted("d" * 64)
        sent.append(key)
        return agreed

    person = Person(*REDO, *([("Trust it?", "y")] if trusted else []))
    await _setup(person, tmp_path, check_key=check_key).run()
    assert "not the one it showed before" in person.screen and "d" * 32 in person.screen
    login = _products(tmp_path)["access"].login
    assert sent == (["one"] if trusted else [])
    assert login["UNIFI_ACCESS_API_KEY"] == "one", "being careful does not cost the key"
    assert login["UNIFI_ACCESS_API_SSL_FINGERPRINT"] == ("d" if trusted else "c") * 64


async def test_the_first_key_waits_for_the_port_to_be_trusted_and_asks_once(tmp_path):
    asked = []

    async def check_key(_console, _application, key, agreed):
        asked.append((key, agreed))
        if agreed != "e" * 64:
            raise PortNotTrusted("e" * 64)
        if key == "typo":
            raise KeyRefused("Access did not let that key view doors.")
        return agreed

    person = _first(("Add an Access API key?", "y"), ("Access API key", "typo"), ("Access API key", "one"))
    person.replies[1] = ("address", "192.0.2.2")
    await _setup(person, tmp_path, check_key=check_key).run()
    assert asked == [("typo", RECORDER.fingerprint), ("typo", "e" * 64), ("one", "e" * 64)]
    assert person.asked.count("Trust it? (y/n)") == 1
    assert _products(tmp_path)["access"].login["UNIFI_ACCESS_API_SSL_FINGERPRINT"] == "e" * 64

    other = tmp_path / "other"
    other.mkdir()
    wary = _first(
        ("Add an Access API key?", "y"), ("Access API key", "one"), ("Trust it?", "n"), ("Access API key", "")
    )
    wary.replies[1] = ("address", "192.0.2.2")
    await _setup(wary, other, check_key=check_key).run()
    assert not [key for key in _products(other)["access"].login if "API" in key]


async def test_answering_again_keeps_the_consoles_that_were_left_out(tmp_path, monkeypatch):
    monkeypatch.setitem(RUNS, GATEWAY, ["protect"])
    monkeypatch.setitem(RUNS, RECORDER, ["protect"])
    person = _first(
        *[("another console", "y"), ("address", "192.0.2.2"), ("Password", "x")],
        *[("    on Recorder", "n"), ("Is that right?", "n"), ("What may bots do in Protect", "1")],
    )
    await _setup(person, tmp_path).run()
    assert person.asked.count("    on Recorder (y/n)") == 2
    protect = _products(tmp_path)["protect"]
    assert protect.login["UNIFI_PROTECT_HOST"] == "192.0.2.1" and protect.consoles == {}


async def test_a_saved_key_that_is_refused_or_not_chosen_is_not_dropped_in_silence(tmp_path):
    await _with_an_access_key(tmp_path)

    async def check_key(*_):
        raise KeyRefused("Access did not let that key view doors.")

    refused = Person(*REDO)
    await _setup(refused, tmp_path, check_key=check_key).run()
    assert "  The Access API key on recorder will be removed." in refused.heard
    (tmp_path / "home.json").unlink()
    await _with_an_access_key(tmp_path)
    unchosen = Person(*REDO, ("  Access", "n"))
    await _setup(unchosen, tmp_path).run()
    assert "  Access on recorder and its API key will be removed." in unchosen.heard


async def test_it_says_what_an_access_key_must_be_allowed(tmp_path):
    changes = [("What may bots do in Access", "2"), ("unlocking doors", "y")]
    person = _first(*changes, ("Add an Access API key?", "y"), ("Access API key", "one"))
    person.replies[1] = ("address", "192.0.2.2")
    await _setup(person, tmp_path).run()
    needs = "The key must be allowed to view doors, devices and visitors, edit visitors, unlock doors."
    assert needs in person.heard

    later = tmp_path / "later"
    later.mkdir()
    await _with_an_access_key(later)
    keeps = Person(*changes)
    await _setup(keeps, later).run()
    assert needs in keeps.heard, "a key made for looking may not be allowed what is turned on later"


async def test_a_new_certificate_can_be_agreed_to_without_the_password(tmp_path):
    await _with_an_access_key(tmp_path)

    async def check_key(_console, _application, _key, agreed):
        if agreed != "d" * 64:
            raise PortNotTrusted("d" * 64)
        return agreed

    person = Person(("Trust it?", "y"))
    await _setup(person, tmp_path, check_key=check_key, look_at=_never, sign_in=_never, link=_never).run()
    login = _products(tmp_path)["access"].login
    assert (login["UNIFI_ACCESS_API_KEY"], login["UNIFI_ACCESS_API_SSL_FINGERPRINT"]) == ("one", "d" * 64)


async def test_a_self_hosted_controller_is_not_offered_a_key(tmp_path):
    async def look_at(_address):
        return Console("192.0.2.1", 8443, "a" * 64, "controller:0a1b2c3d", "", "")

    person = _first()
    await _setup(person, tmp_path, look_at=look_at, sign_in=lambda *_: _apps("network")).run()
    assert "API key" not in person.screen


async def _apps(*names):
    return list(names)


async def test_the_summary_comes_before_the_code_is_used_and_can_be_put_right(tmp_path):
    events = []

    class Watched(Person):
        def say(self, text=""):
            events.append(text)
            super().say(text)

    async def link(*_):
        events.append("LINK")
        return dict(LINKED)

    person = Watched(
        *_first().replies,
        *[("What may bots do in Network", "3"), ("Add a Network API key?", "y"), ("Network API key", "one")],
        *[("  InnerSpace", "n"), ("Is that right?", "n"), ("  InnerSpace", "y"), ("What may bots do in Network", "1")],
    )
    assert await _setup(person, tmp_path, link=link).run() == 0
    shown = [line for line in events if line == "LINK" or " on main-house: " in line]
    assert shown == [
        "  Network on main-house: can do everything, including what can disrupt or delete, with an API key",
        "  Network on main-house: can only look, with an API key",
        "  InnerSpace on main-house: can only look",
        "LINK",
    ]
    products = _products(tmp_path)
    assert products["network"].limit == "look" and products["network"].key


async def test_it_says_which_relay_the_pasted_line_named(tmp_path):
    person = _first()
    await _setup(person, tmp_path).run()
    assert "Your relay is relay.example. The code is used after your last answer." in person.heard


class Anyone(Terminal):
    """Answers at random, and in time agrees. Every key it types is another one."""

    def __init__(self, chance: random.Random) -> None:
        self.chance, self.heard, self.rounds, self.typed = chance, [], 0, 0
        self.wanted: dict[str, bool] = {}
        self.levels: dict[str, str] = {}
        self.app, self.placed = "", False
        self.trusts: list[bool] = []

    def say(self, text: str = "") -> None:
        self.heard.append(text)

    def ask(self, question: str, default: str = "") -> str:
        if "address" in question or "Home code" in question:
            return self.chance.choice(["", "192.0.2.1", "192.0.2.2", f"relay.example/{CODE}"])
        if "Is that right?" in question:
            self.rounds += 1
            return "y" if self.rounds > 3 else self.chance.choice("yn")
        if question.startswith("What may bots do in "):
            title = question.removeprefix("What may bots do in ").partition("?")[0]
            choices = _choices(title)
            answer = self.chance.choice([*map(str, range(1, len(choices) + 1)), default, "no"])
            if answer != "no":
                self.levels[title] = choices[int(answer) - 1]
            return answer
        if "(y/n)" not in question:
            return "bot"
        answer = self.chance.choice(["y", "n", default])
        if question.startswith("  ") and " (y/n)" in question and not question.startswith("    "):
            self.app, self.placed = question.split()[0].lower(), False
            self.wanted[self.app] = answer == "y"
        if question.startswith("    on "):
            self.placed = self.placed or answer == "y"
            self.wanted[self.app] = self.placed  # Yes to an app and no to each of its consoles is a no.
        if "Trust it?" in question:
            self.trusts.append(answer == "y")
        return answer

    def secret(self, question: str) -> str:
        self.typed += 1
        return self.chance.choice(["", "x"] if question == "Password" else ["", "two words", f"new-{self.typed}"])


@pytest.mark.parametrize("seed", range(400))
async def test_whatever_happens_nothing_saved_is_lost_or_misused_without_a_word(tmp_path, monkeypatch, seed):
    """The rules themselves, not one way to break them. A key is used only for the app and console it was saved for
    or worked for, with a certificate that was agreed to; and what is no longer there was on the last summary."""
    chance = random.Random(seed)
    for found in (GATEWAY, RECORDER):
        monkeypatch.setitem(RUNS, found, ["network", "protect", "access", "drive"])
    first = _first(*[("another console", "y"), ("address", "192.0.2.2"), ("Password", "x"), ("  Drive", "y")])
    await _setup(first, tmp_path).run()
    data, saved = home.read_json(tmp_path / "home.json"), {}
    for name in ("network", "protect", "access"):
        prefix = home.PRODUCTS[name].prefix
        options = data["products"][name]
        for start, login in ((prefix, options["login"]), ("UNIFI_", options["consoles"]["recorder"])):
            identity, pin = login[f"{start}CONSOLE_IDENTITY"], ""
            login[f"{start}API_KEY"] = f"old-{name}-{identity[-1]}"
            if name == "access" and chance.random() < 0.7:
                pin = login[f"{start}API_SSL_FINGERPRINT"] = identity[-1] * 64
            saved[name, identity] = (login[f"{start}API_KEY"], pin)
    if chance.random() < 0.3:  # Left out of an app before.
        del data["products"]["protect"]["consoles"]["recorder"], saved["protect", RECORDER.identity]
    if chance.random() < 0.3:  # Turned off on the control page.
        turned_off = chance.choice(["network", "protect", "access"])
        data["off"] = {turned_off: data["products"].pop(turned_off)}
    home.write_private(tmp_path / "home.json", data)
    gateway, recorder = GATEWAY, RECORDER
    if chance.random() < 0.3:  # It has another certificate since, or something else says it is this console.
        gateway = dataclasses.replace(GATEWAY, fingerprint="9" * 64)
        monkeypatch.setitem(RUNS, gateway, RUNS[GATEWAY])
    if chance.random() < 0.3:  # Another device answers at the recorder's address since.
        recorder = dataclasses.replace(RECORDER, identity="mac:02:00:00:00:00:0e")
        monkeypatch.setitem(RUNS, recorder, RUNS[RECORDER])

    person, last, worked, agreed = (
        Anyone(chance),
        {},
        set(),
        {(name, who): {pin} for (name, who), (_, pin) in saved.items()},
    )

    async def look_at(address):
        return {"192.0.2.1": gateway, "192.0.2.2": recorder}.get(address) or gateway

    async def check_key(found, application, key, trusted):
        if key.startswith("old-"):
            assert found.fingerprint != gateway.fingerprint or gateway == GATEWAY, "a saved key went to another one"
        where, asked = (application, found.identity), len(person.trusts)
        own = {found.fingerprint} | agreed.setdefault(where, set())
        assert trusted in own, "only a certificate someone agreed to is passed on"
        what = chance.choice(["works", "works", "refused", "away", "moved"])
        if application == "access" and what == "moved":
            moved = chance.choice("de") * 64
            if moved != trusted:
                pending.append((where, moved, asked))
                last[*where, key] = what  # Kept again after a refusal, and not tried this time: the person's choice.
                raise PortNotTrusted(moved)
        what = "works" if what == "moved" else what
        last[*where, key] = what
        if what == "works":
            worked.add((*where, key))
        if what == "refused":
            raise KeyRefused("No.")
        if what == "away":
            raise ConsoleProblem("The console did not answer.")
        return trusted if application == "access" else ""

    class Agreements(list):
        """A certificate counts as agreed to only once the question after it was answered with yes."""

        def settle(self):
            for where, certificate, asked in self:
                if person.trusts[asked]:
                    agreed.setdefault(where, set()).add(certificate)
            self.clear()

    pending = Agreements()

    async def watched(*given):
        pending.settle()
        return await check_key(*given)

    result = await _setup(person, tmp_path, look_at=look_at, check_key=watched).run()
    pending.settle()
    after = home.read_json(tmp_path / "home.json")
    if result == 1:
        assert after == data, "stopping changes nothing"
        return
    home.load(tmp_path)
    summary = person.heard[max(i for i, line in enumerate(person.heard) if "This is what your bots" in line) :]
    now = {}
    for name, options in [*after["products"].items(), *after["off"].items()]:
        for start, login in [(home.PRODUCTS[name].prefix, options["login"])] + [
            ("UNIFI_", login) for login in options["consoles"].values()
        ]:
            now[name, login[f"{start}CONSOLE_IDENTITY"]] = (
                login.get(f"{start}API_KEY", ""),
                login.get(f"{start}API_SSL_FINGERPRINT", ""),
            )
    for name, wanted in person.wanted.items():
        assert (name in after["products"]) is bool(wanted), "yes to an app is a yes, and no is a no"
    for name, options in after["products"].items():
        level = person.levels[answers.TITLES[name]]
        assert (options["limit"], options["changes"]) == (level, level == "disrupt")
        assert not options["doors"] or (name, level) == ("access", "disrupt")
    for name in after["off"]:
        assert name in data["off"], "only what was turned off before stays off"
    for (name, identity), (key, pin) in now.items():
        old, old_pin = saved.get((name, identity), ("", ""))
        if not key:
            assert not pin
            continue
        assert key == old or (name, identity, key) in worked, "saved for exactly this, or it worked there"
        assert last.get((name, identity, key)) != "refused"
        console_own = {
            found.fingerprint for found in (GATEWAY, gateway, RECORDER, recorder) if found.identity == identity
        }
        assert pin in agreed[name, identity] | console_own if name == "access" else not pin
        assert pin or name != "access" or (key == old and not old_pin), "a key that worked keeps its certificate"
    for (name, identity), (key, _) in saved.items():
        handle, title = {GATEWAY.identity: "main-house"}.get(identity, "recorder"), answers.TITLES[name]
        if (name, identity) not in now:
            assert f"  {title} on {handle} and its API key will be removed." in summary
        elif not now[name, identity][0]:
            assert f"  The {title} API key on {handle} will be removed." in summary
    for identity, handle in ((GATEWAY.identity, "main-house"), (RECORDER.identity, "recorder")):
        assert ("drive", identity) in now or f"  Drive on {handle} will be removed." in summary


async def test_settings_are_checked_before_the_code_is_used(tmp_path):
    """The code cuts off the running home, so nothing may fail after it."""
    await _setup(_first(), tmp_path).run()
    data = home.read_json(tmp_path / "home.json")
    login = data["products"]["network"]["login"]
    login["UNIFI_PASSWORD"], login["UNIFI_NETWORK_PASSWORD"] = login["UNIFI_NETWORK_PASSWORD"], ""
    home.write_private(tmp_path / "home.json", data)
    again = Person(("Link it again", "y"), ("Home code", f"relay.example/{CODE}"))
    assert await _setup(again, tmp_path).run() == 0, "a blank setting counts as none, as it does for the server"
    assert _products(tmp_path)["network"].login["UNIFI_NETWORK_PASSWORD"] == 'p "a" #1\' ='


async def test_a_setting_that_cannot_be_used_stops_setup_with_the_code_unused(tmp_path, monkeypatch):
    def refuse(_products):
        raise home.SettingsError("the network login has no password")

    monkeypatch.setattr(home, "check_products", refuse)
    person = _first()
    assert await _setup(person, tmp_path, link=_never).run() == 1
    assert "cannot be used: the network login has no password" in person.screen and not _saved_files(tmp_path)


@pytest.mark.parametrize("name", ["SSL_FINGERPRINT", "API_SSL_FINGERPRINT"])
def test_a_certificate_the_server_cannot_use_is_refused(name):
    login = {"HOST": "192.0.2.1", "USERNAME": "bot", "PASSWORD": "x", name: "a" * 64}
    app = {"changes": False, "doors": False, "login": {f"UNIFI_ACCESS_{key}": login[key] for key in login}}
    home.check_products({"access": app})
    app["login"][f"UNIFI_ACCESS_{name}"] = "SENTINEL"
    with pytest.raises(home.SettingsError, match="fingerprint its server cannot use") as problem:
        home.check_products({"access": app})
    assert "SENTINEL" not in str(problem.value)


async def test_every_mistaken_yes_has_a_way_back(tmp_path):
    await _setup(_first(), tmp_path).run()
    before = home.read_json(tmp_path / "home.json")
    wrong = Person(("Link it again", "y"), ("Home code", "oops"), ("logins again", "y"), ("address", ""))
    assert await _setup(wrong, tmp_path, link=_never).run() == 0
    assert "the link stays" in wrong.screen and "consoles stay" in wrong.screen
    after = home.read_json(tmp_path / "home.json")
    assert (after["relay"], after["products"]) == (before["relay"], before["products"])

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    for replies in ([], [("Home code", f"relay.example/{CODE}")]):
        assert await _setup(Person(*replies), fresh, link=_never).run() == 1
    assert not list(fresh.iterdir())
    alone = _first(("another console", "y"))
    assert await _setup(alone, fresh).run() == 0, "there was no other console after all"
    assert list(_products(fresh)) == ["network"]


async def test_a_console_that_takes_over_an_app_can_be_chosen(tmp_path, monkeypatch):
    """Protect ran on both, was used on the recorder only, and the recorder is gone."""
    for found in (GATEWAY, RECORDER):
        monkeypatch.setitem(RUNS, found, ["network", "protect"])
    both = [("another console", "y"), ("address", "192.0.2.2"), ("Password", "x")]
    await _setup(_first(*both, *[("on Main House", "y"), ("on Recorder", "n"), ("on Main House", "n")]), tmp_path).run()
    assert _products(tmp_path)["protect"].login["UNIFI_PROTECT_HOST"] == "192.0.2.2"
    again = Person(("logins again", "y"), ("address", "192.0.2.1"), ("Username", "bot"), ("Password", "x"))
    await _setup(again, tmp_path).run()
    assert _products(tmp_path)["protect"].login["UNIFI_PROTECT_HOST"] == "192.0.2.1"


async def test_consoles_with_one_name_keep_their_short_names(tmp_path, monkeypatch):
    twin = dataclasses.replace(RECORDER, name=GATEWAY.name)
    monkeypatch.setitem(RUNS, twin, ["protect"])
    monkeypatch.setitem(RUNS, GATEWAY, ["protect"])

    async def look_at(address):
        return {"192.0.2.1": GATEWAY, "192.0.2.2": twin}[address]

    async def renamed(address):
        lodge = dataclasses.replace(await look_at(address), name="Lodge")
        monkeypatch.setitem(RUNS, lodge, ["protect"])
        return lodge

    def names(folder):
        protect = _products(folder)["protect"]
        main = {protect.login["UNIFI_PROTECT_CONSOLE_IDENTITY"]: protect.login["UNIFI_PROTECT_CONSOLE_NAME"]}
        return main | {login["UNIFI_CONSOLE_IDENTITY"]: name for name, login in protect.consoles.items()}

    first = _first(("another console", "y"), ("address", "192.0.2.2"), ("Password", "x"))
    await _setup(first, tmp_path, look_at=look_at).run()
    before = names(tmp_path)
    assert before == {GATEWAY.identity: "main-house", twin.identity: "main-house-2"}
    login = [("Username", "bot"), ("Password", "x")]
    turned = [("address", "192.0.2.2"), *login, ("another console", "y"), ("address", "192.0.2.1"), ("Password", "x")]
    for looks in (look_at, renamed):
        await _setup(Person(("logins again", "y"), *turned), tmp_path, look_at=looks).run()
        assert names(tmp_path) == before


async def test_a_relay_that_stays_away_keeps_the_code_for_next_time(tmp_path):
    async def away(*_):
        raise LinkProblem("Could not reach the relay.")

    person = _first(("same code again?", "n"), ("Home code", ""))
    assert await _setup(person, tmp_path, link=away).run() == 1
    assert "carry on with the same code" in person.screen
    assert [path.name for path in _saved_files(tmp_path)] == ["link.json"]


async def test_trouble_with_a_second_console_keeps_the_first(tmp_path):
    async def sign_in(found, *_):
        if found is RECORDER:
            raise SignInRefused("The console did not accept that username and password.")
        return ["network"]

    second = [("another console", "y"), *[("address", "192.0.2.2")] * 2, *[("Password", "wrong")] * 3]
    person = _first(*second)
    assert await _setup(person, tmp_path, sign_in=sign_in).run() == 0
    assert "wait 15 minutes" in person.screen and list(_products(tmp_path)) == ["network"]
    assert person.asked.count("Password") == 4, "the third refusal is the last, even if its address is typed again"

    async def says_nothing(found, *_):
        return [] if found is RECORDER else ["network"]

    other = tmp_path / "other"
    other.mkdir()
    person = _first(*second[:2], ("Password", "x"))
    assert await _setup(person, other, sign_in=says_nothing).run() == 0
    assert "nothing on it for your bots to see" in person.screen


async def test_new_logins_keep_the_rest_of_what_was_saved(tmp_path):
    person = _first(("another console", "y"), ("address", "192.0.2.2"), ("Password", "x"), ("InnerSpace", "y"))
    await _setup(person, tmp_path).run()
    data = home.read_json(tmp_path / "home.json")
    data["products"]["network"]["login"]["UNIFI_NETWORK_SITE"] = "lake"
    data["products"]["protect"] |= {"limit": "disrupt", "changes": True}
    home.write_private(tmp_path / "home.json", data)
    both = [("address", "192.0.2.1"), ("Password", "new"), ("another console", "y"), ("address", "192.0.2.2")]
    again = Person(("logins again", "y"), ("Username", "bot"), *both, ("Password", "new"))
    await _setup(again, tmp_path).run()
    after = home.read_json(tmp_path / "home.json")["products"]
    for options in data["products"].values():
        for login in (options["login"], *options["consoles"].values()):
            login.update({key: "new" for key in login if key.endswith("PASSWORD")})
    assert after == data["products"]
    assert not [line for line in again.heard if "will be removed" in line]


async def test_new_logins_keep_an_app_that_was_turned_off(tmp_path, monkeypatch):
    monkeypatch.setitem(RUNS, GATEWAY, ["network", "protect"])
    await _setup(_first(), tmp_path).run()
    data = home.read_json(tmp_path / "home.json")
    data["off"] = {"network": data["products"].pop("network")}
    home.write_private(tmp_path / "home.json", data)
    login = [("logins again", "y"), ("address", "192.0.2.1"), ("Username", "bot"), ("Password", "new")]

    left = Person(*login)
    await _setup(left, tmp_path).run()
    after = home.read_json(tmp_path / "home.json")
    assert "network" not in after["products"], "Enter does not turn it on again"
    assert after["off"]["network"]["login"]["UNIFI_NETWORK_PASSWORD"] == "new"
    assert "  Network: stays off, with what is saved for it" in left.heard

    await _setup(Person(*login, ("  Network", "y")), tmp_path).run()
    after = home.read_json(tmp_path / "home.json")
    assert "network" in after["products"] and "network" not in after["off"]


def test_a_key_is_tried_on_the_port_the_server_uses():
    login = {"HOST": "192.0.2.2", "SSL_FINGERPRINT": "b" * 64, "CONSOLE_IDENTITY": "mac:1"}
    assert answers.Place("recorder", login).console.access_port == 12445
    assert answers.Place("recorder", {**login, "API_PORT": "12500"}).console.access_port == 12500


def test_answers_keep_what_they_were_read_from():
    """Settings made by the version before, with things in them that setup never asks about."""
    login = {"HOST": "192.0.2.1", "PORT": "443", "USERNAME": "bot", "PASSWORD": "x", "VERIFY_SSL": "true"}
    network = {f"UNIFI_NETWORK_{key}": value for key, value in {**login, "API_KEY": "k", "SITE": "lake"}.items()}
    other = {f"UNIFI_{key}": value for key, value in {**login, "API_KEY": "l", "API_SSL_FINGERPRINT": "f"}.items()}
    access = {f"UNIFI_ACCESS_{key}": value for key, value in {**login, "CONSOLE_NAME": "main"}.items()}
    network["UNIFI_NETWORK_CONSOLE_IDENTITY"] = "a"
    products = {
        "network": {
            "limit": "disrupt",
            "changes": True,
            "doors": False,
            "login": network,
            "consoles": {},
        },
        "access": {
            "limit": "disrupt",
            "changes": True,
            "doors": True,
            "login": access,
            "consoles": {"recorder": other},
        },
    }
    data = {"products": products, "off": {}}
    assert answers.write(answers.read(data)) == data
    assert answers.removed(answers.read(data), data) == []
    data = {"products": {"network": products["network"]}, "off": {"access": products["access"]}}
    assert answers.write(answers.read(data)) == data


# -- the home code and the relay ----------------------------------------------


@pytest.mark.parametrize(
    ("text", "relay"),
    [
        (CODE, None),
        (f"relay.example/{CODE}", "https://relay.example"),
        (f" https://Relay.Example/#{CODE.lower()} ", "https://relay.example"),
        (f"{CODE} relay.example:8443", "https://relay.example:8443"),
        ("home abcd efgh ijkl mnop", None),
        (
            f"https://home-office-network-setup.me.workers.dev/#{CODE}",
            "https://home-office-network-setup.me.workers.dev",
        ),
        (f"home-abcd-efgh-ijkl-mnopq.example/#{CODE}", "https://home-abcd-efgh-ijkl-mnopq.example"),
    ],
)
def test_a_home_code_can_be_pasted_with_the_address(text, relay):
    found, code = relay_link.parse_home_code(text)
    assert found == relay and code.replace("-", "").replace(" ", "").upper() == CODE.replace("-", "")


@pytest.mark.parametrize(
    "text", ["", "ABCD-EFGH-IJKL-MNOP", "HOME-ABCD", f"http://relay.example/{CODE}", f"a b/{CODE}"]
)
def test_what_is_not_a_home_code_is_explained(text):
    with pytest.raises(LinkProblem) as problem:
        relay_link.parse_home_code(text)
    assert "ABCD-EFGH" not in str(problem.value)


@pytest.mark.parametrize(
    ("status", "body", "words"),
    [
        (403, {}, "did not accept that code"),
        (429, {}, "Wait a minute"),
        (404, {}, "npx unifi-mcp-worker upgrade"),
        (307, {}, "does not understand"),
        (201, {"token": 5}, "does not understand"),
        (201, ["x"], "does not understand"),
    ],
)
async def test_each_refusal_says_what_to_do(status, body, words):
    reached = []

    async def enroll(request):
        reached.append(await request.json())
        return web.json_response(body, status=status, headers={"Location": "/elsewhere"} if status == 307 else {})

    app = web.Application()
    app.router.add_post("/enroll", enroll)
    async with TestServer(app) as server:
        with pytest.raises(LinkProblem, match=words) as problem:
            await relay_link.link(str(server.make_url("")).rstrip("/"), CODE, "t")
    assert reached == [{"code": CODE, "token": "t"}] and CODE not in str(problem.value)


async def test_an_answer_that_arrives_in_pieces_is_read_whole():
    async def enroll(request):
        answer = web.StreamResponse(status=201)
        await answer.prepare(request)
        for piece in (b'{"token": "t", ', b'"location_', b'name": "Home"}'):
            await answer.write(piece)
            await asyncio.sleep(0.02)
        return answer

    app = web.Application()
    app.router.add_post("/enroll", enroll)
    async with TestServer(app) as server:
        relay = str(server.make_url("")).rstrip("/")
        assert await relay_link.link(relay, CODE, "t") == {"url": relay, "token": "t", "location_name": "Home"}


# -- the console, over real TLS -------------------------------------------------


@pytest.fixture(scope="module")
def certificates(tmp_path_factory):
    made = []
    for name in ("one", "two"):
        folder = tmp_path_factory.mktemp(name)
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=unifi.local"]
            + ["-keyout", str(folder / "key.pem"), "-out", str(folder / "cert.pem")],
            check=True,
            capture_output=True,
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(folder / "cert.pem", folder / "key.pem")
        made.append(context)
    return made


def _console_app(logins: list, login_status: int = 200, macs: list | None = None) -> web.Application:
    async def system(_):
        mac = macs.pop(0) if macs else "020000000001"
        return web.json_response({"mac": mac, "name": "My\x1b[31m House", "hardware": {"shortname": "UDMPROSE"}})

    async def login(request):
        logins.append(await request.json())
        return web.json_response({}, status=login_status, headers={"X-CSRF-Token": "c"})

    async def apps(_):
        ready = {"isInstalled": True, "isConfigured": True}
        return web.json_response(
            {"apps": [{"name": "users", **ready}], "controllers": [
                {"name": "network", **ready}, {"name": "protect", "isInstalled": False, "isConfigured": False}
            ]}
        )  # fmt: skip

    async def logout(request):
        logins.append(request.headers.get("X-CSRF-Token"))
        return web.Response()

    app = web.Application()
    app.router.add_get("/api/system", system)
    app.router.add_post("/api/auth/login", login)
    app.router.add_get("/api/apps", apps)
    app.router.add_post("/api/auth/logout", logout)
    return app


async def test_it_looks_first_then_signs_in_and_out(certificates):
    logins: list = []
    server = TestServer(_console_app(logins), scheme="https")
    await server.start_server(ssl=certificates[0])
    try:
        found = await console.look_at(f"https://127.0.0.1:{server.port}/network/default")
        assert not logins, "nothing is sent before the person confirms"
        assert (found.name, found.model) == ("My[31m House", "UDMPROSE")
        assert found.identity == "mac:02:00:00:00:00:01" and len(found.fingerprint) == 64
        assert await console.sign_in(found, "bot", "secret") == ["network"]
        assert logins == [{"username": "bot", "password": "secret"}, "c"]
    finally:
        await server.close()


async def test_a_login_is_never_sent_to_another_certificate(certificates):
    first, logins = TestServer(_console_app([]), scheme="https"), []
    await first.start_server(ssl=certificates[0])
    found = await console.look_at(f"127.0.0.1:{first.port}")
    await first.close()
    other = TestServer(_console_app(logins), scheme="https", port=found.port)
    await other.start_server(ssl=certificates[1])
    try:
        with pytest.raises(ConsoleProblem, match="certificate at that address is not the one you confirmed"):
            await console.sign_in(found, "bot", "secret")
        assert logins == []
    finally:
        await other.close()


async def test_a_login_is_never_sent_to_another_console_with_the_same_certificate(certificates):
    logins: list = []
    # Two answers while looking (identity, then name), then another console answers.
    macs = ["020000000001", "020000000001", "020000000002"]
    server = TestServer(_console_app(logins, macs=macs), scheme="https")
    await server.start_server(ssl=certificates[0])
    try:
        found = await console.look_at(f"127.0.0.1:{server.port}")
        with pytest.raises(ConsoleProblem, match="Another console answers"):
            await console.sign_in(found, "bot", "secret")
        assert logins == []
    finally:
        await server.close()


async def test_a_login_never_goes_over_a_connection_that_was_not_checked(certificates):
    logins: list = []
    app = _console_app(logins)

    @web.middleware
    async def hang_up(request, handler):
        answer = await handler(request)
        answer.force_close()
        return answer

    app.middlewares.append(hang_up)
    server = TestServer(app, scheme="https")
    await server.start_server(ssl=certificates[0])
    try:
        found = await console.look_at(f"127.0.0.1:{server.port}")
        with pytest.raises(ConsoleProblem, match="closed the connection"):
            await console.sign_in(found, "bot", "secret")
        assert logins == []
    finally:
        await server.close()


async def test_a_self_hosted_network_controller_can_sign_in(certificates):
    """It answers /api/system with an empty 404, and says who it is on /status."""
    logins: list = []

    async def status(_):
        return web.json_response({"meta": {"uuid": "0a1b2c3d-0000-4000-8000-000000000001"}})

    async def nothing(_):
        return web.Response(status=404)

    async def login(request):
        logins.append(await request.json())
        return web.json_response({})

    app = web.Application()
    app.router.add_get("/api/system", nothing)
    app.router.add_get("/status", status)
    app.router.add_post("/api/login", login)
    server = TestServer(app, scheme="https")
    await server.start_server(ssl=certificates[0])
    try:
        found = await console.look_at(f"127.0.0.1:{server.port}")
        assert found.identity.startswith("controller:")
        assert await console.sign_in(found, "bot", "secret") == ["network"]
        assert logins == [{"username": "bot", "password": "secret"}]
    finally:
        await server.close()


def test_ctrl_c_at_a_question_stops_at_once(tmp_path):
    """The real command on a real terminal, with settings that a later answer could change."""
    login = {"UNIFI_NETWORK_HOST": "192.0.2.1", "UNIFI_NETWORK_USERNAME": "bot", "UNIFI_NETWORK_PASSWORD": "x"}
    network = {"changes": False, "doors": False, "login": login, "consoles": {}}
    home.write_private(tmp_path / "home.json", {"id": "1", "relay": LINKED, "products": {"network": network}})
    before = (tmp_path / "home.json").read_bytes()
    code = f"""
import functools, pathlib, sys
from unifi_mcp_home import settings, setup, __main__ as cli
settings.CONFIG_DIR = pathlib.Path({str(tmp_path)!r})
cli.Setup = functools.partial(setup.Setup, config_dir=settings.CONFIG_DIR)
sys.exit(cli.main(["setup"]))
"""
    pid, terminal = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", code])
    seen = b""
    while b"Link it again?" not in seen:
        seen += os.read(terminal, 1024)
    os.write(terminal, b"\x03")
    time.sleep(0.5)
    try:
        os.write(terminal, b"n\nn\ny\n")  # the answers someone might type before they notice
        while chunk := os.read(terminal, 1024):
            seen += chunk
    except OSError:
        pass  # The terminal closes when the command ends.
    _, result = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(result) == 1
    assert b"Stopped." in seen and b"What may bots do" not in seen
    assert (tmp_path / "home.json").read_bytes() == before


async def test_an_identity_that_could_change_the_screen_or_the_settings_is_refused(certificates):
    async def status(_):
        return web.json_response({"meta": {"uuid": "abc\nUNIFI_READ_ONLY=false"}})

    app = web.Application()
    app.router.add_get("/status", status)
    server = TestServer(app, scheme="https")
    await server.start_server(ssl=certificates[0])
    try:
        with pytest.raises(ConsoleProblem):
            await console.look_at(f"127.0.0.1:{server.port}")
    finally:
        await server.close()


@pytest.fixture
async def key_servers(certificates):
    """A console, and beside it the port of its own where Access takes keys, with another certificate."""
    seen: list = []

    async def answer(request):
        given = request.headers.get("X-API-Key") or request.headers.get("Authorization")
        seen.append((request.path, given))
        if given in ("good", "Bearer good") or (given == "Bearer doors" and request.path.endswith("/doors")):
            return web.json_response({"code": "SUCCESS", "data": [], "applicationVersion": "1"})
        if given == "page":
            return web.Response(text="<html>", content_type="text/html")
        if given == "Bearer odd":
            return web.json_response({"code": "CODE_NOT_ALLOWED"})
        return web.json_response({"code": "CODE_UNAUTHORIZED"}, status=int(given[-3:]) if given[-3:].isdigit() else 401)

    main, beside = _console_app([]), web.Application()
    for path in ("/proxy/network/integration/v1/info", "/proxy/protect/integration/v1/meta/info"):
        main.router.add_get(path, answer)
    beside.router.add_get("/api/v1/developer/{what}", answer)
    servers = [TestServer(app, scheme="https") for app in (main, beside)]
    for server, certificate in zip(servers, certificates, strict=True):
        await server.start_server(ssl=certificate)
    found = await console.look_at(f"127.0.0.1:{servers[0].port}")
    yield dataclasses.replace(found, access_port=servers[1].port), seen, servers
    for server in servers:
        await server.close()


async def test_a_key_is_tried_where_its_app_takes_it(key_servers):
    found, seen, _ = key_servers
    assert await console.check_key(found, "network", "good", found.fingerprint) == ""
    assert await console.check_key(found, "protect", "good", found.fingerprint) == ""
    with pytest.raises(PortNotTrusted) as port:
        await console.check_key(found, "access", "good", found.fingerprint)
    certificate = port.value.certificate
    assert len(certificate) == 64 and certificate != found.fingerprint
    assert len(seen) == 2, "the key waits until someone agrees to that certificate"
    assert await console.check_key(found, "access", "good", certificate) == certificate
    assert seen == [
        ("/proxy/network/integration/v1/info", "good"),
        ("/proxy/protect/integration/v1/meta/info", "good"),
        *[(f"/api/v1/developer/{what}", "Bearer good") for what in ("doors", "devices", "visitors")],
    ]
    seen.clear()
    with pytest.raises(PortNotTrusted):
        await console.check_key(found, "access", "good", "0" * 64)
    assert seen == [], "a key never goes to a certificate other than the one it was saved with"


@pytest.mark.parametrize(
    ("application", "key", "words"),
    [
        ("network", "bad", "made in Network on this console"),
        ("protect", "bad-403", "made in Protect"),
        ("network", "old-404", "does not take API keys right now"),
        ("network", "busy-429", "Wait a minute"),
        ("network", "ill-500", "does not understand .500."),
        ("network", "page", "does not understand .200."),
        ("access", "doors", "did not let that key view devices"),
        ("access", "bad", "must be made in Access"),
        ("access", "odd", "does not understand .200."),
    ],
)
async def test_a_refused_key_says_why(key_servers, application, key, words):
    found, _, servers = key_servers
    port = await console._certificate("127.0.0.1", servers[1].port)
    with pytest.raises(ConsoleProblem, match=words) as problem:
        await console.check_key(found, application, key, port)
    assert key not in str(problem.value).split()
    # Only a clear no is one: anything else can pass, and a saved key must survive it.
    assert isinstance(problem.value, KeyRefused) is ("bad" in key or key == "doors")


async def test_a_key_is_only_sent_to_the_console_that_was_confirmed(key_servers, certificates):
    found, seen, servers = key_servers
    other = dataclasses.replace(found, identity="mac:02:00:00:00:00:99")
    changed = dataclasses.replace(found, fingerprint="0" * 64)
    for application in ("network", "access"):
        with pytest.raises(ConsoleProblem, match="Another console answers"):
            await console.check_key(other, application, "good", found.fingerprint)
        with pytest.raises(ConsoleProblem, match="not the one this container knows"):
            await console.check_key(changed, application, "good", found.fingerprint)
    await servers[1].close()
    with pytest.raises(ConsoleProblem, match="where Access takes its keys"):
        await console.check_key(found, "access", "good", found.fingerprint)
    assert seen == []


REFUSED = [
    (403, SignInRefused, "did not accept"),
    (429, SignInPaused, "15 minutes"),
    (499, SignInRefused, "second step"),
]


@pytest.mark.parametrize(("status", "kind", "words"), REFUSED)
async def test_a_refused_login_says_why(certificates, status, kind, words):
    server = TestServer(_console_app([], status), scheme="https")
    await server.start_server(ssl=certificates[0])
    try:
        found = await console.look_at(f"127.0.0.1:{server.port}")
        with pytest.raises(kind, match=words) as problem:
            await console.sign_in(found, "bot", "SENTINEL")
        assert "SENTINEL" not in str(problem.value)
    finally:
        await server.close()


async def test_something_else_at_the_address_is_not_a_console(certificates):
    server = TestServer(web.Application(), scheme="https")
    await server.start_server(ssl=certificates[0])
    port = server.port
    try:
        with pytest.raises(ConsoleProblem, match="does not look like a UniFi console"):
            await console.look_at(f"127.0.0.1:{port}")
    finally:
        await server.close()
    with pytest.raises(ConsoleProblem, match="Nothing answered"):
        await console.look_at(f"127.0.0.1:{port}")


@pytest.mark.parametrize(
    ("text", "address"),
    [
        ("192.168.1.1", ("192.168.1.1", 443)),
        (" https://unifi.home:8443/network/default ", ("unifi.home", 8443)),
        ("https://[fd00::1]:8443/", ("fd00::1", 8443)),
        ("[fd00::1]", ("fd00::1", 443)),
        ("fd00::1", ("fd00::1", 443)),
    ],
)
def test_an_address_can_be_typed_or_pasted(text, address):
    assert console.parse_address(text) == address


@pytest.mark.parametrize("text", ["", "ftp://x", "http://x", "me@host", "host:port", "host:0", "https://"])
def test_an_address_that_cannot_be_used_is_explained(text):
    with pytest.raises(ConsoleProblem):
        console.parse_address(text)
