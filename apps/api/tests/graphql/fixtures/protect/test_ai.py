"""Fixture e2e tests for protect/ai resolvers.

# tool: protect_list_ai_devices
# tool: protect_get_ai_settings
# tool: protect_list_ai_policies
"""

from __future__ import annotations

import pytest
from unifi_core.protect.models.ai import AiDevice, AiFeatureSetting, AiPolicy, AiSettings

from tests.graphql.fixtures._helpers import bootstrap, graphql_query, stub_managers


@pytest.mark.asyncio
async def test_protect_ai_devices(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "ai_manager", "list_ai_devices"): [
                AiDevice(id="aik-1", kind="ai_key", name="Key", firmware_version="2.2.8"),
                AiDevice(id="aip-1", kind="ai_port", name="Port", paired_camera_count=0),
            ],
        },
    )
    body = await graphql_query(app, key, f'{{ protect {{ aiDevices(controller: "{cid}") {{ devices count }} }} }}')
    assert body.get("errors") is None, body
    result = body["data"]["protect"]["aiDevices"]
    assert result["count"] == 2
    assert [d["id"] for d in result["devices"]] == ["aik-1", "aip-1"]


@pytest.mark.asyncio
async def test_protect_ai_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "ai_manager", "get_ai_settings"): AiSettings(
                features=[AiFeatureSetting(feature="face_recognition", enabled=True, all_cameras=True, camera_ids=[])],
                ai_reporting_enabled=False,
            ),
        },
    )
    body = await graphql_query(
        app,
        key,
        f'{{ protect {{ aiSettings(controller: "{cid}") {{ features aiReportingEnabled }} }} }}',
    )
    assert body.get("errors") is None, body
    result = body["data"]["protect"]["aiSettings"]
    assert result["aiReportingEnabled"] is False
    assert result["features"][0]["feature"] == "face_recognition"


@pytest.mark.asyncio
async def test_protect_ai_policies(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "ai_manager", "list_ai_policies"): [
                AiPolicy(type="aiSummary", enabled=True, camera_ids=[]),
                AiPolicy(type="speechToText", enabled=False, camera_ids=["cam-1"]),
            ],
        },
    )
    body = await graphql_query(app, key, f'{{ protect {{ aiPolicies(controller: "{cid}") {{ policies count }} }} }}')
    assert body.get("errors") is None, body
    result = body["data"]["protect"]["aiPolicies"]
    assert result["count"] == 2
    assert result["policies"][1] == {"type": "speechToText", "enabled": False, "camera_ids": ["cam-1"]}
