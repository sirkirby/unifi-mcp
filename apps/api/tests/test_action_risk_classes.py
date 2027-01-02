"""Risk classes on the action endpoint, through the real route and the packaged catalog.

An ``erases_data`` action is refused until its server's destructive gate is
open. ``erases_data`` and ``reachability`` actions confirm only with a token
from their own preview. Actions with a core check run it in the preview and
before the write, and core's refusal reaches the caller unchanged.
"""

from __future__ import annotations

import inspect
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from unifi_api.auth.api_key import generate_key, hash_key
from unifi_api.config import ApiConfig, DbConfig, HttpConfig, LoggingConfig
from unifi_api.db.crypto import ColumnCipher, derive_key
from unifi_api.db.models import ApiKey, AuditLog, Base, Controller
from unifi_api.server import create_app
from unifi_api.services.dispatch_overrides import DISPATCH_ARG_TRANSLATORS
from unifi_api.services.manifest import ManifestRegistry
from unifi_api.services.preview_tokens import PreviewTokenRejected, PreviewTokenStore
from unifi_api.services.risk_assessments import RISK_ASSESSORS, value_free_reason
from unifi_core.access.managers.credential_manager import CredentialManager
from unifi_core.exceptions import UniFiValidationError
from unifi_core.network.reachability import ReachabilityRefusal
from unifi_core.policy_gate import FORCED_PREVIEW_RISKS, RISK_ERASES_DATA, RISK_NONE, RISK_REACHABILITY
from unifi_core.protect.models.ai import AiPolicy
from unifi_core.targeting import load_targeting_contract

from tests.risk_helpers import CORE_CHECK_RESULTS, stub_core_checks
from tests.test_action_catalog_invocation_contract import PRODUCT_PACKAGES, REPO_ROOT, _manager_types

REGISTRY = ManifestRegistry.load()
MAC = "aa:bb:cc:00:00:01"

# A request each risk-bearing action accepts: every erases_data and
# reachability action, and every action whose inputs core checks.
SAMPLE_ARGS: dict[str, dict] = {
    "unifi_delete_backup": {"filename": "autobackup_fixture.unf"},
    "unifi_forget_client": {"mac_address": "aa:bb:cc:00:00:02"},
    "unifi_set_device_ip_settings": {"mac_address": MAC, "mode": "dhcp"},
    "unifi_update_network": {"network_id": "net-1", "update_data": {"name": "Lab"}},
    "unifi_delete_network": {"network_id": "net-1"},
    "unifi_update_device_radio": {"mac_address": MAC, "radio": "ng", "tx_power_mode": "low"},
    "unifi_set_outlet_state": {"mac_address": MAC, "outlet_index": 1, "relay_state": False},
    "unifi_set_switch_port_profile": {"mac_address": MAC, "port_overrides": [{"port_idx": 2, "portconf_id": "p-1"}]},
    "unifi_configure_port_mirror": {
        "mac_address": MAC,
        "port_overrides": [{"port_idx": 3, "op_mode": "mirror", "mirror_port_idx": 4}],
    },
    "unifi_configure_port_aggregation": {
        "mac_address": MAC,
        "port_overrides": [{"port_idx": 5, "op_mode": "aggregate", "aggregate_members": [5, 6], "lag_idx": 1}],
    },
    "unifi_update_port_profile": {"profile_id": "p-1", "profile_data": {"name": "Cameras"}},
    "unifi_delete_port_profile": {"profile_id": "p-1"},
    "unifi_update_autobackup_settings": {"update_data": {"autobackup_days": 7}},
    "protect_update_ai_policy": {"policy_type": "faceRecognitionLegacy", "enabled": False},
}

# Core refuses these whatever they ask, so they carry no risk class.
ALWAYS_REFUSED: dict[str, dict] = {
    "access_create_credential": {"credential_type": "nfc", "credential_data": {"user_id": "u-1", "token": "t-1"}},
    "access_revoke_credential": {"credential_id": "card-1"},
}

FORCED = sorted(name for name in REGISTRY.all_tools() if REGISTRY.resolve(name).forced_preview)
ERASES = sorted(name for name in FORCED if REGISTRY.resolve(name).risk == RISK_ERASES_DATA)
REACHABILITY = sorted(name for name in FORCED if REGISTRY.resolve(name).risk == RISK_REACHABILITY)
CHECKED_INPUTS = sorted(
    name
    for name in REGISTRY.all_tools()
    if REGISTRY.resolve(name).risk == RISK_NONE and REGISTRY.resolve(name).destructive_gate
)


