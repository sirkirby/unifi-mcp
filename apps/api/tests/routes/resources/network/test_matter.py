"""REST resource route tests for Network 11+ Matter and Thread endpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from unifi_api.db.models import ApiKey, Controller
from unifi_api.graphql.type_registry_init import build_type_registry
from unifi_api.graphql.types.network.matter import MatterNode, ThreadNetwork
from unifi_api.services.actions import dispatch_action
from unifi_api.services.manifest import ManifestRegistry, ToolEntry
from unifi_core.exceptions import UniFiAuthError, UniFiOperationError
from unifi_core.network.managers.matter_manager import MatterManager, matter_session_required_message

from ..test_network_misc import _bootstrap, _stub_connection

THREAD_NETWORK_1 = {
    "name": "AlphaThread",
    "extended_pan_id": "aaaa000011112222",
    "channel": 15,
    "devices": 3,
    "controller": "HOME_ASSISTANT",
    "last_seen_at": 1735689600,
    "border_routers": [
        {
            "name": "Apple TV",
            "model_name": "Apple TV 4K",
            "vendor_name": "Apple",
            "mac": "aa:bb:cc:dd:ee:01",
            "ip": "192.0.2.20",
            "thread_version": "1.3",
            "network_name": "AlphaThread",
            "extended_address": "1122334455667788",
            "reporter_mac": "aa:bb:cc:dd:ee:ff",
            "fresh": True,
            "first_seen_at": 1735603200,
            "last_seen_at": 1735689600,
            "fingerprint": {"secret": "must-not-leak"},
        }
    ],
    "fabrics": [{"label": "HA Fabric", "vendor_id": 4939, "vendor_name": "Nabu Casa"}],
}

THREAD_NETWORK_2 = {
    "name": "FallbackNameOnly",
    "channel": 20,
    "devices": 1,
    "controller": "APPLE_HOME",
    "border_routers": [],
    "fabrics": [],
}

MATTER_NODE_1 = {
    "node_id": 10,
    "display_name": "Desk Lamp",
    "device_name": "Nanoleaf Bulb",
    "status": "COMMISSIONED",
    "controller": "HOME_ASSISTANT",
    "channel": 15,
    "client_id": "thread-client-10",
    "has_identify": True,
    "error_code": None,
    "created_at": 1735603200,
    "finished_at": 1735603260,
    "setup_code": "MT:SECRET-SETUP-CODE",
    "commission_token": "secret-token-value",
}

MATTER_NODE_2 = {
    "node_id": None,
    "display_name": "Fallback Client ID Node",
    "device_name": "Pending Device",
    "status": "COMMISSIONING",
    "controller": "HOME_ASSISTANT",
    "channel": 20,
    "client_id": "thread-client-fallback",
    "has_identify": False,
    "error_code": None,
}


@pytest.mark.asyncio
async def test_thread_networks_and_matter_nodes_rest_list_and_scrub(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    _stub_connection(app, cid)
    monkeypatch.setattr(MatterManager, "list_thread_networks", AsyncMock(return_value=[THREAD_NETWORK_1]))
    monkeypatch.setattr(MatterManager, "list_matter_nodes", AsyncMock(return_value=[MATTER_NODE_1]))

    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        net_res = await client.get(f"/v1/sites/default/thread-networks?controller={cid}", headers=headers)
        node_res = await client.get(f"/v1/sites/default/matter/nodes?controller={cid}", headers=headers)

    assert net_res.status_code == 200, net_res.text
    assert node_res.status_code == 200, node_res.text

    net_body = net_res.json()
    assert net_body["next_cursor"] is None
    assert net_body["render_hint"] == ThreadNetwork.render_hint("list")
    assert len(net_body["items"]) == 1
    assert net_body["items"][0]["extended_pan_id"] == "aaaa000011112222"
    assert net_body["items"][0]["border_routers"][0]["mac"] == "aa:bb:cc:dd:ee:01"
    assert net_body["items"][0]["fabrics"] == [{"label": "HA Fabric", "vendor_id": 4939, "vendor_name": "Nabu Casa"}]
    assert "must-not-leak" not in net_res.text

    node_body = node_res.json()
    assert node_body["next_cursor"] is None
    assert node_body["render_hint"] == MatterNode.render_hint("list")
    assert len(node_body["items"]) == 1
    assert node_body["items"][0]["node_id"] == 10
    assert node_body["items"][0]["thread_client_id"] == "thread-client-10"
    assert "MT:SECRET-SETUP-CODE" not in node_res.text
    assert "secret-token-value" not in node_res.text


@pytest.mark.asyncio
async def test_matter_rest_empty_lists(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    _stub_connection(app, cid)
    monkeypatch.setattr(MatterManager, "list_thread_networks", AsyncMock(return_value=[]))
    monkeypatch.setattr(MatterManager, "list_matter_nodes", AsyncMock(return_value=[]))

    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        net_res = await client.get(f"/v1/sites/default/thread-networks?controller={cid}", headers=headers)
        node_res = await client.get(f"/v1/sites/default/matter/nodes?controller={cid}", headers=headers)

    assert net_res.status_code == 200
    assert node_res.status_code == 200
    assert net_res.json()["items"] == []
    assert net_res.json()["next_cursor"] is None
    assert node_res.json()["items"] == []
    assert node_res.json()["next_cursor"] is None


@pytest.mark.asyncio
async def test_matter_rest_pagination_and_invalid_cursor(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    _stub_connection(app, cid)
    monkeypatch.setattr(
        MatterManager, "list_thread_networks", AsyncMock(return_value=[THREAD_NETWORK_1, THREAD_NETWORK_2])
    )
    monkeypatch.setattr(MatterManager, "list_matter_nodes", AsyncMock(return_value=[MATTER_NODE_1, MATTER_NODE_2]))

    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        net_p1 = await client.get(f"/v1/sites/default/thread-networks?controller={cid}&limit=1", headers=headers)
        assert net_p1.status_code == 200
        net_cursor = net_p1.json()["next_cursor"]
        assert net_cursor is not None
        net_p2 = await client.get(
            f"/v1/sites/default/thread-networks?controller={cid}&limit=1&cursor={net_cursor}",
            headers=headers,
        )
        assert net_p2.status_code == 200
        assert net_p2.json()["next_cursor"] is None
        assert len(net_p1.json()["items"]) == 1
        assert len(net_p2.json()["items"]) == 1

        node_p1 = await client.get(f"/v1/sites/default/matter/nodes?controller={cid}&limit=1", headers=headers)
        assert node_p1.status_code == 200
        node_cursor = node_p1.json()["next_cursor"]
        assert node_cursor is not None
        node_p2 = await client.get(
            f"/v1/sites/default/matter/nodes?controller={cid}&limit=1&cursor={node_cursor}",
            headers=headers,
        )
        assert node_p2.status_code == 200
        assert node_p2.json()["next_cursor"] is None

        bad_net = await client.get(
            f"/v1/sites/default/thread-networks?controller={cid}&cursor=not-valid-base64!",
            headers=headers,
        )
        bad_node = await client.get(
            f"/v1/sites/default/matter/nodes?controller={cid}&cursor=not-valid-base64!",
            headers=headers,
        )
    assert bad_net.status_code == 400
    assert bad_net.json()["detail"] == "invalid cursor"
    assert bad_node.status_code == 400
    assert bad_node.json()["detail"] == "invalid cursor"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/v1/sites/default/thread-networks",
        "/v1/sites/default/matter/nodes",
    ],
)
@pytest.mark.parametrize(
    "model,values,status",
    [
        (ApiKey, {"scopes": "write"}, 403),
        (Controller, {"product_kinds": "protect"}, 409),
    ],
)
async def test_matter_routes_require_read_scope_and_network_capability(
    tmp_path, monkeypatch, path, model, values, status
):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    _stub_connection(app, cid)
    async with app.state.sessionmaker() as session:
        await session.execute(update(model).values(**values))
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get(f"{path}?controller={cid}", headers={"Authorization": f"Bearer {key}"})
    assert res.status_code == status


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc,expected_substr,forbidden_substr",
    [
        (UniFiAuthError(matter_session_required_message(None)), "session authentication", None),
        (UniFiOperationError("Failed to list Thread networks (Network 11+)."), "Network 11+", None),
        (RuntimeError("private-secret-192.0.2.99"), "RuntimeError", "private-secret-192.0.2.99"),
    ],
)
async def test_matter_rest_error_handling_is_value_free(tmp_path, monkeypatch, exc, expected_substr, forbidden_substr):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    _stub_connection(app, cid)
    monkeypatch.setattr(MatterManager, "list_thread_networks", AsyncMock(side_effect=exc))
    monkeypatch.setattr(MatterManager, "list_matter_nodes", AsyncMock(side_effect=exc))

    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        net_res = await client.get(f"/v1/sites/default/thread-networks?controller={cid}", headers=headers)
        node_res = await client.get(f"/v1/sites/default/matter/nodes?controller={cid}", headers=headers)

    for res in (net_res, node_res):
        assert res.status_code == 502
        assert expected_substr in res.json()["detail"]
        if forbidden_substr:
            assert forbidden_substr not in res.text


@pytest.mark.asyncio
async def test_matter_type_registry_and_action_dispatch():
    types = build_type_registry()
    assert types.lookup_tool("unifi_list_thread_networks") == (ThreadNetwork, "list")
    assert types.lookup_tool("unifi_list_matter_nodes") == (MatterNode, "list")

    manager = MagicMock()
    manager.list_thread_networks = AsyncMock(return_value=[THREAD_NETWORK_1])
    manager.list_matter_nodes = AsyncMock(return_value=[MATTER_NODE_1])
    factory = MagicMock()
    factory.get_domain_manager = AsyncMock(return_value=manager)
    registry = ManifestRegistry(
        {
            "unifi_list_thread_networks": ToolEntry(
                name="unifi_list_thread_networks",
                product="network",
                category="matter",
                manager="matter_manager",
                method="list_thread_networks",
                permission_action="read",
                read_only_hint=True,
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            ),
            "unifi_list_matter_nodes": ToolEntry(
                name="unifi_list_matter_nodes",
                product="network",
                category="matter",
                manager="matter_manager",
                method="list_matter_nodes",
                permission_action="read",
                read_only_hint=True,
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            ),
        }
    )

    net_result = await dispatch_action(
        registry=registry,
        factory=factory,
        session=MagicMock(),
        tool_name="unifi_list_thread_networks",
        controller_id="cid-1",
        controller_products=["network"],
        site="default",
        args={},
        confirm=False,
    )
    node_result = await dispatch_action(
        registry=registry,
        factory=factory,
        session=MagicMock(),
        tool_name="unifi_list_matter_nodes",
        controller_id="cid-1",
        controller_products=["network"],
        site="default",
        args={},
        confirm=False,
    )
    assert net_result == [THREAD_NETWORK_1]
    assert node_result == [MATTER_NODE_1]


def test_matter_manager_factory_wiring():
    from unifi_api.services.managers import _build_network_managers
    from unifi_core.network.managers.matter_manager import MatterManager

    fake_cm = MagicMock()
    builders = _build_network_managers()
    assert "matter_manager" in builders
    mgr = builders["matter_manager"](fake_cm)
    assert isinstance(mgr, MatterManager)
    assert mgr._connection is fake_cm
