"""What a failed Network request raises and logs carries no controller address or body.

The controller is a loopback TLS server reached by name (``localhost``), so
aiohttp's transport text would quote the addresses that name resolved to. The
request runs for real through ConnectionManager.request, aiounifi and aiohttp.
Every answer echoes private text the way a controller quotes a rejected record.
The raised error keeps its class, its HTTP status and any ``api.err.*`` code,
and neither it, its rendered traceback nor the log names the console or
repeats the body.
"""

from __future__ import annotations

import asyncio
import logging
import traceback
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from aiounifi.errors import AiounifiException, Forbidden, RequestError, ResponseError
from aiounifi.models.api import ApiRequest, ApiRequestV2
from unifi_core.exceptions import http_status
from unifi_core.network.managers.connection_manager import (
    CONTROLLER_REASON_WITHHELD,
    ConnectionManager,
    controller_error_code,
    response_status,
)

from tests.network.test_incident_collection_cold import _tls_context

HOST = "localhost"
PRIVATE = "fixture-private-controller-text"
SECRET = "SECRET_TAIL"

# Controller reasons that are withheld rather than redacted: structure free-text
# redaction can get wrong, and prose naming a sensitive field.
REASONS = {
    "escaped-quote": f'{{"x_passphrase": "prefix\\"{SECRET}"}}',
    "sensitive-array": f'{{"x_passphrase": ["first-value", "{SECRET}"]}}',
    "sensitive-object": f'{{"psk": {{"value": "{SECRET}"}}}}',
    "nested-pair": f'{{"wlan": {{"name": "lab", "x_passphrase": "{SECRET}"}}}}',
    "pair": f"Invalid x_passphrase={SECRET}",
    "plain-pair": "Invalid name=lab",
    "names-a-password": "Password must be 8 characters",
    "names-a-token": f"Token {SECRET} expired",
}


def _v2_rejection(message: str) -> web.Response:
    """A v2 rejection whose fields other than its status, code and message echo the request."""
    return web.json_response(
        {
            "errorCode": 400,
            "code": "api.err.InvalidPayload",
            "message": message,
            "details": {"name": PRIVATE},
            "data": [{"name": PRIVATE}],
        },
        status=400,
    )


async def _controller(request: web.Request) -> web.StreamResponse:
    path = request.path
    if path == "/":
        return web.Response(text="UniFi OS")
    if path == "/api/auth/login":
        response = web.json_response({"unique_id": "fixture-user"})
        response.set_cookie("TOKEN", "fixture-session")
        response.headers["x-csrf-token"] = "fixture-csrf"
        return response
    if path.endswith("/self/sites"):
        return web.json_response({"meta": {"rc": "ok"}, "data": [{"name": "default", "desc": "Default"}]})
    if path.endswith("/v1-code"):
        return web.json_response(
            {"meta": {"rc": "error", "msg": "api.err.InvalidObject", "detail": PRIVATE}, "data": [{"name": PRIVATE}]}
        )
    if path.endswith("/v1-free-text"):
        return web.json_response({"meta": {"rc": "error", "msg": "Name is already taken"}, "data": [{"x": PRIVATE}]})
    if path.endswith("/v2-error"):
        return _v2_rejection("Name is already taken")
    if path.endswith("/v2-addressed"):
        # The controller quotes its own URL and address, however it was reached.
        return _v2_rejection(f"Proxy at {request.url} refused the call; ask the {request.url.host} admin")
    if path.startswith("/v2/api/site/default/v2-reason/"):
        return _v2_rejection(REASONS[path.rsplit("/", 1)[1]])
    if path.endswith("/v2-long"):
        return _v2_rejection("First line.\n\n   Second line " + "x" * 1000)
    if path.endswith("/rate-limited"):
        return web.Response(status=429, text=PRIVATE)
    if path.endswith("/forbidden"):
        return web.Response(status=403, text=PRIVATE)
    if path.endswith("/missing"):
        return web.Response(status=404, text=PRIVATE)
    if path.endswith("/bad-json"):
        return web.Response(text="{" + PRIVATE, content_type="application/json")
    if path.endswith("/disconnect"):
        request.transport.close()
        await asyncio.sleep(1)
    return web.Response(status=404)


@pytest.fixture
async def controller(request: pytest.FixtureRequest, tmp_path: Path):
    configured_host = getattr(request, "param", HOST)
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", _controller)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server(ssl=_tls_context(tmp_path))
    # The loopback fixture serves a throwaway self-signed certificate.
    connection = ConnectionManager(
        configured_host, "fixture-user", "fixture-password", port=server.port, retry_delay=0, verify_ssl=False
    )
    try:
        assert await connection.initialize()
        yield connection, server
    finally:
        await connection.cleanup()
        await server.close()