def _server_gate(name: str) -> str:
    return REGISTRY.resolve(name).destructive_gate[-1]


def _category_gate(name: str) -> str:
    return REGISTRY.resolve(name).destructive_gate[0]


@pytest.fixture(autouse=True)
def _clean_policy_env(monkeypatch):
    import os

    for var in list(os.environ):
        if var.startswith(("UNIFI_POLICY_", "UNIFI_PERMISSIONS_")) or var.endswith("READ_ONLY"):
            monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")


async def _bootstrap(tmp_path: Path, *, keys: int = 1):
    config = ApiConfig(
        http=HttpConfig(host="127.0.0.1", port=8080, cors_origins=()),
        logging=LoggingConfig(level="WARNING"),
        db=DbConfig(path=str(tmp_path / "state.db")),
    )
    app = create_app(config)
    async with app.state.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    cid = str(uuid.uuid4())
    materials = [generate_key() for _ in range(keys)]
    async with app.state.sessionmaker() as session:
        for material in materials:
            session.add(
                ApiKey(
                    id=str(uuid.uuid4()),
                    prefix=material.prefix,
                    hash=hash_key(material.plaintext),
                    scopes="read,write",
                    name="t",
                    created_at=datetime.now(timezone.utc),
                )
            )
        session.add(
            Controller(
                id=cid,
                name="N",
                base_url="https://x",
                product_kinds="network,protect,access",
                credentials_blob=ColumnCipher(derive_key("k")).encrypt(b'{"username":"u","password":"p"}'),
                verify_tls=False,
                is_default=True,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    manager = stub_core_checks(MagicMock())
    for name in SAMPLE_ARGS:
        setattr(manager, REGISTRY.resolve(name).manager_method, AsyncMock(return_value=True))
    manager.apply_ai_policy_update = AsyncMock(return_value={"policy_type": "faceRecognitionLegacy", "enabled": False})
    factory = MagicMock()
    factory.get_domain_manager = AsyncMock(return_value=manager)
    app.state.manager_factory = factory
    return app, [m.plaintext for m in materials], cid, manager


async def _post(client, key, cid, name, args, *, confirm=False, token=None, site="default"):
    body = {"site": site, "controller": cid, "args": args, "confirm": confirm}
    if token is not None:
        body["preview_token"] = token
    return await client.post(f"/v1/actions/{name}", headers={"Authorization": f"Bearer {key}"}, json=body)


async def _audit_kinds(app) -> list[str | None]:
    async with app.state.sessionmaker() as session:
        rows = (await session.execute(select(AuditLog).order_by(AuditLog.id))).scalars().all()
    return [row.error_kind for row in rows]


def _open_gate(monkeypatch, name: str) -> None:
    if REGISTRY.resolve(name).risk == RISK_ERASES_DATA:
        monkeypatch.setenv(_server_gate(name), "true")


def _write(manager, name: str) -> AsyncMock:
    return getattr(manager, REGISTRY.resolve(name).manager_method)


# --- guards ------------------------------------------------------------------


def test_every_risk_bearing_tool_in_every_app_manifest_is_enforced_by_the_api() -> None:
    """Each app manifest's risk class and gate reach the catalog, and the API acts on every one."""
    catalog = json.loads((REPO_ROOT / "apps/api/src/unifi_api/action_catalog.json").read_text())
    excluded = {item["name"] for item in catalog["excluded"]}
    risk_bearing: set[str] = set()
    for product, package in PRODUCT_PACKAGES.items():
        manifest = json.loads((REPO_ROOT / f"apps/{product}/src/{package}/tools_manifest.json").read_text())
        for tool in manifest["tools"]:
            risk, gate = tool.get("risk"), tool.get("destructive_gate")
            if risk not in (RISK_ERASES_DATA, RISK_REACHABILITY) and not gate:
                continue
            if tool["name"] in excluded:
                continue
            risk_bearing.add(tool["name"])
            entry = REGISTRY.resolve(tool["name"])
            assert entry.risk == risk, tool["name"]
            assert list(entry.destructive_gate) == (gate or []), tool["name"]
    assert risk_bearing == set(FORCED) | set(CHECKED_INPUTS)
    assert set(SAMPLE_ARGS) == risk_bearing, "add a sample request for each new risk-bearing action"
    # A reachability preview carries core's block, and checked inputs run core's check.
    assert set(REACHABILITY) | set(CHECKED_INPUTS) <= set(RISK_ASSESSORS)
    assert set(RISK_ASSESSORS) - set(ALWAYS_REFUSED) <= risk_bearing
    assert set(FORCED_PREVIEW_RISKS) == {RISK_ERASES_DATA, RISK_REACHABILITY}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(set(RISK_ASSESSORS) - set(ALWAYS_REFUSED)))
async def test_core_checks_call_real_manager_methods_with_the_write_arguments(name) -> None:
    """Each check calls methods that exist on the bound Core manager, with arguments its signature accepts."""
    entry = REGISTRY.resolve(name)
    manager_type = _manager_types()[(entry.product, entry.manager_attr)]
    manager = create_autospec(manager_type, instance=True)
    called = []
    for method, result in CORE_CHECK_RESULTS.items():
        if hasattr(manager_type, method):
            assert inspect.iscoroutinefunction(getattr(manager_type, method)), method
            getattr(manager, method).return_value = result
            called.append(method)
    translator = DISPATCH_ARG_TRANSLATORS.get(name)
    positional, keyword = translator(dict(SAMPLE_ARGS[name])) if translator else ((), dict(SAMPLE_ARGS[name]))
    assert positional == ()

    await RISK_ASSESSORS[name](manager, keyword)

    assert any(getattr(manager, method).await_count for method in called), name


def test_no_batch_or_bulk_route_dispatches_actions() -> None:
    """The action endpoint is the only route that runs catalog writes, one request at a time."""
    app = create_app(
        ApiConfig(
            http=HttpConfig(host="127.0.0.1", port=8080, cors_origins=()),
            logging=LoggingConfig(level="WARNING"),
            db=DbConfig(path=":memory:"),
        )
    )
    paths = [getattr(route, "path", "") for route in app.routes]
    assert not [path for path in paths if "batch" in path.lower() or "bulk" in path.lower()]
    sources = sorted((REPO_ROOT / "apps/api/src/unifi_api").rglob("*.py"))
    callers = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in sources
        if "dispatch_action(" in path.read_text() and path.name != "actions.py"
    ]
    assert callers == []


