"""A client that permits only readOnlyHint tools can collect incident evidence in the default mode.

Each server runs as a real stdio process in its default (lazy) registration
mode, pointed at a loopback address with no controller behind it. The test
acts as a read-only client: it lists tools, keeps only those annotated
``readOnlyHint: true``, and calls the incident evidence tool from that set.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

_script_path = Path(__file__).parent.parent / "scripts" / "smoke_mcp_metadata.py"
_spec = importlib.util.spec_from_file_location("smoke_mcp_metadata_for_reachability", _script_path)
_smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _smoke
_spec.loader.exec_module(_smoke)

# InnerSpace is not listed: it has no incident evidence tool. Its own tests check that lazy mode lists
# exactly its read-only tools directly and reaches its writes only through innerspace_change and innerspace_disrupt.
SERVERS = {
    "network": ("unifi-network-mcp", "unifi", "unifi_get_incident_evidence"),
    "protect": ("unifi-protect-mcp", "protect", "protect_get_incident_evidence"),
}
WINDOW = {"start": "2026-08-08T12:00:00Z", "end": "2026-08-08T13:00:00Z"}


# How each server's tools report a missing controller connection.
CONNECTION_ERRORS = {
    "network": "Cannot run unifi_get_incident_evidence: Not connected to controller",
    "protect": "Failed to collect incident evidence: UniFi Protect connection is not",
}


def _default_mode_env() -> dict[str, str]:
    env = _smoke.smoke_env(registration_mode="lazy")
    env.pop("UNIFI_TOOL_REGISTRATION_MODE")  # exercise the default, not an explicit choice
    return env


def _payload(result: Any) -> dict[str, Any]:
    structured = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if isinstance(structured, dict) and "success" in structured:
        return structured
    for block in result.content:
        if getattr(block, "type", None) == "text":
            return json.loads(block.text)
    raise AssertionError("tool returned no JSON payload")


def _read_only(tool: Any) -> bool:
    annotations = tool.annotations
    return annotations is not None and annotations.read_only_hint is True


async def _read_only_client_collects(product: str) -> None:
    package, prefix, tool_name = SERVERS[product]
    params = StdioServerParameters(
        command="uv",
        args=["run", "--no-sync", "--package", package, package],
        cwd=_smoke.REPO_ROOT,
        env=_default_mode_env(),
    )
    async with Client(params) as client:
        listed = (await client.list_tools()).tools
        permitted = {tool.name for tool in listed if _read_only(tool)}
        # A read-only client may use the dispatcher that only reads, and neither of the others.
        assert f"{prefix}_read" in permitted
        assert not {f"{prefix}_change", f"{prefix}_disrupt"} & permitted
        assert {f"{prefix}_change", f"{prefix}_disrupt"} <= {tool.name for tool in listed}
        assert tool_name in permitted

        result = await client.call_tool(tool_name, {**WINDOW, "max_calls": 1, "max_elapsed_ms": 5_000})
        payload = _payload(result)
        # The tool ran: no controller answers on loopback, so like every domain tool it reports the
        # connection error (still connecting, or unreachable) rather than evidence or an all-clear.
        assert payload["success"] is False
        assert "data" not in payload
        assert payload["error"].startswith(CONNECTION_ERRORS[product])


@pytest.mark.parametrize("product", sorted(SERVERS))
def test_read_only_client_reaches_incident_evidence_in_default_mode(product: str) -> None:
    async def run() -> None:
        with anyio.fail_after(90):
            await _read_only_client_collects(product)

    anyio.run(run)
