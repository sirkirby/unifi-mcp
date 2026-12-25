"""What the home says when it asks a relay, against a real one that only answers."""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from unifi_mcp_home import connections
from unifi_mcp_home.relay_link import LinkProblem


async def _ask(status: int, body: str = "{}", headers: dict | None = None):
    """Ask a relay that gives this answer. Returns what it was sent, and the answer or the problem."""
    seen = {}

    async def answer(request: web.Request) -> web.Response:
        seen.update(path=request.path, token=request.headers.get("Authorization"), origin=request.headers.get("Origin"))
        seen["body"] = await request.json()
        return web.Response(status=status, text=body, headers=headers)

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", answer)
    async with TestServer(app) as server:
        relay = {"url": str(server.make_url("")).rstrip("/"), "token": "SENTINEL"}
        try:
            return seen, await connections.ask(relay, {"do": "list"})
        except LinkProblem as problem:
            return seen, str(problem)


async def test_it_asks_with_its_own_token():
    seen, said = await _ask(200, '{"connections": []}')
    assert said == {"connections": []}
    assert seen == {
        "path": "/manage/connections",
        "token": "Bearer SENTINEL",
        "origin": None,
        "body": {"do": "list"},
    }


@pytest.mark.parametrize(
    ("status", "body", "says"),
    [
        (401, '{"error": "unknown_home"}', "refuses this home"),
        (403, '{"error": "shared"}', "other homes too"),
        (404, "Not found", "worker@latest upgrade"),
        (409, '{"error": "not_confirmed"}', "not confirmed"),
        (409, '{"error": "sign_in_off"}', "can't sign in"),
        (410, '{"error": "gone"}', "not there any more"),
        (429, "Too many requests", "Wait a minute"),
        (400, '{"error": "bad_request"}', "does not understand"),
        (500, "<html>", "does not understand"),
        (500, '{"error": ["gone"]}', "does not understand"),
    ],
)
async def test_a_no_is_put_in_words(status, body, says):
    _, said = await _ask(status, body)
    assert says in said and "SENTINEL" not in said


async def test_it_follows_the_relay_nowhere_else():
    seen, said = await _ask(307, headers={"Location": "/elsewhere"})
    assert seen["path"] == "/manage/connections" and "does not understand" in said


async def test_no_answer_is_a_problem_to_act_on():
    with pytest.raises(LinkProblem, match="did not answer"):
        await connections.ask({"url": "http://127.0.0.1:1", "token": "SENTINEL"}, {"do": "list"})
