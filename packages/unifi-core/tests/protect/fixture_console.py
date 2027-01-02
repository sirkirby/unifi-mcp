"""A Protect console made of recorded-shape JSON, read through the real uiprotect client.

Mocks accept any attribute, so they keep passing when uiprotect drops one. Here
the SDK parses the document itself, and only its HTTP exchange is replaced. Every
value in ``fixtures/console.json`` is made up.
"""

from __future__ import annotations

import asyncio
import copy
import json
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from aiohttp import WSMessage, WSMsgType
from uiprotect.exceptions import BadRequest
from unifi_core.protect.console_client import ConsoleClient

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


def _merge(row: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """Change only the fields that were sent, nested ones included, as the console does."""
    for key, value in changes.items():
        row[key] = _merge(row[key], value) if isinstance(value, dict) and isinstance(row.get(key), dict) else value
    return row


class FixtureConsole:
    """Answers reads from one document, applies changes to it and keeps every change it was sent."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.bootstrap = copy.deepcopy(document["bootstrap"])
        self.events = copy.deepcopy(document["events"])
        self.writes: list[dict[str, Any]] = []
        self.refused_field: str | None = None
        self.answers_changes = True

    def _events(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        """Apply the filters the console applies; ``params`` is the query Core sent."""
        rows = [
            event
            for event in self.events
            if event["start"] >= int(params.get("start", 0))
            and event["start"] <= int(params.get("end", event["start"]))
            and event["type"] in params.get("types", [event["type"]])
            and event.get("camera") in params.get("cameras", [event.get("camera")])
            and ("smartDetectTypes" not in params or {*params["smartDetectTypes"]} & {*event["smartDetectTypes"]})
        ]
        rows.sort(key=lambda event: event["start"], reverse=params.get("orderDirection") == "DESC")
        return rows[: int(params["limit"])] if "limit" in params else rows

    def _answer(self, url: str, params: dict[str, Any]) -> Any:
        if url == "events":
            return self._events(params)
        if url == "bootstrap":
            return self.bootstrap
        if url.endswith("/ptz/preset"):
            return [{"id": "fixture-preset", "name": "Gate", "slot": 1, "ptz": {"pan": 1, "tilt": 2, "zoom": 3}}]
        name, _, item_id = url.partition("/")
        rows = self.events if name == "events" else self.bootstrap.get(name)
        if name in ("keyrings", "ulp-users"):
            return []
        if rows is not None and item_id:
            rows = next((row for row in rows if row["id"] == item_id), None)
        return rows

    def _change(self, url: str, method: str, body: dict[str, Any] | None, public: bool) -> Any:
        self.writes.append({"api": "public" if public else "private", "request": f"{method} {url}", "body": body})
        if self.refused_field in (body or {}):
            raise BadRequest("Request failed: refused by the fixture")
        if method != "patch":
            return {}
        collection, device_id = url.removeprefix("/v1/").split("/")
        row = next(row for row in self.bootstrap[collection] if row["id"] == device_id)
        return _merge(row, copy.deepcopy(body or {}))

    async def api_request_raw(self, url: str, method: str = "get", **kwargs: Any) -> bytes:
        public = bool(kwargs.get("public_api"))
        await asyncio.sleep(0)  # as on a network, what else is under way goes on before the answer
        if method != "get":
            answer = self._change(url, method, kwargs.get("json"), public)
            if not self.answers_changes:
                return b""
        elif public or kwargs.get("api_path"):
            answer = None
        else:
            answer = self._answer(url, kwargs.get("params") or {})
        if answer is None:
            raise BadRequest(f"Request failed: {url} - Status: 404 - Reason: not in the fixture")
        return json.dumps(answer).encode()


async def fixture_connection(document: dict[str, Any]) -> SimpleNamespace:
    """A connection manager stand-in whose client has parsed the document as it would a console's."""
    client = ConsoleClient("192.0.2.1", 443, "fixture-user", "fixture-password", store_sessions=False)
    console = FixtureConsole(document)
    client.api_request_raw = console.api_request_raw  # type: ignore[method-assign]
    await client.update()

    async def accept_ids(**_: Any) -> None:
        return None

    return SimpleNamespace(
        client=client,
        console=console,
        host="192.0.2.1",
        require_public_api_key=lambda _action: None,
        validate_public_id_portability=accept_ids,
        add_connect_hook=lambda _hook: None,
    )


def announce_event(client: ConsoleClient, event: dict[str, Any], action: str = "add", model: str = "event") -> None:
    """Deliver ``event``, or a change to another ``model``, the way the console announces it on its websocket."""
    header = {"action": action, "newUpdateId": "fixture-update-2", "modelKey": model, "id": event["id"]}
    frames = [json.dumps(part).encode() for part in (header, event)]
    packet = b"".join(
        struct.pack("!bbbbi", kind, 1, 0, 0, len(frame)) + frame for kind, frame in enumerate(frames, start=1)
    )
    client._process_ws_message(WSMessage(WSMsgType.BINARY, packet, None))