@pytest.mark.asyncio
async def test_catalog_lists_risk_and_destructive_gate(tmp_path) -> None:
    app, (key,), _cid, _manager = await _bootstrap(tmp_path)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        items = (await client.get("/v1/catalog/tools", headers={"Authorization": f"Bearer {key}"})).json()["items"]
    by_name = {item["name"]: item for item in items}
    for name in FORCED:
        assert by_name[name]["risk"] == REGISTRY.resolve(name).risk
    for name in ERASES + CHECKED_INPUTS:
        assert by_name[name]["destructive_gate"] == list(REGISTRY.resolve(name).destructive_gate)
    assert by_name["unifi_reboot_device"]["risk"] == RISK_NONE
    assert "risk" not in by_name["unifi_list_clients"]
    await app.state.engine.dispose()


# --- destructive gate ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ERASES)
@pytest.mark.parametrize("confirm", [False, True])
async def test_erases_data_is_refused_while_its_gate_is_closed(tmp_path, monkeypatch, name, confirm) -> None:
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    # Neither the action gates nor the global level open it.
    product = REGISTRY.resolve(name).product.upper()
    monkeypatch.setenv(f"UNIFI_POLICY_{product}_{REGISTRY.resolve(name).permission_action.upper()}", "true")
    monkeypatch.setenv("UNIFI_POLICY_DESTRUCTIVE", "true")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await _post(client, key, cid, name, SAMPLE_ARGS[name], confirm=confirm)
    assert response.status_code == 403
    assert _server_gate(name) in response.json()["detail"]
    app.state.manager_factory.get_domain_manager.assert_not_awaited()
    _write(manager, name).assert_not_awaited()
    assert await _audit_kinds(app) == ["destructive_gate"]
    await app.state.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ERASES)
