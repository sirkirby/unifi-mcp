"""Tests for AiManager and the Protect AI models.

The bootstrap fixture mirrors the shape a real Protect 7.4.114 NVR returns for
an adopted virtual AI Key and two AI Ports; identifiers are synthetic.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.protect.managers.ai_manager import AiManager
from unifi_core.protect.models.ai import ai_device_from_raw, ai_settings_from_raw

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


@pytest.mark.asyncio
async def test_list_ai_devices_orders_keys_before_ports_and_omits_identifiers():
    mgr, cm = _manager(BOOTSTRAP)
    devices = await mgr.list_ai_devices()
    assert [(d.kind, d.id) for d in devices] == [("ai_key", "aik-1"), ("ai_port", "aip-1"), ("ai_port", "aip-2")]
    cm.client.api_request.assert_awaited_once_with("bootstrap")
    dumped = [d.model_dump(exclude_none=True) for d in devices]
    blob = repr(dumped)
    for secret in ("AA:BB:CC", "192.0.2", "guid-secret"):
        assert secret not in blob
    key = dumped[0]
    assert key["firmware_version"] == "2.2.8" and key["is_connected"] is True
    assert "paired_camera_ids" not in key and "capacity_points" not in key


@pytest.mark.asyncio
async def test_ai_port_reports_pairing_and_capacity_and_disconnected_state():
    mgr, _ = _manager(BOOTSTRAP)
    _, port_a, port_b = await mgr.list_ai_devices()
    assert port_a.paired_camera_ids == ["cam-1", "cam-2"] and port_a.paired_camera_count == 2
    assert port_a.capacity_points == 0.5
    assert port_b.is_connected is False  # derived from state when isConnected is absent
    assert port_b.paired_camera_count == 0


@pytest.mark.asyncio
async def test_list_ai_devices_with_no_ai_hardware_is_empty_not_an_error():
    mgr, _ = _manager({"aiprocessors": [], "aiports": [], "nvr": {}})
    assert await mgr.list_ai_devices() == []


@pytest.mark.asyncio
async def test_unavailable_is_an_error_not_an_empty_success():
    mgr, _ = _manager({"nvr": {"name": "old firmware"}})
    with pytest.raises(ValueError, match="does not report AI devices"):
        await mgr.list_ai_devices()
    with pytest.raises(ValueError, match="does not report AI feature settings"):
        await mgr.get_ai_settings()


@pytest.mark.asyncio
async def test_get_ai_settings_maps_known_features_only_and_keeps_scope():
    mgr, _ = _manager(BOOTSTRAP)
    settings = await mgr.get_ai_settings()
    by_name = {f.feature: f for f in settings.features}
    assert set(by_name) == {"face_recognition", "license_plate_recognition", "speech_to_text"}
    assert by_name["face_recognition"].enabled is True
    lpr = by_name["license_plate_recognition"]
    assert (lpr.enabled, lpr.all_cameras, lpr.camera_ids) == (False, False, ["cam-1"])
    assert settings.smart_detection == {"enable": True, "precision": "auto"}
    assert settings.ai_reporting_enabled is False


@pytest.mark.asyncio
async def test_get_ai_settings_without_nvr_section_is_a_clear_error():
    mgr, _ = _manager({"aiports": []})
    with pytest.raises(ValueError, match="NVR section"):
        await mgr.get_ai_settings()


@pytest.mark.asyncio
async def test_unexpected_bootstrap_shape_is_a_clear_error():
    mgr, _ = _manager(["not", "a", "dict"])
    with pytest.raises(ValueError, match="unexpected bootstrap"):
        await mgr.list_ai_devices()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        {"aiprocessors": {"id": "key-1"}, "aiports": []},
        {"aiprocessors": None, "aiports": []},
        {"aiprocessors": [], "aiports": None},
        {"aiports": "oops"},
    ],
)
async def test_present_but_invalid_device_collection_is_an_error_not_no_hardware(raw):
    mgr, _ = _manager(raw)
    with pytest.raises(ValueError, match="unexpected (aiprocessors|aiports) collection"):
        await mgr.list_ai_devices()


@pytest.mark.asyncio
async def test_one_collection_absent_and_the_other_empty_is_still_valid():
    mgr, _ = _manager({"aiports": []})
    assert await mgr.list_ai_devices() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("block", [None, [], [{"faceRecognitionSettings": {}}], "oops"])
async def test_invalid_ai_feature_settings_section_is_an_error_not_an_empty_success(block):
    mgr, _ = _manager({"nvr": {"aiFeatureSettings": block}})
    with pytest.raises(ValueError, match="unexpected aiFeatureSettings"):
        await mgr.get_ai_settings()


@pytest.mark.asyncio
async def test_empty_ai_feature_settings_dict_is_a_valid_empty_result():
    mgr, _ = _manager({"nvr": {"aiFeatureSettings": {}}})
    assert (await mgr.get_ai_settings()).features == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({}, None),  # neither field reported: unknown, not disconnected
        ({"isConnected": None}, None),
        ({"state": "CONNECTED"}, True),
        ({"state": "DISCONNECTED"}, False),
        ({"isConnected": True, "state": "DISCONNECTED"}, True),  # explicit flag wins
        ({"isConnected": False, "state": "CONNECTED"}, False),
        ({"isConnected": None, "state": "CONNECTED"}, True),
    ],
)
def test_connection_status_is_unknown_when_not_reported(raw, expected):
    assert ai_device_from_raw(raw, "ai_port").is_connected is expected


def test_models_tolerate_missing_and_malformed_fields():
    assert ai_device_from_raw({}, "ai_key").model_dump(exclude_none=True)["kind"] == "ai_key"
    assert ai_device_from_raw({"pairedCameras": "oops"}, "ai_port").paired_camera_ids is None
    assert ai_settings_from_raw({"aiFeatureSettings": {"faceRecognitionSettings": "oops"}}).features == []
    assert ai_settings_from_raw({}).features == []
    assert ai_settings_from_raw({"aiFeatureSettings": [{"faceRecognitionSettings": {}}]}).features == []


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
        self.calls.append((method, path, json))
        if path == "ai-policies":
            return list(self.state.values())
        policy = path.split("/", 1)[1]
        if self.accept_patch:
            self.state[policy]["enabled"] = json["enabled"]
        return self.state[policy]


def _policy_manager(state, accept_patch=True):
    cm = MagicMock()
    cm.client = FakePolicyClient(state, accept_patch)
    return AiManager(cm), cm.client


@pytest.mark.asyncio
async def test_list_ai_policies_shapes_rows():
    mgr, _ = _policy_manager({"aiSummary": False, "lprLegacy": True})
    assert await mgr.list_ai_policies() == [
        {"type": "aiSummary", "enabled": False, "cameras": []},
        {"type": "lprLegacy", "enabled": True, "cameras": []},
    ]


@pytest.mark.asyncio
async def test_policy_preview_never_writes():
    mgr, client = _policy_manager({"aiSummary": False})
    preview = await mgr.update_ai_policy("aiSummary", True)
    assert preview["current_state"] == {"enabled": False} and preview["proposed_changes"] == {"enabled": True}
    assert [c[0] for c in client.calls] == ["get"]


@pytest.mark.asyncio
async def test_policy_apply_patches_then_reads_back():
    mgr, client = _policy_manager({"aiSummary": False})
    result = await mgr.apply_ai_policy_update("aiSummary", True)
    assert result == {"policy_type": "aiSummary", "previous": {"enabled": False}, "current": {"enabled": True}}
    assert ("patch", "ai-policies/aiSummary", {"enabled": True}) in client.calls
    assert client.calls[-1][:2] == ("get", "ai-policies")  # read-back came after the write


@pytest.mark.asyncio
async def test_policy_apply_fails_loudly_when_nvr_ignores_the_change():
    mgr, _ = _policy_manager({"aiSummary": False}, accept_patch=False)
    with pytest.raises(ValueError, match="still reports enabled=False"):
        await mgr.apply_ai_policy_update("aiSummary", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["personReverification", "../nvr", "", "aiSummary/extra"])
async def test_policy_rejects_unsupported_types_before_any_request(bad):
    mgr, client = _policy_manager({"aiSummary": False})
    with pytest.raises(ValueError, match="Unsupported AI policy"):
        await mgr.update_ai_policy(bad, True)
    with pytest.raises(ValueError, match="Unsupported AI policy"):
        await mgr.apply_ai_policy_update(bad, True)
    assert client.calls == []


@pytest.mark.asyncio
async def test_policy_missing_on_console_is_an_error_and_enabled_must_be_bool():
    mgr, client = _policy_manager({"aiSummary": False})
    with pytest.raises(ValueError, match="does not report"):
        await mgr.update_ai_policy("deepUnderstanding", True)
    with pytest.raises(ValueError, match="true or false"):
        await mgr.apply_ai_policy_update("aiSummary", "yes")
    assert all(c[0] == "get" for c in client.calls)
