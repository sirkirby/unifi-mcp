"""Serve the page and its operations over TLS, to a browser that opened it at this device and to nothing else."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import signal
import socket
from collections.abc import Awaitable, Callable
from importlib import resources

from aiohttp import web

from unifi_mcp_home.page import access
from unifi_mcp_home.page.door import Door, NeedsCode, NotSignedIn, Refused, Wait
from unifi_mcp_home.page.operations import BadRequest, Operations, Outdated, Problem

logger = logging.getLogger("unifi-mcp-home")

FILES = {
    "/": ("index.html", "text/html"),
    "/page.css": ("page.css", "text/css"),
    "/page.js": ("page.js", "text/javascript"),
}
# A header, not a cookie: browsers send a cookie to every port of an address, so to other apps on the same device too.
SESSION = "X-Session"
MAX_BODY = 64 * 1024
# A browser opens a handful. Each one that is encrypted costs about 300 KB, also before anyone signed in.
MOST_CONNECTIONS = 64
QUIET = 60
BODY_TIMEOUT = 10
# No Strict-Transport-Security: with it a browser would not let anyone past the certificate this container signs itself.
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
        "form-action 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "require-trusted-types-for 'script'; trusted-types 'none'"
    ),
    "Cache-Control": "no-store",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Server": "unifi-mcp",
}


def _answer(status: int, body: dict) -> web.Response:
    return web.json_response(body, status=status)


def _problem(status: int, kind: str, message: str, **more: object) -> web.Response:
    return _answer(status, {"error": kind, "message": message, **more})


class Listener(socket.socket):
    """Holds at most MOST_CONNECTIONS open, and lets go of the oldest for a new one.

    It counts them before they are encrypted, which is what costs memory. The newest counts because someone who only
    wants to keep others out would hold on to old ones.
    """

    def __init__(self, port: int) -> None:
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # Docker publishes this only at the address the person gave it.
        self.bind(("0.0.0.0", port))
        self._open: list[socket.socket] = []

    def accept(self) -> tuple[socket.socket, object]:
        connection, address = super().accept()
        self._open = [one for one in self._open if one.fileno() != -1]
        while len(self._open) >= MOST_CONNECTIONS:
            with contextlib.suppress(OSError):
                # Its owner, the event loop, sees the end of it and closes it.
                self._open.pop(0).shutdown(socket.SHUT_RDWR)
        self._open.append(connection)
        return connection, address


class Sparingly:
    """Says each thing in the log once a minute at most, for what anyone on the network can cause."""

    def __init__(self) -> None:
        self._more: dict[str, int] = {}

    def warn(self, what: str) -> None:
        if what in self._more:
            self._more[what] += 1
            return
        logger.warning("%s", what)
        self._more[what] = 0
        asyncio.get_running_loop().call_later(QUIET, self._sum_up, what)

    def _sum_up(self, what: str) -> None:
        if more := self._more.pop(what):
            logger.warning("%s: %s more times since then", what, more)


def make_app(page: access.PageSettings, door: Door, operations: Operations) -> web.Application:
    log = Sparingly()
    said_code = False

    @web.middleware
    async def guard(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]):
        try:
            response = _refusal(request) or await handler(request)
        except web.HTTPException as error:
            response = _problem(error.status, "bad_request", "There is nothing here.")
        except NotSignedIn:
            response = _problem(401, "signed_out", "You were signed out. Sign in again.")
        except Wait as problem:
            response = _problem(429, "wait", str(problem), seconds=problem.seconds)
        except NeedsCode as problem:
            say_code()
            response = _problem(403, "code", str(problem))
        except Refused as problem:
            response = _problem(403, "refused", str(problem))
        except BadRequest as problem:
            response = _problem(400, "bad_request", str(problem))
        except Outdated as problem:
            response = _problem(409, "outdated", str(problem))
        except Problem as problem:
            response = _problem(422, "problem", str(problem))
        except access.home.SettingsError as problem:
            response = _problem(503, "busy", str(problem))
        except (TimeoutError, ConnectionError):
            response = _problem(408, "bad_request", "The request did not arrive.")
        except Exception as error:
            # Its text could hold what was typed.
            log.warn(f"The control page failed on a request ({type(error).__name__})")
            response = _problem(500, "failed", "Something went wrong. Nothing was saved. Reload the page.")
        response.headers.update(HEADERS)
        return response

    def _refusal(request: web.Request) -> web.Response | None:
        """Turn away whatever this page did not send itself, before it is read or counted as a guess."""
        hosts = request.headers.getall("Host", [])
        if len(hosts) != 1 or not page.answers_to(hosts[0]):
            # Another name for this device may belong to someone else's page.
            return _problem(
                421,
                "bad_request",
                "Open the page at this device's own address, such as https://192.168.1.50:8443. To use a name of your "
                "own, add it with: docker exec -it unifi-mcp page",
            )
        if request.method in ("GET", "HEAD"):
            return None
        if request.headers.getall("Origin", []) != [f"https://{hosts[0]}"]:
            return _problem(403, "bad_request", "Only the page itself can ask that.")
        if request.headers.getall("Content-Type", []) != ["application/json"]:
            return _problem(415, "bad_request", "Only JSON is understood here.")
        return None

    async def body(request: web.Request) -> dict:
        async with asyncio.timeout(BODY_TIMEOUT):
            raw = await request.read()
        try:
            given = json.loads(raw)
            # JSON can hold halves of characters, which are no text and cannot be hashed or saved.
            json.dumps(given, ensure_ascii=False).encode()
        except (ValueError, RecursionError):
            given = None
        if not isinstance(given, dict):
            raise BadRequest("That is not a JSON object.")
        return given

    def texts(given: dict, *names: str) -> list[str]:
        if set(given) != set(names) or not all(isinstance(text, str) and len(text) <= 1000 for text in given.values()):
            raise BadRequest(f"This takes {' and '.join(names)}.")
        return [given[name] for name in names]

    def file(name: str, kind: str) -> Callable[[web.Request], Awaitable[web.Response]]:
        content = resources.files("unifi_mcp_home.page").joinpath("files", name).read_bytes()

        async def send(_request: web.Request) -> web.Response:
            return web.Response(body=content, content_type=kind, charset="utf-8")

        return send

    async def let_in(entering: Awaitable[str], how: str) -> web.Response:
        try:
            token = await entering
        except Refused:
            log.warn(f"Someone was refused at the control page ({how})")
            raise
        logger.info("Someone signed in to the control page (%s)", how)
        return _answer(200, {"session": token})

    def say_code() -> None:
        nonlocal said_code
        if not said_code:
            said_code = True
            # Whoever can read the log can read the settings too, so this tells them nothing they could not take.
            logger.info("To choose the control page's first password, use this code: %s", door.setup_code)

    async def way_in(_request: web.Request) -> web.Response:
        way = await asyncio.to_thread(door.way_in)
        if way == "code":
            say_code()
        return _answer(200, {"way": way})

    def session_of(request: web.Request) -> str:
        """The token that was sent. Every real one is plain letters."""
        token = request.headers.get(SESSION, "")
        if not token.isascii():
            raise NotSignedIn
        return token

    async def first_password(request: web.Request) -> web.Response:
        given = texts(await body(request), "password", "code")
        # Behind a proxy, whoever is asking cannot be seen. This helps where it can: what counts is to be first.
        passed_on = any(name in request.headers for name in ("Forwarded", "X-Forwarded-For"))
        at_home = not passed_on and not access.is_public(request.remote or "")
        return await let_in(door.first_password(*given, at_home), "first password")

    async def with_password(request: web.Request) -> web.Response:
        return await let_in(door.with_password(*texts(await body(request), "password")), "password")

    async def with_code(request: web.Request) -> web.Response:
        return await let_in(door.with_code(*texts(await body(request), "code")), "one-time code")

    async def change_password(request: web.Request) -> web.Response:
        token = session_of(request)
        door.session(token)
        await door.change_password(token, *texts(await body(request), "current", "new"))
        logger.info("The control page's password was changed")
        return _answer(200, {})

    async def sign_out(request: web.Request) -> web.Response:
        door.sign_out(session_of(request))
        return _answer(200, {})

    async def call(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        session = door.session(session_of(request), active=not operations.is_passive(name))
        return _answer(200, await operations.call(session, name, await body(request)))

    app = web.Application(middlewares=[guard], client_max_size=MAX_BODY)
    for path, (name, kind) in FILES.items():
        app.router.add_get(path, file(name, kind))
    app.router.add_post("/way-in", way_in)
    app.router.add_post("/first-password", first_password)
    app.router.add_post("/sign-in", with_password)
    app.router.add_post("/sign-in-with-code", with_code)
    app.router.add_post("/sign-out", sign_out)
    app.router.add_post("/password", change_password)
    app.router.add_post("/call/{name}", call)
    return app


async def serve(page: access.PageSettings, door: Door, operations: Operations, port: int) -> None:
    """Until it is stopped."""
    # What the web server itself has to say is about requests it could not read, with what was in them.
    logging.getLogger("aiohttp.server").disabled = True
    runner = web.AppRunner(make_app(page, door, operations), access_log=None, keepalive_timeout=20, shutdown_timeout=2)
    await runner.setup()
    done = asyncio.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(number, done.set)
    try:
        await web.SockSite(runner, Listener(port), ssl_context=page.tls()).start()
        logger.info("The control page is on at %s", page.url)
        await done.wait()
    finally:
        await runner.cleanup()