async def test_erases_data_gate_follows_core_precedence(tmp_path, monkeypatch, name) -> None:
    app, (key,), cid, _manager = await _bootstrap(tmp_path)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        monkeypatch.setenv(_server_gate(name), "true")
        assert (await _post(client, key, cid, name, SAMPLE_ARGS[name])).status_code == 200
        monkeypatch.setenv(_category_gate(name), "false")
        assert (await _post(client, key, cid, name, SAMPLE_ARGS[name])).status_code == 403
        monkeypatch.delenv(_server_gate(name))
        monkeypatch.setenv(_category_gate(name), "true")
        assert (await _post(client, key, cid, name, SAMPLE_ARGS[name])).status_code == 200
        monkeypatch.setenv(f"UNIFI_{REGISTRY.resolve(name).product.upper()}_READ_ONLY", "true")
        response = await _post(client, key, cid, name, SAMPLE_ARGS[name])
    assert response.status_code == 403
    assert "read-only" in response.json()["detail"]
    await app.state.engine.dispose()


# --- forced preview ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("name", FORCED)
async def test_forced_preview_issues_a_token_that_confirms_once(tmp_path, monkeypatch, name) -> None:
    _open_gate(monkeypatch, name)
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    args = SAMPLE_ARGS[name]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        refused = await _post(client, key, cid, name, args, confirm=True)
        assert refused.status_code == 428
        # The targeting contract's code: every surface refuses a missing preview the same way.
        assert refused.json()["detail"]["kind"] == load_targeting_contract()["preview_refusal_code"]
        _write(manager, name).assert_not_awaited()

        preview = await _post(client, key, cid, name, args)
        assert preview.status_code == 200
        payload = preview.json()
        assert payload["requires_confirmation"] is True
        assert payload["risk"] == REGISTRY.resolve(name).risk
        if name in REACHABILITY:
            assert "reachability" in payload
        else:
            assert payload["erases"] is True
        token = payload["preview_token"]
        assert payload["preview_token_expires_in_seconds"] == app.state.preview_tokens.ttl_seconds
        _write(manager, name).assert_not_awaited()

        confirmed = await _post(client, key, cid, name, args, confirm=True, token=token)
        assert confirmed.status_code == 200, confirmed.text
        _write(manager, name).assert_awaited_once()

        reused = await _post(client, key, cid, name, args, confirm=True, token=token)
        assert reused.status_code == 428
        assert "already used" in reused.json()["detail"]["message"]
    _write(manager, name).assert_awaited_once()
    assert await _audit_kinds(app) == ["preview_token", None, None, "preview_token"]
    await app.state.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["unifi_set_device_ip_settings", "unifi_forget_client"])
async def test_token_is_bound_to_the_previewed_request(tmp_path, monkeypatch, name) -> None:
    _open_gate(monkeypatch, name)
    app, (key, other_key), cid, manager = await _bootstrap(tmp_path, keys=2)
    args = SAMPLE_ARGS[name]
    changed = {**args, "mac_address": "aa:bb:cc:00:00:99"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for attempt in (
            dict(key=key, args=changed),  # different arguments
            dict(key=key, args=args, site="other"),  # different site
            dict(key=other_key, args=args),  # different API key
        ):
            token = (await _post(client, key, cid, name, args)).json()["preview_token"]
            response = await _post(
                client,
                attempt["key"],
                cid,
                name,
                attempt["args"],
                confirm=True,
                token=token,
                site=attempt.get("site", "default"),
            )
            assert response.status_code == 428
            assert "different request" in response.json()["detail"]["message"]
            # A refused token is spent: the matching request cannot use it afterwards.
            again = await _post(client, key, cid, name, args, confirm=True, token=token)
            assert again.status_code == 428
    _write(manager, name).assert_not_awaited()
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_token_expires(tmp_path) -> None:
    name = "unifi_delete_network"
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    now = [1000.0]
    app.state.preview_tokens = PreviewTokenStore(clock=lambda: now[0])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token = (await _post(client, key, cid, name, SAMPLE_ARGS[name])).json()["preview_token"]
        now[0] += app.state.preview_tokens.ttl_seconds
        response = await _post(client, key, cid, name, SAMPLE_ARGS[name], confirm=True, token=token)
    assert response.status_code == 428
    assert "expired" in response.json()["detail"]["message"]
    _write(manager, name).assert_not_awaited()
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_routine_actions_confirm_without_a_token(tmp_path) -> None:
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    manager.reboot_device = AsyncMock(return_value=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await _post(client, key, cid, "unifi_reboot_device", {"mac_address": MAC}, confirm=True)
    assert response.status_code == 200
    manager.reboot_device.assert_awaited_once()
    assert len(app.state.preview_tokens) == 0
    await app.state.engine.dispose()


# --- core checks and refusals ------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("expanded", [{2: "AP trunk"}, {}])
async def test_port_override_preview_names_the_profiles_the_write_replaces(tmp_path, expanded) -> None:
    name = "unifi_set_switch_port_profile"
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    plan = {"reachability": {"checks": []}, "profile_expanded_ports": expanded}
    manager.plan_port_overrides = AsyncMock(return_value=plan)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await _post(client, key, cid, name, SAMPLE_ARGS[name])
    assert response.json().get("profile_expanded_ports") == ({"2": "AP trunk"} if expanded else None)
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_reachability_preview_returns_cores_block_unchanged(tmp_path) -> None:
    name = "unifi_update_port_profile"
    block = {"verdict": "warn", "affected_ports": [{"switch": MAC, "port_idx": 2}], "recovery": "factory reset"}
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    manager.assess_port_profile_change = AsyncMock(return_value=block)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await _post(client, key, cid, name, SAMPLE_ARGS[name])
    assert response.json()["reachability"] == block
    manager.assess_port_profile_change.assert_awaited_once_with("p-1", {"name": "Cameras"})
    await app.state.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True], ids=["preview", "confirmed"])
