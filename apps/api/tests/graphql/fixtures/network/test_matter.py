"""Fixture e2e tests for the network/matter GraphQL resolvers and Strawberry types.

# tool: unifi_list_thread_networks
# tool: unifi_list_matter_nodes
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from unifi_api.graphql.types.network.matter import MatterFabric, MatterNode, ThreadBorderRouter, ThreadNetwork
from unifi_api.services.managers import ManagerFactory
from unifi_core.exceptions import UniFiAuthError, UniFiOperationError

from tests.graphql.fixtures._helpers import bootstrap, graphql_query, stub_managers

THREAD_NETWORK_A = {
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
            "fingerprint": {"internal": "never-exposed"},
        }
    ],
    "fabrics": [{"label": "HA Fabric", "vendor_id": 4939, "vendor_name": "Nabu Casa"}],
}

THREAD_NETWORK_B = {
    "name": "BetaThread",
    "extended_pan_id": "bbbb000011112222",
    "channel": 25,
    "devices": 1,
    "controller": "APPLE_HOME",
    "last_seen_at": 1735689700,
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
    "setup_code": "MT:SECRET-CODE-10",
    "commission_token": "secret-commission-10",
}

MATTER_NODE_2 = {
    "node_id": 20,
    "display_name": "Door Sensor",
    "device_name": "Eve Door",
    "status": "FAILED",
    "controller": "HOME_ASSISTANT",
    "channel": 25,
    "client_id": "thread-client-20",
    "has_identify": False,
    "error_code": "TIMEOUT",
    "created_at": 1735603300,
    "finished_at": None,
    "setup_code": "MT:SECRET-CODE-20",
}


def _stub(monkeypatch, *, networks=None, nodes=None):
    stub_managers(
        monkeypatch,
        {
            ("network", "matter_manager", "list_thread_networks"): (
                [THREAD_NETWORK_A, THREAD_NETWORK_B] if networks is None else networks
            ),
            ("network", "matter_manager", "list_matter_nodes"): (
                [MATTER_NODE_1, MATTER_NODE_2] if nodes is None else nodes
            ),
        },
    )


@pytest.mark.asyncio
async def test_thread_networks_and_matter_nodes_graphql(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="network")
    _stub(monkeypatch)

    body = await graphql_query(
        app,
        key,
        f'''{{ network {{
            threadNetworks(controller: "{cid}") {{
                items {{
                    name extendedPanId channel deviceCount controller lastSeen
                    borderRouters {{
                        name model vendor mac ip threadVersion networkName
                        extendedAddress reporterMac fresh firstSeen lastSeen
                    }}
                    fabrics {{ label vendorId vendorName }}
                }}
                nextCursor
            }}
            matterNodes(controller: "{cid}") {{
                items {{
                    nodeId name deviceName status controller channel
                    threadClientId hasIdentify errorCode createdAt finishedAt
                }}
                nextCursor
            }}
        }} }}''',
    )
    assert body.get("errors") is None, body
    networks = body["data"]["network"]["threadNetworks"]
    nodes = body["data"]["network"]["matterNodes"]
    assert networks["nextCursor"] is None
    assert nodes["nextCursor"] is None
    assert len(networks["items"]) == 2
    assert networks["items"][1] == {
        "name": "AlphaThread",
        "extendedPanId": "aaaa000011112222",
        "channel": 15,
        "deviceCount": 3,
        "controller": "HOME_ASSISTANT",
        "lastSeen": "2025-01-01T00:00:00+00:00",
        "borderRouters": [
            {
                "name": "Apple TV",
                "model": "Apple TV 4K",
                "vendor": "Apple",
                "mac": "aa:bb:cc:dd:ee:01",
                "ip": "192.0.2.20",
                "threadVersion": "1.3",
                "networkName": "AlphaThread",
                "extendedAddress": "1122334455667788",
                "reporterMac": "aa:bb:cc:dd:ee:ff",
                "fresh": True,
                "firstSeen": "2024-12-31T00:00:00+00:00",
                "lastSeen": "2025-01-01T00:00:00+00:00",
            }
        ],
        "fabrics": [{"label": "HA Fabric", "vendorId": 4939, "vendorName": "Nabu Casa"}],
    }
    assert len(nodes["items"]) == 2
    assert nodes["items"][1]["threadClientId"] == "thread-client-10"
    assert nodes["items"][0]["errorCode"] == "TIMEOUT"
    rendered = str(body)
    assert "MT:SECRET-CODE" not in rendered
    assert "secret-commission-10" not in rendered
    assert "never-exposed" not in rendered


@pytest.mark.asyncio
async def test_matter_graphql_empty_and_pagination(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="network")
    _stub(monkeypatch)

    page1 = await graphql_query(
        app,
        key,
        f'''{{ network {{
            threadNetworks(controller: "{cid}", limit: 1) {{ items {{ extendedPanId }} nextCursor }}
            matterNodes(controller: "{cid}", limit: 1) {{ items {{ nodeId }} nextCursor }}
        }} }}''',
    )
    assert page1.get("errors") is None, page1
    net_cursor = page1["data"]["network"]["threadNetworks"]["nextCursor"]
    node_cursor = page1["data"]["network"]["matterNodes"]["nextCursor"]
    assert net_cursor is not None
    assert node_cursor is not None

    page2 = await graphql_query(
        app,
        key,
        f'''{{ network {{
            threadNetworks(controller: "{cid}", limit: 1, cursor: "{net_cursor}") {{
                items {{ extendedPanId }} nextCursor
            }}
            matterNodes(controller: "{cid}", limit: 1, cursor: "{node_cursor}") {{
                items {{ nodeId }} nextCursor
            }}
        }} }}''',
    )
    assert page2.get("errors") is None, page2
    assert page2["data"]["network"]["threadNetworks"]["nextCursor"] is None
    assert page2["data"]["network"]["matterNodes"]["nextCursor"] is None
    assert [
        page1["data"]["network"]["threadNetworks"]["items"][0]["extendedPanId"],
        page2["data"]["network"]["threadNetworks"]["items"][0]["extendedPanId"],
    ] == ["bbbb000011112222", "aaaa000011112222"]
    assert [
        page1["data"]["network"]["matterNodes"]["items"][0]["nodeId"],
        page2["data"]["network"]["matterNodes"]["items"][0]["nodeId"],
    ] == [20, 10]

    _stub(monkeypatch, networks=[], nodes=[])
    empty = await graphql_query(
        app,
        key,
        f'''{{ network {{
            threadNetworks(controller: "{cid}") {{ items {{ name }} nextCursor }}
            matterNodes(controller: "{cid}") {{ items {{ nodeId }} nextCursor }}
        }} }}''',
    )
    assert empty.get("errors") is None, empty
    assert empty["data"]["network"] == {
        "threadNetworks": {"items": [], "nextCursor": None},
        "matterNodes": {"items": [], "nextCursor": None},
    }


@pytest.mark.asyncio
async def test_matter_graphql_per_site_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="network")
    stub_managers(monkeypatch, {})

    async def _get(self, session, controller_id, product, attr_name, *, site=None):
        mgr = AsyncMock()
        mgr.list_thread_networks.return_value = [{"name": f"net-{site}", "extended_pan_id": f"pan-{site}"}]
        mgr.list_matter_nodes.return_value = [{"node_id": 1, "display_name": f"node-{site}", "client_id": f"c-{site}"}]
        return mgr

    monkeypatch.setattr(ManagerFactory, "get_domain_manager", _get)

    body = await graphql_query(
        app,
        key,
        f'''{{ network {{
            aNet: threadNetworks(controller: "{cid}", site: "a") {{ items {{ name }} }}
            bNet: threadNetworks(controller: "{cid}", site: "b") {{ items {{ name }} }}
            aNode: matterNodes(controller: "{cid}", site: "a") {{ items {{ name threadClientId }} }}
            bNode: matterNodes(controller: "{cid}", site: "b") {{ items {{ name threadClientId }} }}
        }} }}''',
    )
    assert body.get("errors") is None, body
    assert body["data"]["network"] == {
        "aNet": {"items": [{"name": "net-a"}]},
        "bNet": {"items": [{"name": "net-b"}]},
        "aNode": {"items": [{"name": "node-a", "threadClientId": "c-a"}]},
        "bNode": {"items": [{"name": "node-b", "threadClientId": "c-b"}]},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc,expected_substr,forbidden_substr",
    [
        (
            UniFiAuthError("Matter/Thread inventory requires Network session authentication."),
            "session authentication",
            None,
        ),
        (UniFiOperationError("Failed to list Matter nodes (Network 11+)."), "Network 11+", None),
        (RuntimeError("private-controller-secret"), "RuntimeError", "private-controller-secret"),
    ],
)
async def test_matter_graphql_errors_are_safe(tmp_path, monkeypatch, exc, expected_substr, forbidden_substr):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="network")
    stub_managers(monkeypatch, {})

    async def _get(self, session, controller_id, product, attr_name, *, site=None):
        mgr = AsyncMock()
        mgr.list_thread_networks.side_effect = exc
        mgr.list_matter_nodes.side_effect = exc
        return mgr

    monkeypatch.setattr(ManagerFactory, "get_domain_manager", _get)

    body_net = await graphql_query(
        app, key, f'{{ network {{ threadNetworks(controller: "{cid}") {{ items {{ name }} }} }} }}'
    )
    body_node = await graphql_query(
        app, key, f'{{ network {{ matterNodes(controller: "{cid}") {{ items {{ nodeId }} }} }} }}'
    )
    for body in (body_net, body_node):
        assert body["errors"]
        msg = body["errors"][0]["message"]
        assert expected_substr in msg
        if forbidden_substr:
            assert forbidden_substr not in msg


def test_matter_strawberry_types_helpers_and_fields():
    assert ThreadNetwork.render_hint("list") == {
        "kind": "list",
        "primary_key": "extended_pan_id",
        "display_columns": ["name", "channel", "device_count", "controller"],
    }
    assert MatterNode.render_hint("list") == {
        "kind": "list",
        "primary_key": "node_id",
        "display_columns": ["name", "status", "controller", "channel"],
    }
    tn = ThreadNetwork.from_manager_output(THREAD_NETWORK_A, redact_sensitive=False)
    assert isinstance(tn.border_routers[0], ThreadBorderRouter)
    assert isinstance(tn.fabrics[0], MatterFabric)
    assert tn.to_dict()["extended_pan_id"] == "aaaa000011112222"

    mn = MatterNode.from_manager_output(MATTER_NODE_1, redact_sensitive=False)
    assert mn.to_dict()["thread_client_id"] == "thread-client-10"
