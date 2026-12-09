"""Tests for AiManager and the Protect AI models.

The bootstrap fixture mirrors the shape a real Protect 7.4.114 NVR returns for
an adopted virtual AI Key and two AI Ports; identifiers are synthetic.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from uiprotect.exceptions import BadRequest
from unifi_core.protect.managers.ai_manager import (
    AiFeatureUnsupportedError,
    AiManager,
    AiPolicyNotToggleable,
    AiPolicyVerificationError,
)
from unifi_core.protect.models.ai import AiPolicy, ai_device_from_raw, ai_settings_from_raw
from unifi_core.write_verification import READBACK_SETTLE_DELAYS_SECONDS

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
    with pytest.raises(AiFeatureUnsupportedError, match="does not report AI devices"):
        await mgr.list_ai_devices()
    with pytest.raises(AiFeatureUnsupportedError, match="does not report AI feature settings"):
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


def test_models_tolerate_missing_fields():
    assert ai_device_from_raw({}, "ai_key").model_dump(exclude_none=True)["kind"] == "ai_key"
    assert ai_device_from_raw({}, "ai_port").paired_camera_ids is None  # absent stays unknown
    assert ai_settings_from_raw({}).features == []
    assert ai_settings_from_raw({"aiFeatureSettings": {"faceRecognitionSettings": None}}).features == []


@pytest.mark.parametrize("paired", ["oops", {"id": "cam-1"}, [None], [1], [{"name": "no id"}]])
def test_malformed_paired_cameras_is_an_error(paired):
    with pytest.raises(ValueError, match="pairedCameras"):
        ai_device_from_raw({"pairedCameras": paired}, "ai_port")


def test_paired_camera_objects_keep_only_their_id():
    port = ai_device_from_raw({"pairedCameras": [{"id": "cam-1", "host": "192.0.2.50", "mac": "AA:BB"}]}, "ai_port")
    assert port.paired_camera_ids == ["cam-1"] and port.paired_camera_count == 1
    assert "192.0.2" not in repr(port.model_dump())


def test_non_boolean_is_connected_is_an_error():
    with pytest.raises(ValueError, match="isConnected"):
        ai_device_from_raw({"isConnected": "yes"}, "ai_key")


@pytest.mark.parametrize(
    "block",
    [
        {"faceRecognitionSettings": "oops"},
        {"faceRecognitionSettings": False},
        {"faceRecognitionSettings": {"enabled": "true"}},
        {"faceRecognitionSettings": {"enabled": True, "cameras": "cam-1"}},
        {"faceRecognitionSettings": {"enabled": True, "allCameras": 1}},
    ],
)
def test_malformed_known_feature_is_an_error_not_a_missing_row(block):
    with pytest.raises(ValueError, match="faceRecognitionSettings"):
        ai_settings_from_raw({"aiFeatureSettings": block})


def test_settings_shaper_rejects_non_object_section():
    with pytest.raises(ValueError, match="unexpected aiFeatureSettings"):
        ai_settings_from_raw({"aiFeatureSettings": [{"faceRecognitionSettings": {}}]})


def test_smart_detection_is_an_allowlisted_scalar_projection():
    nvr = {
        "aiFeatureSettings": {},
        "smartDetection": {
            "enable": True,
            "faceRecognition": True,
            "licensePlateRecognition": False,
            "precision": "auto",
            "ulpUserFaceGroupLinking": "linked",
            "host": "192.0.2.9",
            "nested": {"secret": "x"},
        },
    }
    assert ai_settings_from_raw(nvr).smart_detection == {
        "enable": True,
        "faceRecognition": True,
        "licensePlateRecognition": False,
        "precision": "auto",
        "ulpUserFaceGroupLinking": "linked",
    }
    assert ai_settings_from_raw({"smartDetection": {"precision": {"bad": 1}}}).smart_detection == {}
    assert ai_settings_from_raw({"smartDetection": "oops"}).smart_detection is None


@pytest.mark.asyncio
@pytest.mark.parametrize("collection", [[None], ["key-1"], [{"id": "k"}, 7]])
async def test_invalid_device_rows_are_an_error_not_skipped(collection):
    mgr, _ = _manager({"aiprocessors": collection, "aiports": []})
    with pytest.raises(ValueError, match="invalid aiprocessors entry"):
        await mgr.list_ai_devices()


# ---------------------------------------------------------------------------
# AI policies (read and write)
# ---------------------------------------------------------------------------


class FakePolicyClient:
    """Stateful stand-in for the NVR ai-policies endpoint: a PATCH changes what the next GET returns.

    PATCH goes through ``api_request_raw`` and returns an empty body, as the real NVR may.
    ``after_patch`` optionally replaces the GET behaviour once a PATCH was sent.
    """

    def __init__(self, state, accept_patch=True, after_patch=None):
        self.state = {k: {"type": k, "enabled": v, "cameras": []} for k, v in state.items()}
        self.accept_patch = accept_patch
        self.after_patch = after_patch
        self.patched = False
        self.calls = []

    async def api_request(self, path, method="get", json=None, **_):
        assert method == "get" and path == "ai-policies", "writes must use api_request_raw"
        self.calls.append((method, path, json))
        if self.patched and self.after_patch is not None:
            return self.after_patch()
        return [dict(v) for v in self.state.values()]

    async def api_request_raw(self, path, method="get", json=None, **_):
        self.calls.append((method, path, json))
        policy = path.split("/", 1)[1]
        if self.accept_patch:
            self.state[policy]["enabled"] = json["enabled"]
        self.patched = True
        return b""


def _policy_manager(state, accept_patch=True, after_patch=None):
    cm = MagicMock()
    cm.client = FakePolicyClient(state, accept_patch, after_patch)
    return AiManager(cm, readback_sleep=AsyncMock()), cm.client


@pytest.mark.asyncio
async def test_list_ai_policies_shapes_rows():
    mgr, _ = _policy_manager({"aiSummary": False, "lprLegacy": True})
    assert await mgr.list_ai_policies() == [
        AiPolicy(type="aiSummary", enabled=False, camera_ids=[]),
        AiPolicy(type="lprLegacy", enabled=True, camera_ids=[]),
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
    assert result == {
        "policy_type": "aiSummary",
        "changed": True,
        "previous": {"enabled": False},
        "current": {"enabled": True},
    }
    assert ("patch", "ai-policies/aiSummary", {"enabled": True}) in client.calls
    assert client.calls[-1][:2] == ("get", "ai-policies")  # read-back came after the write


@pytest.mark.asyncio
async def test_policy_apply_fails_loudly_when_nvr_ignores_the_change():
    mgr, _ = _policy_manager({"aiSummary": False}, accept_patch=False)
    with pytest.raises(ValueError, match="still reports enabled=False"):
        await mgr.apply_ai_policy_update("aiSummary", True)
    # The read-back was retried over the whole bounded settle wait before giving up.
    assert [c.args[0] for c in mgr._readback_sleep.await_args_list] == list(READBACK_SETTLE_DELAYS_SECONDS)


@pytest.mark.asyncio
async def test_policy_apply_waits_for_a_change_the_nvr_applies_late():
    reads = iter([False, False, True])

    def late():
        return [{"type": "aiSummary", "enabled": next(reads), "cameras": []}]

    mgr, _ = _policy_manager({"aiSummary": False}, after_patch=late)
    result = await mgr.apply_ai_policy_update("aiSummary", True)
    assert result["changed"] is True and result["current"] == {"enabled": True}
    assert mgr._readback_sleep.await_count == 2


@pytest.mark.asyncio
async def test_policy_already_in_requested_state_is_not_written():
    mgr, client = _policy_manager({"aiSummary": True})
    result = await mgr.apply_ai_policy_update("aiSummary", True)
    assert result == {
        "policy_type": "aiSummary",
        "changed": False,
        "previous": {"enabled": True},
        "current": {"enabled": True},
    }
    assert [c[0] for c in client.calls] == ["get"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["personReverification", "../nvr", "", "aiSummary/extra"])
async def test_policy_rejects_unsupported_types_before_any_request(bad):
    mgr, client = _policy_manager({"aiSummary": False})
    with pytest.raises(ValueError, match="policy_type is not a supported AI policy"):
        await mgr.update_ai_policy(bad, True)
    with pytest.raises(ValueError, match="policy_type is not a supported AI policy"):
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


@pytest.mark.asyncio
async def test_policy_apply_tolerates_an_empty_patch_reply():
    mgr, client = _policy_manager({"deepUnderstanding": False})
    result = await mgr.apply_ai_policy_update("deepUnderstanding", True)
    assert result["current"] == {"enabled": True}
    assert [c[0] for c in client.calls] == ["get", "patch", "get"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "match"),
    [
        ([{"type": "aiSummary", "enabled": "false", "cameras": []}], "non-boolean enabled"),
        ([{"type": "aiSummary", "enabled": False, "cameras": ["cam-1"]}], "camera-scoped"),
        ([{"type": "aiSummary", "enabled": False}, {"type": "aiSummary", "enabled": True}], "refusing to guess"),
    ],
)
async def test_policy_write_requires_one_well_typed_nvr_wide_policy(rows, match):
    cm = MagicMock()
    cm.client.api_request = AsyncMock(return_value=rows)
    cm.client.api_request_raw = AsyncMock()
    mgr = AiManager(cm)
    with pytest.raises(ValueError, match=match):
        await mgr.apply_ai_policy_update("aiSummary", True)
    cm.client.api_request_raw.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rows",
    [[None], [{"type": "aiSummary", "enabled": False, "cameras": []}, {"enabled": True}]],
    ids=["null-row", "row-without-type"],
)
async def test_list_ai_policies_rejects_invalid_rows(rows):
    cm = MagicMock()
    cm.client.api_request = AsyncMock(return_value=rows)
    with pytest.raises(ValueError, match="ai-policies entry"):
        await AiManager(cm).list_ai_policies()


@pytest.mark.asyncio
async def test_list_ai_policies_rejects_a_string_camera_list():
    cm = MagicMock()
    cm.client.api_request = AsyncMock(return_value=[{"type": "aiSummary", "enabled": True, "cameras": "cam-1"}])
    with pytest.raises(ValueError, match="aiSummary.cameras"):
        await AiManager(cm).list_ai_policies()


@pytest.mark.asyncio
async def test_failed_read_back_after_a_sent_write_reports_an_unknown_outcome():
    def boom():
        raise ConnectionError("NVR went away")

    mgr, client = _policy_manager({"aiSummary": False}, after_patch=boom)
    with pytest.raises(AiPolicyVerificationError, match="outcome unknown"):
        await mgr.apply_ai_policy_update("aiSummary", True)
    assert ("patch", "ai-policies/aiSummary", {"enabled": True}) in client.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after",
    [
        [{"type": "aiSummary", "enabled": 1, "cameras": []}],
        [],
        [{"type": "aiSummary", "enabled": True, "cameras": []}, {"type": "aiSummary", "enabled": True, "cameras": []}],
    ],
    ids=["non-bool", "missing", "duplicate"],
)
async def test_malformed_read_back_is_unverified_not_a_mismatch(after):
    mgr, _ = _policy_manager({"aiSummary": False}, after_patch=lambda: after)
    with pytest.raises(AiPolicyVerificationError, match="outcome unknown"):
        await mgr.apply_ai_policy_update("aiSummary", True)


@pytest.mark.asyncio
async def test_pre_write_read_failure_is_a_plain_error_and_sends_nothing():
    cm = MagicMock()
    cm.client.api_request = AsyncMock(side_effect=ConnectionError("down"))
    cm.client.api_request_raw = AsyncMock()
    with pytest.raises(ConnectionError):
        await AiManager(cm).apply_ai_policy_update("aiSummary", True)
    cm.client.api_request_raw.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row",
    [{"type": "aiSummary", "enabled": False}, {"type": "aiSummary", "enabled": False, "cameras": None}],
    ids=["cameras-missing", "cameras-null"],
)
async def test_unknown_policy_scope_is_never_written(row):
    cm = MagicMock()
    cm.client.api_request = AsyncMock(return_value=[row])
    cm.client.api_request_raw = AsyncMock()
    mgr = AiManager(cm)
    assert (await mgr.list_ai_policies())[0].camera_ids is None  # reported as unknown, not as NVR-wide
    with pytest.raises(ValueError, match="no camera scope"):
        await mgr.update_ai_policy("aiSummary", True)
    with pytest.raises(ValueError, match="no camera scope"):
        await mgr.apply_ai_policy_update("aiSummary", True)
    cm.client.api_request_raw.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after",
    [
        [{"type": "aiSummary", "enabled": True, "cameras": ["cam-1"]}],
        [{"type": "aiSummary", "enabled": True}],
    ],
    ids=["became-camera-scoped", "scope-dropped"],
)
async def test_read_back_must_still_be_nvr_wide(after):
    mgr, _ = _policy_manager({"aiSummary": False}, after_patch=lambda: after)
    with pytest.raises(AiPolicyVerificationError, match="no longer shows one NVR-wide policy"):
        await mgr.apply_ai_policy_update("aiSummary", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [{"status": "invalid"}, "true", 1])
async def test_list_ai_policies_rejects_non_boolean_enabled(enabled):
    cm = MagicMock()
    cm.client.api_request = AsyncMock(return_value=[{"type": "aiSummary", "enabled": enabled, "cameras": []}])
    with pytest.raises(ValueError, match="non-boolean enabled"):
        await AiManager(cm).list_ai_policies()


@pytest.mark.parametrize("field", ["isAdopted", "isUpdating", "isThirdPartyDevice"])
def test_ai_device_rejects_non_boolean_flags(field):
    with pytest.raises(ValueError, match=f"non-boolean {field}"):
        ai_device_from_raw({"id": "ai-1", field: "true"}, "ai_key")


def test_ai_settings_rejects_non_boolean_reporting_flag():
    with pytest.raises(ValueError, match="non-boolean isAiReportingEnabled"):
        ai_settings_from_raw({"aiFeatureSettings": {}, "isAiReportingEnabled": 1})


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [{}, {"error": "restarting"}, {"nvr": None}])
async def test_missing_ai_inventory_requires_a_valid_nvr_section(raw):
    mgr, _ = _manager(raw)
    with pytest.raises(ValueError, match="no NVR section"):
        await mgr.list_ai_devices()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "status", "error_type"),
    [
        ("/proxy/protect/api/ai-policies", 404, AiFeatureUnsupportedError),
        ("/login/ai-policies", 404, BadRequest),
        ("/proxy/protect/api/ai-policies", 400, BadRequest),
    ],
)
async def test_only_a_missing_ai_policy_endpoint_is_unsupported(path, status, error_type):
    mgr, cm = _manager(None)
    cm.client.api_request.side_effect = BadRequest(
        f"Request failed: https://nvr.invalid{path} - Status: {status} - Reason: error"
    )
    with pytest.raises(error_type):
        await mgr.list_ai_policies()


# --- Turning off a policy that may discard stored data needs the destructive gate ---

_AI_GATE_VARS = (
    "UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE",
    "UNIFI_POLICY_PROTECT_DESTRUCTIVE",
    "UNIFI_PROTECT_READ_ONLY",
    "UNIFI_READ_ONLY",
)


@pytest.fixture
def closed_ai_gate(monkeypatch):
    for var in _AI_GATE_VARS:
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["faceRecognitionLegacy", "lprLegacy", "objectIndexing"])
async def test_turning_off_a_library_policy_is_refused_in_preview_and_apply_without_the_gate(closed_ai_gate, policy):
    from unifi_core.protect.managers.ai_manager import AiPolicyGateRefused

    mgr, client = _policy_manager({policy: True})
    with pytest.raises(AiPolicyGateRefused, match="UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE=true"):
        await mgr.update_ai_policy(policy, False)
    with pytest.raises(AiPolicyGateRefused, match="UNIFI_POLICY_PROTECT_DESTRUCTIVE=true"):
        await mgr.apply_ai_policy_update(policy, False)
    assert all(c[0] == "get" for c in client.calls), "a refused change must send nothing"


@pytest.mark.asyncio
@pytest.mark.parametrize("var", ["UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE", "UNIFI_POLICY_PROTECT_DESTRUCTIVE"])
async def test_an_open_gate_allows_turning_off_a_library_policy(closed_ai_gate, var):
    closed_ai_gate.setenv(var, "true")
    mgr, client = _policy_manager({"faceRecognitionLegacy": True})
    preview = await mgr.update_ai_policy("faceRecognitionLegacy", False)
    assert preview["proposed_changes"] == {"enabled": False}
    result = await mgr.apply_ai_policy_update("faceRecognitionLegacy", False)
    assert result["changed"] is True and result["current"] == {"enabled": False}
    assert ("patch", "ai-policies/faceRecognitionLegacy", {"enabled": False}) in client.calls


@pytest.mark.asyncio
async def test_read_only_mode_keeps_the_gate_closed(closed_ai_gate):
    from unifi_core.protect.managers.ai_manager import AiPolicyGateRefused

    closed_ai_gate.setenv("UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE", "true")
    closed_ai_gate.setenv("UNIFI_PROTECT_READ_ONLY", "true")
    mgr, _ = _policy_manager({"lprLegacy": True})
    with pytest.raises(AiPolicyGateRefused):
        await mgr.update_ai_policy("lprLegacy", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["aiSummary", "speechToText", "deepUnderstanding"])
async def test_turning_off_other_policies_stays_routine(closed_ai_gate, policy):
    mgr, _ = _policy_manager({policy: True})
    assert (await mgr.update_ai_policy(policy, False))["proposed_changes"] == {"enabled": False}
    assert (await mgr.apply_ai_policy_update(policy, False))["changed"] is True


@pytest.mark.asyncio
async def test_turning_on_or_a_no_op_off_is_never_refused(closed_ai_gate):
    mgr, _ = _policy_manager({"faceRecognitionLegacy": False, "objectIndexing": False})
    assert (await mgr.apply_ai_policy_update("faceRecognitionLegacy", True))["changed"] is True
    assert (await mgr.update_ai_policy("objectIndexing", False))["current_state"] == {"enabled": False}
    assert (await mgr.apply_ai_policy_update("objectIndexing", False))["changed"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "policy_type", "match"),
    [
        ([{"type": "aiSummary", "enabled": False, "cameras": ["cam-1"]}], "aiSummary", "camera-scoped"),
        ([{"type": "aiSummary", "enabled": False}, {"type": "aiSummary", "enabled": True}], "aiSummary", "guess"),
        ([{"type": "aiSummary", "enabled": False}], "aiSummary", "no camera scope"),
        ([], "aiSummary", "does not report"),
        ([], "personReverification", "policy_type is not a supported AI policy"),
    ],
    ids=["camera-scoped", "ambiguous", "no-scope", "missing", "unsupported"],
)
async def test_untoggleable_policy_raises_a_type_callers_can_tell_from_a_failed_write(rows, policy_type, match):
    """Preview and write refuse with ``AiPolicyNotToggleable``, still a ValueError for existing callers."""
    cm = MagicMock()
    cm.client.api_request = AsyncMock(return_value=rows)
    cm.client.api_request_raw = AsyncMock()
    mgr = AiManager(cm)
    for call in (mgr.update_ai_policy, mgr.apply_ai_policy_update):
        with pytest.raises(AiPolicyNotToggleable, match=match) as refused:
            await call(policy_type, True)
        assert isinstance(refused.value, ValueError)
    cm.client.api_request_raw.assert_not_awaited()


@pytest.mark.asyncio
async def test_unsettled_write_is_not_reported_as_untoggleable():
    mgr, _ = _policy_manager({"aiSummary": False}, accept_patch=False)
    with pytest.raises(ValueError, match="still reports") as failed:
        await mgr.apply_ai_policy_update("aiSummary", True)
    assert not isinstance(failed.value, AiPolicyNotToggleable)