@pytest.mark.parametrize("name", sorted(ALWAYS_REFUSED))
async def test_a_credential_change_is_refused_with_where_to_do_it(tmp_path, name, confirm) -> None:
    app, (key,), cid, _ = await _bootstrap(tmp_path)
    connection = MagicMock()
    app.state.manager_factory.get_domain_manager.return_value = CredentialManager(connection)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await _post(client, key, cid, name, ALWAYS_REFUSED[name], confirm=confirm)
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["kind"] == "core_refusal"
    assert "Nothing was changed" in detail["message"] and "in UniFi Access" in detail["message"]
    connection.proxy_request.assert_not_called()
    await app.state.engine.dispose()


REFUSALS = [
    ("unifi_set_switch_port_profile", "plan_port_overrides", ReachabilityRefusal("Port 2 is the uplink of AP-1.")),
    (
        "unifi_update_autobackup_settings",
        "check_autobackup_retention",
        UniFiValidationError("This retention would delete 3 backups."),
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "check", "refusal"), REFUSALS, ids=[name for name, _c, _r in REFUSALS])
async def test_core_refusal_reaches_the_caller_unchanged(tmp_path, monkeypatch, name, check, refusal) -> None:
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    setattr(manager, check, AsyncMock(side_effect=refusal))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        preview = await _post(client, key, cid, name, SAMPLE_ARGS[name])
        confirmed = await _post(client, key, cid, name, SAMPLE_ARGS[name], confirm=True)
    assert preview.status_code == 409
    assert preview.json()["detail"] == {"kind": "core_refusal", "message": str(refusal)}
    assert len(app.state.preview_tokens) == 0
    if REGISTRY.resolve(name).forced_preview:
        assert confirmed.status_code == 428
    else:
        # The check runs again inside the write turn, before the write.
        assert confirmed.status_code == 409
        assert confirmed.json()["detail"]["message"] == str(refusal)
    _write(manager, name).assert_not_awaited()
    assert (await _audit_kinds(app))[0] == "core_refusal"
    await app.state.engine.dispose()


