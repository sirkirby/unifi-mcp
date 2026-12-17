"""Controllers HTTP routes."""

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from unifi_api.auth.api_key import generate_key, hash_key
from unifi_api.config import ApiConfig, DbConfig, HttpConfig, LoggingConfig
from unifi_api.db.models import ApiKey, Base
from unifi_api.server import create_app


def _cfg(tmp_path: Path) -> ApiConfig:
    return ApiConfig(
        http=HttpConfig(host="127.0.0.1", port=8080, cors_origins=()),
        logging=LoggingConfig(level="WARNING"),
        db=DbConfig(path=str(tmp_path / "state.db")),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "credentials,products",
    [
        ({}, ["network"]),
        ({"username": "u"}, ["network"]),
        ({"password": "p"}, ["access"]),
        ({"username": "u", "api_token": "synthetic"}, ["network"]),
        ({"api_token": "synthetic"}, ["protect"]),
        ({"api_token": "synthetic"}, ["network", "protect"]),
    ],
)
async def test_invalid_credential_configuration_is_rejected_before_persistence(
    tmp_path, monkeypatch, credentials, products
):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/controllers",
            headers=headers,
            json={
                "name": "Synthetic",
                "base_url": "https://controller.test",
                "product_kinds": products,
                **credentials,
            },
        )
        assert response.status_code == 422
        listed = await client.get("/v1/controllers", headers=headers)
        assert listed.json() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("products", [["network"], ["access"], ["network", "access"]])
async def test_complete_key_only_configuration_can_be_created(tmp_path, monkeypatch, products):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/controllers",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "name": "Synthetic",
                "base_url": "https://controller.test",
                "product_kinds": products,
                "api_token": "synthetic-key",
            },
        )
        assert response.status_code == 201


async def _bootstrap_app(tmp_path: Path, scopes: str = "admin"):
    app = create_app(_cfg(tmp_path))
    async with app.state.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = app.state.sessionmaker
    material = generate_key()
    async with sm() as session:
        session.add(
            ApiKey(
                id=str(uuid.uuid4()),
                prefix=material.prefix,
                hash=hash_key(material.plaintext),
                scopes=scopes,
                name="t",
                created_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    return app, material.plaintext


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "credentials,changes",
    [
        ({"api_token": "synthetic"}, {"product_kinds": ["protect"]}),
        ({"username": "u", "password": "p"}, {"username": ""}),
        ({"username": "u", "password": "p"}, {"password": ""}),
        ({"api_token": "synthetic"}, {"api_token": ""}),
    ],
)
async def test_patch_rejects_invalid_merged_credentials(tmp_path, monkeypatch, credentials, changes):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/controllers",
            headers=headers,
            json={
                "name": "Original",
                "base_url": "https://controller.test",
                "product_kinds": ["network"],
                **credentials,
            },
        )
        assert response.status_code == 201
        url = f"/v1/controllers/{response.json()['id']}"
        before = (await client.get(url, headers=headers)).json()
        patched = await client.patch(url, headers=headers, json={"name": "Must not persist", **changes})
        assert patched.status_code == 422
        assert (await client.get(url, headers=headers)).json() == before
        # An unrelated subsequent update still succeeds: rejected credentials were not stored.
        assert (
            await client.patch(url, headers=headers, json={"product_kinds": ["network", "access"]})
        ).status_code == 200


@pytest.mark.asyncio
async def test_patch_can_atomically_switch_authentication_modes(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/controllers",
            headers=headers,
            json={
                "name": "Synthetic",
                "base_url": "https://controller.test",
                "product_kinds": ["network"],
                "api_token": "synthetic",
            },
        )
        url = f"/v1/controllers/{response.json()['id']}"
        assert (
            await client.patch(
                url, headers=headers, json={"product_kinds": ["protect"], "username": "u", "password": "p"}
            )
        ).status_code == 200
        assert (
            await client.patch(
                url, headers=headers, json={"product_kinds": ["network"], "username": "", "password": ""}
            )
        ).status_code == 200


