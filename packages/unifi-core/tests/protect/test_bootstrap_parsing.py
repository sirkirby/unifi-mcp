"""One device's malformed field does not fail the whole Protect connection.

``uiprotect`` parses the bootstrap in one piece and types ``anonymousDeviceId``
as a UUID, so a single device reporting any other value (an Intercom Viewer
does) used to fail every connection attempt and every refresh with
``ValueError``. These tests drive the real SDK against a loopback console.
"""

import copy

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from uiprotect import ProtectApiClient
from unifi_core.protect.managers import connection_manager as pcm
from yarl import URL

VALID_ID = "0f3a2e1c-6b0d-4c8e-9a51-1d2f3e4a5b6c"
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


def _bootstrap(*viewer_ids: object) -> dict:
    bootstrap = copy.deepcopy(BOOTSTRAP)
    bootstrap["viewers"] = [
        {"id": f"fixture-viewer-{index}", "modelKey": "viewer", "anonymousDeviceId": anonymous_id}
        for index, anonymous_id in enumerate(viewer_ids)
    ]
    return bootstrap


class _FakeConsole:
    def __init__(self, bootstrap: dict) -> None:
        self.bootstrap = bootstrap

    async def serve(self, request: web.Request) -> web.StreamResponse:
        if request.path == "/api/auth/login":
            response = web.json_response({})
            response.set_cookie("TOKEN", "fixture-session")
            return response
        if request.path.endswith("/bootstrap"):
            return web.json_response(self.bootstrap)
        return web.Response(status=404)


async def _connect(nvr: TestServer, monkeypatch) -> pcm.ProtectConnectionManager:
    class LocalClient(ProtectApiClient):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._url = URL(f"http://{nvr.host}:{nvr.port}")

    monkeypatch.setattr(pcm, "ProtectApiClient", LocalClient)
    return pcm.ProtectConnectionManager(nvr.host, "fixture-user", "fixture-password", bootstrap_refresh_seconds=0)


@pytest.mark.asyncio
@pytest.mark.parametrize("malformed", ["not-a-uuid", 12345, ["not", "text"]], ids=["text", "number", "list"])
async def test_a_viewer_with_a_malformed_anonymous_device_id_still_connects(monkeypatch, malformed):
    console = _FakeConsole(_bootstrap(malformed, VALID_ID))
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", console.serve)
    async with TestServer(app) as nvr:
        connection = await _connect(nvr, monkeypatch)
        try:
            assert await connection.initialize()
            viewers = connection.client.bootstrap.viewers
            assert viewers["fixture-viewer-0"].anonymous_device_id is None
            assert str(viewers["fixture-viewer-1"].anonymous_device_id) == VALID_ID
        finally:
            await connection.close()


@pytest.mark.asyncio
async def test_a_refresh_survives_a_malformed_anonymous_device_id(monkeypatch):
    console = _FakeConsole(_bootstrap(VALID_ID))
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", console.serve)
    async with TestServer(app) as nvr:
        connection = await _connect(nvr, monkeypatch)
        try:
            assert await connection.initialize()
            console.bootstrap = _bootstrap("not-a-uuid")
            assert await connection.refresh_bootstrap()
            assert connection.client.bootstrap.viewers["fixture-viewer-0"].anonymous_device_id is None
        finally:
            await connection.close()
