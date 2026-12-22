"""The guided setup, answered by a scripted person, against real local TLS servers where it matters."""

from __future__ import annotations

import ssl
import subprocess

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from unifi_core.policy_gate import PolicyGateChecker
from unifi_mcp_home import console, relay_link, setup
from unifi_mcp_home import settings as home
from unifi_mcp_home.console import Console, ConsoleProblem, SignInRefused
from unifi_mcp_home.relay_link import LinkProblem
from unifi_mcp_home.supervisor import server_environment

CODE = "HOME-ABCD-EFGH-IJKL-MNOP"
LINKED = {"url": "https://relay.example", "token": "SENTINEL-token", "location_name": "Home"}


class Person(setup.Terminal):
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


def _setup(person: Person, folder, **parts) -> setup.Setup:
    async def look_at(address):
        return {"192.0.2.1": GATEWAY, "192.0.2.2": RECORDER}[address]

    async def sign_in(found, _username, _password):
        return RUNS[found]

    async def link(_relay, _code):
        return dict(LINKED)

    parts = {"look_at": look_at, "sign_in": sign_in, "link": link, "pause": 0, **parts}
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
    assert (network.product.name, network.changes, network.consoles) == ("network", False, {})
    assert network.login["UNIFI_NETWORK_PASSWORD"] == 'p "a" #1\' ='
    assert network.login["UNIFI_NETWORK_SSL_FINGERPRINT"] == "a" * 64
    assert network.login["UNIFI_NETWORK_CONSOLE_IDENTITY"] == GATEWAY.identity
    assert all(path.stat().st_mode & 0o077 == 0 for path in tmp_path.iterdir())
    assert 'p "a"' not in person.screen and "SENTINEL" not in person.screen


async def test_apps_on_separate_consoles_and_one_on_both(tmp_path):
    person = _first(
        ("another console", "y"),
        ("address", "192.0.2.1"),  # the same one again is turned away
        ("address", "192.0.2.2"),
        ("Password", "other"),
        ("InnerSpace", "y"),
        ("Allow changes in Access", "y"),
    )
    assert await _setup(person, tmp_path).run() == 0
    assert "You already added that console." in person.heard
    products = {item.product.name: item for item in home.load(tmp_path).products}
    assert list(products) == ["network", "protect", "access", "innerspace"]
    assert products["protect"].login["UNIFI_PROTECT_HOST"] == "192.0.2.2"
    assert products["protect"].login["UNIFI_PROTECT_USERNAME"] == "bot", "the last username is suggested"
    assert products["innerspace"].login["UNIFI_INNERSPACE_CONSOLE_NAME"] == "main-house"
    assert products["innerspace"].consoles["recorder"]["UNIFI_HOST"] == "192.0.2.2"
    assert (products["access"].changes, products["access"].doors) == (True, False)


@pytest.mark.parametrize(("changes", "doors"), [(False, False), (True, False), (True, True)])
async def test_unlocking_doors_is_its_own_choice(tmp_path, monkeypatch, changes, doors):
    answers = [("Allow changes in Access", "y" if changes else "n"), ("unlocking doors", "y" if doors else "n")]
    person = _first(*answers)
    person.replies[1] = ("address", "192.0.2.2")
    await _setup(person, tmp_path).run()
    assert ("lets someone into your home" in person.screen) is changes
    access = next(item for item in home.load(tmp_path).products if item.product.name == "access")
    for key, value in server_environment(access, "t", tmp_path).items():
        if key.startswith("UNIFI_"):
            monkeypatch.setenv(key, value)
    gate = PolicyGateChecker("ACCESS", {"door": "doors", "visitor": "visitors"})
    assert gate.check("door", "update") is doors
    assert gate.check("visitor", "create") is changes


