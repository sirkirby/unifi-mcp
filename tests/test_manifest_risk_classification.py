"""Every tool that can change state carries a reviewed risk class.

Each server's ``categories.RISK_CLASSES`` maps every create, update or delete
tool to ``erases_data``, ``reachability`` or ``none``. The committed manifest
records the class each tool registers with, and the two must agree, so a new
write tool, or a changed class, is a reviewed edit to that map.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest
from unifi_mcp_shared.risk_classes import (
    risk_classification_problems,
    risk_wording_problems,
    unclassified_tools,
)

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
    return json.loads(path.read_text())["tools"]


def _risk_classes(server: str) -> dict[str, str]:
    return importlib.import_module(f"{SERVERS[server]}.categories").RISK_CLASSES


@pytest.mark.parametrize("server", sorted(SERVERS))
def test_risk_classes_cover_exactly_the_write_tools(server):
    """Every write tool has an entry, and every entry names a write tool."""
    assert risk_classification_problems(_tools(server), _risk_classes(server)) == []


@pytest.mark.parametrize("server", sorted(SERVERS))
def test_every_write_tool_is_classified(server):
    """No write tool ships without a valid class."""
    assert unclassified_tools(_tools(server), _risk_classes(server)) == []


@pytest.mark.parametrize("server", sorted(SERVERS))
def test_descriptions_match_their_risk_class(server):
    assert risk_wording_problems(_tools(server)) == []
