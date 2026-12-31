"""Manager factory tests — caching + invalidation."""

import asyncio
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from unifi_api.db.crypto import ColumnCipher, derive_key
from unifi_api.db.engine import create_engine
from unifi_api.db.models import Base, Controller
from unifi_api.db.session import get_sessionmaker
from unifi_api.services.managers import (
    ManagerFactory,
    UnknownProduct,
    _build_network_managers,
)
from unifi_core import sign_ins


class _FakeCM:
    """Stand-in for ConnectionManager — records initialize() invocations."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.init_calls = 0
        self.close_calls = 0
        self.reconnect_blocked = False
        self.close_gate: "asyncio.Event | None" = None

    async def initialize(self) -> bool:
        self.init_calls += 1
        return True

    async def close(self) -> None:
        if self.close_gate is not None:
            await self.close_gate.wait()
        self.close_calls += 1


@pytest.mark.asyncio
async def test_event_listener_is_owned_across_rotation(tmp_path, monkeypatch):
    from unifi_api.services.streams import SubscriberPool

    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    pool = SubscriberPool()
    factory = ManagerFactory(sm, cipher, on_manager_discard=pool.disconnect_manager)

    class Listener:
        def __init__(self, cm):
            self.started = asyncio.Event()
            self.cancelled = asyncio.Event()
            self.stop_listening = AsyncMock()

        async def start_listening(self):
            self.started.set()
            try:
                await asyncio.Future()
            finally:
                self.cancelled.set()

        def add_subscriber(self, callback):
            self.callback = callback
            return lambda: None

    factory._builder_cache["network"] = {"event_manager": Listener}
    try:
        async with sm() as session:
            old = await factory.get_domain_manager(session, cid, "network", "event_manager")
            await asyncio.wait_for(old.started.wait(), 1)
            sub = await pool.attach(cid, "network", old)
            assert await factory.get_domain_manager(session, cid, "network", "event_manager") is old
            await factory.invalidate_controller(cid)
            assert old.cancelled.is_set()
            old.stop_listening.assert_awaited_once()
            assert sub.queue.get_nowait() is None
            replacement = await factory.get_domain_manager(session, cid, "network", "event_manager")
            assert replacement is not old
            await asyncio.wait_for(replacement.started.wait(), 1)
    finally:
        await factory.invalidate_controller(cid)
        await engine.dispose()


def _patch_cm(monkeypatch, module, attr: str) -> list[_FakeCM]:
    """Replace a product's ConnectionManager with a fake; return the
    instance list so callers can assert against constructions."""
    instances: list[_FakeCM] = []

    def _factory(**kwargs):
        cm = _FakeCM(**kwargs)
        instances.append(cm)
        return cm

    monkeypatch.setattr(module, attr, _factory)
    return instances


def _patch_network_cm(monkeypatch) -> list[_FakeCM]:
    from unifi_core.network.managers import connection_manager as cm_module

    return _patch_cm(monkeypatch, cm_module, "ConnectionManager")


def _patch_protect_cm(monkeypatch) -> list[_FakeCM]:
    from unifi_core.protect.managers import connection_manager as cm_module

    return _patch_cm(monkeypatch, cm_module, "ProtectConnectionManager")


async def _seed(tmp_path: Path, products: list[str] = ["network"]):
    engine = create_engine(tmp_path / "state.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = get_sessionmaker(engine)
    cipher = ColumnCipher(derive_key("k"))
    cid = str(uuid.uuid4())
    creds = cipher.encrypt(json.dumps({"username": "u", "password": "p", "api_token": None}).encode())
    async with sm() as session:
        session.add(
            Controller(
                id=cid,
                name="N",
                base_url="https://192.0.2.1",
                product_kinds=",".join(products),
                credentials_blob=creds,
                verify_tls=False,
                is_default=True,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    return engine, sm, cipher, cid


@pytest.mark.asyncio
async def test_factory_caches_connection_manager(tmp_path: Path, monkeypatch) -> None:
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        cm1 = await factory.get_connection_manager(session, cid, "network")
        cm2 = await factory.get_connection_manager(session, cid, "network")
    assert cm1 is cm2
    await engine.dispose()


@pytest.mark.asyncio
async def test_network_factory_passes_key_before_initializing_without_session_credentials(tmp_path, monkeypatch):
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    try:
        async with sm() as session:
            controller = await session.get(Controller, cid)
            controller.credentials_blob = cipher.encrypt(json.dumps({"api_token": "synthetic-key"}).encode())
            await session.commit()
            cm = await factory.get_connection_manager(session, cid, "network")
            assert cm.kwargs["username"] == cm.kwargs["password"] == ""
            assert cm.kwargs["auth"].has_api_key
            assert cm.init_calls == 1
    finally:
        await factory.invalidate_controller(cid)
        await engine.dispose()


def test_firewall_manager_builder_receives_connection_auth() -> None:
    auth = object()
    cm = _FakeCM()
    cm.unifi_auth = auth

    manager = _build_network_managers()["firewall_manager"](cm)

    assert manager._connection is cm
    assert manager._auth is auth


def test_nat_manager_builder_receives_shared_connection() -> None:
    cm = _FakeCM()
    manager = _build_network_managers()["nat_manager"](cm)
    assert manager._connection is cm


@pytest.mark.asyncio
async def test_nat_manager_factory_reuses_manager_and_connection(tmp_path, monkeypatch) -> None:
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    try:
        async with sm() as session:
            first = await factory.get_domain_manager(session, cid, "network", "nat_manager")
            second = await factory.get_domain_manager(session, cid, "network", "nat_manager")
            connection = await factory.get_connection_manager(session, cid, "network")
        assert first is second
        assert first._connection is connection
    finally:
        await factory.invalidate_controller(cid)
        await engine.dispose()


@pytest.mark.asyncio
async def test_network_factory_wires_cached_traffic_route_manager_into_firewall_manager(tmp_path, monkeypatch) -> None:
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    try:
        async with sm() as session:
            firewall_manager = await factory.get_domain_manager(session, cid, "network", "firewall_manager")
            traffic_route_manager = await factory.get_domain_manager(session, cid, "network", "traffic_route_manager")
            network_manager = await factory.get_domain_manager(session, cid, "network", "network_manager")

        assert firewall_manager._traffic_route_manager is traffic_route_manager
        assert traffic_route_manager._network_manager is network_manager
    finally:
        await factory.invalidate_controller(cid)
        await engine.dispose()


def test_traffic_flow_manager_builder_receives_dpi_catalog_with_connection_auth() -> None:
    auth = object()
    cm = _FakeCM()
    cm.unifi_auth = auth

    manager = _build_network_managers()["traffic_flow_manager"](cm)

    assert manager._connection is cm
    assert manager._dpi_manager._connection is cm
    assert manager._dpi_manager._auth is auth


@pytest.mark.asyncio
async def test_invalidate_drops_cached_instance(tmp_path: Path, monkeypatch) -> None:
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        cm1 = await factory.get_connection_manager(session, cid, "network")
    await factory.invalidate_controller(cid)
    async with sm() as session:
        cm2 = await factory.get_connection_manager(session, cid, "network")
    assert cm1 is not cm2
    await engine.dispose()


@pytest.mark.asyncio
async def test_unknown_product_raises(tmp_path: Path, monkeypatch) -> None:
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path, products=["network"])
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        with pytest.raises(UnknownProduct):
            await factory.get_connection_manager(session, cid, "drive")
    await engine.dispose()


@pytest.mark.asyncio
async def test_factory_calls_initialize_on_construction(tmp_path: Path, monkeypatch) -> None:
    """ConnectionManager.initialize() must be awaited after construction.

    Regression guard for the Phase 2 bug where the factory built
    ConnectionManagers but never initialized them, causing downstream
    manager-method calls to hang trying to authenticate.
    """
    instances = _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path, products=["network"])
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        cm = await factory.get_connection_manager(session, cid, "network")
    assert len(instances) == 1
    assert instances[0] is cm
    assert instances[0].init_calls == 1
    # Subsequent fetches use the cache — initialize must NOT be called again.
    async with sm() as session:
        cm2 = await factory.get_connection_manager(session, cid, "network")
    assert cm2 is cm
    assert instances[0].init_calls == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_failed_initialization_is_closed_and_not_cached(tmp_path: Path, monkeypatch) -> None:
    instances: list[_FakeCM] = []

    class _FailingCM(_FakeCM):
        last_connection_error = "Unauthorized"

        async def initialize(self) -> bool:
            self.init_calls += 1
            return False

    def factory(**kwargs):
        cm = _FailingCM(**kwargs)
        instances.append(cm)
        return cm

    from unifi_core.network.managers import connection_manager as cm_module

    monkeypatch.setattr(cm_module, "ConnectionManager", factory)
    engine, sm, cipher, cid = await _seed(tmp_path)
    manager_factory = ManagerFactory(sm, cipher)

    for _ in range(2):
        async with sm() as session:
            with pytest.raises(ConnectionError, match="Unauthorized"):
                await manager_factory.get_connection_manager(session, cid, "network")

    assert len(instances) == 2
    assert all(cm.init_calls == 1 and cm.close_calls == 1 for cm in instances)
    assert manager_factory._connection_cache == {}
    await engine.dispose()


@pytest.mark.asyncio
async def test_raising_initialization_is_closed_and_not_cached(tmp_path: Path, monkeypatch) -> None:
    instances: list[_FakeCM] = []

    class _RaisingCM(_FakeCM):
        async def initialize(self) -> bool:
            self.init_calls += 1
            raise RuntimeError("login exploded")

    def factory(**kwargs):
        cm = _RaisingCM(**kwargs)
        instances.append(cm)
        return cm

    from unifi_core.network.managers import connection_manager as cm_module

    monkeypatch.setattr(cm_module, "ConnectionManager", factory)
    engine, sm, cipher, cid = await _seed(tmp_path)
    manager_factory = ManagerFactory(sm, cipher)

    async with sm() as session:
        with pytest.raises(RuntimeError, match="login exploded"):
            await manager_factory.get_connection_manager(session, cid, "network")

    assert len(instances) == 1
    assert instances[0].close_calls == 1
    assert manager_factory._connection_cache == {}
    await engine.dispose()


@pytest.mark.asyncio
async def test_non_boolean_initialization_result_fails_closed(tmp_path: Path, monkeypatch) -> None:
    instances: list[_FakeCM] = []

    class _AmbiguousCM(_FakeCM):
        async def initialize(self) -> bool:
            self.init_calls += 1
            return None  # type: ignore[return-value]

    def factory(**kwargs):
        cm = _AmbiguousCM(**kwargs)
        instances.append(cm)
        return cm

    from unifi_core.network.managers import connection_manager as cm_module

    monkeypatch.setattr(cm_module, "ConnectionManager", factory)
    engine, sm, cipher, cid = await _seed(tmp_path)
    manager_factory = ManagerFactory(sm, cipher)

    async with sm() as session:
        with pytest.raises(ConnectionError, match="Failed to initialize"):
            await manager_factory.get_connection_manager(session, cid, "network")

    assert instances[0].close_calls == 1
    assert manager_factory._connection_cache == {}
    await engine.dispose()


@pytest.mark.asyncio
async def test_network_connection_cache_is_scoped_by_site(tmp_path: Path, monkeypatch) -> None:
    instances = _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)

    async with sm() as session:
        site_a = await factory.get_connection_manager(session, cid, "network", site="site-a")
        site_b = await factory.get_connection_manager(session, cid, "network", site="site-b")
        site_a_again = await factory.get_connection_manager(session, cid, "network", site="site-a")

    assert site_a is site_a_again
    assert site_a is not site_b
    assert [cm.kwargs["site"] for cm in instances] == ["site-a", "site-b"]
    await engine.dispose()


@pytest.mark.asyncio
async def test_network_domain_managers_remain_isolated_under_forced_interleaving(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    both_started = asyncio.Event()
    started: list[str] = []

    class _SiteManager:
        def __init__(self, cm: _FakeCM) -> None:
            self.cm = cm

        async def observe_site(self) -> str:
            started.append(self.cm.kwargs["site"])
            if len(started) == 2:
                both_started.set()
            await both_started.wait()
            await asyncio.sleep(0)
            return self.cm.kwargs["site"]

    factory._builder_cache["network"] = {"site_manager": _SiteManager}

    async def _call(site: str) -> str:
        async with sm() as session:
            manager = await factory.get_domain_manager(
                session,
                cid,
                "network",
                "site_manager",
                site=site,
            )
        return await manager.observe_site()

    assert await asyncio.gather(_call("site-a"), _call("site-b")) == ["site-a", "site-b"]
    await engine.dispose()


@pytest.mark.asyncio
async def test_probe_preserves_cached_production_connection(tmp_path: Path, monkeypatch) -> None:
    instances = _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        cached = await factory.get_connection_manager(session, cid, "network")

    result = await factory.probe_controller(cid)

    assert result["ok"] is True
    assert len(instances) == 2
    assert instances[0] is cached
    assert instances[0].close_calls == 0
    assert instances[1].close_calls == 1
    assert factory._connection_cache[(cid, "network", "default")] is cached
    await factory.invalidate_controller(cid)
    await engine.dispose()


@pytest.mark.asyncio
async def test_probe_heals_auth_blocked_cached_connection(tmp_path: Path, monkeypatch) -> None:
    instances = _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        cached = await factory.get_connection_manager(session, cid, "network")
    cached.reconnect_blocked = True

    result = await factory.probe_controller(cid)

    assert result["ok"] is True
    # The blocked cached connection was dropped and closed; the next request
    # reconstructs instead of failing until the auth-circuit cool-down expires.
    assert (cid, "network", "default") not in factory._connection_cache
    assert cached.close_calls == 1
    async with sm() as session:
        fresh = await factory.get_connection_manager(session, cid, "network")
    assert fresh is not cached
    assert len(instances) == 3  # cached + isolated probe + reconstructed
    await factory.invalidate_controller(cid)
    await engine.dispose()


@pytest.mark.asyncio
async def test_invalidate_sweeps_connection_cache_before_awaiting_closes(tmp_path: Path, monkeypatch) -> None:
    """A domain-manager rebuild racing invalidate must not grab a closing connection."""
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        cm_a = await factory.get_connection_manager(session, cid, "network", site="site-a")
        cm_b = await factory.get_connection_manager(session, cid, "network", site="site-b")
    gate = asyncio.Event()
    cm_a.close_gate = gate
    cm_b.close_gate = gate

    invalidate = asyncio.create_task(factory.invalidate_controller(cid))
    for _ in range(10):
        await asyncio.sleep(0)  # let invalidate suspend inside the first close()

    # Both entries must already be gone even though closes are still pending.
    assert not [k for k in factory._connection_cache if k[0] == cid]

    async def rebuild():
        async with sm() as session:
            return await factory.get_domain_manager(session, cid, "network", "client_manager", site="site-b")

    rebuild_task = asyncio.create_task(rebuild())
    for _ in range(10):
        await asyncio.sleep(0)
    # The rebuild is parked on the per-controller lock, not bound to cm_b.
    assert not rebuild_task.done()

    gate.set()
    await invalidate
    manager = await rebuild_task
    rebuilt_cm = factory._connection_cache[(cid, "network", "site-b")]
    assert rebuilt_cm is not cm_b
    assert manager is factory._domain_cache[(cid, "network", "client_manager", "site-b")]
    await factory.invalidate_controller(cid)
    await engine.dispose()


@pytest.mark.asyncio
async def test_probe_closes_fresh_uncached_connection(tmp_path: Path, monkeypatch) -> None:
    instances = _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)

    result = await factory.probe_controller(cid)

    assert result["ok"] is True
    assert len(instances) == 1
    assert instances[0].close_calls == 1
    assert factory._connection_cache == {}
    await engine.dispose()


@pytest.mark.asyncio
async def test_invalidation_waits_for_inflight_construction(tmp_path: Path, monkeypatch) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    instances: list[_FakeCM] = []

    class _SlowCM(_FakeCM):
        async def initialize(self) -> bool:
            self.init_calls += 1
            started.set()
            await release.wait()
            return True

    def cm_factory(**kwargs):
        cm = _SlowCM(**kwargs)
        instances.append(cm)
        return cm

    from unifi_core.network.managers import connection_manager as cm_module

    monkeypatch.setattr(cm_module, "ConnectionManager", cm_factory)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)

    async def construct():
        async with sm() as session:
            return await factory.get_connection_manager(session, cid, "network")

    construction = asyncio.create_task(construct())
    await started.wait()
    invalidation = asyncio.create_task(factory.invalidate_controller(cid))
    await asyncio.sleep(0)
    assert not invalidation.done()
    release.set()
    await construction
    await invalidation

    assert factory._connection_cache == {}
    assert instances[0].close_calls == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_invalidation_removes_domain_cache_before_awaiting_close(tmp_path: Path) -> None:
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    close_started = asyncio.Event()
    release_close = asyncio.Event()

    class _SlowCloseCM:
        async def close(self) -> None:
            close_started.set()
            await release_close.wait()

    domain_key = (cid, "network", "network_manager", "default")
    factory._domain_cache[domain_key] = object()
    factory._connection_cache[(cid, "network", "default")] = _SlowCloseCM()

    invalidation = asyncio.create_task(factory.invalidate_controller(cid))
    await close_started.wait()

    assert domain_key not in factory._domain_cache

    release_close.set()
    await invalidation
    await engine.dispose()


@pytest.mark.asyncio
async def test_invalidate_supports_cleanup_only_connection_manager(tmp_path: Path) -> None:
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    cleanup = AsyncMock()
    factory._connection_cache[(cid, "network", "default")] = type("CleanupOnlyCM", (), {"cleanup": cleanup})()

    await factory.invalidate_controller(cid)

    cleanup.assert_awaited_once()
    await engine.dispose()


@pytest.mark.asyncio
async def test_invalidate_closes_every_site_connection(tmp_path: Path, monkeypatch) -> None:
    instances = _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)

    async with sm() as session:
        await factory.get_connection_manager(session, cid, "network", site="site-a")
        await factory.get_connection_manager(session, cid, "network", site="site-b")

    await factory.invalidate_controller(cid)

    assert len(instances) == 2
    assert [cm.close_calls for cm in instances] == [1, 1]
    await engine.dispose()


@pytest.mark.asyncio
async def test_invalidate_stops_listening_event_managers(tmp_path: Path, monkeypatch) -> None:
    """The Network EventManager owns a background websocket task; dropping it
    from the cache must stop the task, or it keeps reconnecting with the
    discarded credentials."""
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        mgr = await factory.get_domain_manager(session, cid, "network", "event_manager")
    stop = AsyncMock()
    monkeypatch.setattr(mgr, "stop_listening", stop)

    await factory.invalidate_controller(cid)

    stop.assert_awaited_once()
    await engine.dispose()


@pytest.mark.asyncio
async def test_probe_heal_stops_listening_event_managers(tmp_path: Path, monkeypatch) -> None:
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        cached = await factory.get_connection_manager(session, cid, "network")
        mgr = await factory.get_domain_manager(session, cid, "network", "event_manager")
    cached.reconnect_blocked = True
    stop = AsyncMock()
    monkeypatch.setattr(mgr, "stop_listening", stop)

    result = await factory.probe_controller(cid)

    assert result["ok"] is True
    stop.assert_awaited_once()
    await engine.dispose()


@pytest.mark.asyncio
async def test_invalidate_still_closes_the_connection_when_a_listener_fails_to_stop(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_network_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path)
    factory = ManagerFactory(sm, cipher)
    async with sm() as session:
        cm = await factory.get_connection_manager(session, cid, "network")
        mgr = await factory.get_domain_manager(session, cid, "network", "event_manager")
    monkeypatch.setattr(mgr, "stop_listening", AsyncMock(side_effect=RuntimeError("stuck")))

    await factory.invalidate_controller(cid)

    assert cm.close_calls == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_invalidate_finishes_listener_and_connection_cleanup_before_propagating_cancellation() -> None:
    factory = ManagerFactory(None, None)  # type: ignore[arg-type]
    controller_id = "controller"
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    second_stopped = asyncio.Event()
    connection_closed = asyncio.Event()

    class _FirstListener:
        async def stop_listening(self) -> None:
            first_started.set()
            await release_first.wait()

    class _SecondListener:
        async def stop_listening(self) -> None:
            second_stopped.set()

    class _Connection:
        async def close(self) -> None:
            connection_closed.set()

    factory._domain_cache[(controller_id, "network", "first", "default")] = _FirstListener()
    factory._domain_cache[(controller_id, "network", "second", "default")] = _SecondListener()
    factory._connection_cache[(controller_id, "network", "default")] = _Connection()

    invalidation = asyncio.create_task(factory.invalidate_controller(controller_id))
    await first_started.wait()
    invalidation.cancel()
    await asyncio.sleep(0)
    assert not invalidation.done()

    release_first.set()
    with pytest.raises(asyncio.CancelledError):
        await invalidation

    assert second_stopped.is_set()
    assert connection_closed.is_set()


@pytest.mark.asyncio
async def test_manager_stop_cancellation_is_deferred_until_every_listener_stops() -> None:
    factory = ManagerFactory(None, None)  # type: ignore[arg-type]
    second_stopped = asyncio.Event()

    class _CancelledListener:
        async def stop_listening(self) -> None:
            raise asyncio.CancelledError

    class _SecondListener:
        async def stop_listening(self) -> None:
            second_stopped.set()

    with pytest.raises(asyncio.CancelledError):
        await factory._stop_domain_managers([_CancelledListener(), _SecondListener()])

    assert second_stopped.is_set()


@pytest.mark.asyncio
async def test_invalidate_finishes_every_connection_close_before_propagating_cancellation() -> None:
    factory = ManagerFactory(None, None)  # type: ignore[arg-type]
    controller_id = "controller"
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    closed: list[str] = []

    class _Connection:
        def __init__(self, name: str, gate: asyncio.Event | None = None) -> None:
            self.name = name
            self.gate = gate

        async def close(self) -> None:
            if self.gate is not None:
                first_started.set()
                await self.gate.wait()
            closed.append(self.name)

    factory._connection_cache[(controller_id, "network", "site-a")] = _Connection("first", release_first)
    factory._connection_cache[(controller_id, "network", "site-b")] = _Connection("second")

    invalidation = asyncio.create_task(factory.invalidate_controller(controller_id))
    await first_started.wait()
    invalidation.cancel()
    await asyncio.sleep(0)
    assert not invalidation.done()

    release_first.set()
    with pytest.raises(asyncio.CancelledError):
        await invalidation

    assert closed == ["first", "second"]


@pytest.mark.asyncio
async def test_probe_heal_closes_removed_connection_when_listener_stop_is_cancelled() -> None:
    factory = ManagerFactory(None, None)  # type: ignore[arg-type]
    controller_id = "controller"
    stop_started = asyncio.Event()
    release_stop = asyncio.Event()
    connection_closed = asyncio.Event()

    class _Listener:
        async def stop_listening(self) -> None:
            stop_started.set()
            await release_stop.wait()

    class _Connection:
        reconnect_blocked = True

        async def close(self) -> None:
            connection_closed.set()

    factory._domain_cache[(controller_id, "network", "events", "default")] = _Listener()
    factory._connection_cache[(controller_id, "network", "default")] = _Connection()

    healing = asyncio.create_task(factory._heal_blocked_connections(controller_id, {"network": {"ok": True}}))
    await stop_started.wait()
    healing.cancel()
    release_stop.set()

    with pytest.raises(asyncio.CancelledError):
        await healing

    assert connection_closed.is_set()


class _SiblingListener:
    """Domain manager that owns a subscription, for sibling-eviction tests."""

    def __init__(self, cm):
        self.stop_listening = AsyncMock()
        self.unsubscribed = False
        self._callbacks: list = []

    def add_subscriber(self, callback):
        self._callbacks.append(callback)

        def _unsub() -> None:
            self.unsubscribed = True
            self._callbacks.remove(callback)

        return _unsub

    def emit(self, event: dict) -> None:
        for callback in list(self._callbacks):
            callback(event)


async def _seed_console(tmp_path: Path, monkeypatch, **factory_kwargs):
    """A two-product console with a cached connection and listener for each."""
    _patch_network_cm(monkeypatch)
    _patch_protect_cm(monkeypatch)
    engine, sm, cipher, cid = await _seed(tmp_path, products=["network", "protect"])
    factory = ManagerFactory(sm, cipher, **factory_kwargs)
    factory._builder_cache["network"] = {"event_manager": _SiblingListener}
    factory._builder_cache["protect"] = {"event_manager": _SiblingListener}
    async with sm() as session:
        net_cm = await factory.get_connection_manager(session, cid, "network")
        await factory.get_connection_manager(session, cid, "protect")
        net_mgr = await factory.get_domain_manager(session, cid, "network", "event_manager")
        protect_mgr = await factory.get_domain_manager(session, cid, "protect", "event_manager")
    return engine, sm, cid, factory, net_cm, net_mgr, protect_mgr


@pytest.mark.asyncio
async def test_probe_heal_leaves_a_healthy_products_manager_cached(tmp_path: Path, monkeypatch) -> None:
    """Healing a blocked Network connection must not evict Protect on the same console."""
    engine, sm, cid, factory, net_cm, net_mgr, protect_mgr = await _seed_console(tmp_path, monkeypatch)
    net_cm.reconnect_blocked = True

    assert (await factory.probe_controller(cid))["ok"] is True

    net_mgr.stop_listening.assert_awaited_once()
    protect_mgr.stop_listening.assert_not_awaited()
    # Still the cached instance: not merely left running, but never rebuilt.
    async with sm() as session:
        assert await factory.get_domain_manager(session, cid, "protect", "event_manager") is protect_mgr

    await engine.dispose()


@pytest.mark.asyncio
async def test_probe_heal_keeps_a_healthy_sibling_stream_delivering(tmp_path: Path, monkeypatch) -> None:
    """A live Protect stream must survive the healing of a blocked Network connection."""
    from unifi_api.services.streams import SubscriberPool

    pool = SubscriberPool()
    engine, _sm, cid, factory, net_cm, net_mgr, protect_mgr = await _seed_console(
        tmp_path, monkeypatch, on_manager_discard=pool.disconnect_manager
    )

    sub = await pool.attach(cid, "protect", protect_mgr)
    protect_mgr.emit({"id": "before"})
    assert sub.queue.get_nowait() == {"id": "before"}

    net_cm.reconnect_blocked = True
    assert (await factory.probe_controller(cid))["ok"] is True

    # The healed Network listener is stopped; the untouched Protect one still
    # carries its subscription and its stream was never terminated.
    net_mgr.stop_listening.assert_awaited_once()
    assert protect_mgr.unsubscribed is False
    protect_mgr.emit({"id": "after"})
    assert sub.queue.get_nowait() == {"id": "after"}

    await engine.dispose()


@pytest.mark.asyncio
async def test_a_request_does_not_wait_the_whole_minute_for_a_full_console():
    """The console is free again after about a minute, which is longer than a request may hang."""

    async def full():
        raise sign_ins.SignInLimitReached(40)

    class FullConsole(_FakeCM):
        async def initialize(self) -> bool:
            return await sign_ins.when_free("192.0.2.1", 443, full, patience=sign_ins.WHILE_CONNECTING)

    connection = FullConsole()
    with pytest.raises(sign_ins.SignInLimitReached, match="sign-ins a minute"):
        await asyncio.wait_for(ManagerFactory._require_initialized(connection, "network"), 5)
    assert connection.close_calls == 1