async def test_a_wrong_login_can_be_tried_again_and_then_the_address(tmp_path):
    tries = []

    async def sign_in(found, username, password):
        tries.append((found.host, password))
        if password != "right":
            raise SignInRefused("The console did not accept that username and password.")
        return ["network"]

    person = Person(
        ("Home code", CODE),
        ("relay's address", "relay.example"),
        *[("address", "192.0.2.1"), *[("Username", "bot"), ("Password", "wrong")] * 3],
        *[("address", "192.0.2.1"), ("Username", "bot"), ("Password", "right")],
    )
    assert await _setup(person, tmp_path, sign_in=sign_in).run() == 0
    assert [password for _, password in tries] == ["wrong"] * 3 + ["right"]
    assert home.load(tmp_path).products[0].login["UNIFI_NETWORK_PASSWORD"] == "right"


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
    before = (tmp_path / "network.env").read_text()

    async def never(*_):
        raise AssertionError("nothing should be asked of the relay or the console")

    again = Person(("Allow changes in Network", "y"))
    assert await _setup(again, tmp_path, link=never, look_at=never, sign_in=never).run() == 0
    assert (tmp_path / "network.env").read_text() == before
    assert home.load(tmp_path).products[0].changes is True
    third = Person()
    await _setup(third, tmp_path, link=never, look_at=never, sign_in=never).run()
    assert home.load(tmp_path).products[0].changes is True, "the current choice is the suggestion"


async def test_a_new_set_of_consoles_replaces_the_old_one(tmp_path):
    first = _first(("another console", "y"), ("address", "192.0.2.2"), ("Password", "x"), ("InnerSpace", "y"))
    await _setup(first, tmp_path).run()
    assert (tmp_path / "innerspace.d" / "recorder.env").exists()
    again = Person(("logins again", "y"), ("address", "192.0.2.1"), ("Username", "bot"), ("Password", "x"))
    await _setup(again, tmp_path).run()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["network.env", "products.json", "relay.json"]


@pytest.mark.parametrize(
    ("status", "words", "code"),
    [
        ({"state": "connected", "detail": ""}, "Connected.", 0),
        ({"state": "offline", "detail": "your relay cannot be reached"}, "Not connected yet: your relay", 1),
        ({"state": "refused", "detail": "run setup again"}, "run setup again", 1),
        (None, "not running yet", 0),
    ],
)
async def test_it_says_whether_it_worked(tmp_path, status, words, code):
    person = _first()
    assert await _setup(person, tmp_path, status=lambda: status).run() == code
    assert words in person.screen


# -- the home code and the relay ----------------------------------------------


@pytest.mark.parametrize(
    ("text", "relay"),
    [
        (CODE, None),
        (f"relay.example/{CODE}", "https://relay.example"),
        (f" https://Relay.Example/#{CODE.lower()} ", "https://relay.example"),
        (f"{CODE} relay.example:8443", "https://relay.example:8443"),
        ("home abcd efgh ijkl mnop", None),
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
            await relay_link.link(str(server.make_url("")).rstrip("/"), CODE)
    assert reached == [{"code": CODE}] and CODE not in str(problem.value)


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


def _console_app(logins: list, login_status: int = 200) -> web.Application:
    async def system(_):
        return web.json_response(
            {"mac": "020000000001", "name": "My\x1b[31m House", "hardware": {"shortname": "UDMPROSE"}}
        )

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
        with pytest.raises(ConsoleProblem):
            await console.sign_in(found, "bot", "secret")
        assert logins == []
    finally:
        await other.close()


@pytest.mark.parametrize(("status", "words"), [(403, "did not accept"), (429, "Wait a few"), (499, "second step")])
async def test_a_refused_login_says_why(certificates, status, words):
    server = TestServer(_console_app([], status), scheme="https")
    await server.start_server(ssl=certificates[0])
    try:
        found = await console.look_at(f"127.0.0.1:{server.port}")
        with pytest.raises(SignInRefused, match=words) as problem:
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


@pytest.mark.parametrize("text", ["", "ftp://x", "me@host", "host:port", "host:0"])
def test_an_address_that_cannot_be_used_is_explained(text):
    with pytest.raises(ConsoleProblem):
        console.parse_address(text)
