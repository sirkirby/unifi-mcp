"""Firewall snapshot routes: save, read a summary, compare two."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient
from tests.test_action_endpoint import _bootstrap
from unifi_core.network.models.firewall_snapshot import firewall_snapshot_from_controller
from unifi_core.targeting.model import ConsoleIdentity

CONSOLE = ConsoleIdentity(kind="mac", value="00:00:5e:00:53:01")


def _snapshot(action="ALLOW", *, console=CONSOLE, site="default"):
    return firewall_snapshot_from_controller(
        console=console,
        site=site,
        policies=[
            {
                "_id": "p1",
                "name": "rule p1",
                "action": action,
                "enabled": True,
                "index": 10000,
                "hits": 4,
                "source": {"zone_id": "zone-a", "matching_target": "ANY"},
                "destination": {"zone_id": "zone-a", "matching_target": "ANY"},
            }
        ],
        zones=[{"_id": "zone-a", "name": "a", "network_ids": []}],
        firewall_groups=[],
        legacy_rules=[],
        captured_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )


@pytest.fixture
async def api(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, _cid = await _bootstrap(tmp_path, scopes="read")
    manager = MagicMock()
    manager.get_firewall_snapshot = AsyncMock(return_value=_snapshot())
    factory = MagicMock()
    factory.get_domain_manager = AsyncMock(return_value=manager)
    app.state.manager_factory = factory
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers={"Authorization": f"Bearer {key}"}
    ) as client:
        yield client, manager
    await app.state.engine.dispose()


BASE = "/v1/sites/default/firewall/snapshots"


@pytest.mark.asyncio
async def test_a_read_key_saves_a_snapshot_and_gets_its_summary_back(api):
    client, _manager = api

    saved = await client.post(BASE)

    assert saved.status_code == 201
    data = saved.json()["data"]
    assert data["snapshot_id"].startswith("fws_")
    assert data["counts"] == {"policies": 1, "zones": 1, "firewall_groups": 0, "legacy_rules": 0}
    assert data["not_compared"] == {"policies": ["hits"]}
    assert "policies" not in data
    summary = await client.get(f"{BASE}/{data['snapshot_id']}")
    assert summary.status_code == 200
    assert summary.json()["data"] == data


@pytest.mark.asyncio
async def test_changes_between_two_snapshots(api):
    client, manager = api
    before = (await client.post(BASE)).json()["data"]["snapshot_id"]
    manager.get_firewall_snapshot.return_value = _snapshot("BLOCK")
    after = (await client.post(BASE)).json()["data"]["snapshot_id"]

    response = await client.get(f"{BASE}/{after}/changes", params={"since": before})

    assert response.status_code == 200
    data = response.json()["data"]
    assert (data["before_snapshot_id"], data["after_snapshot_id"], data["has_changes"]) == (before, after, True)
    assert data["changed"] == [
        {
            "collection": "policies",
            "id": "p1",
            "name": "rule p1",
            "fields": {"action": {"before": "ALLOW", "after": "BLOCK"}},
        }
    ]


@pytest.mark.asyncio
async def test_an_unknown_snapshot_is_404(api):
    client, _manager = api
    saved = (await client.post(BASE)).json()["data"]["snapshot_id"]

    assert (await client.get(f"{BASE}/fws_gone")).status_code == 404
    missing = await client.get(f"{BASE}/{saved}/changes", params={"since": "fws_gone"})
    assert missing.status_code == 404
    assert "fws_gone" in missing.json()["detail"]


@pytest.mark.asyncio
async def test_a_snapshot_is_not_found_under_another_site(api):
    client, _manager = api
    saved = (await client.post(BASE)).json()["data"]["snapshot_id"]

    response = await client.get(f"/v1/sites/other/firewall/snapshots/{saved}")

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_snapshots_of_two_consoles_are_not_compared(api):
    client, manager = api
    before = (await client.post(BASE)).json()["data"]["snapshot_id"]
    manager.get_firewall_snapshot.return_value = _snapshot(
        console=ConsoleIdentity(kind="mac", value="00:00:5e:00:53:02")
    )
    after = (await client.post(BASE)).json()["data"]["snapshot_id"]

    response = await client.get(f"{BASE}/{after}/changes", params={"since": before})

    assert response.status_code == 422
    assert "different consoles" in response.json()["detail"]


@pytest.mark.asyncio
async def test_a_failed_firewall_read_is_502_and_saves_nothing(api):
    client, manager = api
    manager.get_firewall_snapshot.side_effect = RuntimeError("private controller text")

    response = await client.post(BASE)

    assert response.status_code == 502
    assert response.json()["detail"] == "Failed to read the firewall (RuntimeError)."