AI_POLICY_REFUSALS = [
    # Core's own rules decide: a camera-scoped row, more than one row, no row,
    # and turning a library off while the Protect destructive gate is closed.
    ([AiPolicy(type="faceRecognitionLegacy", enabled=True, camera_ids=["cam-1"])], "camera-scoped"),
    (
        [
            AiPolicy(type="faceRecognitionLegacy", enabled=True, camera_ids=[]),
            AiPolicy(type="faceRecognitionLegacy", enabled=False, camera_ids=[]),
        ],
        "refusing to guess",
    ),
    ([], "does not report"),
    ([AiPolicy(type="faceRecognitionLegacy", enabled=True, camera_ids=[])], "UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("policies", "reason"), AI_POLICY_REFUSALS, ids=["camera", "ambiguous", "missing", "gate"])
async def test_ai_policy_refusals_are_409_with_cores_reason(tmp_path, policies, reason) -> None:
    name = "protect_update_ai_policy"
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    manager.list_ai_policies = AsyncMock(return_value=policies)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        preview = await _post(client, key, cid, name, SAMPLE_ARGS[name])
        confirmed = await _post(client, key, cid, name, SAMPLE_ARGS[name], confirm=True)
    for response in (preview, confirmed):
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["kind"] == "core_refusal"
        assert reason in response.json()["detail"]["message"]
    manager.apply_ai_policy_update.assert_not_awaited()
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_ai_policy_write_failure_is_not_a_refusal(tmp_path, monkeypatch) -> None:
    """A verification failure after the write is sent stays an execution failure, not a 409."""
    name = "protect_update_ai_policy"
    monkeypatch.setenv("UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE", "true")
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    manager.list_ai_policies = AsyncMock(
        return_value=[AiPolicy(type="faceRecognitionLegacy", enabled=True, camera_ids=[])]
    )
    manager.apply_ai_policy_update = AsyncMock(side_effect=ValueError("still reports enabled=True"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        preview = await _post(client, key, cid, name, SAMPLE_ARGS[name])
        confirmed = await _post(client, key, cid, name, SAMPLE_ARGS[name], confirm=True)
    assert preview.status_code == 200
    assert preview.json()["current_state"] == {"enabled": True}
    assert confirmed.status_code == 200
    assert confirmed.json()["success"] is False
    manager.apply_ai_policy_update.assert_awaited_once()
    await app.state.engine.dispose()


SECRET = "hunter2-Sup3rSecret-pasted"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["preview", "confirm-check", "confirm-write"])
async def test_refusals_never_carry_submitted_values(tmp_path, monkeypatch, path) -> None:
    """A credential pasted into an address field reaches neither the response nor the audit row."""
    name = "unifi_set_device_ip_settings"
    args = {"mac_address": MAC, "mode": "static", "ip": f" {SECRET} ", "netmask": "24", "gateway": "192.0.2.1"}
    # Core's own wording for each refusal, quoting what was sent.
    quoted = UniFiValidationError(f"ip '{SECRET}' is not an IPv4 address.")
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    if path == "preview":
        manager.preview_device_ip_settings = AsyncMock(side_effect=quoted)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token = None
        if path != "preview":
            token = (await _post(client, key, cid, name, args)).json()["preview_token"]
            check = "preview_device_ip_settings" if path == "confirm-check" else "set_device_ip_settings"
            setattr(manager, check, AsyncMock(side_effect=quoted))
        response = await _post(client, key, cid, name, args, confirm=path != "preview", token=token)
    assert response.status_code == 409
    assert response.json()["detail"]["message"] == "ip '<ip>' is not an IPv4 address."
    assert SECRET not in response.text
    async with app.state.sessionmaker() as session:
        rows = (await session.execute(select(AuditLog))).scalars().all()
    assert rows and all(SECRET not in (row.detail or "") for row in rows)
    assert rows[-1].detail == "ip '<ip>' is not an IPv4 address."
    await app.state.engine.dispose()


def test_value_free_reason_replaces_submitted_text_by_field_and_keeps_vocabulary() -> None:
    schema = REGISTRY.resolve("unifi_set_device_ip_settings").input_schema
    args = {"mac_address": MAC, "mode": "static", "ip": "192.0.2.1", "gateway": "192.0.2.10"}
    reason = "ip 192.0.2.1 and gateway 192.0.2.10 on 192.0.2.0/24 conflict in static mode for aa:bb:cc:00:00:01."
    assert value_free_reason(reason, schema, args) == (
        "ip <ip> and gateway <gateway> on 192.0.2.0/24 conflict in static mode for <mac_address>."
    )
    nested = value_free_reason(
        "name 'Lab VLAN' is taken",
        REGISTRY.resolve("unifi_update_network").input_schema,
        {"network_id": "n", "update_data": {"name": "Lab VLAN"}},
    )
    assert nested == "name '<update_data.name>' is taken"


@pytest.mark.asyncio
async def test_core_recheck_inside_the_write_is_a_refusal(tmp_path) -> None:
    """The controller changed between the API's check and core's own: still core's reason, not a failure."""
    name = "unifi_delete_port_profile"
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    manager.delete_port_profile = AsyncMock(side_effect=ReachabilityRefusal("Port 7 now uses this profile."))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token = (await _post(client, key, cid, name, SAMPLE_ARGS[name])).json()["preview_token"]
        response = await _post(client, key, cid, name, SAMPLE_ARGS[name], confirm=True, token=token)
    assert response.status_code == 409
    assert response.json()["detail"]["message"] == "Port 7 now uses this profile."
    await app.state.engine.dispose()


def test_token_store_bounds_outstanding_tokens_and_prunes_expired() -> None:
    now = [0.0]
    store = PreviewTokenStore(ttl_seconds=10, max_tokens_per_key=2, clock=lambda: now[0])
    first, second = store.issue("a"), store.issue("b")
    third = store.issue("c")  # full: the oldest is dropped
    assert len(store) == 2
    with pytest.raises(PreviewTokenRejected, match="unknown or was already used"):
        store.redeem(first, "a")
    store.redeem(third, "c")
    now[0] = 10
    store.issue("d")  # prunes the expired one
    assert len(store) == 1
    with pytest.raises(PreviewTokenRejected, match="unknown"):
        store.redeem(second, "b")
    with pytest.raises(PreviewTokenRejected, match="requires a preview first"):
        store.redeem(None, "d")


def test_one_key_cannot_push_out_another_keys_tokens() -> None:
    store = PreviewTokenStore(max_tokens_per_key=2)
    kept = store.issue("mine", key_id="careful")
    for n in range(10):
        store.issue(f"flood-{n}", key_id="noisy")
    assert len(store) == 3
    store.redeem(kept, "mine", key_id="careful")


def test_a_flood_from_one_key_never_lets_another_keys_token_survive_a_wrong_key_attempt() -> None:
    store = PreviewTokenStore(max_tokens_per_key=2, max_keys=4)
    token = store.issue("mine", key_id="owner")
    for n in range(50):
        store.issue(f"flood-{n}", key_id="noisy")
    with pytest.raises(PreviewTokenRejected, match="different request"):
        store.redeem(token, "theirs", key_id="noisy")
    with pytest.raises(PreviewTokenRejected, match="unknown or was already used"):
        store.redeem(token, "mine", key_id="owner")
    assert len(store._owners) <= 4  # entries track live sets only


def test_another_keys_attempt_is_refused_and_spends_the_token() -> None:
    store = PreviewTokenStore()
    token = store.issue("mine", key_id="owner")
    with pytest.raises(PreviewTokenRejected, match="different request"):
        store.redeem(token, "theirs", key_id="other")
    with pytest.raises(PreviewTokenRejected, match="unknown or was already used"):
        store.redeem(token, "mine", key_id="owner")


def test_revoking_a_controller_refuses_only_its_outstanding_tokens() -> None:
    store = PreviewTokenStore()
    home = store.issue("home-change", key_id="k", controller_id="home")
    lake = store.issue("lake-change", key_id="k", controller_id="lake")
    store.revoke_controller("home")
    later = store.issue("home-change", key_id="k", controller_id="home")
    with pytest.raises(PreviewTokenRejected, match="controller was changed after the preview"):
        store.redeem(home, "home-change", key_id="k")
    # Refused once and spent: presenting it again finds nothing.
    with pytest.raises(PreviewTokenRejected, match="unknown or was already used"):
        store.redeem(home, "home-change", key_id="k")
    store.confirm_unchanged(store.redeem(lake, "lake-change", key_id="k"))
    # A preview made after the change confirms as usual.
    store.confirm_unchanged(store.redeem(later, "home-change", key_id="k"))
    assert not store._controllers


def test_a_spent_token_is_refused_when_its_controller_changes_before_the_write() -> None:
    store = PreviewTokenStore()
    bound = store.redeem(store.issue("change", key_id="k", controller_id="home"), "change", key_id="k")
    store.confirm_unchanged(bound)
    store.revoke_controller("home")
    with pytest.raises(PreviewTokenRejected, match="controller was changed after the preview"):
        store.confirm_unchanged(bound)
    store.confirm_unchanged(None)  # a confirm that needed no token has nothing to check


def test_revocation_bookkeeping_stays_bounded() -> None:
    store = PreviewTokenStore(max_tokens_per_key=2, max_keys=2)
    for n in range(20):
        store.issue(f"d-{n}", key_id=f"key-{n % 3}", controller_id="home")
        store.revoke_controller("home")
    assert len(store._controllers) <= 4


async def _grant_admin(app) -> None:
    async with app.state.sessionmaker() as session:
        for row in (await session.execute(select(ApiKey))).scalars():
            row.scopes = "read,write,admin"
        await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["rest", "admin"])
async def test_changing_a_controller_after_its_preview_refuses_the_confirm(tmp_path, monkeypatch, route) -> None:
    name = "unifi_forget_client"
    _open_gate(monkeypatch, name)
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    app.state.manager_factory.invalidate_controller = AsyncMock()
    await _grant_admin(app)
    args = SAMPLE_ARGS[name]
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token = (await _post(client, key, cid, name, args)).json()["preview_token"]
        if route == "rest":
            changed = await client.patch(f"/v1/controllers/{cid}", headers=headers, json={"name": "renamed"})
        else:
            changed = await client.post(
                f"/admin/controllers/{cid}/update",
                headers=headers,
                data={"name": "N", "base_url": "https://192.0.2.9", "product_kinds": ["network", "protect"]},
            )
        assert changed.status_code == 200, changed.text
        confirmed = await _post(client, key, cid, name, args, confirm=True, token=token)
    assert confirmed.status_code == 428
    assert "controller was changed after the preview" in confirmed.json()["detail"]["message"]
    _write(manager, name).assert_not_awaited()
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_a_confirm_waiting_for_its_turn_is_refused_when_its_controller_changes(tmp_path, monkeypatch) -> None:
    from unifi_api.services import actions as actions_module

    name = "unifi_forget_client"
    _open_gate(monkeypatch, name)
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    resolve = actions_module._manager_for

    async def changed_while_waiting(*a, **kw):
        # The controller is re-pointed after the token was spent, before the write.
        app.state.preview_tokens.revoke_controller(cid)
        return await resolve(*a, **kw)

    args = SAMPLE_ARGS[name]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token = (await _post(client, key, cid, name, args)).json()["preview_token"]
        monkeypatch.setattr(actions_module, "_manager_for", changed_while_waiting)
        confirmed = await _post(client, key, cid, name, args, confirm=True, token=token)
    assert confirmed.status_code == 428
    assert "controller was changed after the preview" in confirmed.json()["detail"]["message"]
    _write(manager, name).assert_not_awaited()
    await app.state.engine.dispose()


# --- more than one controller -------------------------------------------------


async def _add_controller(app, name: str = "lake") -> str:
    cid = str(uuid.uuid4())
    async with app.state.sessionmaker() as session:
        session.add(
            Controller(
                id=cid,
                name=name,
                base_url="https://192.0.2.2",
                product_kinds="network",
                credentials_blob=ColumnCipher(derive_key("k")).encrypt(b'{"username":"u","password":"p"}'),
                verify_tls=False,
                is_default=False,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    return cid


@pytest.mark.asyncio
async def test_with_several_controllers_every_change_confirms_only_with_its_own_preview(tmp_path) -> None:
    name, args = "unifi_toggle_wlan", {"wlan_id": "w-1"}
    app, (key,), cid, manager = await _bootstrap(tmp_path)
    manager.toggle_wlan = AsyncMock(return_value=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # One controller: this change has no forced preview and confirms directly.
        assert (await _post(client, key, cid, name, args, confirm=True)).status_code == 200
        assert manager.toggle_wlan.await_count == 1
        other = await _add_controller(app)
        refused = await _post(client, key, cid, name, args, confirm=True)
        assert refused.status_code == 428
        assert manager.toggle_wlan.await_count == 1
        # A preview for one controller does not confirm the same change on another.
        token = (await _post(client, key, cid, name, args)).json()["preview_token"]
        crossed = await _post(client, key, other, name, args, confirm=True, token=token)
        assert crossed.status_code == 428
        assert "different request" in crossed.json()["detail"]["message"]
        token = (await _post(client, key, cid, name, args)).json()["preview_token"]
        assert (await _post(client, key, cid, name, args, confirm=True, token=token)).status_code == 200
        assert manager.toggle_wlan.await_count == 2
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_with_several_controllers_a_read_must_name_its_controller(tmp_path) -> None:
    app, (key,), cid, _ = await _bootstrap(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await _add_controller(app)
        response = await client.get("/v1/sites/default/networks", headers=headers)
        assert response.status_code == 400
        assert response.json()["detail"]["kind"] == "target_required"
    await app.state.engine.dispose()
