"""Fixture e2e tests for access/policies and schedules resolvers.

# tool: access_list_policies
# tool: access_get_policy
# tool: access_list_schedules
"""

from __future__ import annotations

import pytest

from tests.graphql.fixtures._helpers import bootstrap, graphql_query, stub_managers


@pytest.mark.asyncio
async def test_access_policies_list(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="access")
    stub_managers(
        monkeypatch,
        {
            ("access", "policy_manager", "list_policies"): [
                {"unique_id": "pol1", "name": "Office Hours", "configs": {"is_active": True}},
                {"unique_id": "pol2", "name": "After Hours", "configs": {"is_active": False}},
            ],
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        access {{ policies(controller: "{cid}", limit: 10) {{
            items {{ id name enabled }}
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    items = body["data"]["access"]["policies"]["items"]
    assert len(items) == 2
    assert {it["id"]: it["enabled"] for it in items} == {"pol1": True, "pol2": False}


@pytest.mark.asyncio
async def test_access_policy_detail(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="access")
    stub_managers(
        monkeypatch,
        {
            ("access", "policy_manager", "list_policies"): [
                {"unique_id": "pol1", "name": "Office Hours", "configs": {"is_active": True}},
            ],
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        access {{ policy(controller: "{cid}", id: "pol1") {{
            id name enabled
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    assert body["data"]["access"]["policy"]["id"] == "pol1"
    assert body["data"]["access"]["policy"]["name"] == "Office Hours"


@pytest.mark.asyncio
async def test_access_schedules_list(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="access")
    stub_managers(
        monkeypatch,
        {
            ("access", "policy_manager", "list_schedules"): [
                {"unique_id": "sched1", "name": "Weekdays", "is_default": True},
                {"unique_id": "sched2", "name": "Weekends", "is_default": False},
            ],
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        access {{ schedules(controller: "{cid}", limit: 10) {{
            items {{ id name isDefault }}
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    items = body["data"]["access"]["schedules"]["items"]
    assert len(items) == 2
    assert {it["id"]: it["isDefault"] for it in items} == {"sched1": True, "sched2": False}
