"""Tests for the protect_*_ai_* tools.

The bootstrap fixture mirrors the shape a real Protect 7.4.114 NVR returns for
an adopted virtual AI Key and two AI Ports; identifiers are synthetic.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from unifi_core.protect.managers.ai_manager import AiManager

BOOTSTRAP = {
    "aiprocessors": [
        {
            "id": "aik-1",
            "name": "TestKey",
            "displayName": "TestKey",
            "type": "UP-AI-KEY",
            "marketName": "AI Key",
            "state": "CONNECTED",
            "isAdopted": True,
            "isUpdating": False,
            "firmwareVersion": "2.2.8",
            "latestFirmwareVersion": "2.2.8",
            "isThirdPartyDevice": False,
            "connectedSince": 1_796_000_000_000,
            "mac": "AA:BB:CC:00:00:01",
            "host": "192.0.2.10",
            "guid": "guid-secret",
        }
    ],
    "aiports": [
        {
            "id": "aip-1",
            "name": "Port A",
            "type": "UVC AI Port",
            "state": "CONNECTED",
            "isConnected": True,
            "isAdopted": True,
            "firmwareVersion": "5.1.18",
            "pairedCameras": ["cam-1", "cam-2"],
            "aiPortCapacityPoints": 0.5,
            "mac": "AA:BB:CC:00:00:02",
            "host": "192.0.2.11",
        },
        {"id": "aip-2", "name": "Port B", "type": "UVC AI Port", "state": "DISCONNECTED", "pairedCameras": []},
    ],
    "nvr": {
        "aiFeatureSettings": {
            "faceRecognitionSettings": {"enabled": True, "allCameras": True, "cameras": []},
            "licensePlateRecognitionSettings": {"enabled": False, "allCameras": False, "cameras": ["cam-1"]},
            "speechToTextSettings": {"enabled": False, "allCameras": True, "cameras": []},
            "unknownFutureSettings": {"enabled": True},
        },
        "smartDetection": {"enable": True, "precision": "auto"},
        "isAiReportingEnabled": False,
    },
}


def _manager(raw):
    cm = MagicMock()
    cm.client.api_request = AsyncMock(return_value=raw)
    return AiManager(cm), cm


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tools_wrap_manager_and_report_failures_without_raising():
    from unifi_protect_mcp.tools import ai as ai_tools

    mgr, _ = _manager(BOOTSTRAP)
    with patch.object(ai_tools, "ai_manager", mgr):
        listed = await ai_tools.protect_list_ai_devices()
        got = await ai_tools.protect_get_ai_settings()
    assert listed["success"] is True and listed["data"]["count"] == 3
    assert got["success"] is True and len(got["data"]["features"]) == 3

    broken = MagicMock()
    broken.client.api_request = AsyncMock(side_effect=RuntimeError("boom"))
    with patch.object(ai_tools, "ai_manager", AiManager(broken)):
        bad_list = await ai_tools.protect_list_ai_devices()
        bad_get = await ai_tools.protect_get_ai_settings()
    assert bad_list["success"] is False and "Failed to list AI devices" in bad_list["error"]
    assert bad_get["success"] is False and "Failed to get AI settings" in bad_get["error"]


def test_tools_are_declared_read_only_in_the_manifest():
    import json
    from pathlib import Path

    import unifi_protect_mcp

    manifest = json.loads((Path(unifi_protect_mcp.__file__).parent / "tools_manifest.json").read_text())
    tools = {t["name"]: t for t in manifest["tools"]}
    for name in ("protect_list_ai_devices", "protect_get_ai_settings"):
        assert tools[name]["annotations"]["readOnlyHint"] is True
        assert tools[name]["permission_action"] == "read"


# ---------------------------------------------------------------------------
# AI policies (read and write)
# ---------------------------------------------------------------------------


class FakePolicyClient:
    """Stateful stand-in for the NVR ai-policies endpoint: a PATCH changes what the next GET returns."""

    def __init__(self, state, accept_patch=True):
        self.state = {k: {"type": k, "enabled": v, "cameras": []} for k, v in state.items()}
        self.accept_patch = accept_patch
        self.calls = []

    async def api_request(self, path, method="get", json=None, **_):
        assert method == "get" and path == "ai-policies", "writes must use api_request_raw"
        self.calls.append((method, path, json))
        return [dict(v) for v in self.state.values()]

    async def api_request_raw(self, path, method="get", json=None, **_):
        self.calls.append((method, path, json))
        policy = path.split("/", 1)[1]
        if self.accept_patch:
            self.state[policy]["enabled"] = json["enabled"]
        return b""  # the NVR may answer a PATCH with an empty body


def _policy_manager(state, accept_patch=True):
    cm = MagicMock()
    cm.client = FakePolicyClient(state, accept_patch)
    return AiManager(cm), cm.client


@pytest.mark.asyncio
async def test_policy_tool_preview_then_confirm():
    from unifi_protect_mcp.tools import ai as ai_tools

    mgr, client = _policy_manager({"aiSummary": False})
    with patch.object(ai_tools, "ai_manager", mgr):
        preview = await ai_tools.protect_update_ai_policy("aiSummary", True, confirm=False)
        assert preview["requires_confirmation"] is True and not any(c[0] == "patch" for c in client.calls)
        done = await ai_tools.protect_update_ai_policy("aiSummary", True, confirm=True)
        bad = await ai_tools.protect_update_ai_policy("deepUnderstanding", True, confirm=True)
        listed = await ai_tools.protect_list_ai_policies()
    assert done["success"] is True and done["data"]["current"] == {"enabled": True}
    assert bad["success"] is False and "does not report" in bad["error"]
    assert listed["data"]["count"] == 1
    assert listed["data"]["policies"][0] == {"type": "aiSummary", "enabled": True, "camera_ids": []}


@pytest.mark.asyncio
async def test_reads_keep_null_fields_so_unreported_status_stays_visible():
    from unifi_protect_mcp.tools import ai as ai_tools

    mgr, _ = _manager([{"type": "aiSummary", "enabled": True}])
    with patch.object(ai_tools, "ai_manager", mgr):
        listed = await ai_tools.protect_list_ai_policies()
    assert listed["data"]["policies"] == [{"type": "aiSummary", "enabled": True, "camera_ids": None}]

    mgr, _ = _manager(BOOTSTRAP)
    with patch.object(ai_tools, "ai_manager", mgr):
        devices = (await ai_tools.protect_list_ai_devices())["data"]["devices"]
    assert all("is_connected" in d for d in devices)


def test_policy_update_tool_is_gated_in_the_ai_category():
    import json
    from pathlib import Path

    import unifi_protect_mcp

    manifest = json.loads((Path(unifi_protect_mcp.__file__).parent / "tools_manifest.json").read_text())
    tools = {t["name"]: t for t in manifest["tools"]}
    upd = tools["protect_update_ai_policy"]
    assert (upd["permission_category"], upd["permission_action"]) == ("ai", "update")
    assert tools["protect_list_ai_policies"]["annotations"]["readOnlyHint"] is True


@pytest.mark.asyncio
async def test_turning_off_face_recognition_is_refused_without_the_ai_destructive_gate(monkeypatch):
    from unifi_protect_mcp.tools import ai as ai_tools

    for var in ("UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE", "UNIFI_POLICY_PROTECT_DESTRUCTIVE"):
        monkeypatch.delenv(var, raising=False)
    mgr, client = _policy_manager({"faceRecognitionLegacy": True})
    with patch.object(ai_tools, "ai_manager", mgr):
        preview = await ai_tools.protect_update_ai_policy("faceRecognitionLegacy", False, confirm=False)
        confirmed = await ai_tools.protect_update_ai_policy("faceRecognitionLegacy", False, confirm=True)
    for result in (preview, confirmed):
        assert result["success"] is False
        assert "UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE=true" in result["error"]
    assert not any(c[0] == "patch" for c in client.calls)

    monkeypatch.setenv("UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE", "true")
    with patch.object(ai_tools, "ai_manager", mgr):
        done = await ai_tools.protect_update_ai_policy("faceRecognitionLegacy", False, confirm=True)
    assert done["success"] is True and done["data"]["current"] == {"enabled": False}


def test_policy_update_tool_lists_the_ai_destructive_gate_and_stays_routine():
    import json
    from pathlib import Path

    import unifi_protect_mcp

    manifest = json.loads((Path(unifi_protect_mcp.__file__).parent / "tools_manifest.json").read_text())
    upd = {t["name"]: t for t in manifest["tools"]}["protect_update_ai_policy"]
    assert upd["risk"] == "none"
    assert upd["destructive_gate"] == ["UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE", "UNIFI_POLICY_PROTECT_DESTRUCTIVE"]
