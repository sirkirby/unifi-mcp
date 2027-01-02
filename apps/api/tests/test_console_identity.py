"""Console identity per controller record: recorded on first connection, then checked before every login."""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from unifi_api.db.crypto import ColumnCipher, derive_key
from unifi_api.db.engine import create_engine
from unifi_api.db.models import Base, Controller
from unifi_api.db.session import get_sessionmaker
from unifi_api.services import console_identity as identity_module
from unifi_api.services.console_identity import ConsoleIdentityRefused, console_identity_for
from unifi_api.services.managers import ControllerInitializationFailed, ManagerFactory
from unifi_core.targeting import ConsoleIdentity, ConsoleIdentityMismatch, ConsoleIdentityUnreachable

HOME = ConsoleIdentity(kind="mac", value="02:00:00:00:00:01")
LAKE = ConsoleIdentity(kind="mac", value="02:00:00:00:00:02")


class _FakeCM:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def initialize(self) -> bool:
        return True

    async def close(self) -> None:
        return None


async def _db(tmp_path: Path, *names: str, products: str = "network"):
    engine = create_engine(tmp_path / "state.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = get_sessionmaker(engine)
    cipher = ColumnCipher(derive_key("k"))
    creds = cipher.encrypt(json.dumps({"username": "u", "password": "p", "api_token": None}).encode())
    ids = []
    async with sm() as session:
        for n, name in enumerate(names, start=1):
            cid = str(uuid.uuid4())
            ids.append(cid)
            session.add(
                Controller(
                    id=cid,
                    name=name,
                    base_url=f"https://192.0.2.{n}",
                    product_kinds=products,
                    credentials_blob=creds,
                    verify_tls=False,
                    is_default=n == 1,
                    created_at=datetime.now(timezone.utc),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        await session.commit()
    return engine, sm, cipher, ids


def _answers(monkeypatch, by_host: dict[str, ConsoleIdentity | Exception]) -> list[str]:
    asked: list[str] = []

    async def _read(host, port=443, **_):
        asked.append(host)
        answer = by_host[host]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(identity_module, "read_console_identity", _read)
    return asked


async def _row(sm, cid) -> Controller:
    async with sm() as session:
        return await session.get(Controller, cid)


@pytest.mark.asyncio
async def test_first_connection_records_the_identity_and_later_ones_reuse_it(tmp_path, monkeypatch) -> None:
    engine, sm, _, (cid,) = await _db(tmp_path, "home")
    asked = _answers(monkeypatch, {"192.0.2.1": HOME})
    assert await console_identity_for(sm, await _row(sm, cid), host="192.0.2.1", port=443) == HOME
    assert (await _row(sm, cid)).console_identity == HOME.token
    assert await console_identity_for(sm, await _row(sm, cid), host="192.0.2.1", port=443) == HOME
    assert asked == ["192.0.2.1"]
    await engine.dispose()


@pytest.mark.asyncio
async def test_a_single_controller_without_a_readable_identity_stays_unchecked(tmp_path, monkeypatch) -> None:
    engine, sm, _, (cid,) = await _db(tmp_path, "home")
    _answers(monkeypatch, {"192.0.2.1": ConsoleIdentityUnreachable("Console 'console' did not answer.")})
    assert await console_identity_for(sm, await _row(sm, cid), host="192.0.2.1", port=443) is None
    assert (await _row(sm, cid)).console_identity is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_with_several_controllers_an_unreadable_identity_refuses_the_connection(tmp_path, monkeypatch) -> None:
    engine, sm, _, (home, _lake) = await _db(tmp_path, "home", "lake")
    _answers(monkeypatch, {"192.0.2.1": ConsoleIdentityUnreachable("Console 'console' did not answer.")})
    with pytest.raises(ConsoleIdentityRefused, match="could not be read") as refused:
        await console_identity_for(sm, await _row(sm, home), host="192.0.2.1", port=443)
    assert "192.0.2" not in str(refused.value)
    await engine.dispose()


@pytest.mark.asyncio
async def test_a_console_already_configured_as_another_controller_is_refused(tmp_path, monkeypatch) -> None:
    engine, sm, _, (home, lake) = await _db(tmp_path, "home", "lake")
    _answers(monkeypatch, {"192.0.2.1": HOME, "192.0.2.2": HOME})
    await console_identity_for(sm, await _row(sm, home), host="192.0.2.1", port=443)
    with pytest.raises(ConsoleIdentityRefused, match="already configured as controller 'home'"):
        await console_identity_for(sm, await _row(sm, lake), host="192.0.2.2", port=443)
    assert (await _row(sm, lake)).console_identity is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_the_factory_hands_the_recorded_identity_to_the_connection_manager(tmp_path, monkeypatch) -> None:
    from unifi_core.network.managers import connection_manager as cm_module

    built: list[_FakeCM] = []

    def _build(**kwargs):
        built.append(_FakeCM(**kwargs))
        return built[-1]

    monkeypatch.setattr(cm_module, "ConnectionManager", _build)
    engine, sm, cipher, (home, lake) = await _db(tmp_path, "home", "lake")
    _answers(monkeypatch, {"192.0.2.1": HOME, "192.0.2.2": ConsoleIdentityUnreachable("no answer")})
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        await factory.get_connection_manager(session, home, "network")
        with pytest.raises(ControllerInitializationFailed, match="identity could not be read"):
            await factory.get_connection_manager(session, lake, "network")
    assert len(built) == 1
    assert built[0].kwargs["console_identity"] == HOME
    assert built[0].kwargs["console_name"] == "home"
    await factory.invalidate_controller(home)
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "product,module_path,cls",
    [
        ("protect", "unifi_core.protect.managers.connection_manager", "ProtectConnectionManager"),
        ("access", "unifi_core.access.managers.connection_manager", "AccessConnectionManager"),
        ("innerspace", "unifi_core.innerspace.managers.connection_manager", "InnerSpaceConnectionManager"),
        ("drive", "unifi_core.drive.managers.connection_manager", "DriveConnectionManager"),
    ],
)
async def test_every_product_checks_the_recorded_identity(tmp_path, monkeypatch, product, module_path, cls) -> None:
    import importlib

    built: list[_FakeCM] = []

    def _build(**kwargs):
        built.append(_FakeCM(**kwargs))
        return built[-1]

    monkeypatch.setattr(importlib.import_module(module_path), cls, _build)
    engine, sm, cipher, (home,) = await _db(tmp_path, "home", products=product)
    _answers(monkeypatch, {"192.0.2.1": HOME})
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        await factory.get_connection_manager(session, home, product)
    assert built[0].kwargs["console_identity"] == HOME
    assert built[0].kwargs["console_name"] == "home"
    assert "ssl_fingerprint" in built[0].kwargs
    await factory.invalidate_controller(home)
    await engine.dispose()


@pytest.mark.asyncio
async def test_a_recorded_identity_that_no_longer_matches_is_refused_before_any_manager(tmp_path, monkeypatch) -> None:
    engine, sm, _, (cid,) = await _db(tmp_path, "home")
    _answers(monkeypatch, {"192.0.2.1": HOME})
    await console_identity_for(sm, await _row(sm, cid), host="192.0.2.1", port=443)

    async def _moved(profile, **_):
        raise ConsoleIdentityMismatch("Console 'console' now answers as a different console.")

    monkeypatch.setattr("unifi_core.targeting.identity.verify_console_identity", _moved)
    with pytest.raises(ConsoleIdentityRefused, match="different console") as refused:
        await console_identity_for(sm, await _row(sm, cid), host="192.0.2.1", port=443)
    assert "192.0.2" not in str(refused.value)
    assert (await _row(sm, cid)).console_identity == HOME.token  # never re-pinned silently
    await engine.dispose()


async def _during_probe(monkeypatch, sm, cid, answer, change):
    """The identity probe answers *answer* after *change* commits to the record."""

    async def _read(host, port=443, **_):
        async with sm() as session:
            row = await session.get(Controller, cid)
            change(row)
            await session.commit()
        return answer

    monkeypatch.setattr(identity_module, "read_console_identity", _read)


@pytest.mark.asyncio
async def test_an_address_change_during_the_probe_records_nothing(tmp_path, monkeypatch) -> None:
    engine, sm, _, (cid,) = await _db(tmp_path, "home")
    probed = await _row(sm, cid)
    await _during_probe(monkeypatch, sm, cid, HOME, lambda row: setattr(row, "base_url", "https://192.0.2.9"))
    with pytest.raises(ConsoleIdentityRefused, match="settings changed"):
        await console_identity_for(sm, probed, host="192.0.2.1", port=443)
    assert (await _row(sm, cid)).console_identity is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_the_first_recorded_identity_stands_against_a_concurrent_one(tmp_path, monkeypatch) -> None:
    engine, sm, _, (cid,) = await _db(tmp_path, "home")
    probed = await _row(sm, cid)
    await _during_probe(monkeypatch, sm, cid, LAKE, lambda row: setattr(row, "console_identity", HOME.token))
    assert await console_identity_for(sm, probed, host="192.0.2.1", port=443) == HOME
    assert (await _row(sm, cid)).console_identity == HOME.token
    await engine.dispose()


@pytest.mark.asyncio
async def test_managers_built_unchecked_are_rebuilt_once_a_second_controller_exists(tmp_path, monkeypatch) -> None:
    from unifi_core.network.managers import connection_manager as cm_module

    built: list[_FakeCM] = []

    def _build(**kwargs):
        built.append(_FakeCM(**kwargs))
        return built[-1]

    monkeypatch.setattr(cm_module, "ConnectionManager", _build)
    engine, sm, cipher, (home,) = await _db(tmp_path, "home")
    _answers(monkeypatch, {"192.0.2.1": ConsoleIdentityUnreachable("no answer")})
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        await factory.get_connection_manager(session, home, "network")
        await factory.get_domain_manager(session, home, "network", "client_manager")
        assert built[0].kwargs["console_identity"] is None  # one controller: unchecked, as before
    async with sm() as session:
        session.add(
            Controller(
                id="second",
                name="lake",
                base_url="https://192.0.2.2",
                product_kinds="network",
                credentials_blob=(await _row(sm, home)).credentials_blob,
                verify_tls=False,
                is_default=False,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    async with sm() as session:
        for call in (
            factory.get_connection_manager(session, home, "network"),
            factory.get_domain_manager(session, home, "network", "client_manager"),
        ):
            with pytest.raises(ControllerInitializationFailed, match="identity could not be read"):
                await call
    assert len(built) == 1
    await engine.dispose()
