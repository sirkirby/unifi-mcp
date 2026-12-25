"""Serve the page and its operations over TLS, to a browser that opened it at its own address and to nothing else."""

from __future__ import annotations

import asyncio
import json
import logging
import signal
from collections.abc import Awaitable, Callable
from importlib import resources

from aiohttp import web

from unifi_mcp_home.page import access
from unifi_mcp_home.page.door import Door, NotSignedIn, Refused, Wait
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


def make_app(page: access.PageSettings, door: Door, operations: Operations) -> web.Application:
    """The page at one address. Another address needs another app."""
    own_origin = page.url
    own_host = own_origin.removeprefix("https://")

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
            logger.error("The control page failed on a request (%s)", type(error).__name__)
            response = _problem(500, "failed", "Something went wrong. Nothing was saved. Reload the page.")
        response.headers.update(HEADERS)
        return response

    def _refusal(request: web.Request) -> web.Response | None:
        """Turn away whatever this page did not send itself, before it is read or counted as a guess."""
        if request.headers.getall("Host", []) != [own_host]:
            # Another name for this device may belong to someone else's page.
            return _problem(421, "bad_request", "Open the page at the address it was set up with.")
        if request.method in ("GET", "HEAD"):
            return None
        if request.headers.getall("Origin", []) != [own_origin]:
            return _problem(403, "bad_request", "Only the page itself can ask that.")
        if request.headers.getall("Content-Type", []) != ["application/json"]:
            return _problem(415, "bad_request", "Only JSON is understood here.")
        return None

    async def body(request: web.Request) -> dict:
        async with asyncio.timeout(BODY_TIMEOUT):
            raw = await request.read()
        try:
            given = json.loads(raw)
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
            logger.warning("Someone was refused at the control page (%s)", how)
            raise
        logger.info("Someone signed in to the control page (%s)", how)
        return _answer(200, {"session": token})

    async def with_password(request: web.Request) -> web.Response:
        return await let_in(door.with_password(*texts(await body(request), "password")), "password")

    async def with_code(request: web.Request) -> web.Response:
        return await let_in(door.with_code(*texts(await body(request), "code")), "one-time code")

    async def change_password(request: web.Request) -> web.Response:
        token = request.headers.get(SESSION, "")
        door.session(token)
        await door.change_password(token, *texts(await body(request), "current", "new"))
        logger.info("The control page's password was changed")
        return _answer(200, {})

    async def sign_out(request: web.Request) -> web.Response:
        door.sign_out(request.headers.get(SESSION, ""))
        return _answer(200, {})

    async def call(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        session = door.session(request.headers.get(SESSION, ""), active=not operations.is_passive(name))
        return _answer(200, await operations.call(session, name, await body(request)))

    app = web.Application(middlewares=[guard], client_max_size=MAX_BODY)
    for path, (name, kind) in FILES.items():
        app.router.add_get(path, file(name, kind))
    app.router.add_post("/sign-in", with_password)
    app.router.add_post("/sign-in-with-code", with_code)
    app.router.add_post("/sign-out", sign_out)
    app.router.add_post("/password", change_password)
    app.router.add_post("/call/{name}", call)
    return app


async def serve(page: access.PageSettings, door: Door, operations: Operations, port: int) -> None:
    """Until it is stopped."""
    runner = web.AppRunner(make_app(page, door, operations), access_log=None, keepalive_timeout=20)
    await runner.setup()
    done = asyncio.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(number, done.set)
    try:
        # Docker publishes this only at the address the person gave it.
        await web.TCPSite(runner, "0.0.0.0", port, ssl_context=page.tls(), shutdown_timeout=2).start()
        logger.info("The control page is on at %s", page.url)
        await done.wait()
    finally:
        await runner.cleanup()
