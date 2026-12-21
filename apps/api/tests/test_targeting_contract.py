"""The parts of the console-targeting contract that apply to the API, run against the API.

The API names controllers by UUID and is designed around resources, so it never
runs ``contract_v1.json`` whole. Three parts of it do apply: whether an action
reads or writes comes from its declared action and risk class; a write confirms
only with a preview token bound to its controller; and a refusal carries the
contract's code. These tests read the contract itself, so a change to it that
the API does not follow fails here.
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from unifi_api.services.actions import _classify_action
from unifi_api.services.manifest import CatalogLoadError, ManifestRegistry, ToolEntry, _parse_catalog
from unifi_core.targeting import WRITE_ACTIONS, load_targeting_contract, operation_for

from tests.test_action_risk_classes import (  # noqa: F401 (the autouse fixture applies here too)
    SAMPLE_ARGS,
    _add_controller,
    _bootstrap,
    _clean_policy_env,
    _open_gate,
    _post,
    _write,
)

CONTRACT = load_targeting_contract()
OPERATION_CASES = CONTRACT["operation_cases"]
API_KIND = {"read": "read", "write": "mutation"}


def _case_id(case: dict) -> str:
    return f"{case['permission_action']!r}/{case['risk']!r}"


def _classified(permission_action, risk, read_only_hint) -> str | None:
    """What the action dispatcher makes of an action declared this way; None when it refuses it."""
    entry = ToolEntry(
        name="contract_case",
        product="network",
        category="clients",
        manager="client_manager",
        method="get_clients",
        permission_action=permission_action,
        read_only_hint=read_only_hint,
        risk=risk,
    )
    try:
        return _classify_action(entry)
    except ValueError:
        return None


def _loaded(permission_action, risk, read_only_hint) -> str | None:
    """What the catalog loader and the dispatcher make of it together; None when either refuses it."""
    action = {
        "name": "contract_case",
        "product": "network",
        "category": "clients",
        "permission_action": permission_action,
        "read_only_hint": read_only_hint,
        "manager_attr": "client_manager",
        "manager_method": "get_clients",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    if risk is not None:
        action["risk"] = risk
    raw = json.dumps({"schema_version": 1, "actions": [action], "excluded": []})
    try:
        entry = _parse_catalog(raw)["contract_case"]
    except CatalogLoadError:
        return None
    return _classified(entry.permission_action, entry.risk, entry.read_only_hint)


# --- read or write -------------------------------------------------------------


@pytest.mark.parametrize("case", OPERATION_CASES, ids=_case_id)
def test_the_dispatcher_classifies_every_contract_case_as_core_does(case) -> None:
    expect = case["expect"]
    read_hint = _classified(case["permission_action"], case["risk"], True)
    write_hint = _classified(case["permission_action"], case["risk"], False)
    if expect == "read":
        assert (read_hint, write_hint) == ("read", None)
    elif expect == "write":
        assert (read_hint, write_hint) == (None, "mutation")
    else:
        assert (read_hint, write_hint) == (None, None)


@pytest.mark.parametrize("case", OPERATION_CASES, ids=_case_id)
def test_the_catalog_never_serves_a_contract_case_another_way(case) -> None:
    # The catalog may refuse more than the contract does (every write names its
    # reviewed risk class, one that erases data names its gate too, and a read
    # names no risk class at all), never less, and what it accepts it classifies as core does.
    expect = case["expect"]
    outcomes = {_loaded(case["permission_action"], case["risk"], hint) for hint in (True, False)}
    if expect == "read":
        assert outcomes <= {"read", None}
        if case["risk"] is None:
            assert "read" in outcomes
    elif expect == "write":
        assert "read" not in outcomes
        if case["permission_action"] in WRITE_ACTIONS and case["risk"] in ("none", "reachability"):
            assert "mutation" in outcomes
    else:
        assert outcomes == {None}


def test_every_packaged_action_reads_or_writes_as_core_says() -> None:
    registry = ManifestRegistry.load()
    assert len(registry) > 0
    for name in registry.all_tools():
        entry = registry.resolve(name)
        assert _classify_action(entry) == API_KIND[operation_for(entry.permission_action, entry.risk)], name


# --- refusals --------------------------------------------------------------------


def _assert_preview_refusal(response) -> None:
    assert response.status_code == 428
    detail = response.json()["detail"]
    assert detail["refused"] == CONTRACT["preview_refusal_code"]
    assert detail["mutation_applied"] is False


@pytest.mark.asyncio
async def test_a_confirm_without_its_preview_is_refused_with_the_contract_code(tmp_path, monkeypatch) -> None:
    name = "unifi_forget_client"
    _open_gate(monkeypatch, name)
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    args = SAMPLE_ARGS[name]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        _assert_preview_refusal(await _post(client, key, cid, name, args, confirm=True))
        _assert_preview_refusal(await _post(client, key, cid, name, args, confirm=True, token="not-a-token"))
    _write(manager, name).assert_not_awaited()
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_a_preview_confirms_only_on_the_controller_it_was_taken_for(tmp_path, monkeypatch) -> None:
    name, args = "unifi_forget_client", SAMPLE_ARGS["unifi_forget_client"]
    _open_gate(monkeypatch, name)
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    other = await _add_controller(app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token = (await _post(client, key, cid, name, args)).json()["preview_token"]
        _assert_preview_refusal(await _post(client, key, other, name, args, confirm=True, token=token))
    _write(manager, name).assert_not_awaited()
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_an_unnamed_controller_among_several_is_refused_with_the_contract_code(tmp_path) -> None:
    app, (key,), _, _ = await _bootstrap(tmp_path)
    await _add_controller(app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/v1/sites/default/networks", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 400
    assert response.json()["detail"]["refused"] == "target_required"
    assert "target_required" in CONTRACT["refusal_codes"]
    await app.state.engine.dispose()
