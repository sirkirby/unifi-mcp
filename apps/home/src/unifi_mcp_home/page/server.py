"""Serve the page and its operations over TLS, to a browser that opened it at this device and to nothing else."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import signal
import socket
from collections.abc import Awaitable, Callable
from importlib import resources

from aiohttp import web

from unifi_mcp_home.page import access
from unifi_mcp_home.page.asks import Ask, Asks, as_given, problem
from unifi_mcp_home.page.operations import BadRequest

logger = logging.getLogger("unifi-mcp-home")

FILES = {
    "/": ("index.html", "text/html"),
    "/page.css": ("page.css", "text/css"),
    "/page.js": ("page.js", "text/javascript"),
    "/bots.js": ("bots.js", "text/javascript"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/icon.png": ("icon.png", "image/png"),
}
# Which version of the files above this is. The page takes it along when it opens, and asks again now and then, to say
# when it is an old one.
EDITION = "/edition.js"
# A header, not a cookie: browsers send a cookie to every port of an address, so to other apps on the same device too.
SESSION = "X-Session"
MAX_BODY = 64 * 1024
# A browser opens a handful. Each one that is encrypted costs about 300 KB, also before anyone signed in.
MOST_CONNECTIONS = 64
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


def _read(name: str) -> bytes:
    return resources.files("unifi_mcp_home.page").joinpath("files", name).read_bytes()


def edition() -> str:
    files = b"".join(hashlib.sha256(_read(name)).digest() for name, _ in FILES.values())
    return f'export const EDITION = "{hashlib.sha256(files).hexdigest()}";\n'


def _answer(status: int, body: dict) -> web.Response:
    return web.json_response(body, status=status)


def _problem(status: int, kind: str, message: str) -> web.Response:
    return _answer(*problem(status, kind, message))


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


def make_app(page: access.PageSettings, asks: Asks) -> web.Application:
    @web.middleware
    async def guard(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]):
        try:
            response = _refusal(request) or await handler(request)
        except web.HTTPException as error:
            response = _problem(error.status, "bad_request", "There is nothing here.")
        except Exception as error:
            asks.log.warn(f"The control page failed on a request ({type(error).__name__})")
            response = _problem(500, "failed", "Something went wrong. Reload the page.")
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

    def file(content: bytes, kind: str) -> Callable[[web.Request], Awaitable[web.Response]]:
        async def send(_request: web.Request) -> web.Response:
            return web.Response(body=content, content_type=kind, charset=None if kind == "image/png" else "utf-8")

        return send

    async def ask(request: web.Request) -> web.Response:
        async def given() -> dict:
            async with asyncio.timeout(BODY_TIMEOUT):
                try:
                    return as_given(await request.read())
                except web.HTTPRequestEntityTooLarge:
                    raise BadRequest("That is more than this page sends.") from None

        # Behind a proxy, whoever is asking cannot be seen. This helps where it can: what counts is to be first.
        passed_on = any(name in request.headers for name in ("Forwarded", "X-Forwarded-For"))
        nearby = not passed_on and not access.is_public(request.remote or "")
        return _answer(*await asks.answer(request.path, Ask(request.headers.get(SESSION, ""), given, nearby)))

    app = web.Application(middlewares=[guard], client_max_size=MAX_BODY)
    for path, (name, kind) in FILES.items():
        app.router.add_get(path, file(_read(name), kind))
    app.router.add_get(EDITION, file(edition().encode(), "text/javascript"))
    app.router.add_post("/{path:.*}", ask)
    return app


async def serve(page: access.PageSettings, asks: Asks, port: int) -> None:
    """Until it is stopped."""
    # What the web server itself has to say is about requests it could not read, with what was in them.
    logging.getLogger("aiohttp.server").disabled = True
    runner = web.AppRunner(make_app(page, asks), access_log=None, keepalive_timeout=20, shutdown_timeout=2)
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
