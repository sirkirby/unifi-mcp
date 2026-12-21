"""The Protect connection keeps its console session in memory, never on disk.

``uiprotect`` saves each login cookie to ``<user config dir>/ufp/unifi_protect.json``
(world-readable) and reuses it on the next login to the same address unless the
client is built with ``store_sessions=False``. These tests drive the real SDK
against a loopback fake console and check that nothing is written, that a saved
session is never consulted, and that an expired or rejected session still
recovers by logging in again.
"""

import time

import jwt
import orjson
import pytest
import uiprotect.api
from aiohttp import web
from aiohttp.test_utils import TestServer
from uiprotect import ProtectApiClient
from uiprotect.api import get_user_hash
from unifi_core.protect.managers import connection_manager as pcm
from yarl import URL

SIGNING_KEY = "fixture-signing-key-with-32-characters"
BOOTSTRAP = {
    "authUserId": "fixture-user",
    "accessKey": "fixture-key",
    "lastUpdateId": "fixture-update",
    "nvr": {
        "id": "fixture-nvr",
        "modelKey": "nvr",
        "version": "5.0.0",
        "timezone": "UTC",
        "hosts": ["127.0.0.1"],
        "ports": {"rtsp": 7447, "rtsps": 7441},
    },
    **{
        key: []
        for key in (
            "cameras",
            "users",
            "groups",
            "liveviews",
            "viewers",
            "lights",
            "sensors",
            "chimes",
            "bridges",
            "ringtones",
            "aiports",
        )
    },
}


def _token(lifetime_seconds: float) -> str:
    return jwt.encode({"exp": time.time() + lifetime_seconds}, SIGNING_KEY, algorithm="HS256")


class _FakeConsole:
    """A loopback console that issues its own cookies and refuses any other."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self.token_lifetime = 3600.0
        self.reject_next_read = False
        self.issued: set[str] = set()

    async def serve(self, request: web.Request) -> web.StreamResponse:
        self.seen.append(request.path)
        if request.path == "/api/auth/login":
            token = _token(self.token_lifetime)
            self.issued.add(token)
            response = web.json_response({})
            response.headers["x-csrf-token"] = "fixture-csrf"
            response.set_cookie("TOKEN", token)
            return response
        if request.cookies.get("TOKEN") not in self.issued:
            return web.Response(status=401)
        if request.path.endswith("/bootstrap"):
            return web.json_response(BOOTSTRAP)
        if request.path.endswith("/nvr"):
            if self.reject_next_read:
                self.reject_next_read = False
                return web.Response(status=401)
            return web.json_response({"id": "fixture-nvr"})
        return web.Response(status=404)


@pytest.fixture
def config_dirs(tmp_path, monkeypatch):
    """Point the SDK's config and cache directories at an empty temporary tree."""
    config_root = tmp_path / "config"
    cache_root = tmp_path / "cache"
    monkeypatch.setattr(uiprotect.api, "user_config_dir", lambda *a, **k: str(config_root))
    monkeypatch.setattr(uiprotect.api, "user_cache_dir", lambda *a, **k: str(cache_root))
    return config_root / "ufp" / "unifi_protect.json", tmp_path


def _local_client(nvr: TestServer, built: list[dict], *, force_store: bool | None = None):
    class LocalClient(ProtectApiClient):
        def __init__(self, **kwargs):
            built.append(dict(kwargs))
            if force_store is not None:
                kwargs["store_sessions"] = force_store
            super().__init__(**kwargs)
            self._url = URL(f"http://{nvr.host}:{nvr.port}")

    return LocalClient


def _files_under(root) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


@pytest.mark.asyncio
async def test_core_builds_the_client_without_stored_sessions_and_writes_nothing(monkeypatch, config_dirs):
    session_file, root = config_dirs
    console = _FakeConsole()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", console.serve)
    async with TestServer(app) as nvr:
        built: list[dict] = []
        monkeypatch.setattr(pcm, "ProtectApiClient", _local_client(nvr, built))
        connection = pcm.ProtectConnectionManager(nvr.host, "fixture-user", "fixture-password")
        try:
            assert await connection.initialize()
            assert built and all(kwargs.get("store_sessions") is False for kwargs in built)
            assert console.seen[:2] == ["/api/auth/login", "/proxy/protect/api/bootstrap"]
            assert not session_file.exists()
            assert _files_under(root) == []
        finally:
            await connection.close()
    assert _files_under(root) == []


def _write_saved_session(session_file, url: str) -> bytes:
    """A session file holding a still-valid cookie for this console and user."""
    session_file.parent.mkdir(parents=True)
    payload = orjson.dumps(
        {
            "sessions": {
                get_user_hash(url, "fixture-user"): {
                    "metadata": {},
                    "cookiename": "TOKEN",
                    "value": _token(3600),
                    "csrf": "saved-csrf",
                }
            }
        }
    )
    session_file.write_bytes(payload)
    return payload


@pytest.mark.asyncio
@pytest.mark.parametrize("force_store", [None, True], ids=["core-default", "control-sessions-on"])
async def test_a_saved_session_is_never_consulted(monkeypatch, config_dirs, force_store):
    """With core's client the saved cookie is ignored and a real login happens.

    The control run turns sessions back on to prove the file would otherwise be
    trusted: the SDK sends the saved cookie and skips the login.
    """
    session_file, _ = config_dirs
    console = _FakeConsole()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", console.serve)
    async with TestServer(app) as nvr:
        saved = _write_saved_session(session_file, f"http://{nvr.host}:{nvr.port}")
        # The fake honours the saved cookie too, so only a login decides the outcome.
        saved_cookie = orjson.loads(saved)["sessions"]
        console.issued.add(next(iter(saved_cookie.values()))["value"])
        built: list[dict] = []
        monkeypatch.setattr(pcm, "ProtectApiClient", _local_client(nvr, built, force_store=force_store))
        connection = pcm.ProtectConnectionManager(nvr.host, "fixture-user", "fixture-password")
        try:
            assert await connection.initialize()
            if force_store is None:
                assert console.seen[0] == "/api/auth/login"
                assert session_file.read_bytes() == saved
            else:
                assert "/api/auth/login" not in console.seen
        finally:
            await connection.close()


@pytest.mark.asyncio
async def test_an_expired_or_rejected_session_logs_in_again_without_touching_disk(monkeypatch, config_dirs):
    session_file, root = config_dirs
    console = _FakeConsole()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", console.serve)
    async with TestServer(app) as nvr:
        built: list[dict] = []
        monkeypatch.setattr(pcm, "ProtectApiClient", _local_client(nvr, built))
        connection = pcm.ProtectConnectionManager(nvr.host, "fixture-user", "fixture-password")
        try:
            # A token inside the SDK's 60-second safety margin counts as expired.
            console.token_lifetime = 30
            assert await connection.initialize()
            console.token_lifetime = 3600
            console.seen.clear()
            assert await connection.client.api_request("nvr") == {"id": "fixture-nvr"}
            assert console.seen == ["/api/auth/login", "/proxy/protect/api/nvr"]

            # The console drops the session early: the read is retried once after a fresh login.
            console.reject_next_read = True
            console.seen.clear()
            assert await connection.client.api_request("nvr") == {"id": "fixture-nvr"}
            assert console.seen == ["/proxy/protect/api/nvr", "/api/auth/login", "/proxy/protect/api/nvr"]
            assert not session_file.exists()
            assert _files_under(root) == []
        finally:
            await connection.close()
