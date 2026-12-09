"""A backup command cut off by its write budget reports its outcome through the action route.

The request runs through the real app, the action endpoint's dispatch and the
real Network ``SystemManager`` and ``ConnectionManager``. Only the connection's
aiounifi controller is replaced, by one whose request ends in the write
budget's timeout, sent or not. The backup command's own error sanitizing must
hand that timeout on as it is, so the route reports ``mutation_applied``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from unifi_api.auth.api_key import generate_key, hash_key
from unifi_api.config import ApiConfig, DbConfig, HttpConfig, LoggingConfig
from unifi_api.db.crypto import ColumnCipher, derive_key
from unifi_api.db.models import ApiKey, AuditLog, Base, Controller
from unifi_api.server import create_app
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.network.managers.system_manager import SystemManager
from unifi_core.operation_gate import WriteRequestTimeout, reset_gate_registry_for_tests


class _Session:
    closed = False

    async def close(self):
        return None


class _Config:
    def __init__(self):
        self.session = _Session()


class _Connectivity:
    def __init__(self):
        self.can_retry_login = True
        self.config = _Config()
        self.is_unifi_os = True


class _CutOffController:
    """An aiounifi controller whose every request ends in the write budget's timeout."""

    def __init__(self, request_sent: bool):
        self.connectivity = _Connectivity()
        self.request_sent = request_sent

    async def login(self):
        self.connectivity.can_retry_login = False

    async def request(self, api_request):
        message = (
            "Write request ran past its hold budget; it may or may not have been applied."
            if self.request_sent
            else "Write request was not sent: its hold budget was already spent."
        )
        raise WriteRequestTimeout(message, request_sent=self.request_sent)


async def _bootstrap(tmp_path: Path, monkeypatch, *, request_sent: bool) -> tuple:
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    reset_gate_registry_for_tests()
    config = ApiConfig(
        http=HttpConfig(host="127.0.0.1", port=8080, cors_origins=()),
        logging=LoggingConfig(level="WARNING"),
        db=DbConfig(path=str(tmp_path / "state.db")),
    )
    app = create_app(config)
    async with app.state.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    cid = str(uuid.uuid4())
    material = generate_key()
    cipher = ColumnCipher(derive_key("k"))
    async with app.state.sessionmaker() as session:
        session.add(
            ApiKey(
                id=str(uuid.uuid4()),
                prefix=material.prefix,
                hash=hash_key(material.plaintext),
                scopes="admin",
                name="t",
                created_at=datetime.now(timezone.utc),
            )
        )
        session.add(
            Controller(
                id=cid,
                name="N",
                base_url="https://controller.invalid",
                product_kinds="network",
                credentials_blob=cipher.encrypt(b'{"username":"u","password":"p","api_token":null}'),
                verify_tls=False,
                is_default=True,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()

    async def construct(session, controller_id, product, *, site=None):
        connection = ConnectionManager("controller.invalid", "u", "p")
        connection.controller = _CutOffController(request_sent)
        connection._aiohttp_session = connection.controller.connectivity.config.session
        connection._initialized = True
        connection._auth_generation = 1
        return connection

    factory = app.state.manager_factory
    monkeypatch.setattr(factory, "_construct_connection_manager", construct)
    monkeypatch.setattr(factory, "_builders_for", lambda product: {"system_manager": SystemManager})
    return app, material.plaintext, cid


@pytest.fixture(autouse=True)
def _fresh_gates():
    reset_gate_registry_for_tests()
    yield
    reset_gate_registry_for_tests()


@pytest.mark.parametrize(("request_sent", "applied"), [(True, None), (False, False)], ids=["sent", "not_sent"])
async def test_a_cut_off_backup_reports_whether_it_was_applied(tmp_path, monkeypatch, request_sent, applied):
    app, key, cid = await _bootstrap(tmp_path, monkeypatch, request_sent=request_sent)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/actions/unifi_create_backup",
            headers={"Authorization": f"Bearer {key}"},
            json={"site": "default", "controller": cid, "args": {}, "confirm": True},
        )
    body = response.json()
    assert response.status_code == 200, body
    assert body["success"] is False
    assert "mutation_applied" in body and body["mutation_applied"] is applied
    assert "hold budget" in body["error"]
    async with app.state.sessionmaker() as session:
        rows = list((await session.execute(select(AuditLog))).scalars())
    assert [row.error_kind for row in rows if row.outcome == "error"] == ["write_request_timeout"]
    await app.state.engine.dispose()
