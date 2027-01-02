"""A Protect console made of recorded-shape JSON, read through the real uiprotect client.

Mocks accept any attribute, so they keep passing when uiprotect drops one. Here
the SDK parses the document itself, and only its HTTP exchange is replaced. Every
value in ``fixtures/console.json`` is made up.
"""

from __future__ import annotations

import copy
import json
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from uiprotect import ProtectApiClient
from uiprotect.data.websocket import WSPacket, WSSubscriptionMessage
from uiprotect.exceptions import BadRequest

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


class FixtureConsole:
    """Answers reads of the private API from one document and refuses everything else."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.bootstrap = copy.deepcopy(document["bootstrap"])
        self.events = copy.deepcopy(document["events"])

    def _answer(self, url: str) -> Any:
        if url == "bootstrap":
            return self.bootstrap
        name, _, item_id = url.partition("/")
        rows = self.events if name == "events" else self.bootstrap.get(name)
        if name in ("keyrings", "ulp-users"):
            return []
        if rows is not None and item_id:
            rows = next((row for row in rows if row["id"] == item_id), None)
        return rows

    async def api_request_raw(self, url: str, method: str = "get", **kwargs: Any) -> bytes:
        answer = self._answer(url) if method == "get" and not kwargs.get("api_path") else None
        if answer is None:
            raise BadRequest(f"Request failed: {url} - Status: 404 - Reason: not in the fixture")
        return json.dumps(answer).encode()


async def fixture_connection(document: dict[str, Any]) -> SimpleNamespace:
    """A connection manager stand-in whose client has parsed the document as it would a console's."""
    client = ProtectApiClient("192.0.2.1", 443, "fixture-user", "fixture-password", store_sessions=False)
    client.api_request_raw = FixtureConsole(document).api_request_raw  # type: ignore[method-assign]
    await client.update()
    return SimpleNamespace(client=client, host="192.0.2.1")


def event_message(client: ProtectApiClient, event: dict[str, Any]) -> WSSubscriptionMessage | None:
    """What subscribers get when the console announces ``event`` on its websocket."""
    action = {"action": "add", "newUpdateId": "fixture-update-2", "modelKey": "event", "id": event["id"]}
    frames = [json.dumps(part).encode() for part in (action, event)]
    packet = b"".join(
        struct.pack("!bbbbi", kind, 1, 0, 0, len(frame)) + frame for kind, frame in enumerate(frames, start=1)
    )
    return client.bootstrap.process_ws_packet(WSPacket(packet))
