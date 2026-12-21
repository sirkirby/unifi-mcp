"""A credential-like value sent into a model field never comes back out.

Pydantic quotes the submitted value in ``str(ValidationError)``. These tests
send one through the action route and the request body and read the response,
the captured log and the audit row, none of which may carry it.
"""

import importlib
import inspect
import logging
import pkgutil
from unittest.mock import AsyncMock, MagicMock

import pytest
import unifi_api
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel
from sqlalchemy import select
from unifi_api.db.models import AuditLog
from unifi_core.core_model import CoreModel
from unifi_core.network.models._actions import PortForwardCreateInput

from tests.test_action_endpoint import _bootstrap

SECRET = "Hunter2-credential-7f3a9c"
VALID_FORWARD = {"name": "web", "dst_port": "8443", "fwd_port": "443", "fwd_ip": "10.0.0.5"}


class _RaisesOnEveryCall:
    """A manager whose every method fails validating a Core model with the secret in it."""

    def __getattr__(self, name):
        async def fail(*args, **kwargs):
            PortForwardCreateInput(**{**VALID_FORWARD, "enabled": SECRET})

        return fail


async def _app(tmp_path, monkeypatch, caplog, manager):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await _bootstrap(tmp_path)
    factory = MagicMock()
    factory.get_domain_manager = AsyncMock(return_value=manager)
    app.state.manager_factory = factory
    caplog.set_level(logging.DEBUG)
    return app, key, cid


async def _post(app, key, body, tool="unifi_create_port_forward"):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post(f"/v1/actions/{tool}", headers={"Authorization": f"Bearer {key}"}, json=body)


async def _audit_details(app, tool):
    async with app.state.sessionmaker() as session:
        rows = (await session.execute(select(AuditLog))).scalars().all()
    return [row.detail or "" for row in rows if row.target == tool]


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True], ids=["preview", "confirmed"])
async def test_translator_model_field_never_echoes_the_value(tmp_path, monkeypatch, caplog, confirm):
    app, key, cid = await _app(tmp_path, monkeypatch, caplog, MagicMock())
    data = {**VALID_FORWARD, "enabled": SECRET}

    response = await _post(
        app, key, {"site": "default", "controller": cid, "args": {"port_forward_data": data}, "confirm": confirm}
    )

    assert SECRET not in response.text
    assert SECRET not in caplog.text
    assert await _audit_details(app, "unifi_create_port_forward") == [
        "Invalid action arguments for 'unifi_create_port_forward': "
        "enabled: Input should be a valid boolean, unable to interpret input"
    ]


@pytest.mark.asyncio
async def test_manager_validation_failure_reaches_the_audit_row_value_free(tmp_path, monkeypatch, caplog):
    app, key, cid = await _app(tmp_path, monkeypatch, caplog, _RaisesOnEveryCall())

    response = await _post(
        app, key, {"site": "default", "controller": cid, "args": {"port_forward_data": VALID_FORWARD}, "confirm": True}
    )

    assert SECRET not in response.text
    assert SECRET not in caplog.text
    details = await _audit_details(app, "unifi_create_port_forward")
    assert details == ["enabled: Input should be a valid boolean, unable to interpret input"]


@pytest.mark.asyncio
async def test_request_body_validation_422_never_echoes_the_value(tmp_path, monkeypatch, caplog):
    app, key, cid = await _app(tmp_path, monkeypatch, caplog, MagicMock())

    response = await _post(
        app,
        key,
        {"site": "default", "controller": cid, "args": {"port_forward_data": VALID_FORWARD}, "confirm": SECRET},
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == "confirm"
    assert set(response.json()["detail"][0]) == {"type", "loc", "msg"}
    assert SECRET not in response.text
    assert SECRET not in caplog.text


def test_every_api_model_inherits_core_model():
    models = []
    for info in pkgutil.walk_packages(unifi_api.__path__, "unifi_api."):
        module = importlib.import_module(info.name)
        models += [
            obj
            for _, obj in inspect.getmembers(module, inspect.isclass)
            if issubclass(obj, BaseModel) and obj.__module__ == info.name
        ]
    assert len(models) >= 10
    assert [m.__qualname__ for m in models if not issubclass(m, CoreModel)] == []
