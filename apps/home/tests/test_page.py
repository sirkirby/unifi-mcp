"""The control page: who gets in, what they can change, and what never comes out."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import os
import random
import re
import ssl
import sys
import time
import types

import aiohttp
import pytest
from aiohttp.test_utils import TestServer
from test_supervisor import Config, Running, _free_port, products_on_free_ports
from unifi_core import sign_ins
from unifi_core.policy_gate import PolicyGateChecker
from unifi_core.vault import Item, ItemField, Secret, VaultRefusedError
from unifi_mcp_home import answers, connections, linking, login_state, logins
from unifi_mcp_home import settings as home
from unifi_mcp_home.console import (
    Console,
    ConsoleFull,
    ConsoleProblem,
    KeyRefused,
    PortNotTrusted,
    SignInPaused,
    SignInRefused,
)
from unifi_mcp_home.page import access, asks, devices, operations
from unifi_mcp_home.page import server as pageserver
from unifi_mcp_home.page.asks import Ask, Asks, AtHome
from unifi_mcp_home.page.door import Door, Refused, Wait
from unifi_mcp_home.page.operations import BadRequest, Later, Operations, Outdated, Problem
from unifi_mcp_home.page.server import make_app
from unifi_mcp_home.page.sessions import NotSignedIn, Session, Sessions
from unifi_mcp_home.page.terminal import PageQuestions
from unifi_mcp_home.relay_link import CodeRefused, LinkProblem, NotReached
from unifi_mcp_home.supervisor import server_environment
from unifi_mcp_home.terminal import Terminal
from unifi_mcp_shared.effect_limit import effect_limit

PASSWORD = "SENTINEL the page's own"
REAL_COST = access.SCRYPT
GATEWAY = Console("192.0.2.1", 443, "a" * 64, "mac:02:00:00:00:00:0a", "Main House", "UDMPROSE")
RECORDER = Console("192.0.2.2", 443, "b" * 64, "mac:02:00:00:00:00:0b", "Recorder", "UNVR")
CABIN = Console("192.0.2.3", 443, "c" * 64, "mac:02:00:00:00:00:0c", "Cabin", "UCG")
ANSWER_AT = {console.host: console for console in (GATEWAY, RECORDER, CABIN)}
RUNS = {
    GATEWAY.identity: ["network", "innerspace"],
    RECORDER.identity: ["protect", "access"],
    CABIN.identity: ["network", "protect"],
}


@pytest.fixture(autouse=True)
def quick_passwords(monkeypatch):
    """The real cost is tested once. Everything else only needs the hash to be a hash."""
    monkeypatch.setattr(access, "SCRYPT", {"n": 2, "r": 1, "p": 1})


@pytest.fixture
def folder(tmp_path):
    """A home with a gateway and a recorder, a key for each kind, and the page turned on."""
    saved = {}
    for console in (GATEWAY, RECORDER):
        answers.put_console(saved, console, "bot", f"SENTINEL-{console.name}", RUNS[console.identity])
    saved["network"].places[0].key = "SENTINEL-network-key"
    saved["access"].places[0].key, saved["access"].places[0].key_certificate = "SENTINEL-access-key", "d" * 64
    saved["protect"].limit = "disrupt"
    relay = {"url": "https://relay.example", "token": "SENTINEL-relay", "location_name": "Home"}
    home.write_private(tmp_path / "home.json", {"id": "first", "relay": relay, **answers.write(saved)})
    _opened_at(tmp_path, "192.0.2.50:8443", PASSWORD)
    return tmp_path


def _opened_at(folder, address, password) -> None:
    """A page someone opens at *address*, with its password chosen."""
    home.write_private(folder / "page.json", {**access._certificate(address), **access._password(password)})


def _operations(folder, **parts) -> Operations:
    async def look_at(address):
        return ANSWER_AT[address]

    async def sign_in(console, _username, password):
        if password == "wrong":
            raise SignInRefused("The console did not accept that username and password.")
        return RUNS[console.identity]

    async def check_key(_console, application, _key, trusted):
        return trusted if application == "access" else ""

    async def link(relay, code, token):
        if code.endswith("AAAA"):
            raise CodeRefused("The relay did not accept that code.")
        return {"url": relay, "token": token, "location_name": "Home"}

    parts = {"look_at": look_at, "sign_in": sign_in, "check_key": check_key, "link": link, **parts}
    return Operations(folder, **parts)


def _someone() -> Session:
    return Session("", 0, 0)


def _move_to_vault(folder) -> dict:
    """The same home with every password and key in a vault. What is saved then."""
    data = home.read_json(folder / "home.json")
    for name, options in data["products"].items():
        for handle, login in (("", options["login"]), *options["consoles"].items()):
            for key in [key for key in login if key.endswith(("_PASSWORD", "_API_KEY"))]:
                login[f"{key}_REF"] = f"op://SENTINEL/{name}{handle}/{key}"
                del login[key]
    data["vaults"] = {"op": {"token": "ops_SENTINEL"}}
    home.parse(data)
    home.write_private(folder / "home.json", data)
    return data


def _products(folder) -> dict:
    return home.read_json(folder / "home.json")["products"]


# -- what can be changed ------------------------------------------------------


async def test_it_shows_everything_but_the_secrets(folder):
    shown = await _operations(folder).call(_someone(), "settings", {})
    assert "SENTINEL" not in json.dumps(shown)
    apps = {app["name"]: app for app in shown["apps"]}
    assert {name: app["limit"] for name, app in apps.items()} == {
        "network": "look",
        "protect": "disrupt",
        "access": "look",
        "drive": None,
        "innerspace": "look",
    }
    assert apps["access"]["levels"] == ["look", "disrupt"] and apps["network"]["levels"] == list(home.LEVELS)
    gateway, recorder = shown["consoles"]
    assert (gateway["name"], gateway["address"], gateway["username"]) == ("main-house", "192.0.2.1", "bot")
    assert [(app["name"], app["key"] and app["key"]["saved"]) for app in recorder["apps"]] == [
        ("protect", False),
        ("access", True),
    ]


async def test_a_level_is_saved_and_the_rest_stays(folder):
    before = home.read_json(folder / "home.json")
    work = _operations(folder)
    done = await work.call(
        _someone(), "set_limits", {"base": "first", "apps": {"access": {"limit": "disrupt", "doors": True}}}
    )
    after = home.read_json(folder / "home.json")
    assert after["id"] == done["base"] != "first" and done["removed"] == []
    assert after["relay"] == before["relay"]
    access_now = after["products"].pop("access")
    assert (access_now["limit"], access_now["doors"], access_now["changes"]) == ("disrupt", True, True)
    del before["products"]["access"]
    assert after["products"] == before["products"]


async def test_saving_what_is_already_so_restarts_nothing(folder):
    file = (folder / "home.json").read_bytes()
    given = {"base": "first", "apps": {"network": {"limit": "look", "doors": False}}}
    assert (await _operations(folder).call(_someone(), "set_limits", given))["base"] == "first"
    assert (folder / "home.json").read_bytes() == file


@pytest.mark.parametrize(
    "apps",
    [
        {"access": {"limit": "change", "doors": False}},
        {"access": {"limit": "look", "doors": True}},
        {"network": {"limit": "disrupt", "doors": True}},
        {"network": {"limit": "everything", "doors": False}},
        {"network": {"limit": "look"}},
        {"network": {"limit": "look", "doors": 0}},
        {"network": "look"},
        {"talk": {"limit": "look", "doors": False}},
    ],
)
async def test_what_an_app_cannot_be_set_to_is_refused(folder, apps):
    with pytest.raises(BadRequest):
        await _operations(folder).call(_someone(), "set_limits", {"base": "first", "apps": apps})
    assert home.load(folder).id == "first"


async def test_an_app_can_be_turned_off_and_on_without_its_key(folder):
    work, someone = _operations(folder), _someone()
    off = await work.call(
        someone, "set_limits", {"base": "first", "apps": {"access": {"limit": "off", "doors": False}}}
    )
    assert "access" not in _products(folder), "no server runs for it"
    assert [item.product.name for item in home.load(folder).products] == ["network", "innerspace", "protect"]
    shown = await work.call(someone, "settings", {})
    assert next(app for app in shown["apps"] if app["name"] == "access")["limit"] == "off"
    await work.call(someone, "set_limits", {"base": off["base"], "apps": {"access": {"limit": "look", "doors": False}}})
    assert _products(folder)["access"]["login"]["UNIFI_ACCESS_API_KEY"] == "SENTINEL-access-key"


async def test_bots_keep_at_least_one_app(folder):
    everything = {name: {"limit": "off", "doors": False} for name in ("network", "innerspace", "protect", "access")}
    with pytest.raises(Problem, match="at least one app"):
        await _operations(folder).call(_someone(), "set_limits", {"base": "first", "apps": everything})
    assert home.load(folder).id == "first"


async def test_a_change_made_from_old_settings_is_not_saved(folder):
    work = _operations(folder)
    await work.call(
        _someone(), "set_limits", {"base": "first", "apps": {"network": {"limit": "change", "doors": False}}}
    )
    now = (folder / "home.json").read_bytes()
    for name, more in {
        "set_limits": {"apps": {"protect": {"limit": "look", "doors": False}}},
        "remove_console": {"console": GATEWAY.identity},
        "remove_key": {"console": GATEWAY.identity, "app": "network"},
        "save_key": {"console": GATEWAY.identity, "app": "network", "key": "new", "trust": ""},
        "look_at_console": {"address": "192.0.2.3"},
    }.items():
        with pytest.raises(Outdated):
            await work.call(_someone(), name, {"base": "first", **more})
    assert (folder / "home.json").read_bytes() == now


async def test_a_new_console_joins_the_apps_that_were_chosen(folder):
    work, someone = _operations(folder), _someone()
    found = await work.call(someone, "look_at_console", {"base": "first", "address": "192.0.2.3"})
    assert (found["label"], found["known_as"], found["new_certificate"]) == ("Cabin", None, False)
    login = {"base": "first", "draft": found["draft"], "username": "bot", "password": "SENTINEL-cabin"}
    signed = await work.call(someone, "sign_in_to_console", login)
    assert [(app["name"], app["use"]) for app in signed["apps"]] == [("network", True), ("protect", True)]
    # What is allowed in an app holds here at once, so the page has to say so before it is saved.
    assert [(app["limit"], app["doors"], app["new_here"]) for app in signed["apps"]] == [
        ("look", False, True),
        ("disrupt", False, True),
    ]
    assert all(app["changes"] and app["disrupts"] for app in signed["apps"])
    done = await work.call(someone, "save_console", {"base": "first", "draft": found["draft"], "apps": ["protect"]})
    products = _products(folder)
    assert products["protect"]["consoles"]["cabin"]["UNIFI_PASSWORD"] == "SENTINEL-cabin"
    assert products["protect"]["limit"] == "disrupt" and "cabin" not in products["network"]["consoles"]
    assert done["removed"] == [] and someone.draft is None
    home.check_products(products)


async def _sign_in_again(folder, console: Console, apps: list[str]) -> dict:
    async def look_at(_address):
        return console

    work, someone = _operations(folder, look_at=look_at), _someone()
    found = await work.call(someone, "look_at_console", {"base": "first", "address": console.host})
    login = {"base": "first", "draft": found["draft"], "username": "new", "password": "SENTINEL-new"}
    signed = await work.call(someone, "sign_in_to_console", login)
    saved = await work.call(someone, "save_console", {"base": "first", "draft": found["draft"], "apps": apps})
    return {**found, **signed, **saved}


async def test_a_new_password_keeps_the_keys_and_the_name(folder):
    done = await _sign_in_again(folder, RECORDER, ["protect", "access"])
    assert (done["known_as"], done["removed"]) == ("recorder", [])
    products = _products(folder)
    for name in ("protect", "access"):
        assert products[name]["login"][f"UNIFI_{name.upper()}_PASSWORD"] == "SENTINEL-new"
    assert products["access"]["login"]["UNIFI_ACCESS_API_KEY"] == "SENTINEL-access-key"
    assert products["access"]["login"]["UNIFI_ACCESS_API_SSL_FINGERPRINT"] == "d" * 64


async def test_a_home_with_a_vault_shows_the_same_and_no_address(folder):
    before = await _operations(folder).call(_someone(), "settings", {})
    _move_to_vault(folder)
    shown = await _operations(folder).call(_someone(), "settings", {})
    assert "SENTINEL" not in json.dumps(shown)
    assert (before["choose_from"], shown["choose_from"]) == ({"op": False}, {"op": True})
    for console, was in zip(shown["consoles"], before["consoles"], strict=True):
        assert (was.pop("vault"), console.pop("vault")) == ("", "op")
        for app, was_app in zip(console["apps"], was["apps"], strict=True):
            if app["key"]:
                assert (was_app["key"].pop("vault"), app["key"].pop("vault")) == (
                    "",
                    "op" if app["key"]["saved"] else "",
                )
    assert shown["consoles"] == before["consoles"] and shown["apps"] == before["apps"]


async def test_changing_something_else_leaves_the_vault_as_it_was(folder):
    before = _move_to_vault(folder)
    await _set(folder, "network", "change")
    after = home.read_json(folder / "home.json")
    assert after["vaults"] == before["vaults"]
    assert {name: (app["login"], app["consoles"]) for name, app in after["products"].items()} == {
        name: (app["login"], app["consoles"]) for name, app in before["products"].items()
    }


async def test_linking_again_keeps_the_vault(folder):
    before = _move_to_vault(folder)
    await _operations(folder).call(_someone(), "link_relay", {"base": "first", "code": CODES[1]})
    after = home.read_json(folder / "home.json")
    assert after["relay"] != before["relay"]
    assert (after["vaults"], after["products"]) == (before["vaults"], before["products"])


async def test_a_password_that_is_typed_takes_the_place_of_one_in_the_vault(folder):
    before = _move_to_vault(folder)["products"]
    done = await _sign_in_again(folder, RECORDER, ["protect", "access"])
    products = _products(folder)
    for name in ("protect", "access"):
        login = products[name]["login"]
        assert login[f"UNIFI_{name.upper()}_PASSWORD"] == "SENTINEL-new"
        assert f"UNIFI_{name.upper()}_PASSWORD_REF" not in login
    key = "UNIFI_ACCESS_API_KEY_REF"
    assert done["removed"] == [] and products["access"]["login"][key] == before["access"]["login"][key]
    assert products["network"]["login"] == before["network"]["login"]


async def test_the_address_of_a_key_never_follows_a_console_that_is_reached_another_way(folder):
    _move_to_vault(folder)
    done = await _sign_in_again(folder, dataclasses.replace(RECORDER, fingerprint="e" * 64), ["protect", "access"])
    assert done["removed"] == ["The Access API key on recorder"]
    assert not [key for key in _products(folder)["access"]["login"] if "API" in key]


async def test_a_key_in_the_vault_can_be_replaced_and_removed(folder):
    _move_to_vault(folder)
    where = {"console": GATEWAY.identity, "app": "network"}
    given = {"base": "first", **where, "key": "SENTINEL-second", "trust": ""}
    saved = await _operations(folder).call(_someone(), "save_key", given)
    login = _products(folder)["network"]["login"]
    assert login["UNIFI_NETWORK_API_KEY"] == "SENTINEL-second" and "UNIFI_NETWORK_API_KEY_REF" not in login

    _move_to_vault(folder)
    done = await _operations(folder).call(_someone(), "remove_key", {"base": saved["base"], **where})
    assert done["removed"] == ["The Network API key on main-house"]
    assert not [key for key in _products(folder)["network"]["login"] if "API" in key]


# -- giving a password or key that is in a vault ------------------------------


ITEM, SECRET_KEY = "op://SENTINEL/console", "SENTINEL-key-0123"
USERNAME_AT, PASSWORD_AT, KEY_AT = (f"{ITEM}/{name}" for name in ("username", "password", "key"))


class Opened:
    """A vault that holds a password and a key, for whoever has the right token."""

    scheme = "op"

    def __init__(self) -> None:
        self.holds = {"op://SENTINEL/console/password": "SENTINEL-kept", "op://SENTINEL/console/key": SECRET_KEY}
        self.tokens, self.made, self.reads, self.fails = {"ops_SENTINEL"}, [], 0, None
        # The address by ID of what has a name too.
        self.ids: dict[str, str] = {}
        self.holds[USERNAME_AT] = "bot"
        login = [
            ("username", USERNAME_AT, "username"),
            ("password", PASSWORD_AT, "password"),
            ("Türen", KEY_AT, "secret"),
        ]
        self.lists = [(ITEM, "Recorder login", "Consoles", True, login)]

    def __call__(self, token):
        self.made.append(token)

        async def read(references):
            self.reads += 1
            if self.fails:
                raise self.fails
            if token not in self.tokens:
                raise VaultRefusedError("The token is not accepted.")
            found = {}
            for reference in references:
                address = self.ids.get(reference, reference)
                if address not in self.holds:
                    raise VaultRefusedError("There is no such item.", reference=reference)
                found[reference] = Secret(self.holds[address], address)
            return found

        async def items():
            await read([])
            return [Item(id, name, vault, is_login) for id, name, vault, is_login, _fields in self.lists]

        async def fields(item_id):
            await read([])
            held = next(entry[-1] for entry in self.lists if entry[0] == item_id)
            return [ItemField(name, at, self.holds[at], kind) for name, at, kind in held if at in self.holds]

        return types.SimpleNamespace(scheme="op", read=read, items=items, fields=fields)


@pytest.fixture
def opened(monkeypatch):
    vault = Opened()
    monkeypatch.setattr(home, "VAULTS", {"op": vault})
    return vault


async def _from_vault(work, someone, token="ops_SENTINEL", console=RECORDER, base="first") -> dict:
    found = await work.call(someone, "look_at_console", {"base": base, "address": console.host})
    given = {"base": base, "draft": found["draft"], "vault": "op", "item": ITEM, "token": token}
    await work.call(someone, "sign_in_with_item", given)
    apps = {"base": base, "draft": found["draft"], "apps": RUNS[console.identity]}
    return await work.call(someone, "save_console", apps)


async def test_a_console_is_signed_in_to_with_a_password_from_a_vault(folder, opened):
    tried = []

    async def sign_in(console, username, password):
        tried.append((console.name, username, password))
        return RUNS[console.identity]

    work, someone = _operations(folder, sign_in=sign_in), _someone()
    done = await _from_vault(work, someone)
    assert tried == [("Recorder", "bot", "SENTINEL-kept")]
    login = _products(folder)["protect"]["login"]
    assert login["UNIFI_PROTECT_PASSWORD_REF"] == PASSWORD_AT and "UNIFI_PROTECT_PASSWORD" not in login
    assert "SENTINEL-kept" not in (folder / "home.json").read_text(), "what was read is never saved"
    assert home.read_json(folder / "home.json")["vaults"] == {"op": {"token": "ops_SENTINEL"}}
    # From then on the home knows the token, so nobody has to give it again, and one sign-in serves every read.
    done = await _from_vault(work, someone, token="", console=CABIN, base=done["base"])
    with pytest.raises(BadRequest, match="signed in to that vault already"):
        await _from_vault(work, someone, console=CABIN, base=done["base"])
    assert opened.made == ["ops_SENTINEL"]


@pytest.mark.parametrize(
    ("lacks", "token", "words"),
    [
        ("", "", "token is needed too"),
        ("", "ops_wrong", "not accepted"),
        (USERNAME_AT, "ops_SENTINEL", "That item has no username. Add it there, or choose another item"),
        (PASSWORD_AT, "ops_SENTINEL", "That item has no password"),
    ],
)
async def test_what_cannot_be_read_from_a_vault_is_never_sent_to_a_console(folder, opened, lacks, token, words):
    async def sign_in(*_):
        raise AssertionError("a try would count towards locking the account")

    opened.holds.pop(lacks, None)
    before = (folder / "home.json").read_bytes()
    with pytest.raises(Problem, match=words) as problem:
        await _from_vault(_operations(folder, sign_in=sign_in), _someone(), token)
    assert "SENTINEL" not in str(problem.value) and (folder / "home.json").read_bytes() == before


async def test_a_vault_is_shown_by_name_and_nothing_in_it(folder, opened):
    work, given = _operations(folder), {"base": "first", "vault": "op", "token": "ops_SENTINEL"}
    assert (await work.call(_someone(), "vault_items", given))["items"] == [
        {"id": ITEM, "name": "Recorder login", "login": True}
    ]
    opened.lists.append(("op://SENTINEL/other", "a key", "Second", False, []))
    names = [item["name"] for item in (await work.call(_someone(), "vault_items", given))["items"]]
    assert names == ["a key (Second)", "Recorder login (Consoles)"]
    # A key can have any name, and can be the password of an item of its own.
    fields = (await work.call(_someone(), "keys_in_item", {**given, "item": ITEM}))["keys"]
    assert fields == [{"address": KEY_AT, "name": "Türen", "for": ""}], "the password is too short for a key"
    opened.holds[PASSWORD_AT] = "SENTINEL-long-enough"
    fields = (await work.call(_someone(), "keys_in_item", {**given, "item": ITEM}))["keys"]
    assert [field["name"] for field in fields] == ["password", "Türen"] and "long-enough" not in json.dumps(fields)
    opened.holds[PASSWORD_AT] = "https://recorder.example"
    fields = (await work.call(_someone(), "keys_in_item", {**given, "item": ITEM}))["keys"]
    assert [field["name"] for field in fields] == ["Türen"], "a web address is no key"
    opened.lists = []
    with pytest.raises(Problem, match="sees no items"):
        await work.call(_someone(), "vault_items", given)
    assert "vaults" not in home.read_json(folder / "home.json")


@pytest.mark.parametrize(
    ("name", "app"),
    [("Protect key", "protect"), ("network-api-key", "network"), ("Access and Protect", ""), ("credential", "")],
)
async def test_a_field_that_names_an_app_is_suggested_for_it(folder, opened, name, app):
    opened.lists[0][-1][2] = (name, KEY_AT, "secret")
    given = {"base": "first", "vault": "op", "token": "ops_SENTINEL", "item": ITEM}
    assert (await _operations(folder).call(_someone(), "keys_in_item", given))["keys"][0]["for"] == app


async def _signed_in_with_item(work, someone) -> tuple[dict, dict]:
    found = await work.call(someone, "look_at_console", {"base": "first", "address": RECORDER.host})
    where = {"base": "first", "draft": found["draft"]}
    answer = await work.call(
        someone, "sign_in_with_item", {**where, "vault": "op", "item": ITEM, "token": "ops_SENTINEL"}
    )
    return where, answer


async def test_a_console_and_its_keys_are_saved_together(folder, opened):
    sent = []

    async def check_key(_console, application, key, trusted):
        if application == "access" and trusted != "e" * 64:
            raise PortNotTrusted("e" * 64)
        sent.append((application, key))
        return trusted if application == "access" else ""

    opened.holds["op://SENTINEL/other/password"] = "SENTINEL-other-key"
    work, someone = _operations(folder, check_key=check_key), _someone()
    where, answer = await _signed_in_with_item(work, someone)
    assert answer["keys"] == [{"address": KEY_AT, "name": "Türen", "for": ""}]
    assert {app["name"] for app in answer["apps"] if app["adds"]} == {"protect", "access"}
    before = (folder / "home.json").read_bytes()
    given = {
        **where,
        "apps": ["protect", "access"],
        "keys": {"access": KEY_AT, "protect": "op://SENTINEL/other/password"},
    }
    port = await work.call(someone, "save_console_and_keys", {**given, "trust": ""})
    assert port["trust"] == "e" * 64 and ("access", SECRET_KEY) not in sent
    assert (folder / "home.json").read_bytes() == before
    await work.call(someone, "save_console_and_keys", {**given, "trust": "e" * 64})
    protect, access = (_products(folder)[name]["login"] for name in ("protect", "access"))
    assert protect["UNIFI_PROTECT_API_KEY_REF"] == "op://SENTINEL/other/password"
    assert access["UNIFI_ACCESS_API_KEY_REF"] == KEY_AT and "UNIFI_ACCESS_API_KEY" not in access
    assert access["UNIFI_ACCESS_API_SSL_FINGERPRINT"] == "e" * 64
    assert access["UNIFI_ACCESS_USERNAME"] == "bot" and access["UNIFI_ACCESS_PASSWORD_REF"] == PASSWORD_AT
    assert SECRET_KEY not in (folder / "home.json").read_text()


async def test_nothing_is_saved_when_one_of_the_keys_does_not_work(folder, opened):
    async def check_key(*_):
        raise ConsoleProblem("The console did not accept that key.")

    work, someone = _operations(folder, check_key=check_key), _someone()
    where, _answer = await _signed_in_with_item(work, someone)
    before = (folder / "home.json").read_bytes()
    given = {**where, "apps": ["protect"], "trust": ""}
    with pytest.raises(Problem, match="^The Protect API key: The console did not accept"):
        await work.call(someone, "save_console_and_keys", {**given, "keys": {"protect": KEY_AT}})
    opened.holds[KEY_AT] = "SENTINEL with spaces"
    with pytest.raises(Problem, match="does not look like an API key") as problem:
        await work.call(someone, "save_console_and_keys", {**given, "keys": {"protect": KEY_AT}})
    assert "SENTINEL" not in str(problem.value)
    for keys in ({"access": KEY_AT}, {"protect": 1}):
        with pytest.raises(BadRequest):
            await work.call(someone, "save_console_and_keys", {**given, "keys": keys})
    assert (folder / "home.json").read_bytes() == before


async def test_a_token_is_not_saved_when_the_console_refuses_the_login(folder, opened):
    opened.holds[PASSWORD_AT] = "wrong"
    before = (folder / "home.json").read_bytes()
    with pytest.raises(Problem, match="did not accept that username"):
        await _from_vault(_operations(folder), _someone())
    assert (folder / "home.json").read_bytes() == before


async def test_a_password_in_a_vault_that_a_server_could_not_read_is_not_saved(folder, opened):
    before = (folder / "home.json").read_bytes()
    opened.holds[PASSWORD_AT] = "SENTINEL\0"
    with pytest.raises(Problem, match="a character this container cannot use") as problem:
        await _from_vault(_operations(folder), _someone())
    assert "SENTINEL" not in str(problem.value) and (folder / "home.json").read_bytes() == before


async def test_a_key_from_a_vault_is_tried_and_waits_for_its_port_to_be_trusted(folder, opened):
    sent = []

    async def check_key(_console, _application, key, trusted):
        if trusted != "e" * 64:
            raise PortNotTrusted("e" * 64)
        sent.append(key)
        return trusted

    work = _operations(folder, check_key=check_key)
    where = {"base": "first", "console": RECORDER.identity, "app": "access", "address": KEY_AT}
    given = {**where, "token": "ops_SENTINEL", "trust": ""}
    answer = await work.call(_someone(), "save_key_from_vault", given)
    assert answer["trust"] == "e" * 64 and not sent and "vaults" not in home.read_json(folder / "home.json")
    await work.call(_someone(), "save_key_from_vault", {**given, "trust": "e" * 64})
    login = _products(folder)["access"]["login"]
    assert sent == [SECRET_KEY] and login["UNIFI_ACCESS_API_KEY_REF"] == KEY_AT
    assert "UNIFI_ACCESS_API_KEY" not in login and login["UNIFI_ACCESS_API_SSL_FINGERPRINT"] == "e" * 64


async def test_a_token_goes_when_nothing_uses_it_any_more(folder, opened):
    work, someone = _operations(folder), _someone()
    base = (await _from_vault(work, someone))["base"]
    # Turned off is still in use: it can be turned on again.
    off = {name: {"limit": "off", "doors": False} for name in ("protect", "access")}
    base = (await work.call(someone, "set_limits", {"base": base, "apps": off}))["base"]
    assert "vaults" in home.read_json(folder / "home.json")
    await work.call(someone, "remove_console", {"base": base, "console": RECORDER.identity})
    assert "ops_" not in (folder / "home.json").read_text()


async def test_reading_the_vault_again_tries_everything_and_makes_the_servers_start_again(folder, opened):
    tried = []

    async def sign_in(console, _username, password):
        tried.append((console.name, password))
        if password == "wrong":
            raise SignInRefused("The console did not accept that username and password.")
        return RUNS[console.identity]

    async def check_key(_console, application, key, trusted):
        tried.append((application, key))
        return trusted

    work, someone = _operations(folder, sign_in=sign_in, check_key=check_key), _someone()
    base = (await _from_vault(work, someone))["base"]
    given = {"base": base, "console": RECORDER.identity, "app": "access", "address": KEY_AT, "token": "", "trust": ""}
    base = (await work.call(someone, "save_key_from_vault", given))["base"]
    before = home.read_json(folder / "home.json")

    tried.clear()
    opened.reads, opened.holds[PASSWORD_AT] = 0, "SENTINEL-changed"
    after = await work.call(someone, "read_vault_again", {"base": base})
    assert sorted(tried) == [("access", SECRET_KEY), ("recorder", "SENTINEL-changed")], "each login once"
    assert opened.reads == 1
    assert home.read_json(folder / "home.json") == {**before, "id": after["base"]} and after["base"] != base

    for holds, words in (
        ("wrong", "recorder: The console did not accept"),
        (None, "The password of recorder: There is"),
    ):
        opened.holds[PASSWORD_AT] = holds
        if holds is None:
            del opened.holds[PASSWORD_AT]
        with pytest.raises(Problem, match=words):
            await work.call(someone, "read_vault_again", {"base": after["base"]})
        assert home.load(folder).id == after["base"], "the servers go on with what they have"


async def test_reading_the_vault_again_waits_for_a_full_console(folder, opened):
    full = []

    async def sign_in(console, *_):
        if full:
            raise ConsoleFull(40)
        return RUNS[console.identity]

    work, someone = _operations(folder, sign_in=sign_in), _someone()
    base = (await _from_vault(work, someone))["base"]
    full.append(True)
    for name, more in (("read_vault_again", {}), ("replace_vault_token", {"vault": "op", "token": "ops_SENTINEL"})):
        with pytest.raises(Later, match="recorder: .*not about your login") as later:
            await work.call(someone, name, {"base": base, **more})
        assert later.value.seconds > 30


async def test_giving_the_same_address_again_uses_what_is_there_now(folder, opened):
    """The settings stay the same, but the servers have to start again to get it."""
    work, someone = _operations(folder), _someone()
    base = (await _from_vault(work, someone))["base"]
    opened.holds[PASSWORD_AT] = "SENTINEL-changed"
    again = (await _from_vault(work, someone, token="", base=base))["base"]
    given = {"console": RECORDER.identity, "app": "access", "address": KEY_AT, "token": "", "trust": ""}
    first = (await work.call(someone, "save_key_from_vault", {"base": again, **given}))["base"]
    opened.holds[KEY_AT] = "SENTINEL-other"
    second = (await work.call(someone, "save_key_from_vault", {"base": first, **given}))["base"]
    assert len({base, again, first, second}) == 4 and home.load(folder).id == second


async def test_a_new_name_in_the_vault_breaks_nothing(folder, opened):
    """What is saved is the address by ID, also for what was saved by name before."""
    opened.ids = {PASSWORD_AT: "op://v1/i1/password", KEY_AT: "op://v1/i1/key"}
    opened.holds = {"op://v1/i1/password": "SENTINEL-kept", "op://v1/i1/key": SECRET_KEY, "op://v1/i1/username": "bot"}
    work, someone = _operations(folder), _someone()
    login = [(kind, f"op://v1/i1/{kind}", kind) for kind in ("username", "password")]
    opened.lists = [(ITEM, "Recorder login", "Consoles", True, login)]
    base = (await _from_vault(work, someone))["base"]
    given = {"base": base, "console": RECORDER.identity, "app": "access", "address": KEY_AT, "token": "", "trust": ""}
    base = (await work.call(someone, "save_key_from_vault", given))["base"]
    by_id = (folder / "home.json").read_text()
    assert "op://v1/i1/password" in by_id and "op://v1/i1/key" in by_id and "op://SENTINEL" not in by_id

    by_name = by_id.replace("op://v1/i1/", "op://SENTINEL/console/")
    for name, more in (("read_vault_again", {}), ("replace_vault_token", {"vault": "op", "token": "ops_SENTINEL"})):
        (folder / "home.json").write_text(by_name)
        base = (await work.call(someone, name, {"base": base, **more}))["base"]
        assert home.read_json(folder / "home.json") == {**json.loads(by_id), "id": base}
        base = json.loads(by_id)["id"]

    opened.ids = {}  # The names are gone.
    (folder / "home.json").write_text(by_id)
    await work.call(someone, "read_vault_again", {"base": base})


async def test_a_console_that_turns_down_a_password_from_a_vault_is_not_taken_for_a_vault_problem(folder, opened):
    async def sign_in(*_):
        raise SignInRefused("The console did not accept that username and password.")

    work, someone = _operations(folder, sign_in=sign_in), _someone()
    for words in ("did not accept", "did not accept", "did not accept.* in 15 minutes", "none is sent"):
        if words != "none is sent":  # The dialog stays open for the last one.
            await work.call(someone, "look_at_console", {"base": "first", "address": RECORDER.host})
        with pytest.raises(Problem, match=words) as problem:
            given = {"base": "first", "draft": someone.draft.id, "vault": "op", "item": ITEM}
            await work.call(someone, "sign_in_with_item", {**given, "token": "ops_SENTINEL"})
        assert str(problem.value).startswith("The login was read from your vault. ")


async def test_what_an_app_that_is_turned_off_has_in_a_vault_is_checked_too(folder, opened):
    work, someone = _operations(folder), _someone()
    base = (await _from_vault(work, someone))["base"]
    off = {name: {"limit": "off", "doors": False} for name in ("protect", "access")}
    base = (await work.call(someone, "set_limits", {"base": base, "apps": off}))["base"]
    opened.holds[PASSWORD_AT] = "SENTINEL\0"
    for name, more in (("read_vault_again", {}), ("replace_vault_token", {"vault": "op", "token": "ops_SENTINEL"})):
        with pytest.raises(Problem, match="The password of recorder is too long, or has a character"):
            await work.call(someone, name, {"base": base, **more})
    assert home.load(folder).id == base


async def test_a_new_token_is_saved_once_it_reads_everything(folder, opened):
    work, someone = _operations(folder), _someone()
    base = (await _from_vault(work, someone))["base"]
    given = {"base": base, "vault": "op", "token": "ops_new"}
    with pytest.raises(Problem, match="not accepted"):
        await work.call(someone, "replace_vault_token", given)
    assert home.load(folder).vaults == {"op": "ops_SENTINEL"}
    opened.tokens = {"ops_new"}
    await work.call(someone, "replace_vault_token", given)
    assert home.load(folder).vaults == {"op": "ops_new"}


async def test_there_is_nothing_to_read_again_without_a_vault(folder, opened):
    with pytest.raises(BadRequest):
        await _operations(folder).call(_someone(), "read_vault_again", {"base": "first"})
    with pytest.raises(BadRequest):
        given = {"base": "first", "vault": "op", "token": "ops_new"}
        await _operations(folder).call(_someone(), "replace_vault_token", given)


async def test_an_older_page_still_adds_a_console_and_a_key(folder):
    """The relay can bring a page from before there were vaults. What it sends must go on working."""
    for name, takes in {
        "sign_in_to_console": {"base", "draft", "username", "password"},
        "save_key": {"base", "console", "app", "key", "trust"},
    }.items():
        assert set(getattr(Operations, name).takes) == takes


@pytest.mark.parametrize("change", [{"host": "192.0.2.9"}, {"port": 8443}, {"fingerprint": "e" * 64}])
async def test_a_saved_key_never_follows_a_console_that_is_reached_another_way(folder, change):
    """A console says itself which one it is, so one that lies about it must not be sent a key nobody typed again."""
    done = await _sign_in_again(folder, dataclasses.replace(RECORDER, **change), ["protect", "access"])
    assert next(app for app in done["apps"] if app["name"] == "access")["loses_key"] is True
    assert done["removed"] == ["The Access API key on recorder"]
    assert "SENTINEL-access-key" not in (folder / "home.json").read_text()


async def test_leaving_an_app_out_removes_it_with_its_key(folder):
    done = await _sign_in_again(folder, RECORDER, ["protect"])
    assert done["removed"] == ["Access on recorder and its API key"]
    assert "access" not in _products(folder)


async def test_a_console_can_be_removed_but_not_the_last(folder):
    work = _operations(folder)
    done = await work.call(_someone(), "remove_console", {"base": "first", "console": RECORDER.identity})
    assert list(_products(folder)) == ["network", "innerspace"]
    assert done["removed"] == ["Protect on recorder", "Access on recorder and its API key"]
    with pytest.raises(Problem, match="at least one app"):
        await work.call(_someone(), "remove_console", {"base": done["base"], "console": GATEWAY.identity})


async def test_the_page_stops_before_a_console_locks_you_out(folder):
    tries = []

    async def sign_in(*_):
        tries.append(1)
        raise SignInRefused("The console did not accept that username and password.")

    work = _operations(folder, sign_in=sign_in)
    for someone in (_someone(), _someone()):  # Another browser does not start over.
        found = await work.call(someone, "look_at_console", {"base": "first", "address": "192.0.2.3"})
        for _ in range(2):
            with pytest.raises(Problem):
                await work.call(
                    someone,
                    "sign_in_to_console",
                    {"base": "first", "draft": found["draft"], "username": "bot", "password": "x"},
                )
    assert len(tries) == logins.TRIES
    with pytest.raises(Problem, match="15 minutes"):
        await work.call(_someone(), "look_at_console", {"base": "first", "address": "192.0.2.3"})


async def test_everyone_who_signs_in_shares_one_count(tmp_path):
    """The console does not care which of them asked, or how often this container was started."""
    tries = []

    async def sign_in(*_):
        tries.append(1)
        await asyncio.sleep(0)
        raise SignInRefused("No.")

    several = [logins.Logins(sign_in, tmp_path) for _ in range(4)]
    said = await asyncio.gather(*(one(CABIN, "bot", "x") for one in several * 3), return_exceptions=True)
    assert len(tries) == logins.TRIES and all(isinstance(one, ConsoleProblem) for one in said)
    assert logins.Logins(sign_in, tmp_path).paused(CABIN)


async def test_only_a_refusal_counts(tmp_path):
    answers_given = [ConsoleProblem("It did not answer.")] * 5 + [SignInRefused("No.")] * 2 + [["network"]]

    async def sign_in(*_):
        answer = answers_given.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    guarded = logins.Logins(sign_in, tmp_path)
    for _ in range(7):
        with pytest.raises(ConsoleProblem):
            await guarded(CABIN, "bot", "x")
    assert await guarded(CABIN, "bot", "right") == ["network"]
    assert home.read_json(tmp_path / logins.LOGINS_FILE) == {}, "nothing is left to remember"


async def test_a_sign_in_that_is_stopped_halfway_counts(tmp_path):
    """The console may have counted it, and nobody heard."""
    reached = []

    async def silent(*_):
        reached.append(1)
        await asyncio.sleep(60)

    login = logins.Logins(silent, tmp_path)
    for _ in range(logins.TRIES):
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(login(GATEWAY, "bot", "x"), 0.05)
    with pytest.raises(SignInPaused):
        await login(GATEWAY, "bot", "x")
    assert len(reached) == logins.TRIES and login.paused(GATEWAY)
    assert "did not work" in login.paused(GATEWAY), "the console never said that it refused them"


async def test_no_password_is_sent_when_its_refusal_could_not_be_counted(tmp_path, monkeypatch):
    async def never(*_):
        raise AssertionError("a password was sent")

    login = logins.Logins(never, tmp_path)

    def full(*_):
        raise OSError(28, "No space left on device")

    for name, broken in {"pwrite": full, "open": full}.items():
        with monkeypatch.context() as patch:
            patch.setattr(logins.os, name, broken)
            with pytest.raises(ConsoleProblem, match="none was tried: No space left"):
                await login(GATEWAY, "bot", "x")
    with monkeypatch.context() as patch, pytest.raises(ConsoleProblem, match="none was tried: No space left"):
        patch.setattr(logins.os, "pwrite", lambda *_: 1)  # only a part fits
        await login(GATEWAY, "bot", "x")


async def test_a_login_that_works_does_not_hide_a_refusal_at_the_same_moment(tmp_path):
    tries = []

    async def sign_in(_console, _username, password):
        tries.append(password)
        await asyncio.sleep(0.01)
        if password == "wrong":
            raise SignInRefused("No.")
        return ["network"]

    page, terminal = logins.Logins(sign_in, tmp_path), logins.Logins(sign_in, tmp_path)
    await asyncio.gather(
        page(CABIN, "bot", "right"), *(terminal(CABIN, "bot", "wrong") for _ in range(8)), return_exceptions=True
    )
    in_a_row = "".join("." if one == "wrong" else "|" for one in tries).split("|")
    assert max(map(len, in_a_row)) == logins.TRIES and len(tries) <= 1 + 2 * logins.TRIES - 1


async def test_waiting_in_line_to_sign_in_keeps_nobody_else_waiting(tmp_path):
    """Setup may be signing in, in another process. The page still answers meanwhile."""
    release = asyncio.Event()

    async def slow(*_):
        await release.wait()
        return ["network"]

    first = asyncio.create_task(logins.Logins(slow, tmp_path)(CABIN, "bot", "x"))
    await asyncio.sleep(0)
    second = asyncio.create_task(logins.Logins(slow, tmp_path)(CABIN, "bot", "x"))
    longest = 0.0
    for _ in range(20):
        before = time.monotonic()
        await asyncio.sleep(0.01)
        longest = max(longest, time.monotonic() - before)
    assert longest < 0.5 and not second.done()
    release.set()
    assert await first == await second == ["network"]


async def test_a_login_is_tried_once(folder):
    tries = []

    async def sign_in(*_):
        tries.append(1)
        return RUNS[CABIN.identity]

    work, someone = _operations(folder, sign_in=sign_in), _someone()
    found = await work.call(someone, "look_at_console", {"base": "first", "address": "192.0.2.3"})
    given = {"base": "first", "draft": found["draft"], "username": "bot", "password": "x"}
    await work.call(someone, "sign_in_to_console", given)
    assert len(tries) == 1


async def test_a_full_console_is_no_refusal_and_says_when_to_send_it_again(folder):
    tries = []

    async def sign_in(*_):
        tries.append(1)
        raise ConsoleFull(62)

    work, someone = _operations(folder, sign_in=sign_in), _someone()
    found = await work.call(someone, "look_at_console", {"base": "first", "address": "192.0.2.3"})
    given = {"base": "first", "draft": found["draft"], "username": "bot", "password": "x"}
    for _ in range(logins.TRIES + 1):
        with pytest.raises(Later, match="not about your login") as later:
            await work.call(someone, "sign_in_to_console", given)
        assert 55 < later.value.seconds <= 62
    assert len(tries) == 1, "nothing is sent until the console takes sign-ins again"
    assert not logins.Logins(sign_in, folder).paused(CABIN)


async def test_a_person_may_use_the_turn_the_servers_leave(tmp_path):
    async def sign_in(*_):
        return ["network"]

    login_state.share_turns(tmp_path)
    here = sign_ins._named(CABIN.host, CABIN.port)
    while not sign_ins._sign_ins.wait(here, take=True):
        pass
    assert await logins.Logins(sign_in, tmp_path)(CABIN, "bot", "x") == ["network"]
    with pytest.raises(ConsoleFull):
        await logins.Logins(sign_in, tmp_path)(CABIN, "bot", "x")


async def test_refusals_are_forgotten_after_the_console_would_have(tmp_path):
    now = [0.0]

    async def sign_in(*_):
        raise SignInRefused("No.")

    guarded = logins.Logins(sign_in, tmp_path, now=lambda: now[0])
    for _ in range(logins.TRIES):
        with pytest.raises(ConsoleProblem):
            await guarded(CABIN, "bot", "x")
    assert "in 15 minutes" in guarded.paused(CABIN) and not guarded.paused(GATEWAY)
    now[0] += logins.PAUSE - 61
    assert "in 2 minutes" in guarded.paused(CABIN)
    now[0] += 30
    with pytest.raises(SignInPaused, match="none is sent to it for now.* in 1 minute\\."):
        await guarded(CABIN, "bot", "changed since")
    now[0] += 31
    assert not guarded.paused(CABIN)


async def test_a_key_waits_for_its_port_to_be_trusted(folder):
    sent = []

    async def check_key(_console, _application, key, trusted):
        if trusted != "e" * 64:
            raise PortNotTrusted("e" * 64)
        sent.append(key)
        return trusted

    work = _operations(folder, check_key=check_key)
    given = {"base": "first", "console": RECORDER.identity, "app": "access", "key": "SENTINEL-second", "trust": ""}
    answer = await work.call(_someone(), "save_key", given)
    assert answer == {"trust": "e" * 64, "port": 12445, "first": False} and not sent
    assert home.load(folder).id == "first"
    await work.call(_someone(), "save_key", {**given, "trust": "e" * 64})
    login = _products(folder)["access"]["login"]
    assert (login["UNIFI_ACCESS_API_KEY"], login["UNIFI_ACCESS_API_SSL_FINGERPRINT"]) == ("SENTINEL-second", "e" * 64)


async def test_a_replaced_key_goes_only_to_the_port_that_was_trusted_before(folder):
    trusted = []

    async def check_key(_console, _application, _key, certificate):
        trusted.append(certificate)
        return certificate

    given = {"base": "first", "console": RECORDER.identity, "app": "access", "key": "SENTINEL-second", "trust": ""}
    await _operations(folder, check_key=check_key).call(_someone(), "save_key", given)
    assert trusted == ["d" * 64]


async def test_what_a_server_would_not_read_is_not_saved(folder, monkeypatch):
    def refuse(_products, _secrets):
        raise home.SettingsError("the network login cannot be used")

    monkeypatch.setattr(home, "check_products", refuse)
    given = {"base": "first", "apps": {"network": {"limit": "change", "doors": False}}}
    with pytest.raises(Problem, match="cannot be used"):
        await _operations(folder).call(_someone(), "set_limits", given)
    assert home.load(folder).id == "first"


async def test_a_key_that_does_not_work_is_not_saved(folder):
    async def check_key(*_):
        raise KeyRefused("The console did not accept that key.")

    work = _operations(folder, check_key=check_key)
    given = {"base": "first", "console": GATEWAY.identity, "app": "network", "key": "SENTINEL-bad", "trust": ""}
    with pytest.raises(Problem, match="did not accept that key"):
        await work.call(_someone(), "save_key", given)
    with pytest.raises(Problem, match="does not look like"):
        await work.call(_someone(), "save_key", {**given, "key": "two words"})
    with pytest.raises(BadRequest):
        await work.call(_someone(), "save_key", {**given, "app": "innerspace"})
    assert _products(folder)["network"]["login"]["UNIFI_NETWORK_API_KEY"] == "SENTINEL-network-key"


async def test_settings_from_an_older_container_can_be_changed(folder):
    data = home.read_json(folder / "home.json")
    del data["off"]
    for options in data["products"].values():
        del options["limit"]
        options["login"] = {key: value for key, value in options["login"].items() if "CONSOLE" not in key}
    home.write_private(folder / "home.json", data)
    work = _operations(folder)
    shown = await work.call(_someone(), "settings", {})
    assert [console["name"] for console in shown["consoles"]] == ["Your console", "Your console"]
    assert all(app["key"] is None for console in shown["consoles"] for app in console["apps"])
    await work.call(
        _someone(), "set_limits", {"base": "first", "apps": {"network": {"limit": "change", "doors": False}}}
    )
    home.load(folder)


async def test_signing_in_again_replaces_a_login_that_did_not_say_which_console_it_was_for(folder):
    data = home.read_json(folder / "home.json")
    for options in data["products"].values():
        options["login"] = {key: value for key, value in options["login"].items() if "CONSOLE" not in key}
    home.write_private(folder / "home.json", data)
    done = await _sign_in_again(folder, GATEWAY, ["network", "innerspace"])
    assert done["known_as"] == "Your console"
    login = _products(folder)["network"]["login"]
    assert login["UNIFI_NETWORK_CONSOLE_IDENTITY"] == GATEWAY.identity
    assert login["UNIFI_NETWORK_API_KEY"] == "SENTINEL-network-key", "the same certificate at the same address"
    assert not _products(folder)["network"]["consoles"] and done["removed"] == []


@pytest.mark.parametrize("given", [{}, {"base": 1, "apps": {}}, {"base": "first", "apps": {}, "more": 1}, {"apps": {}}])
async def test_an_operation_takes_exactly_what_it_says(folder, given):
    with pytest.raises(BadRequest):
        await _operations(folder).call(_someone(), "set_limits", given)


@pytest.mark.parametrize("name", ["", "call", "_save", "config_dir", "sign_in", "check_key", "is_passive", "__init__"])
async def test_only_operations_can_be_called(folder, name):
    with pytest.raises(BadRequest):
        await _operations(folder).call(_someone(), name, {})


CODES = [f"relay.example/#HOME-{group}-EFGH-IJKL-MNOP" for group in ("AAAA", "BBBB", "CCCC")]


def _settings(folder) -> dict:
    try:
        return home.usable(folder)
    except home.NotSetUp:
        return {"id": ""}


@pytest.mark.parametrize("seed", range(150))
async def test_whatever_is_asked_nothing_secret_comes_out_and_only_usable_settings_are_saved(
    folder, caplog, monkeypatch, seed
):
    """Random people doing random things. The rules hold after every step, whatever it was."""
    caplog.set_level(logging.DEBUG)
    chance, consoles = random.Random(seed), dict(ANSWER_AT)
    linked, lost, empty = [], {}, seed % 3 == 0
    if empty:  # Someone who sets up a new device.
        (folder / "home.json").unlink()
    agreed = {("network", "SENTINEL-network-key"): {GATEWAY}, ("access", "SENTINEL-access-key"): {RECORDER}}

    async def read_vault(references):
        if chance.random() < 0.2:
            raise VaultRefusedError("There is no such item.", reference=references[0])
        return {reference: Secret(reference, reference) for reference in references}

    monkeypatch.setattr(home, "VAULTS", {"op": lambda _token: types.SimpleNamespace(scheme="op", read=read_vault)})
    if seed % 3 == 1:  # Someone whose secrets are in a vault.
        saved = _move_to_vault(folder)
        agreed = {
            ("network", saved["products"]["network"]["login"]["UNIFI_NETWORK_API_KEY_REF"]): {GATEWAY},
            ("access", saved["products"]["access"]["login"]["UNIFI_ACCESS_API_KEY_REF"]): {RECORDER},
        }

    async def look_at(address):
        found = consoles[address]
        if chance.random() < 0.3:  # Something else answers there now, and may claim to be the same console.
            found = consoles[address] = dataclasses.replace(
                found, fingerprint=chance.choice("abcde") * 64, identity=chance.choice([found, GATEWAY]).identity
            )
        return found

    async def sign_in(_console, _username, password):
        assert "SENTINEL" in password
        if chance.random() < 0.2:
            raise SignInRefused("The console did not accept that username and password.")
        return chance.choice([["network", "protect", "access"], ["innerspace"], ["talk"], []])

    async def check_key(console, application, key, trusted):
        what = chance.choice(["works", "works", "refused", "moved"])
        if what == "refused":
            raise KeyRefused("The console did not accept that key.")
        if application == "access" and what == "moved" and trusted != "f" * 64:
            raise PortNotTrusted("f" * 64)
        agreed.setdefault((application, key), set()).add(console)
        return trusted if application == "access" else ""

    async def link(relay, code, token):
        now = _settings(folder)
        assert now["id"] == given["link_relay"]["base"], "a code is used only for the settings the person saw"
        # The relay may have used one whose answer was lost: only the same token gets that answer again.
        assert lost.get(code, token) == token
        linked.append(token)
        what = chance.choice(["works", "refused", "lost", "lost", "not reached"])
        if what == "refused":
            lost.pop(code, None)
            raise CodeRefused("The relay did not accept that code.")
        if what == "lost":
            lost[code] = token
            raise LinkProblem("Could not reach the relay.")
        if what == "not reached":
            raise NotReached("Could not reach the relay.")
        lost.clear()
        return {"url": relay, "token": token, "location_name": "Home"}

    work = _operations(folder, look_at=look_at, sign_in=sign_in, check_key=check_key, link=link)
    people = [_someone(), _someone()]
    drafts, bases, said = ["none"], ["" if empty else "first"], []
    for number in range(40):
        someone, base = chance.choice(people), chance.choice([bases[-1]] * 6 + bases)
        identity = chance.choice([*(c.identity for c in ANSWER_AT.values()), "nobody"])
        app = chance.choice(list(answers.TITLES))
        some = lambda options: chance.sample(options, chance.randint(0, len(options)))  # noqa: E731
        given = {
            "settings": {},
            "status_now": {},
            "set_limits": {
                "base": base,
                "apps": {
                    name: {"limit": chance.choice(["off", *home.LEVELS]), "doors": chance.random() < 0.2}
                    for name in some(list(answers.TITLES))
                },
            },
            "look_at_console": {"base": base, "address": chance.choice(list(ANSWER_AT))},
            "sign_in_to_console": {
                "base": base,
                "draft": drafts[-1],
                "username": "bot",
                "password": f"SENTINEL-{number}",
            },
            "sign_in_from_vault": {
                "base": base,
                "draft": drafts[-1],
                "username": "bot",
                "address": f"op://SENTINEL/{number}/password",
                "token": chance.choice(["", f"ops_SENTINEL-{number}"]),
            },
            "save_key_from_vault": {
                "base": base,
                "console": identity,
                "app": app,
                "address": f"op://SENTINEL/{number}/key",
                "token": chance.choice(["", f"ops_SENTINEL-{number}"]),
                "trust": chance.choice(["", "f" * 64]),
            },
            "read_vault_again": {"base": base},
            "replace_vault_token": {"base": base, "vault": "op", "token": f"ops_SENTINEL-{number}"},
            "save_console": {"base": base, "draft": drafts[-1], "apps": some(list(answers.TITLES))},
            "remove_console": {"base": base, "console": identity},
            "save_key": {
                "base": base,
                "console": identity,
                "app": app,
                "key": f"SENTINEL-key-{number}",
                "trust": chance.choice(["", "f" * 64]),
            },
            "remove_key": {"base": base, "console": identity, "app": app},
            "link_relay": {"base": base, "code": chance.choice(["", "talk", *CODES])},
        }
        name = chance.choice(list(given))
        before = _settings(folder)
        try:
            answer = await work.call(someone, name, given[name])
        except (BadRequest, Problem) as problem:
            said.append(str(problem))
            assert _settings(folder) == before, "a refusal changes nothing"
            continue
        said.append(json.dumps(answer))
        drafts.append(answer.get("draft", drafts[-1]))
        after = _settings(folder)
        assert after.get("relay") == before.get("relay") or name == "link_relay"
        if after != before:
            assert after["id"] == answer["base"] and before["id"] == given[name]["base"]
            in_use = "_REF" in json.dumps([after["products"], after["off"]])
            assert ("vaults" in after) == in_use, "a token stays exactly as long as something needs it"
            if name not in ("save_console", "save_key_from_vault", "replace_vault_token"):
                assert after.get("vaults") in (None, before.get("vaults"))
            bases.append(after["id"])
            home.load(folder)
            home.check_products(after["products"])
            for group in ("products", "off"):
                for product, options in after[group].items():
                    prefix = home.PRODUCTS[product].prefix
                    for start, login in [(prefix, options["login"])] + [
                        ("UNIFI_", login) for login in options["consoles"].values()
                    ]:
                        if key := login.get(f"{start}API_KEY") or login.get(f"{start}API_KEY_REF"):
                            where = (login[f"{start}HOST"], login[f"{start}SSL_FINGERPRINT"])
                            assert where in {(c.host, c.fingerprint) for c in agreed[product, key]}, (
                                "a key is used only where it was tried"
                            )
    told = "".join(said) + caplog.text + "".join(map(repr, people))
    assert "SENTINEL" not in told and "EFGH" not in told and not any(token in told for token in linked)


def test_two_who_save_never_undo_each_other(folder):
    data = home.usable(folder)
    with home.saving(folder, "first"):
        started = time.monotonic()
        with pytest.raises(home.Busy), home.saving(folder, "first", wait=0.1):
            raise AssertionError("two at once")
        assert time.monotonic() - started < 2
        home.write_private(folder / "home.json", {**data, "id": "second"})
    with pytest.raises(home.SavedElsewhere), home.saving(folder, "first"):
        raise AssertionError("saved over the second")
    with home.saving(folder, "second"):
        pass


async def _add(folder, console: Console, apps: list[str], password="SENTINEL-new") -> dict:
    """Add a console, or sign in to one again, from whatever is saved now."""

    async def look_at(_address):
        return console

    async def sign_in(*_):
        return apps

    work, someone = _operations(folder, look_at=look_at, sign_in=sign_in), _someone()
    base = _settings(folder)["id"]
    found = await work.call(someone, "look_at_console", {"base": base, "address": console.host})
    login = {"base": base, "draft": found["draft"], "username": "bot", "password": password}
    await work.call(someone, "sign_in_to_console", login)
    return await work.call(someone, "save_console", {"base": base, "draft": found["draft"], "apps": apps})


async def _set(folder, name: str, limit: str, doors: bool = False) -> None:
    given = {"base": _settings(folder)["id"], "apps": {name: {"limit": limit, "doors": doors}}}
    await _operations(folder).call(_someone(), "set_limits", given)


@pytest.mark.parametrize(("limit", "doors"), [("look", False), ("disrupt", False), ("disrupt", True)])
async def test_unlocking_doors_is_its_own_choice(folder, monkeypatch, limit, doors):
    """From the choice on the page to what the server then refuses."""
    await _set(folder, "access", limit, doors)
    saved = next(item for item in home.load(folder).products if item.product.name == "access")
    for key, value in server_environment(saved, "t", folder, folder / "sign-ins.db").items():
        if key.startswith("UNIFI_"):
            monkeypatch.setenv(key, value)
    gate = PolicyGateChecker("ACCESS", {"door": "doors", "visitor": "visitors"})
    assert gate.check("door", "update") is doors
    assert gate.check("visitor", "create") is (limit != "look")
    assert effect_limit() == home.LEVELS[limit]


@pytest.mark.parametrize(("changes", "limit"), [(False, "look"), (True, "disrupt")])
async def test_settings_from_before_there_were_levels_keep_what_they_allowed(folder, changes, limit):
    data = home.read_json(folder / "home.json")
    del data["products"]["network"]["limit"]
    data["products"]["network"]["changes"] = changes
    home.write_private(folder / "home.json", data)
    await _set(folder, "protect", "look")
    saved = _products(folder)["network"]
    assert (saved["limit"], saved["changes"]) == (limit, changes)


async def test_the_servers_can_read_what_was_saved_on_two_consoles(tmp_path):
    """An app on two consoles keeps a key for each, in the names its server reads."""
    odd = 'p "a" #1\' ='
    for console in (GATEWAY, RECORDER):
        await _add(tmp_path, console, ["protect", "access"], odd)
    work = _operations(tmp_path)
    for console, app, key in ((GATEWAY, "protect", "one"), (RECORDER, "protect", "two"), (RECORDER, "access", "three")):
        given = {"base": home.load(tmp_path).id, "console": console.identity, "app": app, "key": key, "trust": ""}
        await work.call(_someone(), "save_key", given)
    saved = {item.product.name: item for item in home.load(tmp_path).products}
    assert saved["protect"].login["UNIFI_PROTECT_API_KEY"] == "one"
    assert saved["protect"].consoles["recorder"]["UNIFI_API_KEY"] == "two"
    assert saved["access"].consoles["recorder"]["UNIFI_API_SSL_FINGERPRINT"] == RECORDER.fingerprint
    assert (saved["protect"].key, saved["access"].key) == ("an API key", "an API key on some consoles")
    assert saved["protect"].login["UNIFI_PROTECT_PASSWORD"] == odd
    for item in saved.values():
        item.write_to(tmp_path / "run" / item.product.name)
    assert (tmp_path / "home.json").stat().st_mode & 0o077 == 0


async def test_consoles_with_one_name_keep_their_short_names(tmp_path):
    twin = dataclasses.replace(RECORDER, name=GATEWAY.name)

    def names():
        saved = _products(tmp_path)["protect"]
        main = {saved["login"]["UNIFI_PROTECT_CONSOLE_IDENTITY"]: saved["login"]["UNIFI_PROTECT_CONSOLE_NAME"]}
        return main | {login["UNIFI_CONSOLE_IDENTITY"]: name for name, login in saved["consoles"].items()}

    for console in (GATEWAY, twin):
        await _add(tmp_path, console, ["protect"])
    before = names()
    assert before == {GATEWAY.identity: "main-house", twin.identity: "main-house-2"}
    for console in (twin, GATEWAY, dataclasses.replace(twin, name="Lodge")):
        assert (await _add(tmp_path, console, ["protect"]))["removed"] == []
        assert names() == before


async def test_signing_in_again_keeps_the_rest_of_what_was_saved(folder):
    data = home.read_json(folder / "home.json")
    data["products"]["network"]["login"]["UNIFI_NETWORK_SITE"] = "lake"
    data["off"] = {"innerspace": data["products"].pop("innerspace")}
    home.write_private(folder / "home.json", data)
    assert (await _add(folder, GATEWAY, ["network", "innerspace"]))["removed"] == []
    after = home.read_json(folder / "home.json")
    data["products"]["network"]["login"]["UNIFI_NETWORK_PASSWORD"] = "SENTINEL-new"
    data["off"]["innerspace"]["login"]["UNIFI_INNERSPACE_PASSWORD"] = "SENTINEL-new"
    assert (after["products"], after["off"]) == (data["products"], data["off"]), "and what was off stays off"


async def test_a_self_hosted_controller_is_not_offered_a_key(tmp_path):
    await _add(tmp_path, Console("192.0.2.1", 8443, "a" * 64, "controller:0a1b2c3d", "", ""), ["network"])
    (shown,) = (await _operations(tmp_path).call(_someone(), "settings", {}))["consoles"]
    assert [app["key"] for app in shown["apps"]] == [None]


async def test_it_says_what_an_access_key_must_be_allowed(folder):
    async def needs():
        shown = (await _operations(folder).call(_someone(), "settings", {}))["consoles"]
        apps = {app["name"]: app for console in shown for app in console["apps"]}
        return apps["access"]["key"]["must_allow"][0]

    assert await needs() == "The key must be allowed to view doors, devices and visitors."
    await _set(folder, "access", "disrupt", True)
    assert (
        await needs() == "The key must be allowed to view doors, devices and visitors, edit visitors, unlock doors."
    ), "a key made for looking may not be allowed what is turned on later"


# -- who gets in --------------------------------------------------------------


@pytest.fixture
def clock():
    return [1000.0]


@pytest.fixture
def door(folder, clock):
    return Door(folder, now=lambda: clock[0])


async def test_the_password_opens_a_session_that_ends(door, clock):
    token = await door.with_password(PASSWORD)
    clock[0] += 29 * 60
    door.sessions.get(token)
    clock[0] += 29 * 60
    door.sessions.get(token, active=False)  # What the page asks by itself does not keep it open.
    clock[0] += 2 * 60
    with pytest.raises(NotSignedIn):
        door.sessions.get(token)
    token = await door.with_password(PASSWORD)
    for _ in range(12 * 60 // 20 - 1):
        clock[0] += 20 * 60
        door.sessions.get(token)
    clock[0] += 20 * 60
    with pytest.raises(NotSignedIn):
        door.sessions.get(token)
    assert token not in repr(door) and PASSWORD not in repr(door)


async def test_guessing_has_to_wait_and_a_code_does_not(door, clock, folder):
    for _ in range(5):
        with pytest.raises(Refused, match="not the password"):
            await door.with_password("guess")
    waits = []
    for _ in range(8):
        with pytest.raises(Wait) as wait:
            await door.with_password(PASSWORD)  # Not even the right one is looked at yet.
        waits.append(wait.value.seconds)
        clock[0] += wait.value.seconds
        with pytest.raises(Refused, match="not the password"):
            await door.with_password("guess")
    assert waits[0] <= 5 and max(waits) == 60 and waits == sorted(waits)
    door.sessions.get(await door.with_code(access.new_code(folder)))
    clock[0] += 60
    door.sessions.get(await door.with_password(PASSWORD))


async def test_many_guesses_at_once_do_not_pile_up(door, monkeypatch):
    looked_at = []
    monkeypatch.setattr(access.PageSettings, "is_password", lambda _page, given: looked_at.append(given))
    results = await asyncio.gather(*(door.with_password("guess") for _ in range(50)), return_exceptions=True)
    assert len(looked_at) == 5, "each one takes time and memory"
    assert all(isinstance(result, Refused) for result in results)


async def test_a_code_works_once_and_not_for_long(door, folder, monkeypatch):
    code = access.new_code(folder)
    assert code.replace("-", "") not in (folder / "page.json").read_text()
    with pytest.raises(Refused):
        await door.with_code("0" * 32)
    results = await asyncio.gather(*(door.with_code(f" {code.upper()} ") for _ in range(5)), return_exceptions=True)
    assert sum(isinstance(result, str) for result in results) == 1
    late = access.new_code(folder)
    now = time.time()
    monkeypatch.setattr(access.time, "time", lambda: now + 601)
    with pytest.raises(Refused, match="works once"):
        await door.with_code(late)


async def test_a_new_password_ends_every_other_session(door, folder):
    mine, other = await door.with_password(PASSWORD), await door.with_password(PASSWORD)
    unused = access.new_code(folder)
    with pytest.raises(Refused, match="not the password"):
        await door.change_password(mine, "guess", "a long new password")
    with pytest.raises(Refused, match="at least 12"):
        await door.change_password(mine, PASSWORD, "short")
    await door.change_password(mine, PASSWORD, "a long new password")
    door.sessions.get(mine)
    for gone in (door.with_password(PASSWORD), door.with_code(unused)):
        with pytest.raises(Refused):
            await gone
    with pytest.raises(NotSignedIn):
        door.sessions.get(other)
    access.set_password(folder, "set in the terminal")
    with pytest.raises(NotSignedIn):
        door.sessions.get(mine)


async def test_a_password_set_in_the_terminal_wins_over_whatever_happens_at_that_moment(door, folder, monkeypatch):
    """The person at the terminal wants everyone out, also someone who is getting in right then."""
    use_code, set_password = access.use_code, access.set_password

    def code_then_reset(*given):
        page = use_code(*given)
        set_password(folder, "set in the terminal")
        return page

    monkeypatch.setattr(access, "use_code", code_then_reset)
    late = await door.with_code(access.new_code(folder))
    with pytest.raises(NotSignedIn):
        door.sessions.get(late)

    mine = await door.with_password("set in the terminal")

    def reset_first(*given):
        set_password(folder, "set in the terminal again")
        return set_password(*given)

    monkeypatch.setattr(access, "set_password", reset_first)
    with pytest.raises(NotSignedIn):
        await door.change_password(mine, "set in the terminal", "a password of an intruder")
    assert access.load(folder).is_password("set in the terminal again")
    with pytest.raises(NotSignedIn):
        door.sessions.get(mine)


async def test_without_its_file_no_session_goes_on(door, folder):
    token = await door.with_password(PASSWORD)
    (folder / "page.json").unlink()
    with pytest.raises(NotSignedIn):
        door.sessions.get(token)


async def test_sessions_do_not_add_up(door):
    tokens = [await door.with_password(PASSWORD) for _ in range(30)]
    assert len(door.sessions) == 20
    door.sessions.get(tokens[-1])


def test_the_password_is_saved_as_a_slow_hash(tmp_path, monkeypatch):
    monkeypatch.undo()
    _opened_at(tmp_path, "192.0.2.50:8443", PASSWORD)
    text = (tmp_path / "page.json").read_text()
    assert "SENTINEL" not in text and (tmp_path / "page.json").stat().st_mode & 0o077 == 0
    page = access.load(tmp_path)
    assert page.is_password(PASSWORD) and not page.is_password(PASSWORD + " ")
    assert access.SCRYPT["n"] * access.SCRYPT["r"] * 128 >= 32 * 1024 * 1024
    assert page.key not in repr(page) and page.password["hash"] not in repr(page)


def test_a_made_password_is_one_a_person_could_have_been_asked_for():
    made = {access.new_password() for _ in range(50)}
    assert len(made) == 50 and not any(access.password_problem(password) for password in made)


# -- the first password --------------------------------------------------------


@pytest.fixture
def new_door(tmp_path):
    access.prepare(tmp_path)
    return Door(tmp_path)


async def test_whoever_comes_first_to_an_empty_device_chooses_the_password(new_door, tmp_path):
    assert new_door.way_in() == "first"
    with pytest.raises(Refused, match="No password has been chosen"):
        await new_door.with_password("")
    with pytest.raises(Refused, match="at least"):
        await new_door.first_password("short", True)
    with pytest.raises(Refused, match="home network"):
        await new_door.first_password(PASSWORD, False)
    given = await asyncio.gather(
        *(new_door.first_password(f"{PASSWORD} {n}", True) for n in range(5)), return_exceptions=True
    )
    assert sum(isinstance(token, str) for token in given) == 1, "only one of them is first"
    assert new_door.way_in() == "password"
    before = (tmp_path / "page.json").read_bytes()
    with pytest.raises(Refused, match="already"):
        await new_door.first_password("another password", True)
    assert (tmp_path / "page.json").read_bytes() == before


@pytest.mark.parametrize("file", ["home.json", "link.json"])
@pytest.mark.parametrize("text", ["{}", "not even JSON"])
async def test_a_device_that_holds_a_login_is_not_for_whoever_comes_first(new_door, tmp_path, file, text):
    """After an update, someone else on the network could be the first to open the page."""
    (tmp_path / file).write_text(text)
    assert new_door.way_in() == "terminal"
    with pytest.raises(Refused, match="docker exec -it unifi-mcp page"):
        await new_door.first_password(PASSWORD, True)
    assert access.load(tmp_path).password is None


async def test_a_login_saved_at_that_very_moment_is_not_for_them_either(new_door, tmp_path, monkeypatch):
    real = access._password

    def meanwhile(password):
        (tmp_path / "home.json").write_text("{}")
        return real(password)

    monkeypatch.setattr(access, "_password", meanwhile)
    with pytest.raises(Refused, match="set up already"):
        await new_door.first_password(PASSWORD, True)
    assert access.load(tmp_path).password is None


async def test_nobody_can_keep_the_device_busy_with_first_passwords(folder, door, monkeypatch):
    monkeypatch.setattr(access, "_hash", lambda *_: pytest.fail("the slow part, for someone who is refused"))
    with pytest.raises(Refused):
        await door.first_password("another password", True)
    home.write_private(folder / "page.json", access._certificate(None))
    with pytest.raises(Refused):
        await door.first_password("another password", True)


def test_a_damaged_password_is_not_taken_for_none(folder):
    data = home.read_json(folder / "page.json")
    for damaged in (None, "", {}, {"salt": "00"}, {"salt": "zz", "hash": "00"}):
        home.write_private(folder / "page.json", {**data, "password": damaged})
        with pytest.raises(home.SettingsError):
            access.load(folder)
        with pytest.raises(home.SettingsError):
            access.first_password(folder, PASSWORD)


def test_the_first_start_makes_a_certificate_and_an_old_one_is_renewed(tmp_path, monkeypatch):
    first = access.prepare(tmp_path)
    assert first.password is None and access.prepare(tmp_path) == first
    _opened_at(tmp_path, "unifi.example.com:8443", PASSWORD)
    before = access.load(tmp_path)
    assert access.prepare(tmp_path) == before
    monkeypatch.setattr(access, "RENEW_BEFORE", access.CERTIFICATE_LASTS)
    after = access.prepare(tmp_path)
    assert after.fingerprint != before.fingerprint
    assert (after.password, after.address) == (before.password, before.address)


# -- setting up a new home -----------------------------------------------------


async def test_a_new_home_is_set_up_from_nothing(tmp_path):
    work, someone = _operations(tmp_path), _someone()

    async def ask(name, **given):
        return await work.call(someone, name, given)

    shown = await ask("settings")
    assert (shown["base"], shown["relay"], shown["consoles"], shown["unfinished_link"]) == ("", None, [], False)
    with pytest.raises(Problem, match="console first"):
        await ask("link_relay", base="", code=CODES[1])
    found = await ask("look_at_console", base="", address=GATEWAY.host)
    login = {"username": "bot", "password": "SENTINEL-typed"}
    offered = await ask("sign_in_to_console", base="", draft=found["draft"], **login)
    assert {app["name"]: (app["use"], app["limit"]) for app in offered["apps"]}["network"] == (True, "look")
    base = (await ask("save_console", base="", draft=found["draft"], apps=["network"]))["base"]
    assert home.load(tmp_path).relay is None
    with pytest.raises(Outdated):
        await ask("link_relay", base="", code=CODES[1])
    with pytest.raises(Problem, match="whole line"):
        await ask("link_relay", base=base, code="HOME-BBBB-EFGH-IJKL-MNOP")
    done = await ask("link_relay", base=base, code=CODES[1])
    saved = home.load(tmp_path)
    assert (saved.id, saved.relay.url, saved.relay.location_name) == (done["base"], "https://relay.example", "Home")
    assert [item.product.name for item in saved.products] == ["network"]
    shown = await ask("settings")
    assert shown["relay"] == {"location": "Home", "address": "relay.example"}
    assert saved.relay.token not in json.dumps(shown)


async def test_a_code_whose_answer_was_lost_can_be_carried_on_with(folder):
    sent, lose = [], [True, True, False]

    async def link(relay, code, token):
        sent.append((relay, code, token))
        if lose[len(sent) - 1]:
            raise LinkProblem("Could not reach the relay.")
        return {"url": relay, "token": token, "location_name": "Cabin"}

    work, before = _operations(folder, link=link), (folder / "home.json").read_bytes()
    for code in (CODES[1], CODES[1].lower().replace("#home", "#HOME")):
        with pytest.raises(Problem, match="Could not reach"):
            await work.call(_someone(), "link_relay", {"base": "first", "code": code})
        assert (await work.call(_someone(), "settings", {}))["unfinished_link"] is True
        assert (folder / "home.json").read_bytes() == before
    await work.call(_someone(), "link_relay", {"base": "first", "code": ""})
    assert len({token for *_, token in sent}) == 1, "another token would be refused"
    assert home.load(folder).relay.location_name == "Cabin" and not (folder / "link.json").exists()
    assert home.usable(folder)["products"] == json.loads(before)["products"]
    with pytest.raises(Problem, match="Paste the line"):
        await work.call(_someone(), "link_relay", {"base": home.load(folder).id, "code": " "})


class Relay:
    """Uses a code once, and gives the same answer again only for the token it was used with, like the real one."""

    def __init__(self, *happens: str) -> None:
        self.happens, self.used, self.accepts = list(happens), {}, None

    async def link(self, relay, code, token):
        what = self.happens.pop(0) if self.happens else "works"
        if what == "not reached":
            raise NotReached("Could not reach the relay.")
        if what == "refused" or self.used.setdefault(code, token) != token:
            raise CodeRefused("The relay did not accept that code.")
        self.accepts = token
        if what == "lost":
            raise LinkProblem("The answer was lost.")
        return {"url": relay, "token": token, "location_name": "Home"}


async def _link(folder, relay, code, base="first") -> dict:
    return await _operations(folder, link=relay.link).call(_someone(), "link_relay", {"base": base, "code": code})


async def test_another_code_does_not_lose_the_one_before_it(folder):
    relay = Relay("lost", "refused")
    for code in (CODES[1], CODES[2]):
        with pytest.raises(Problem):
            await _link(folder, relay, code)
    await _link(folder, relay, CODES[1])
    assert home.load(folder).relay.token == relay.accepts and not (folder / "link.json").exists()


async def test_a_code_given_again_uses_the_link_it_made_before(folder, monkeypatch):
    relay, real = Relay(), home.parse

    def stopped(_data):
        raise home.CannotSave("home.json cannot be saved.")

    monkeypatch.setattr(home, "parse", stopped)
    given, apps = {"url": "https://relay.example", "code": "HOME-A"}, {"products": _products(folder)}
    with pytest.raises(home.CannotSave):
        await linking.link_and_save(folder, None, given, apps, relay.link)
    assert linking.is_made(linking.unfinished(folder))
    monkeypatch.setattr(home, "parse", real)
    await linking.link_and_save(folder, "first", given, apps, relay.link)
    assert home.load(folder).relay.token == relay.accepts and not (folder / "link.json").exists()


async def test_two_who_give_a_code_at_once_send_the_same_token(folder):
    relay = Relay("lost")
    said = await asyncio.gather(*(_link(folder, relay, CODES[1]) for _ in range(2)), return_exceptions=True)
    assert sum(isinstance(one, Problem) for one in said) == 1
    assert home.load(folder).relay.token == relay.accepts


async def test_a_relay_that_was_never_reached_leaves_nothing_to_carry_on_with(folder):
    relay = Relay("not reached", "lost", "not reached")
    with pytest.raises(Problem):
        await _link(folder, relay, CODES[1])
    assert not (folder / "link.json").exists()
    for _ in range(2):
        with pytest.raises(Problem):
            await _link(folder, relay, CODES[1])
    assert linking.unfinished(folder)["token"] == relay.accepts, "the try before it may have used the code"


async def test_a_code_that_was_spent_is_kept_when_the_save_after_it_fails(folder, monkeypatch):
    before, real, saves = (folder / "home.json").read_bytes(), os.fsync, []

    async def link(relay, _code, token):
        saves.append("the code is spent")
        return {"url": relay, "token": token, "location_name": "New\x1b[2J"}

    def broken(file):
        if saves:
            saves.append("a save after that")
        if len(saves) == 3:
            raise OSError(5, "Input/output error")
        real(file)

    monkeypatch.setattr(home.os, "fsync", broken)
    work = _operations(folder, link=link)
    with pytest.raises(Problem, match="home.json cannot be saved: Input/output error"):
        await work.call(_someone(), "link_relay", {"base": "first", "code": CODES[1]})
    assert (folder / "home.json").read_bytes() == before
    monkeypatch.setattr(home.os, "fsync", real)

    async def never(*_):
        raise AssertionError("the code was used already")

    work = _operations(folder, link=never)
    assert (await work.call(_someone(), "settings", {}))["unfinished_link"] is True
    await work.call(_someone(), "link_relay", {"base": "first", "code": ""})
    assert home.load(folder).relay.location_name == "New\x1b[2J" and not (folder / "link.json").exists()
    assert "\x1b" not in (await work.call(_someone(), "settings", {}))["relay"]["location"]


@pytest.mark.parametrize("room", [0, 1, 2])
async def test_a_code_is_not_used_when_the_disk_has_no_room_for_what_comes_after(folder, monkeypatch, room):
    """The code cuts off the running home, so a full disk has to be noticed before it."""
    before, real, taken = (folder / "home.json").read_bytes(), os.fsync, []

    async def never(*_):
        raise AssertionError("the code was used")

    def full(file):
        taken.append(os.fstat(file).st_size)
        if len(taken) > room:
            raise OSError(28, "No space left on device")
        real(file)

    monkeypatch.setattr(home.os, "fsync", full)
    with pytest.raises(Problem, match="No space left on device"):
        await _operations(folder, link=never).call(_someone(), "link_relay", {"base": "first", "code": CODES[1]})
    assert (folder / "home.json").read_bytes() == before and taken[0] > len(before)
    assert {path.name for path in folder.iterdir()} <= {"home.json", "link.json", "page.json", "logins.json"}


def test_what_an_older_container_left_unfinished_is_carried_on_with(tmp_path):
    for left in (
        {"url": "https://relay.example", "code": "HOME-A", "token": "t"},
        {"url": "https://relay.example", "token": "t", "location_name": "Home"},
    ):
        home.write_private(tmp_path / "link.json", left)
        assert linking.unfinished(tmp_path) == left
    for broken in ({}, {"url": "x"}, {"before": "no"}, {"url": "https://r.example", "code": 1, "token": "t"}):
        home.write_private(tmp_path / "link.json", broken)
        assert linking.unfinished(tmp_path) is None


async def test_settings_that_cannot_be_used_are_not_taken_for_a_new_home(folder):
    (folder / "home.json").write_text("{}")
    before = (folder / "home.json").read_bytes()
    for name, given in (
        ("settings", {}),
        ("look_at_console", {"base": "", "address": GATEWAY.host}),
        ("link_relay", {"base": "", "code": CODES[1]}),
        ("set_limits", {"base": "", "apps": {}}),
    ):
        with pytest.raises(Problem):
            await _operations(folder).call(_someone(), name, given)
    assert (folder / "home.json").read_bytes() == before


# -- the address --------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "address", "url"),
    [
        ("192.168.1.50", "192.168.1.50:8443", "https://192.168.1.50:8443"),
        (" https://192.168.1.50:9443/ ", "192.168.1.50:9443", "https://192.168.1.50:9443"),
        ("192.168.1.50:443", "192.168.1.50:443", "https://192.168.1.50"),
        ("NAS.home", "nas.home:8443", "https://nas.home:8443"),
        ("fd00::50", "[fd00::50]:8443", "https://[fd00::50]:8443"),
        ("[fd00:0::50]:9000", "[fd00::50]:9000", "https://[fd00::50]:9000"),
    ],
)
def test_an_address_is_kept_as_a_browser_names_it(tmp_path, text, address, url):
    assert access.parse_address(text) == address
    _opened_at(tmp_path, address, PASSWORD)
    page = access.load(tmp_path)
    assert page.url == url
    assert page.tls().minimum_version == ssl.TLSVersion.TLSv1_2


@pytest.mark.parametrize(
    "text",
    ["", "http://192.168.1.50", "192.168.1", "192.168.1.500", "a b", "me@nas", "nas/path", "nas:0", "nas:x", "nä"],
)
def test_an_address_that_cannot_work_is_refused(text):
    with pytest.raises(access.PageProblem):
        access.parse_address(text)


def test_an_address_on_the_internet_is_noticed():
    assert access.is_public("8.8.8.8")
    assert not any(map(access.is_public, ("192.168.1.50", "nas.home", "fd00::50", "100.64.0.1", "172.17.0.1", "")))


def test_it_answers_at_this_device_and_not_at_a_name_someone_else_could_point_here(tmp_path):
    page = access.prepare(tmp_path)
    for host in ("192.168.1.50:8443", "10.0.0.2", "[fd00::50]:9443", "[::1]", "localhost:8443", "nas:8443", "nas.local",
                 "unifi-mcp.home.arpa:9000", "pi.tail1234.ts.net:8443", "my_nas.lan"):  # fmt: skip
        assert page.answers_to(host), host
    for host in ("", "evil.example:8443", "evil.example", "nas.local.evil.example", "evil.example#.lan", ".lan",
                 "192.168.1.50.evil.example", "nas.local:8443:1", "[fd00::50", "a b.lan", "nas.local\n"):  # fmt: skip
        assert not page.answers_to(host), host
    access.move(tmp_path, "unifi.example.com:443")
    page = access.load(tmp_path)
    assert page.url == "https://unifi.example.com"
    assert page.answers_to("unifi.example.com") and page.answers_to("unifi.example.com:8443")
    assert page.answers_to("192.168.1.50:8443") and not page.answers_to("other.example.com")


# -- over the network ---------------------------------------------------------


class Browser:
    """Asks as the page does, over real TLS, unless told otherwise."""

    def __init__(self, server, page) -> None:
        self.base, self.page = f"https://127.0.0.1:{server.port}", page
        # The server is on another port here, so the address the page was set up with is named by hand.
        self.host = page.url.removeprefix("https://")
        self.http = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=aiohttp.Fingerprint(bytes.fromhex(page.fingerprint)))
        )
        self.token = ""

    async def ask(self, path, body=None, method="POST", data=None, **headers) -> tuple[int, dict, dict]:
        sent = {"Host": self.host, "Origin": self.page.url, "Content-Type": "application/json", "X-Session": self.token}
        sent = {
            key: value
            for key, value in {**sent, **{k.replace("_", "-"): v for k, v in headers.items()}}.items()
            if value
        }
        data = json.dumps(body or {}) if data is None else data
        async with self.http.request(
            method,
            self.base + path,
            data=data if method == "POST" else None,
            headers=sent,
            skip_auto_headers=["Content-Type"],
        ) as answer:
            text = await answer.text()
            return (
                answer.status,
                json.loads(text) if answer.content_type == "application/json" else text,
                answer.headers,
            )

    async def sign_in(self) -> None:
        self.token = (await self.ask("/sign-in", {"password": PASSWORD}))[1]["session"]


@pytest.fixture
async def browser(folder, door):
    page = access.load(folder)
    server = TestServer(make_app(page, AtHome(door, _operations(folder))), scheme="https")
    await server.start_server(ssl=page.tls())
    browser = Browser(server, page)
    yield browser
    await browser.http.close()
    await server.close()


async def test_the_page_is_served_locked_down(browser):
    for path, kind in {"/": "text/html", "/page.js": "text/javascript", "/page.css": "text/css"}.items():
        status, text, headers = await browser.ask(path, method="GET")
        assert status == 200 and headers["Content-Type"].startswith(kind) and text
        assert "default-src 'none'" in headers["Content-Security-Policy"]
        assert "unsafe" not in headers["Content-Security-Policy"]
        assert headers["Cache-Control"] == "no-store" and headers["X-Frame-Options"] == "DENY"
        assert not {"Set-Cookie", "Strict-Transport-Security", "Access-Control-Allow-Origin"} & set(headers)
    page = (await browser.ask("/", method="GET"))[1]
    script = (await browser.ask("/page.js", method="GET"))[1]
    assert not re.search(r"<script(?![^>]*src=)|<style|\son\w+=|\sstyle=", page)
    assert not re.search(r"https?://", page + script), "nothing comes from anywhere else"
    assert not re.search(r"innerHTML|outerHTML|insertAdjacent|document\.write|eval\(|localStorage|\bcookie", script)


async def test_an_open_page_can_tell_that_there_is_another_version(browser, monkeypatch):
    status, now, headers = await browser.ask("/edition.js", method="GET")
    assert status == 200 and re.fullmatch(r'export const EDITION = "[0-9a-f]{64}";\n', now)
    assert headers["Cache-Control"] == "no-store" and headers["Content-Type"].startswith("text/javascript")
    assert now == pageserver.edition()
    read = pageserver._read
    for changed, _ in pageserver.FILES.values():
        monkeypatch.setattr(pageserver, "_read", lambda name, changed=changed: read(name) + b" " * (name == changed))
        assert pageserver.edition() != now


async def test_the_page_has_an_icon_for_a_tab_and_for_a_phone(browser):
    page = (await browser.ask("/", method="GET"))[1]
    icons = dict(re.findall(r'<link rel="([a-z -]*icon)"[^>]*href="([^"]+)"', page))
    assert icons == {"icon": "icon.svg", "alternate icon": "icon.png", "apple-touch-icon": "icon.png"}
    kinds = {path: (await browser.ask(f"/{path}", method="HEAD"))[2]["Content-Type"] for path in set(icons.values())}
    assert kinds == {"icon.svg": "image/svg+xml; charset=utf-8", "icon.png": "image/png"}


async def test_someone_who_signed_in_can_work_and_sign_out(browser, folder):
    await browser.sign_in()
    status, shown, _ = await browser.ask("/call/settings")
    assert (status, shown["base"]) == (200, "first")
    change = {"base": "first", "apps": {"network": {"limit": "change", "doors": False}}}
    assert (await browser.ask("/call/set_limits", change))[0] == 200
    assert (await browser.ask("/call/set_limits", change))[:2][0] == 409
    assert _products(folder)["network"]["limit"] == "change"
    assert (await browser.ask("/sign-out"))[0] == 200
    assert (await browser.ask("/call/settings"))[0] == 401


async def test_a_page_nobody_uses_signs_out_though_it_reads_the_settings_again(browser, clock):
    await browser.sign_in()
    for _ in range(3):
        clock[0] += 14 * 60
        last = [(await browser.ask(f"/call/{name}"))[0] for name in ("status_now", "settings")]
    assert last == [401, 401]


async def test_someone_else_saving_is_not_a_failure_or_a_change(browser, folder, monkeypatch):
    await browser.sign_in()
    held = home.locked
    monkeypatch.setattr(home, "locked", lambda config_dir, wait=5: held(config_dir, 0.05))
    change = {"base": "first", "apps": {"network": {"limit": "change", "doors": False}}}
    code = access.new_code(folder)
    with held(folder):
        status, said, _ = await browser.ask("/call/set_limits", change)
        assert (status, said["error"]) == (422, "problem") and "in a moment" in said["message"]
        for path, given in (
            ("/password", {"current": PASSWORD, "new": "a long new password"}),
            ("/sign-in-with-code", {"code": code}),
        ):
            status, said, _ = await browser.ask(path, given)
            assert (status, said["error"]) == (503, "busy") and "in a moment" in said["message"]
        # Anyone can send a wrong code, so those must not fill the line.
        started = time.monotonic()
        wrong = await asyncio.gather(*(browser.ask("/sign-in-with-code", {"code": "0" * 32}) for _ in range(200)))
        assert {status for status, *_ in wrong} == {403} and time.monotonic() - started < 4
    assert (await browser.ask("/sign-in-with-code", {"code": code}))[0] == 200
    assert (await browser.ask("/call/set_limits", change))[0] == 200


@pytest.mark.parametrize(
    "path",
    ["/call/settings", "/call/status_now", "/call/set_limits", "/call/link_relay", "/call/nothing", "/password"],
)
@pytest.mark.parametrize("token", ["", "x", "Bearer x"])
async def test_nothing_works_without_a_session(browser, path, token):
    browser.token = token
    status, said, _ = await browser.ask(path, {"current": "x", "new": "y"} if path == "/password" else {})
    assert (status, said["error"]) == (401, "signed_out")


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Host": "evil.example"}, 421),
        ({"Host": "192.0.2.50.evil.example:8443"}, 421),
        ({"Host": "192.0.2.51:8443"}, 403),
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "https://192.0.2.50:8444"}, 403),
        ({"Origin": "http://192.0.2.50:8443"}, 403),
        ({"Origin": "null"}, 403),
        ({"Origin": ""}, 403),
        ({"Content_Type": "text/plain"}, 415),
        ({"Content_Type": "application/x-www-form-urlencoded"}, 415),
        ({"Content_Type": ""}, 415),
    ],
)
async def test_what_the_page_did_not_send_is_refused_before_it_counts(browser, door, headers, expected):
    for _ in range(7):
        assert (await browser.ask("/sign-in", {"password": "guess"}, **headers))[0] == expected
    assert door._wrong == 0
    await browser.sign_in()
    assert (await browser.ask("/call/settings", **headers))[0] == expected


async def test_an_answer_that_cannot_be_sent_is_an_ordinary_failure(browser, monkeypatch, caplog):
    await browser.sign_in()

    async def odd(*_) -> dict:
        return {"SENTINEL": {1, 2}}

    monkeypatch.setattr(Operations, "call", odd)
    status, said, headers = await browser.ask("/call/settings")
    assert (status, said["error"], headers["X-Frame-Options"]) == (500, "failed", "DENY")
    assert "TypeError" in caplog.text and "SENTINEL" not in caplog.text + str(said)


async def test_an_address_that_is_not_there_costs_nothing(browser, door, caplog):
    for _ in range(2):
        assert [(await browser.ask(path))[0] for path in ("/nothing", "/page.css", "/call")] == [404] * 3
        await browser.sign_in()
    assert door._wrong == 0 and not [one for one in caplog.records if one.levelno >= logging.WARNING]


async def test_each_way_in_has_its_own_requests_and_sessions(folder):
    """What every way in shares lets nobody in by itself, and a session from one is nothing to another."""

    async def unread() -> dict:
        raise AssertionError("nobody should read what a stranger sends")

    async def nothing() -> dict:
        return {}

    one, other = Sessions(lambda _: True), Sessions(lambda _: True)
    asks, token = Asks(one, _operations(folder)), one.start("")
    for path in ("/way-in", "/first-password", "/sign-in", "/sign-in-with-code", "/password", "/nothing"):
        assert (await asks.answer(path, Ask(token, unread)))[0] == 404
    assert (await asks.answer("/call/settings", Ask(other.start(""), unread)))[0] == 401
    assert (await asks.answer("/call/settings", Ask(token, nothing)))[0] == 200


async def test_another_name_for_the_device_gets_no_page_either(browser):
    assert (await browser.ask("/", method="GET", Host="evil.example"))[0] == 421
    assert (await browser.ask("/", method="OPTIONS"))[0] in (403, 405)


async def test_what_is_not_understood_is_refused_without_repeating_it(browser, caplog):
    await browser.sign_in()
    for data in ("", "[]", "{", '"SENTINEL"', "[" * 50000, '{"password": 1}'):
        for path in ("/sign-in", "/call/set_limits"):
            status, said, _ = await browser.ask(path, data=data)
            assert status == 400 and "SENTINEL" not in str(said)
    assert (await browser.ask("/call/settings", data="x" * 70000))[0] == 400
    assert (await browser.ask("/../home.json", method="GET"))[0] == 405
    assert "SENTINEL" not in caplog.text


async def test_the_page_sends_the_owner_of_a_home_that_is_set_up_to_the_terminal(browser, folder):
    assert (await browser.ask("/way-in"))[1] == {"way": "password"}
    home.write_private(folder / "page.json", access._certificate(None))
    assert (await browser.ask("/way-in"))[1] == {"way": "terminal"}
    status, said, _ = await browser.ask("/first-password", {"password": PASSWORD})
    assert (status, said["error"]) == (403, "refused") and "docker exec -it unifi-mcp page" in said["message"]
    person = Person(("strong password", "n"), ("Password (Enter", PASSWORD), ("same password again", PASSWORD))
    assert PageQuestions(person, folder).run() == 0
    await browser.sign_in()
    assert (await browser.ask("/call/settings"))[0] == 200


async def test_a_full_disk_is_said_and_changes_nothing(browser, folder, monkeypatch):
    await browser.sign_in()
    before = (folder / "home.json").read_bytes()

    def full(_file):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(home.os, "fsync", full)
    change = {"base": "first", "apps": {"network": {"limit": "change", "doors": False}}}
    status, said, _ = await browser.ask("/call/set_limits", change)
    assert status == 422 and "No space left on device" in said["message"]
    assert (folder / "home.json").read_bytes() == before


async def test_someone_who_is_refused_over_and_over_does_not_fill_the_log(browser, caplog, monkeypatch):
    monkeypatch.setattr(asks, "QUIET", 0.3)
    for _ in range(50):
        assert (await browser.ask("/sign-in-with-code", {"code": "0" * 32}))[0] == 403
        if len([line for line in caplog.messages if "refused" in line.lower()]) > 1:
            break
    await asyncio.sleep(0.4)
    said = [line for line in caplog.messages if "refused" in line.lower()]
    assert said[0] == "Someone was refused at the control page (one-time code)"
    assert re.fullmatch(re.escape(said[0]) + r": \d+ more times since then", said[1])


@pytest.mark.parametrize("path", ["/sign-in", "/sign-in-with-code", "/first-password", "/password", "/call/settings"])
async def test_what_is_no_text_is_refused_without_a_word_in_the_log(browser, caplog, path):
    half = "\ud800" * 12
    given = {
        "/sign-in": {"password": half},
        "/sign-in-with-code": {"code": half},
        "/password": {"current": half, "new": half},
    }
    asked = given.get(path, {"password": half})
    for _ in range(3):
        assert (await browser.ask(path, asked))[0] in (400, 401)
    # No browser and no library sends such bytes in a header, so they are written by hand.
    host, port = browser.host, int(browser.base.rpartition(":")[2])
    reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=ssl._create_unverified_context())
    head = f"POST {path} HTTP/1.1\r\nHost: {host}\r\nOrigin: https://{host}\r\nContent-Type: application/json\r\n"
    writer.write(head.encode() + b"Content-Length: 2\r\nX-Session: \xff\xfe\r\n\r\n{}")
    assert (await reader.readline()).split()[1] in (b"400", b"401")
    writer.close()
    assert not [line for line in caplog.messages if "failed" in line]


async def test_a_failure_anyone_can_cause_does_not_fill_the_log(browser, door, caplog, monkeypatch):
    def broken():
        raise RuntimeError("SENTINEL")

    monkeypatch.setattr(door, "way_in", broken)
    for _ in range(20):
        assert (await browser.ask("/way-in"))[0] == 500
    assert caplog.messages.count("The control page failed on a request (RuntimeError)") == 1
    assert "SENTINEL" not in caplog.text


@pytest.mark.parametrize("header", ["X-Forwarded-For", "Forwarded"])
async def test_nobody_comes_first_through_a_proxy(tmp_path, header):
    page = access.prepare(tmp_path)
    server = TestServer(make_app(page, AtHome(Door(tmp_path), _operations(tmp_path))), scheme="https")
    await server.start_server(ssl=page.tls())
    browser = Browser(server, page)
    browser.host, at_home = "192.168.1.50:8443", {"Origin": "https://192.168.1.50:8443"}
    try:
        first = {"password": PASSWORD}
        assert (await browser.ask("/first-password", first, **at_home, **{header: "for=8.8.8.8"}))[0] == 403
        assert (await browser.ask("/first-password", first, **at_home))[0] == 200
    finally:
        await browser.http.close()
        await server.close()


async def test_whoever_holds_connections_open_does_not_keep_others_out(folder, door, caplog, monkeypatch):
    monkeypatch.setattr(logging.getLogger("aiohttp.server"), "disabled", False)
    page, port = access.load(folder), _free_port()
    serving = asyncio.create_task(pageserver.serve(page, AtHome(door, _operations(folder)), port))
    held = []
    try:
        for _ in range(50):
            with contextlib.suppress(OSError):
                held.append(await asyncio.open_connection("127.0.0.1", port))
                break
            await asyncio.sleep(0.1)
        for _ in range(3 * pageserver.MOST_CONNECTIONS):
            held.append(await asyncio.open_connection("127.0.0.1", port))
        browser = Browser(types.SimpleNamespace(port=port), page)
        assert (await browser.ask("/", method="GET"))[0] == 200
        await browser.sign_in()
        await browser.http.close()

        async def is_open(reader) -> bool:
            try:
                await asyncio.wait_for(reader.read(1), 0.5)
            except TimeoutError:
                return True
            except ConnectionError:
                pass
            return False

        still = await asyncio.gather(*(is_open(reader) for reader, _ in held))
        assert 0 < sum(still) < pageserver.MOST_CONNECTIONS and not any(still[: pageserver.MOST_CONNECTIONS])
        # What the web server cannot read is not repeated in the log.
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=ssl._create_unverified_context())
        writer.write(b"GET / HTTP/9.SENTINEL\r\n\r\n")
        assert b" 400 " in await reader.readline()
        writer.close()
        assert "SENTINEL" not in caplog.text
    finally:
        for _, writer in held:
            writer.close()
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)


async def test_a_failure_says_nothing_about_what_was_typed(folder, door, caplog):
    async def sign_in(*given):
        raise RuntimeError(f"broke on {given}")

    page = access.load(folder)
    server = TestServer(make_app(page, AtHome(door, _operations(folder, sign_in=sign_in))), scheme="https")
    await server.start_server(ssl=page.tls())
    browser = Browser(server, page)
    await browser.sign_in()
    found = (await browser.ask("/call/look_at_console", {"base": "first", "address": "192.0.2.3"}))[1]
    login = {"base": "first", "draft": found["draft"], "username": "bot", "password": "SENTINEL-typed"}
    status, said, _ = await browser.ask("/call/sign_in_to_console", login)
    await browser.http.close()
    await server.close()
    assert (status, said["error"]) == (500, "failed")
    assert "SENTINEL" not in str(said) + caplog.text and "RuntimeError" in caplog.text


# -- the terminal and the supervisor ------------------------------------------


class Person(Terminal):
    def __init__(self, *replies) -> None:
        self.replies, self.heard = list(replies), []

    def say(self, text: str = "") -> None:
        self.heard.append(text)

    def ask(self, question: str, default: str = "") -> str:
        for reply in self.replies:
            if reply[0] in question:
                self.replies.remove(reply)
                return reply[1]
        return default

    def secret(self, question: str) -> str:
        return self.ask(question)

    @property
    def screen(self) -> str:
        return "\n".join(self.heard)


def test_the_terminal_says_how_to_open_the_page_and_can_choose_its_password(tmp_path):
    person = Person(("like to do", "2"))
    assert PageQuestions(person, tmp_path).run() == 0
    page = access.load(tmp_path)
    assert page.url in person.screen and "-p 8443:8443" in person.screen and "Nobody has chosen" in person.screen
    assert page.fingerprint[:32] in person.screen and page.fingerprint[32:] in person.screen
    assert page.is_password(re.search(r"Password:  (\S+)", person.screen)[1])


def test_an_own_password_has_to_be_long_and_typed_twice(folder):
    person = Person(
        ("like to do", "3"),
        ("strong password", "n"),
        ("Password", "short"),
        ("Password", "long enough by far"),
        ("again", "something else"),
        ("Password", "long enough by far"),
        ("again", "long enough by far"),
    )
    PageQuestions(person, folder).run()
    assert access.load(folder).is_password("long enough by far")
    assert "long enough by far" not in person.screen


async def test_the_terminal_always_gets_you_back_in(folder, door):
    person = Person(("like to do", "2"))
    PageQuestions(person, folder).run()
    await door.with_code(re.search(r"One-time code:  (\S+)", person.screen)[1])
    person = Person(("like to do", "3"))
    PageQuestions(person, folder).run()
    await door.with_password(re.search(r"Password:  (\S+)", person.screen)[1])
    before = access.load(folder)
    given = (
        ("address", "192.168.1.500"),
        ("address", "8.8.8.8"),
        ("Use it anyway", "n"),
        ("address", "unifi.example.com"),
    )
    PageQuestions(Person(("like to do", "4"), *given), folder).run()
    after = access.load(folder)
    assert after.url == "https://unifi.example.com:8443" and after.fingerprint != before.fingerprint
    assert after.password == before.password


def test_a_password_that_was_not_saved_is_not_shown(folder, monkeypatch):
    before, held = (folder / "page.json").read_bytes(), home.locked
    monkeypatch.setattr(home, "locked", lambda config_dir, wait=5: held(config_dir, 0.05))
    person = Person(("like to do", "3"))
    with held(folder), pytest.raises(home.Busy):
        PageQuestions(person, folder).run()
    assert "Password:" not in person.screen and (folder / "page.json").read_bytes() == before


def test_going_back_changes_nothing(folder):
    before = (folder / "page.json").read_bytes()
    for choice in ("1", "3", "4"):
        PageQuestions(Person(("like to do", choice), ("strong password", "n")), folder).run()
        assert (folder / "page.json").read_bytes() == before


def test_a_page_file_that_cannot_be_used_can_be_made_new(folder):
    home.write_private(folder / "page.json", {"address": "192.0.2.50:8443"})
    with pytest.raises(home.SettingsError, match="not complete"):
        access.load(folder)
    settings = (folder / "home.json").read_bytes()
    person = Person()
    PageQuestions(person, folder).run()
    assert access.load(folder).is_password(re.search(r"Password:  (\S+)", person.screen)[1])
    assert (folder / "home.json").read_bytes() == settings


async def test_the_page_is_there_from_the_first_start_and_sets_up_the_home(tmp_path, monkeypatch):
    """The real page process, beside servers that are only pretended."""
    monkeypatch.setattr(access, "SCRYPT", REAL_COST)
    monkeypatch.setattr(home, "PRODUCTS", products_on_free_ports())
    (tmp_path / "config").mkdir()
    config = Config(tmp_path / "config")
    config.file.unlink()
    port = _free_port()
    async with Running(config, tmp_path) as running:
        fake = running.supervisor._command
        running.supervisor._command = lambda module: (
            [sys.executable, "-m", module] if module == "unifi_mcp_home.page" else fake(module)
        )
        running.supervisor._page_port = port
        await running.until(lambda: (running.status().get("page") or {}).get("state") == "running")
        assert running.status()["state"] == "waiting" and running.status()["page"]["url"] == access.ANYWHERE
        page, url, token = access.load(config.folder), f"https://127.0.0.1:{port}", ""
        pin = aiohttp.Fingerprint(bytes.fromhex(page.fingerprint))

        async def ask(path: str, body: dict) -> dict:
            headers = {"Origin": url, "X-Session": token}
            async with aiohttp.ClientSession() as http:
                async with http.post(url + path, json=body, headers=headers, ssl=pin) as answer:
                    return await answer.json()

        way = None
        async with asyncio.timeout(20):
            while way is None:
                try:
                    way = (await ask("/way-in", {}))["way"]
                except aiohttp.ClientError:
                    await asyncio.sleep(0.1)
        assert way == "first"
        token = (await ask("/first-password", {"password": PASSWORD}))["session"]
        shown = await ask("/call/settings", {})
        assert (shown["base"], shown["relay"], shown["consoles"]) == ("", None, [])

        config.save()  # What adding a console and linking would have saved.
        await running.until(lambda: running.status()["state"] == "connected")
        change = {"base": "first", "apps": {"network": {"limit": "change", "doors": False}}}
        saved = await ask("/call/set_limits", change)
        await running.until(
            lambda: running.status()["settings"] == saved["base"] and running.status()["state"] == "connected"
        )
        now = await ask("/call/status_now", {})
        assert (now["base"], now["running"], now["state"]) == (saved["base"], saved["base"], "connected")
        assert running.status()["page"]["restarts"] == 0, "whoever saved stays signed in"
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)


async def test_a_page_that_cannot_start_does_not_touch_the_servers(tmp_path, monkeypatch):
    monkeypatch.setattr(home, "PRODUCTS", products_on_free_ports())
    (tmp_path / "config").mkdir()
    config = Config(tmp_path / "config")
    home.write_private(config.folder / "page.json", {"address": "x"})
    async with Running(config, tmp_path) as running:
        await running.until(lambda: running.status()["state"] == "connected")
        assert running.status()["page"]["state"] == "error"


# -- the bots that reach this home --------------------------------------------

BOT = {
    "id": "k1",
    "kind": "bot",
    "name": "Helper",
    "publisher": "claude.ai",
    "level": "look",
    "added": 1,
    "used": None,
    "yours": True,
}
ADDRESS = "https://a-relay-with-quite-a-long-name-of-its-own.somebody.workers.dev/oauth/mcp"


def _asking(folder, answer) -> tuple[Operations, list]:
    """Operations for which the relay gives *answer*, and what it was asked."""
    asked = []

    async def ask_relay(relay, what):
        asked.append((relay["token"], what))
        return answer

    return _operations(folder, ask_relay=ask_relay), asked


async def test_it_shows_what_the_relay_says_reaches_this_home(folder):
    work, asked = _asking(
        folder,
        {"address": ADDRESS, "master_key": True, "connections": [{**BOT, "name": "A\u202eb" + "c" * 90}], "x": 1},
    )
    shown = await work.call(_someone(), "connections", {})
    assert shown == {
        "address": ADDRESS,
        "master_key": True,
        "connections": [{**BOT, "name": "Ab" + "c" * 58}],
    }
    assert asked == [("SENTINEL-relay", {"do": "list"})]
    assert work.is_passive("connections") and work.is_passive("connection_added")
    assert not work.is_passive("end_connection")


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"connections": {}},
        {"address": "javascript:alert(1)", "connections": []},
        {"address": "http://relay.example/oauth/mcp", "connections": []},
        *({"address": ADDRESS, "connections": [{**BOT, **wrong}]} for wrong in ({"level": "all"}, {"kind": "home"})),
        *({"address": ADDRESS, "connections": [{**BOT, **wrong}]} for wrong in ({"level": []}, {"kind": {}})),
        *({"address": ADDRESS, "connections": [{**BOT, **wrong}]} for wrong in ({"added": "1"}, {"used": True})),
        *({"address": ADDRESS, "connections": [{**BOT, **wrong}]} for wrong in ({"id": ""}, {"id": 1}, {"id": "a\n"})),
        {"address": ADDRESS, "connections": ["bot"]},
    ],
)
async def test_an_answer_it_does_not_understand_is_not_shown(folder, answer):
    with pytest.raises(Problem, match="does not understand"):
        await _asking(folder, answer)[0].call(_someone(), "connections", {})


async def test_what_is_done_about_a_bot_goes_to_the_relay(folder):
    before = (folder / "home.json").read_bytes()
    made = {"id": "p1", "address": ADDRESS, "code": "ABCD-EFGH", "expires_at": 5}
    work, asked = _asking(folder, made)
    someone = _someone()
    shown = await work.call(someone, "add_connection", {"name": " Helper ", "level": "look"})
    assert shown == {"id": "p1", "address": ADDRESS, "code": "ABCD-EFGH"}
    assert await work.call(someone, "set_connection_level", {"id": "k1", "level": "disrupt"}) == {}
    assert await work.call(someone, "rename_connection", {"id": "k1", "name": "Butler"}) == {}
    assert await work.call(someone, "end_connection", {"id": "k1"}) == {}
    assert [what for _, what in asked] == [
        {"do": "add", "name": "Helper", "level": "look"},
        {"do": "level", "id": "k1", "level": "disrupt"},
        {"do": "rename", "id": "k1", "name": "Butler"},
        {"do": "end", "id": "k1"},
    ]
    assert (folder / "home.json").read_bytes() == before, "nothing at home changes, so no server restarts"


@pytest.mark.parametrize(
    ("said", "state"),
    [
        ({"state": "open", "grant": None}, "open"),
        ({"state": "used", "grant": {"state": "pending", "signed_in": False}}, "approved"),
        ({"state": "used", "grant": {"state": "active", "signed_in": True}}, "done"),
        ({"state": "used", "grant": {"state": "revoked", "signed_in": True}}, "over"),
        ({"state": "expired", "grant": None}, "over"),
        ({"state": "void", "grant": None}, "over"),
        ({}, "over"),
    ],
)
async def test_it_tells_what_became_of_a_code(folder, said, state):
    work, asked = _asking(folder, said)
    assert await work.call(_someone(), "connection_added", {"id": "p1"}) == {"state": state}
    assert await work.call(_someone(), "stop_adding", {"id": "p1"}) == {"state": state}
    assert [what["do"] for _, what in asked] == ["added", "stop"]


async def test_the_relay_is_not_asked_for_what_cannot_be(folder):
    work, asked = _asking(folder, {})
    for name, given, kind in [
        ("add_connection", {"name": " ", "level": "look"}, Problem),
        ("add_connection", {"name": "x" * 61, "level": "look"}, Problem),
        ("add_connection", {"name": "Helper", "level": "doors"}, BadRequest),
        ("set_connection_level", {"id": "k1", "level": "off"}, BadRequest),
        ("rename_connection", {"id": "k1", "name": ""}, Problem),
    ]:
        with pytest.raises(kind):
            await work.call(_someone(), name, given)
    settings = home.read_json(folder / "home.json")
    del settings["relay"]
    home.write_private(folder / "home.json", settings)
    with pytest.raises(Problem, match="Link this home"):
        await work.call(_someone(), "connections", {})
    assert not asked


@pytest.mark.parametrize(
    "wrong",
    [
        *({"address": address} for address in (None, 1, "http://relay.example/oauth/mcp", "https://relay.example/x")),
        *({"code": code} for code in (None, "", "short", "A" * 65, "ABCD EFGH", ["ABCD-EFGH"])),
        *({"id": id} for id in (None, "", 5)),
    ],
)
async def test_a_code_it_does_not_understand_is_not_shown(folder, wrong):
    made = {"id": "p1", "address": ADDRESS, "code": "ABCD-EFGH", **wrong}
    with pytest.raises(Problem, match="does not understand"):
        await _asking(folder, made)[0].call(_someone(), "add_connection", {"name": "Helper", "level": "look"})


async def test_it_says_when_bots_cannot_sign_in(folder):
    work, _ = _asking(folder, {"address": None, "master_key": False, "connections": []})
    shown = await work.call(_someone(), "connections", {})
    assert shown == {"address": None, "master_key": False, "connections": []}


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0.001)


async def test_shutting_someone_out_ends_the_codes(folder, door, monkeypatch):
    monkeypatch.setattr(operations, "TRY_AGAIN", 0)
    asked, says = [], [connections.TryLater("away"), connections.TryLater("away")]

    async def ask_relay(_relay, what):
        asked.append(what["do"])
        if says:
            raise says.pop()
        return {}

    work = _operations(folder, ask_relay=ask_relay)
    devices.turn_on(folder, "https://relay.example")
    for shut_out in (("remove_device", {"device": "none"}), ("turn_off_away", {})):
        await work.call(_someone(), *shut_out)
        await _settle()
    assert asked == ["stop_all"] * 4, "it goes on until the relay has done it"

    asked.clear()
    session = await door.with_password(PASSWORD)
    given = {"current": PASSWORD, "new": "another good password"}

    async def body():
        return given

    status, _ = await AtHome(door, work).answer("/password", Ask(session, body))
    await _settle()
    assert (status, asked) == (200, ["stop_all"])


async def test_no_code_is_made_while_someone_is_shut_out(folder):
    asked, go_on = [], asyncio.Event()

    async def ask_relay(_relay, what):
        asked.append(what["do"])
        await go_on.wait()
        return {"id": "p1", "address": ADDRESS, "code": "ABCD-EFGH"}

    work = _operations(folder, ask_relay=ask_relay)
    add = ("add_connection", {"name": "Helper", "level": "look"})
    first = asyncio.create_task(work.call(_someone(), *add))
    second = asyncio.create_task(work.call(_someone(), *add))
    while not asked:
        await asyncio.sleep(0.001)
    work.end_codes()
    go_on.set()
    assert (await first)["id"] == "p1"
    with pytest.raises(Problem, match="ended just now"):
        await second
    await _settle()
    assert asked == ["add", "stop_all"], "what was made before is ended, and nothing is made after"


@pytest.mark.parametrize("no", [LinkProblem("too old"), connections.NotUnderstood()])
async def test_a_relay_that_says_no_is_not_asked_again(folder, no):
    asked = []

    async def ask_relay(_relay, what):
        asked.append(what["do"])
        raise no

    _operations(folder, ask_relay=ask_relay).end_codes()
    await _settle()
    assert asked == ["stop_all"]
