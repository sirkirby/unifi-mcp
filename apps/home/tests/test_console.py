"""What the page works with: the record of what was chosen, the home code, and consoles over real TLS."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import pty
import ssl
import subprocess
import sys
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from unifi_mcp_home import answers, console, relay_link
from unifi_mcp_home import settings as home
from unifi_mcp_home.console import ConsoleFull, ConsoleProblem, KeyRefused, PortNotTrusted, SignInRefused
from unifi_mcp_home.page import access
from unifi_mcp_home.relay_link import LinkProblem

CODE = "HOME-ABCD-EFGH-IJKL-MNOP"

# -- the record ----------------------------------------------------------------


@pytest.mark.parametrize("name", ["SSL_FINGERPRINT", "API_SSL_FINGERPRINT"])
def test_a_certificate_the_server_cannot_use_is_refused(name):
    login = {"HOST": "192.0.2.1", "USERNAME": "bot", "PASSWORD": "x", name: "a" * 64}
    app = {"changes": False, "doors": False, "login": {f"UNIFI_ACCESS_{key}": login[key] for key in login}}
    home.check_products({"access": app})
    app["login"][f"UNIFI_ACCESS_{name}"] = "SENTINEL"
    with pytest.raises(home.SettingsError, match="fingerprint its server cannot use") as problem:
        home.check_products({"access": app})
    assert "SENTINEL" not in str(problem.value)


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


def _console_app(
    logins: list, login_status: int = 200, macs: list | None = None, login_answer: object = None
) -> web.Application:
    async def system(_):
        mac = macs.pop(0) if macs else "020000000001"
        return web.json_response({"mac": mac, "name": "My\x1b[31m House", "hardware": {"shortname": "UDMPROSE"}})

    async def login(request):
        logins.append(await request.json())
        return web.json_response(login_answer, status=login_status, headers={"X-CSRF-Token": "c"})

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


@pytest.mark.parametrize("command", ["page", "setup"])
def test_ctrl_c_at_a_question_stops_at_once(tmp_path, command):
    """The real command on a real terminal, with an answer after it that would choose a password. Older instructions
    call it ``setup``."""
    access.prepare(tmp_path)
    home.write_private(tmp_path / "home.json", {"id": "1"})
    before = (tmp_path / "page.json").read_bytes()
    code = f"""
import pathlib, sys
from unifi_mcp_home import settings, __main__ as cli
settings.CONFIG_DIR = pathlib.Path({str(tmp_path)!r})
sys.exit(cli.main([{command!r}]))
"""
    pid, terminal = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", code])
    seen = b""
    while b"What would you like to do?" not in seen:
        seen += os.read(terminal, 1024)
    os.write(terminal, b"\x03")
    time.sleep(0.5)
    try:
        os.write(terminal, b"\n\n")  # the answers someone might type before they notice
        while chunk := os.read(terminal, 1024):
            seen += chunk
    except OSError:
        pass  # The terminal closes when the command ends.
    _, result = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(result) == 1
    assert b"Stopped." in seen and (tmp_path / "page.json").read_bytes() == before
    assert b":8443" in seen and b"-p 8443:8443" in seen
    assert (b"on a web page now" in seen) is (command == "setup")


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
    (429, ConsoleFull, "not about your login"),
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


@pytest.mark.parametrize(
    ("answer", "logged"),
    [
        ({"code": "AUTHENTICATION_FAILED", "message": "SENTINEL"}, "with 403 (AUTHENTICATION_FAILED)"),
        ({"code": "SENTINEL-1 \n"}, "with 403 (no reason)"),
        ({"code": ["x"]}, "with 403 (no reason)"),
        ("text", "with 403 (no reason)"),
    ],
)
async def test_a_refused_login_leaves_the_consoles_reason_in_the_log(certificates, caplog, answer, logged):
    server = TestServer(_console_app([], 403, login_answer=answer), scheme="https")
    await server.start_server(ssl=certificates[0])
    try:
        with pytest.raises(SignInRefused):
            await console.sign_in(await console.look_at(f"127.0.0.1:{server.port}"), "bot", "SENTINEL")
    finally:
        await server.close()
    assert logged in caplog.text and "SENTINEL" not in caplog.text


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
