"""Network references REST route: shape, cold-cache errors and the session read."""

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from unifi_core.exceptions import (
    UniFiAuthError,
    UniFiConnectionError,
    UniFiPermissionError,
)

from tests.routes.resources.test_network_resources import _bootstrap

REFERENCE_READ = {
    "network_id": "net-1",
    "name": "Corporate",
    "references": {
        "wlans": [{"id": "wlan-1", "name": "Office"}],
        "port_profiles": [{"id": "p-1", "name": "All", "role": ["native"]}],
        "device_port_overrides": [
            {
                "device_id": "dev-1",
                "device_name": "Switch",
                "device_mac": "aa:bb:cc:dd:ee:01",
                "port_idx": 3,
                "role": ["native"],
            }
        ],
        "firewall_policies": [{"id": "fp-1", "name": "Block", "direction": "source"}],
        "clients": [{"mac": "aa:bb:cc:dd:ee:02", "name": "Laptop", "hostname": "laptop", "reason": "fixed_ip"}],
    },
    "counts": {
        "wlans": 1,
        "port_profiles": 1,
        "device_port_overrides": 1,
        "firewall_policies": 1,
        "clients": 1,
    },
    "unavailable": [],
}


def _stub_manager(monkeypatch, app, manager) -> None:
    async def fake_get_domain_manager(*args, **kwargs):
        return manager

    monkeypatch.setattr(app.state.manager_factory, "get_domain_manager", fake_get_domain_manager)


def _stub_manager_error(monkeypatch, app, error) -> None:
    async def fake_get_domain_manager(*args, **kwargs):
        raise error

    monkeypatch.setattr(app.state.manager_factory, "get_domain_manager", fake_get_domain_manager)


@pytest.mark.asyncio
async def test_detail_returns_every_family(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)

    async def fake_get_network_references(network_id, **kwargs):
        assert network_id == "net-1"
        assert kwargs == {"include_clients": True}
        return REFERENCE_READ

    _stub_manager(monkeypatch, app, SimpleNamespace(get_network_references=fake_get_network_references))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(
            f"/v1/sites/default/networks/net-1/references?controller={cid}",
            headers={"Authorization": f"Bearer {key}"},
        )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["data"]["network_id"] == "net-1"
    assert body["data"]["counts"]["clients"] == 1
    assert body["data"]["references"]["clients"][0]["reason"] == "fixed_ip"
    assert body["data"]["references"]["device_port_overrides"][0]["device_mac"] == "aa:bb:cc:dd:ee:01"
    assert body["render_hint"]["kind"] == "detail"


@pytest.mark.asyncio
async def test_cold_cache_permission_failure_is_403(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    _stub_manager_error(monkeypatch, app, UniFiPermissionError("denied"))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(
            f"/v1/sites/default/networks/net-1/references?controller={cid}",
            headers={"Authorization": f"Bearer {key}"},
        )

    assert r.status_code == 403, r.text


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [UniFiAuthError("rejected"), UniFiConnectionError("no answer")])
async def test_cold_cache_transport_failure_is_502(tmp_path, monkeypatch, error) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    _stub_manager_error(monkeypatch, app, error)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(
            f"/v1/sites/default/networks/net-1/references?controller={cid}",
            headers={"Authorization": f"Bearer {key}"},
        )

    assert r.status_code == 502, r.text
