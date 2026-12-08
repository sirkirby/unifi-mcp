"""REST routes for Protect AI devices, AI settings and AI policies."""

import pytest
from httpx import ASGITransport, AsyncClient
from unifi_core.protect.managers.ai_manager import AiManager
from unifi_core.protect.models.ai import AiDevice, AiFeatureSetting, AiPolicy, AiSettings

from tests.routes.resources.test_protect_events_system import _bootstrap, _stub_connection


async def _get(app, key, path):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        return await c.get(path, headers={"Authorization": f"Bearer {key}"})


@pytest.mark.asyncio
async def test_list_ai_devices_route(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    _stub_connection(app, cid)

    async def fake(self):
        return [AiDevice(id="aik-1", kind="ai_key", name="Key")]

    monkeypatch.setattr(AiManager, "list_ai_devices", fake)
    r = await _get(app, key, f"/v1/sites/default/ai-devices?controller={cid}")
    assert r.status_code == 200, r.text
    device = r.json()["data"]["devices"][0]
    assert device["id"] == "aik-1"
    assert "is_connected" in device and device["is_connected"] is None


@pytest.mark.asyncio
async def test_get_ai_settings_route(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    _stub_connection(app, cid)

    async def fake(self):
        return AiSettings(features=[AiFeatureSetting(feature="face_recognition", enabled=True)])

    monkeypatch.setattr(AiManager, "get_ai_settings", fake)
    r = await _get(app, key, f"/v1/sites/default/ai-settings?controller={cid}")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["features"][0]["enabled"] is True


@pytest.mark.asyncio
async def test_ai_routes_reject_a_controller_without_protect(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path, products="network")
    for path in ("ai-devices", "ai-settings", "ai-policies"):
        r = await _get(app, key, f"/v1/sites/default/{path}?controller={cid}")
        assert r.status_code == 409, r.text


@pytest.mark.asyncio
async def test_list_ai_policies_route(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    _stub_connection(app, cid)

    async def fake(self):
        return [AiPolicy(type="aiSummary", enabled=False, camera_ids=[]), AiPolicy(type="deepUnderstanding")]

    monkeypatch.setattr(AiManager, "list_ai_policies", fake)
    r = await _get(app, key, f"/v1/sites/default/ai-policies?controller={cid}")
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {
        "policies": [
            {"type": "aiSummary", "enabled": False, "camera_ids": []},
            {"type": "deepUnderstanding", "enabled": None, "camera_ids": None},
        ],
        "count": 2,
    }


def test_ai_policy_update_dispatches_to_the_applying_method() -> None:
    from unifi_api.services.dispatch_overrides import DISPATCH_OVERRIDES

    assert DISPATCH_OVERRIDES["protect_update_ai_policy"] == ("ai_manager", "apply_ai_policy_update")