@pytest.mark.asyncio
async def test_create_list_get_delete(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            "/v1/controllers",
            headers=headers,
            json={
                "name": "Home",
                "base_url": "https://192.0.2.1",
                "username": "root",
                "password": "hunter2",
                "product_kinds": ["network"],
                "verify_tls": False,
                "is_default": True,
            },
        )
        assert r.status_code == 201, r.text
        cid = r.json()["id"]
        r = await c.get("/v1/controllers", headers=headers)
        assert r.status_code == 200 and len(r.json()) == 1
        assert "credentials_blob" not in r.json()[0]
        r = await c.get(f"/v1/controllers/{cid}", headers=headers)
        assert r.status_code == 200 and r.json()["name"] == "Home"
        assert "credentials_blob" not in r.json()
        r = await c.delete(f"/v1/controllers/{cid}", headers=headers)
        assert r.status_code == 204
        r = await c.get(f"/v1/controllers/{cid}", headers=headers)
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_read_scope_cannot_create(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path, scopes="read")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            "/v1/controllers",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "name": "X",
                "base_url": "https://x",
                "username": "u",
                "password": "p",
                "product_kinds": ["network"],
                "verify_tls": True,
                "is_default": False,
            },
        )
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_no_auth_401(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, _ = await _bootstrap_app(tmp_path)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/v1/controllers")
        assert r.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"product_kinds": ["sitemanager"]},
        {"product_kinds": ["unknown"]},
    ],
)
async def test_console_rejects_cloud_products(tmp_path, monkeypatch, change):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    payload = {
        "name": "Console",
        "base_url": "https://192.0.2.1",
        "product_kinds": ["network"],
        "api_token": "synthetic-console",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        rejected = await client.post("/v1/controllers", headers=headers, json={**payload, **change})
        assert rejected.status_code == 422
        assert "synthetic-cloud-key-DO-NOT-DISCLOSE-42" not in rejected.text
        created = await client.post("/v1/controllers", headers=headers, json=payload)
        url = "/v1/controllers/" + created.json()["id"]
        rejected = await client.patch(url, headers=headers, json=change)
        assert rejected.status_code == 422
        assert (await client.get(url, headers=headers)).json()["product_kinds"] == ["network"]


PIN = "AB:" * 31 + "AB"
BODY = {"name": "Home", "base_url": "https://192.0.2.1", "username": "u", "password": "p", "product_kinds": ["network"]}


async def _set_identity(app, cid: str, token: str | None) -> None:
    from unifi_api.db.models import Controller

    async with app.state.sessionmaker() as session:
        row = await session.get(Controller, cid)
        row.console_identity = token
        await session.commit()


@pytest.mark.asyncio
async def test_identity_is_reported_and_cleared_only_by_an_address_change_or_a_reset(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        body = BODY
        r = await c.post("/v1/controllers", headers=headers, json={**body, "tls_fingerprint": PIN})
        assert r.status_code == 201, r.text
        cid = r.json()["id"]
        assert r.json()["tls_pinned"] is True and r.json()["identity_recorded"] is False
        assert "console_identity" not in r.json() and "tls_fingerprint" not in r.json()

        await _set_identity(app, cid, "mac:02:00:00:00:00:01")
        r = await c.patch(f"/v1/controllers/{cid}", headers=headers, json={"name": "House"})
        assert r.json()["identity_recorded"] is True
        r = await c.patch(f"/v1/controllers/{cid}", headers=headers, json={"base_url": "https://192.0.2.1"})
        assert r.json()["identity_recorded"] is True  # same address
        r = await c.patch(f"/v1/controllers/{cid}", headers=headers, json={"base_url": "https://192.0.2.9"})
        assert r.json()["identity_recorded"] is False

        await _set_identity(app, cid, "mac:02:00:00:00:00:01")
        r = await c.patch(f"/v1/controllers/{cid}", headers=headers, json={"reset_identity": True})
        assert r.json()["identity_recorded"] is False

        r = await c.patch(f"/v1/controllers/{cid}", headers=headers, json={"tls_fingerprint": ""})
        assert r.json()["tls_pinned"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["post", "patch"])
async def test_a_malformed_certificate_pin_is_refused_without_echoing_it(tmp_path, monkeypatch, method) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    body = BODY
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        if method == "post":
            r = await c.post("/v1/controllers", headers=headers, json={**body, "tls_fingerprint": "not-a-pin-zz"})
        else:
            cid = (await c.post("/v1/controllers", headers=headers, json=body)).json()["id"]
            r = await c.patch(f"/v1/controllers/{cid}", headers=headers, json={"tls_fingerprint": "not-a-pin-zz"})
        assert r.status_code == 422
        assert "not-a-pin-zz" not in r.text


@pytest.mark.asyncio
async def test_a_console_that_moved_is_a_409_and_nothing_is_sent(tmp_path, monkeypatch) -> None:
    from unifi_core.targeting import ConsoleIdentityMismatch

    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        cid = (await c.post("/v1/controllers", headers=headers, json=BODY)).json()["id"]
        await _set_identity(app, cid, "mac:02:00:00:00:00:01")

        async def _moved(profile, **_):
            raise ConsoleIdentityMismatch("Console 'console' now answers as a different console.")

        monkeypatch.setattr("unifi_core.targeting.identity.verify_console_identity", _moved)
        r = await c.get(f"/v1/sites/default/networks?controller={cid}", headers=headers)
        assert r.status_code == 409
        assert r.json()["detail"]["kind"] == "console_not_confirmed"
        assert "different console" in r.json()["detail"]["message"]
        assert "192.0.2" not in r.text


async def _moved_console(app, c, headers, monkeypatch, products):
    from unifi_core.targeting import ConsoleIdentityMismatch

    cid = (await c.post("/v1/controllers", headers=headers, json={**BODY, "product_kinds": products})).json()["id"]
    await _set_identity(app, cid, "mac:02:00:00:00:00:01")

    async def _moved(profile, **_):
        raise ConsoleIdentityMismatch("Console 'console' now answers as a different console.")

    monkeypatch.setattr("unifi_core.targeting.identity.verify_console_identity", _moved)
    return cid


@pytest.mark.asyncio
async def test_a_moved_console_is_a_409_for_actions_and_is_audited(tmp_path, monkeypatch) -> None:
    from sqlalchemy import select
    from unifi_api.db.models import AuditLog

    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        cid = await _moved_console(app, c, headers, monkeypatch, ["network"])
        body = {"site": "default", "controller": cid, "args": {"wlan_id": "w-1"}, "confirm": True}
        r = await c.post("/v1/actions/unifi_toggle_wlan", headers=headers, json=body)
        assert r.status_code == 409
        assert r.json()["detail"]["kind"] == "console_not_confirmed"
    async with app.state.sessionmaker() as session:
        kinds = (await session.execute(select(AuditLog.error_kind))).scalars().all()
    assert "console_not_confirmed" in kinds


@pytest.mark.asyncio
async def test_a_moved_console_is_a_409_for_drive_reads(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key = await _bootstrap_app(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        cid = await _moved_console(app, c, headers, monkeypatch, ["drive"])
        r = await c.get(f"/v1/sites/default/drive/storage-pools?controller={cid}", headers=headers)
        assert r.status_code == 409
        assert r.json()["detail"]["kind"] == "console_not_confirmed"
        assert "192.0.2" not in r.text


def test_graphql_names_a_console_refusal() -> None:
    from graphql import GraphQLError
    from unifi_api.graphql.errors import format_graphql_error
    from unifi_api.services.managers import ControllerConsoleRefused

    refused = ControllerConsoleRefused("Failed to initialize network controller connection: The console moved.")
    error = GraphQLError(refused.args[0], path=["network"], original_error=refused)
    formatted = format_graphql_error(error)
    assert formatted["extensions"]["code"] == "CONSOLE_NOT_CONFIRMED"
    assert "The console moved." in formatted["message"]