def _assert_no_controller_text(error: BaseException, records: list[logging.LogRecord], port: int) -> None:
    rendered = "".join(traceback.format_exception(error)) + repr(error.args)
    logged = "\n".join(record.getMessage() + (record.exc_text or "") for record in records)
    for text in (rendered, logged):
        for private in (PRIVATE, SECRET, HOST, "127.0.0.1", "::1", f":{port}", "https://"):
            assert private not in text, (private, text)
    assert not any(record.exc_info for record in records)


CASES = [
    # path, request class, raised class, status, code, message
    (
        "/v1-code",
        ApiRequest,
        AiounifiException,
        None,
        "api.err.InvalidObject",
        "{'meta': {'rc': 'error', 'msg': 'api.err.InvalidObject'}}",
    ),
    (
        "/v1-free-text",
        ApiRequest,
        AiounifiException,
        None,
        None,
        "{'meta': {'rc': 'error', 'msg': 'Name is already taken'}}",
    ),
    (
        "/v2-error",
        ApiRequestV2,
        AiounifiException,
        400,
        None,
        "{'errorCode': 400, 'code': 'api.err.InvalidPayload', 'message': 'Name is already taken'}",
    ),
    ("/rate-limited", ApiRequest, ResponseError, 429, None, "Call /api/s/default/rate-limited received 429"),
    ("/missing", ApiRequest, ResponseError, 404, None, "Call /api/s/default/missing received 404 Not Found"),
    ("/forbidden", ApiRequest, Forbidden, 403, None, "Call /api/s/default/forbidden received 403 Forbidden. "),
    (
        "/disconnect",
        ApiRequest,
        RequestError,
        None,
        None,
        "Error requesting data from /api/s/default/disconnect: ServerDisconnectedError",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("path", "request_cls", "raised", "status", "code", "message"), CASES)
async def test_a_controller_error_keeps_class_status_and_code_only(
    controller, caplog, path, request_cls, raised, status, code, message
):
    connection, server = controller
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(raised) as caught:
            await connection.request(request_cls(method="post", path=path, data={"name": "fixture-name"}))
    error = caught.value
    assert type(error) is raised
    assert str(error).startswith(message)
    assert http_status(error) == status
    if raised is ResponseError:
        assert response_status(error) == status
    assert controller_error_code(error) == code
    _assert_no_controller_text(error, caplog.records, server.port)


@pytest.mark.asyncio
async def test_a_body_that_is_not_json_is_not_kept_on_the_error(controller, caplog):
    connection, server = controller
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(ValueError) as caught:
            await connection.request(ApiRequest(method="get", path="/bad-json"))
    assert PRIVATE not in getattr(caught.value, "doc", "")
    _assert_no_controller_text(caught.value, caplog.records, server.port)


@pytest.mark.asyncio
async def test_an_unreachable_controller_raises_its_transport_class_without_addresses(controller, caplog):
    """aiohttp names the console and every address it resolved to; none of that is raised."""
    connection, server = controller
    await server.close()
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(RequestError) as caught:
            await connection.request(ApiRequest(method="get", path="/stat/health"))
    error = caught.value
    assert str(error) == "Error requesting data from /api/s/default/stat/health: ClientConnectorError"
    assert ConnectionManager._is_unreachable_error(error)
    _assert_no_controller_text(error, caplog.records, server.port)


async def _v2_reason(connection, caplog, port: int, path: str) -> str:
    """The reason a v2 rejection keeps, after checking nothing else of the body survived."""
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(AiounifiException) as caught:
            await connection.request(ApiRequestV2(method="post", path=path, data={"name": "fixture-name"}))
    error = caught.value
    _assert_no_controller_text(error, caplog.records, port)
    assert set(error.args[0]) == {"errorCode", "code", "message"}
    assert http_status(error) == 400
    return error.args[0]["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("controller", [HOST, "127.0.0.1"], indirect=True)
async def test_a_reason_quoting_the_controller_address_keeps_only_the_path(controller, caplog):
    connection, server = controller
    reason = await _v2_reason(connection, caplog, server.port, "/v2-addressed")
    assert reason == "Proxy at /v2/api/site/default/v2-addressed refused the call; ask the <controller> admin"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(REASONS))
async def test_a_reason_with_structure_or_a_sensitive_field_is_withheld(controller, caplog, case):
    connection, server = controller
    reason = await _v2_reason(connection, caplog, server.port, f"/v2-reason/{case}")
    assert reason == CONTROLLER_REASON_WITHHELD


@pytest.mark.asyncio
async def test_a_plain_reason_is_kept(controller, caplog):
    connection, server = controller
    assert await _v2_reason(connection, caplog, server.port, "/v2-error") == "Name is already taken"


@pytest.mark.asyncio
async def test_a_long_reason_is_one_capped_line(controller, caplog):
    connection, server = controller
    reason = await _v2_reason(connection, caplog, server.port, "/v2-long")
    assert reason.startswith("First line. Second line xxx")
    assert "\n" not in reason
    assert len(reason) == 200 and reason.endswith("\u2026")
