"""Home setup offers the middle level for an app exactly when the app has an ordinary change to allow."""

import json
from pathlib import Path

import pytest
from unifi_mcp_home.setup import APPLICATIONS, CHANGES, DISRUPTS
from unifi_mcp_shared.tool_effect import tool_effect

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", APPLICATIONS)
def test_an_app_offers_the_levels_its_tools_have(name):
    manifest = json.loads((ROOT / f"apps/{name}/src/unifi_{name}_mcp/tools_manifest.json").read_text())
    effects = {
        tool_effect(tool.get("annotations"), tool["permission_action"], tool.get("risk"))
        for tool in manifest["tools"]
        if tool.get("permission_action")
    }
    assert ("change" in effects) == (name in CHANGES)
    assert ("disrupt" in effects) == (name in DISRUPTS)
