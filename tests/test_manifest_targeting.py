"""Every tool says whether it reads or writes, so a console can be chosen for it mechanically.

Console targeting decides read vs write from a tool's declared
``permission_action`` and risk class (``unifi_core.targeting.operation_for``),
never from its MCP annotations. A tool with no declared action cannot be
targeted, and a write annotated read-only would be offered where only reads
belong. Meta-tools dispatch other tools and carry no console of their own.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from unifi_core.targeting import TargetRefused, operation_for
from unifi_mcp_shared.meta_tools import is_meta_tool

ROOT = Path(__file__).resolve().parent.parent
SERVERS = {
    "network": "unifi_network_mcp",
    "protect": "unifi_protect_mcp",
    "access": "unifi_access_mcp",
    "sitemanager": "unifi_sitemanager_mcp",
    "innerspace": "unifi_innerspace_mcp",
    "drive": "unifi_drive_mcp",
}


def _tools(server: str) -> list[dict]:
    path = ROOT / "apps" / server / "src" / SERVERS[server] / "tools_manifest.json"
    return [tool for tool in json.loads(path.read_text())["tools"] if not is_meta_tool(tool["name"])]


def _operation(tool: dict) -> str | None:
    try:
        return operation_for(tool.get("permission_action"), tool.get("risk"))
    except TargetRefused:
        return None


@pytest.mark.parametrize("server", sorted(SERVERS))
def test_every_tool_declares_read_or_write(server):
    undeclared = sorted(tool["name"] for tool in _tools(server) if _operation(tool) is None)
    assert undeclared == [], "declare permission_action ('read' for a tool that only reads)"


@pytest.mark.parametrize("server", sorted(SERVERS))
def test_no_write_is_annotated_read_only(server):
    contradictions = sorted(
        tool["name"]
        for tool in _tools(server)
        if _operation(tool) == "write" and (tool.get("annotations") or {}).get("readOnlyHint") is True
    )
    assert contradictions == []


@pytest.mark.parametrize("server", sorted(SERVERS))
def test_every_read_is_annotated_read_only(server):
    contradictions = sorted(
        tool["name"]
        for tool in _tools(server)
        if _operation(tool) == "read" and (tool.get("annotations") or {}).get("readOnlyHint") is not True
    )
    assert contradictions == []
