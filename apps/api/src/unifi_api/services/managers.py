"""Per-controller manager factory.

Manual async-aware cache (NOT @lru_cache — async values + per-call session
arg make lru_cache the wrong tool). Per-controller asyncio.Lock around
construction prevents concurrent-cache-miss races.

Public surface:
- ManagerFactory(sessionmaker, cipher)
- get_connection_manager(session, controller_id, product, site=...) -> ConnectionManager
- get_domain_manager(session, controller_id, product, attr_name, site=...) -> domain manager
- invalidate_controller(controller_id)

Network connection and domain-manager caches include the site. A cached
Network manager therefore never changes site after construction, so
concurrent requests for different sites cannot race through mutable shared
ConnectionManager state. Protect and Access have no Network site namespace;
their cache identity remains controller + product.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine
from urllib.parse import urlparse

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from unifi_core import sign_ins
from unifi_core.late_secrets import SecretNotReadError
from unifi_core.request_budget import create_uncharged_task

from unifi_api.db.crypto import ColumnCipher
from unifi_api.db.models import Controller
from unifi_api.services.console_identity import ConsoleIdentityRefused, console_identity_for, controller_count
from unifi_api.services.controllers import get_controller, in_vault, token_for
from unifi_api.services.login_vault import LoginVault, VaultLogin
from unifi_api.services.operation_gate import gate_for, in_read_scope, take_read_slot

logger = logging.getLogger(__name__)

# By controller id: the stored login it was made for, and what is read for it.
_VaultLogins = dict[str, tuple[bytes, VaultLogin]]


class UnknownProduct(Exception):
    """Raised when a requested product is not supported by the controller."""


class UnknownManager(Exception):
    """Raised when a requested domain manager attribute is not registered."""


# Fixed text for a Drive controller stored without a login; the controller routes
# refuse to create one, so only a record written some other way can reach it.
DRIVE_NO_LOGIN = (
    "Failed to initialize drive controller connection: the controller has no username and password. "
    "UniFi Drive needs a local UniFi OS account on the NAS; update the controller with one."
)


class ControllerInitializationFailed(ConnectionError):
    """A connection manager did not initialize.

    The message names the product and adds the connection manager's
    ``last_connection_error``. InnerSpace builds that text from fixed strings, so
    the InnerSpace surfaces return it. ``connection_manager`` is the manager that
    failed when the factory keeps it (InnerSpace), otherwise ``None``.
    """

    def __init__(self, message: str, *, connection_manager: Any = None) -> None:
        super().__init__(message)
        self.connection_manager = connection_manager


class ControllerConsoleRefused(ControllerInitializationFailed):
    """The console at the controller's address could not be confirmed as the one recorded; nothing was sent to it.

    The message is fixed text naming at most the controller record's own name.
    """


class ControllerLoginRefused(ControllerInitializationFailed):
    """The console refused the controller's stored login, its token included."""


class ControllerLoginNotRead(ControllerInitializationFailed):
    """The controller's login could not be read from the vault; nothing was sent to the console.

    The message is fixed text naming the secret, never its address. A connection that exists already raises core's
    ``SecretNotReadError`` for the same.
    """


# Per-product mapping: runtime-singleton attribute name (as referenced by
# tool modules, e.g. ``client_manager``) -> a builder callable that
# constructs the domain manager from a connection_manager.
#
# Builders are lazy imports — they avoid importing unifi_core's
# product-specific modules at startup unless the product is actually used.


def _build_network_managers() -> dict[str, Callable[..., Any]]:
    from unifi_core.network.managers.acl_manager import AclManager
    from unifi_core.network.managers.client_group_manager import ClientGroupManager
    from unifi_core.network.managers.client_manager import ClientManager
    from unifi_core.network.managers.content_filter_manager import ContentFilterManager
    from unifi_core.network.managers.device_manager import DeviceManager
    from unifi_core.network.managers.dns_manager import DnsManager
    from unifi_core.network.managers.dpi_manager import DpiManager
    from unifi_core.network.managers.dynamic_dns_manager import DynamicDnsManager
    from unifi_core.network.managers.event_manager import EventManager
    from unifi_core.network.managers.firewall_manager import FirewallManager
    from unifi_core.network.managers.gateway_settings_manager import GatewaySettingsManager
    from unifi_core.network.managers.hotspot_manager import HotspotManager
    from unifi_core.network.managers.matter_manager import MatterManager
    from unifi_core.network.managers.nat_manager import NatManager
    from unifi_core.network.managers.network_manager import NetworkManager
    from unifi_core.network.managers.oon_manager import OonManager
    from unifi_core.network.managers.qos_manager import QosManager
    from unifi_core.network.managers.routing_manager import RoutingManager
    from unifi_core.network.managers.stats_manager import StatsManager
    from unifi_core.network.managers.switch_manager import SwitchManager
    from unifi_core.network.managers.system_manager import SystemManager
    from unifi_core.network.managers.traffic_flow_manager import TrafficFlowManager
    from unifi_core.network.managers.traffic_route_manager import TrafficRouteManager
    from unifi_core.network.managers.usergroup_manager import UsergroupManager
    from unifi_core.network.managers.vpn_manager import VpnManager

    return {
        "acl_manager": lambda cm: AclManager(cm),
        "client_group_manager": lambda cm: ClientGroupManager(cm),
        "client_manager": lambda cm: ClientManager(cm),
        "content_filter_manager": lambda cm: ContentFilterManager(cm),
        "device_manager": lambda cm: DeviceManager(cm),
        "dns_manager": lambda cm: DnsManager(cm),
        # DpiManager takes (cm, auth). The connection manager carries a
        # UniFiAuth instance (see _construct_connection_manager); when no
        # API token is configured for the controller, the auth is unset
        # internally and DpiManager raises with fixed text naming the setting.
        "dpi_manager": lambda cm: DpiManager(cm, getattr(cm, "unifi_auth", None)),
        "dynamic_dns_manager": lambda cm: DynamicDnsManager(cm),
        "event_manager": lambda cm: EventManager(cm),
        # FirewallManager uses both V2 session auth and the public Integration
        # API. Pass the connection's UniFiAuth so zone CRUD and policy ordering
        # can supply X-API-Key when an API token is configured.
        "firewall_manager": lambda cm, *, traffic_route_manager=None: FirewallManager(
            cm,
            getattr(cm, "unifi_auth", None),
            traffic_route_manager=traffic_route_manager,
        ),
        "gateway_settings_manager": lambda cm: GatewaySettingsManager(cm),
        "hotspot_manager": lambda cm: HotspotManager(cm),
        "matter_manager": lambda cm: MatterManager(cm),
        "network_manager": lambda cm: NetworkManager(cm),
        "nat_manager": lambda cm: NatManager(cm),
        "oon_manager": lambda cm: OonManager(cm),
        "qos_manager": lambda cm: QosManager(cm),
        "routing_manager": lambda cm: RoutingManager(cm),
        # StatsManager takes (cm, client_manager) — circular for now, fail
        # at call time if needed.
        "stats_manager": lambda cm: StatsManager(cm, ClientManager(cm)),
        "switch_manager": lambda cm: SwitchManager(cm),
        "system_manager": lambda cm: SystemManager(cm),
        "traffic_flow_manager": lambda cm: TrafficFlowManager(
            cm,
            DpiManager(cm, getattr(cm, "unifi_auth", None)),
            ClientManager(cm),
        ),
        "traffic_route_manager": lambda cm, *, network_manager=None: TrafficRouteManager(cm, network_manager),
        "usergroup_manager": lambda cm: UsergroupManager(cm),
        "vpn_manager": lambda cm: VpnManager(cm),
    }


def _build_protect_managers() -> dict[str, Callable[..., Any]]:
    from unifi_core.protect.managers.ai_manager import AiManager
    from unifi_core.protect.managers.alarm_facade import AlarmRulesFacade
    from unifi_core.protect.managers.alarm_manager import AlarmManager
    from unifi_core.protect.managers.camera_manager import CameraManager
    from unifi_core.protect.managers.chime_manager import ChimeManager
    from unifi_core.protect.managers.event_manager import EventManager
    from unifi_core.protect.managers.light_manager import LightManager
    from unifi_core.protect.managers.liveview_manager import LiveviewManager
    from unifi_core.protect.managers.recognition_manager import RecognitionManager
    from unifi_core.protect.managers.recording_manager import RecordingManager
    from unifi_core.protect.managers.sensor_manager import SensorManager
    from unifi_core.protect.managers.system_manager import SystemManager

    return {
        "alarm_manager": lambda cm: AlarmManager(cm),
        "alarm_facade": lambda cm: AlarmRulesFacade.from_connection(cm),
        "camera_manager": lambda cm: CameraManager(cm),
        "chime_manager": lambda cm: ChimeManager(cm),
        "event_manager": lambda cm: EventManager(cm),
        "light_manager": lambda cm: LightManager(cm),
        "liveview_manager": lambda cm: LiveviewManager(cm),
        "recognition_manager": lambda cm: RecognitionManager(cm),
        "recording_manager": lambda cm: RecordingManager(cm),
        "sensor_manager": lambda cm: SensorManager(cm),
        "ai_manager": lambda cm: AiManager(cm),
        "system_manager": lambda cm: SystemManager(cm),
    }


def _build_access_managers() -> dict[str, Callable[..., Any]]:
    from unifi_core.access.managers.credential_manager import CredentialManager
    from unifi_core.access.managers.device_manager import DeviceManager
    from unifi_core.access.managers.door_manager import DoorManager
    from unifi_core.access.managers.event_manager import EventManager
    from unifi_core.access.managers.policy_manager import PolicyManager
    from unifi_core.access.managers.system_manager import SystemManager
    from unifi_core.access.managers.visitor_manager import VisitorManager

    return {
        "credential_manager": lambda cm: CredentialManager(cm),
        "device_manager": lambda cm: DeviceManager(cm),
        "door_manager": lambda cm: DoorManager(cm),
        "event_manager": lambda cm: EventManager(cm),
        "policy_manager": lambda cm: PolicyManager(cm),
        "system_manager": lambda cm: SystemManager(cm),
        "visitor_manager": lambda cm: VisitorManager(cm),
    }


def _build_innerspace_managers() -> dict[str, Callable[..., Any]]:
    from unifi_core.innerspace.managers.attenuation_manager import InnerSpaceAttenuationManager
    from unifi_core.innerspace.managers.floor_plan_manager import InnerSpaceFloorPlanManager
    from unifi_core.innerspace.managers.inventory_manager import InnerSpaceInventoryManager
    from unifi_core.innerspace.managers.project_manager import InnerSpaceProjectManager
    from unifi_core.innerspace.managers.project_settings_manager import InnerSpaceProjectSettingsManager
    from unifi_core.innerspace.managers.system_manager import InnerSpaceSystemManager
    from unifi_core.innerspace.managers.wall_manager import InnerSpaceWallManager
    from unifi_core.innerspace.managers.wall_type_manager import InnerSpaceWallTypeManager

    # Every manager of one controller shares its connection manager. The
    # controller's operation gate, not the managers, runs one write at a time.
    return {
        "attenuation_manager": lambda cm: InnerSpaceAttenuationManager(cm),
        "floor_plan_manager": lambda cm: InnerSpaceFloorPlanManager(cm),
        "inventory_manager": lambda cm: InnerSpaceInventoryManager(cm),
        "project_manager": lambda cm: InnerSpaceProjectManager(cm),
        "project_settings_manager": lambda cm: InnerSpaceProjectSettingsManager(cm),
        "system_manager": lambda cm: InnerSpaceSystemManager(cm),
        "wall_manager": lambda cm: InnerSpaceWallManager(cm),
        "wall_type_manager": lambda cm: InnerSpaceWallTypeManager(cm),
    }


def _build_drive_managers() -> dict[str, Callable[..., Any]]:
    from unifi_core.drive.managers.file_service_manager import FileServiceManager
    from unifi_core.drive.managers.log_manager import DriveLogManager
    from unifi_core.drive.managers.performance_manager import PerformanceManager
    from unifi_core.drive.managers.shared_drive_manager import SharedDriveManager
    from unifi_core.drive.managers.snapshot_manager import SnapshotManager
    from unifi_core.drive.managers.storage_manager import StorageManager
    from unifi_core.drive.managers.system_manager import DriveSystemManager
    from unifi_core.drive.managers.user_manager import DriveUserManager

    # The file service manager checks NFS grants, and the snapshot manager tells a
    # missing shared drive from a refused one, against the shared drives on the
    # same connection, as the Drive MCP runtime builds them.
    return {
        "file_service_manager": lambda cm: FileServiceManager(cm, SharedDriveManager(cm)),
        "log_manager": lambda cm: DriveLogManager(cm),
        "performance_manager": lambda cm: PerformanceManager(cm),
        "shared_drive_manager": lambda cm: SharedDriveManager(cm),
        "snapshot_manager": lambda cm: SnapshotManager(cm, SharedDriveManager(cm)),
        "storage_manager": lambda cm: StorageManager(cm),
        "system_manager": lambda cm: DriveSystemManager(cm),
        "user_manager": lambda cm: DriveUserManager(cm),
    }


_PRODUCT_BUILDERS: dict[str, Callable[[], dict[str, Callable[..., Any]]]] = {
    "network": _build_network_managers,
    "protect": _build_protect_managers,
    "access": _build_access_managers,
    "innerspace": _build_innerspace_managers,
    "drive": _build_drive_managers,
}


def _split_base_url(base_url: str) -> tuple[str, int]:
    """Parse a base URL into (host, port). Defaults to 443 when port absent."""
    parsed = urlparse(base_url)
    host = parsed.hostname or base_url
    port = parsed.port or 443
    return host, port


class ManagerFactory:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        cipher: ColumnCipher,
        *,
        on_manager_discard: Callable[[Any], None] | None = None,
        login_vault: LoginVault | None = None,
    ) -> None:
        self._sm = sessionmaker
        self._cipher = cipher
        self._login_vault = login_vault or LoginVault()
        # What a controller's connections read from the vault, with the stored login it was made for. It outlives a
        # connection that failed, so that its waits between reads hold for the next one.
        self._vault_logins: _VaultLogins = {}
        self._connection_cache: dict[tuple[str, str, str | None], Any] = {}
        # Controllers whose managers were built without a recorded identity (one
        # controller, identity unreadable). Once a second controller exists they
        # are rebuilt, so cached managers never outlive the rule that requires one.
        self._unchecked: set[str] = set()
        self._domain_cache: dict[tuple[str, str, str, str | None], Any] = {}
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._builder_cache: dict[str, dict[str, Callable[..., Any]]] = {}
        self._listener_tasks: dict[int, asyncio.Task[None]] = {}
        self._on_manager_discard = on_manager_discard

    @staticmethod
    def _site_scope(product: str, site: str | None) -> str | None:
        """Return the cache scope for a product.

        Only Network has a controller-side site namespace. Treat an omitted
        Network site as ``default`` so existing non-site-specific control
        paths keep their historical behavior without sharing an instance
        with an explicitly selected site.
        """
        if product == "network":
            return site or "default"
        return None

    @staticmethod
    def _connection_key_for(domain_key: tuple[str, str, str, str | None]) -> tuple[str, str, str | None]:
        """The connection-cache key the domain manager at ``domain_key`` was built on."""
        controller_id, product, _attr_name, site_scope = domain_key
        return (controller_id, product, site_scope)

    async def _stop_domain_managers(self, managers: list[Any]) -> None:
        """Stop any dropped domain manager that owns a background task.

        The Network EventManager runs a reconnecting websocket task; left
        running after its connection manager is discarded it would keep
        logging in with the old credentials.
        """

        async def _stop_all() -> None:
            deferred_cancellation: asyncio.CancelledError | None = None
            for manager in managers:
                if self._on_manager_discard is not None:
                    self._on_manager_discard(manager)
                task = self._listener_tasks.pop(id(manager), None)
                if task is not None and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                stop = getattr(manager, "stop_listening", None)
                if stop is None:
                    continue
                try:
                    result = stop()
                    if inspect.isawaitable(result):
                        await result
                except asyncio.CancelledError as exc:
                    deferred_cancellation = deferred_cancellation or exc
                except Exception as exc:
                    logger.warning("Failed to stop %s listener: %s", type(manager).__name__, type(exc).__name__)
            if deferred_cancellation is not None:
                raise deferred_cancellation

        await self._finish_cleanup_before_cancellation(_stop_all())

    async def _start_listener(self, manager: Any) -> None:
        try:
            await manager.start_listening()
        except Exception as exc:
            logger.warning("Failed to start event listener: %s", type(exc).__name__)

    @staticmethod
    async def _close_connection_manager(cm: Any) -> None:
        close = getattr(cm, "close", None) or getattr(cm, "aclose", None) or getattr(cm, "cleanup", None)
        if close is None:
            return
        result = close()
        if asyncio.iscoroutine(result):
            await result

    @staticmethod
    async def _finish_cleanup_before_cancellation(cleanup: Coroutine[Any, Any, None]) -> None:
        """Let cleanup finish, then preserve cancellation of its caller."""
        cleanup_task = asyncio.create_task(cleanup)
        caller_cancellation: asyncio.CancelledError | None = None
        while not cleanup_task.done():
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError as exc:
                current_task = asyncio.current_task()
                if current_task is not None and current_task.cancelling():
                    caller_cancellation = caller_cancellation or exc
                if cleanup_task.done():
                    break

        try:
            cleanup_task.result()
        except asyncio.CancelledError:
            if caller_cancellation is not None:
                raise caller_cancellation
            raise
        if caller_cancellation is not None:
            raise caller_cancellation

    async def _close_connection_managers(self, managers: list[Any], description: str) -> None:
        """Close every removed connection before propagating cancellation."""

        async def _close_all() -> None:
            deferred_cancellation: asyncio.CancelledError | None = None
            for cm in managers:
                try:
                    await self._close_connection_manager(cm)
                except asyncio.CancelledError as exc:
                    deferred_cancellation = deferred_cancellation or exc
                except Exception as exc:
                    logger.warning("Failed to close %s connection: %s", description, type(exc).__name__)
            if deferred_cancellation is not None:
                raise deferred_cancellation

        await self._finish_cleanup_before_cancellation(_close_all())

    @classmethod
    async def _require_initialized(
        cls, cm: Any, product: str, *, vault_login: VaultLogin | None = None, keep_on_failure: bool = False
    ) -> Any:
        """Return ``cm`` once initialized. On an unsuccessful login, close it, or with
        ``keep_on_failure`` hand it back open on the raised error."""
        try:
            # A request waits for this, so a console that takes no more sign-ins must answer soon.
            with sign_ins.waiting_at_most(sign_ins.DURING_A_CALL):
                initialized = await cm.initialize()
        except BaseException:
            try:
                await asyncio.shield(cls._close_connection_manager(cm))
            except BaseException as cleanup_error:
                logger.warning(
                    "Failed to close %s connection after initialization error: %s",
                    product,
                    type(cleanup_error).__name__,
                )
            raise
        if initialized is True:
            return cm
        # A fixed-text failure that keeps its category (auth, permission, timeout) and status.
        failure = getattr(cm, "initialization_failure", None)
        detail = getattr(cm, "last_connection_error", None)
        suffix = f": {detail}" if detail else ""
        not_read = vault_login is not None and vault_login.failed
        refused = getattr(cm, "reconnect_blocked", False) is True
        failed = ControllerLoginRefused if refused else ControllerInitializationFailed
        if not_read:
            failed = ControllerLoginNotRead
        # A login that was not read keeps its own pause, so there is nothing to keep the manager for.
        if keep_on_failure and not not_read:
            raise failed(f"Failed to initialize {product} controller connection{suffix}", connection_manager=cm)
        try:
            await cls._close_connection_manager(cm)
        except Exception as cleanup_error:
            logger.warning(
                "Failed to close %s connection after unsuccessful initialization: %s",
                product,
                type(cleanup_error).__name__,
            )
        if isinstance(failure, ConnectionError) and not not_read:
            raise failure
        raise failed(f"Failed to initialize {product} controller connection{suffix}")

    @staticmethod
    def gate_for(controller_id: str, product: str) -> Any:
        """The controller operation gate for ``controller_id``'s ``product``.

        Keyed by the stored controller id plus product, not by connection
        manager: the managers cached here are replaced on invalidation and
        healing, while the gate lasts for the life of the process.
        """
        return gate_for(controller_id, product)

    async def _take_read_slot(self, controller_id: str, product: str) -> None:
        """Under a read route, take the request's read slot before reaching the controller.

        Only a stored controller gets a gate: an id that names none (a GraphQL
        argument) is refused here, before a gate is created for it. The check
        uses a session of its own, closed before the wait for a slot, so a
        queued read holds no database connection.
        """
        if not in_read_scope():
            return
        if not any(key[0] == controller_id and key[1] == product for key in self._connection_cache):
            async with self._sm() as session:
                await get_controller(session, controller_id)
        await take_read_slot(
            self.gate_for(controller_id, product), controller_id=controller_id, label=f"{product} read"
        )

    async def get_connection_manager(
        self,
        session: AsyncSession,
        controller_id: str,
        product: str,
        *,
        site: str | None = None,
    ) -> Any:
        # Under a read route, this request takes its read slot on the
        # controller application's gate before reaching the controller.
        await self._take_read_slot(controller_id, product)
        site_scope = self._site_scope(product, site)
        key = (controller_id, product, site_scope)
        await self._drop_if_unchecked(session, controller_id)
        await self._read_login(controller_id, product)
        cm = self._connection_cache.get(key)
        if cm is not None:
            return cm
        async with self._locks[controller_id]:
            cm = self._connection_cache.get(key)
            if cm is not None:
                return cm
            # Only InnerSpace keeps a failed manager; the other products' call is unchanged.
            keep = {"keep_failed": True} if product == "innerspace" else {}
            try:
                cm = await self._construct_connection_manager(session, controller_id, product, site=site_scope, **keep)
            except ControllerInitializationFailed as failure:
                if failure.connection_manager is not None:
                    # A kept InnerSpace manager: later requests use it, so a refused
                    # login waits out its reconnect cool-down instead of logging in again.
                    self._connection_cache[key] = failure.connection_manager
                raise
            self._connection_cache[key] = cm
            return cm

    def _vault_login(self, controller: Controller, creds: dict, logins: _VaultLogins) -> VaultLogin | None:
        """What to read from the vault for *controller*, or ``None`` when its login is stored here."""
        addresses = in_vault(creds)
        if not addresses:
            return None
        made_for, login = logins.get(controller.id, (b"", None))
        if login is None or made_for != controller.credentials_blob:
            login = self._login_vault.login(addresses)
            logins[controller.id] = (controller.credentials_blob, login)
        return login

    async def _read_login(self, controller_id: str, product: str, logins: _VaultLogins | None = None) -> None:
        """Have the login of a controller before anything is sent to it, also when it has to be read again.

        Called for every request, so that a vault that cannot be read gives one answer for every product, whether or
        not a connection exists already. It costs nothing while the console accepts what was read.
        """
        _, login = (self._vault_logins if logins is None else logins).get(controller_id, (b"", None))
        if login is None:
            return
        try:
            await login.settle()
        except SecretNotReadError as error:
            raise ControllerLoginNotRead(f"Failed to initialize {product} controller connection: {error}") from None

    async def _construct_connection_manager(
        self,
        session: AsyncSession,
        controller_id: str,
        product: str,
        *,
        site: str | None = None,
        keep_failed: bool = False,
        vault_logins: _VaultLogins | None = None,
    ) -> Any:
        """Build and initialize a product's connection manager.

        ``keep_failed`` keeps an InnerSpace manager whose login failed open and
        hands it back on :class:`ControllerInitializationFailed`; the probe leaves
        it unset, so it never caches what it builds. The probe also passes
        ``vault_logins`` of its own, so it reads at once and leaves alone what
        the cached connections read.
        """
        controller = await session.get(Controller, controller_id)
        if controller is None:
            raise ValueError(f"controller {controller_id} not found")
        products = [p for p in controller.product_kinds.split(",") if p]
        if product not in products:
            raise UnknownProduct(f"controller {controller_id} does not support product '{product}'")
        creds = json.loads(self._cipher.decrypt(controller.credentials_blob))
        # Read as one, so a connection that uses only the password still waits for an API token that cannot be read.
        logins = self._vault_logins if vault_logins is None else vault_logins
        vault_login = self._vault_login(controller, creds, logins)
        token = token_for(product, creds)
        late = {"late_secrets": vault_login.for_connection(token)} if vault_login else {}
        # Before the identity: reading that asks the console already.
        await self._read_login(controller_id, product, logins)
        host, port = _split_base_url(controller.base_url)
        # Which console this record is: recorded on first use, then checked by
        # the connection manager before every login (see services.console_identity).
        try:
            identity = await console_identity_for(self._sm, controller, host=host, port=port)
        except ConsoleIdentityRefused as refused:
            raise ControllerConsoleRefused(f"Failed to initialize {product} controller connection: {refused}") from None
        if identity is None:
            self._unchecked.add(controller_id)
        console = {
            "console_identity": identity,
            "console_name": controller.name,
            "ssl_fingerprint": controller.tls_fingerprint,
        }

        # ConnectionManager constructors all take (host, username, password,
        # port, verify_ssl, ...). They differ in optional kwargs:
        #   - network: site, cache_timeout, max_retries, retry_delay
        #   - protect: site, api_key
        #   - access:  api_key, api_port
        #   - innerspace: none; it is session-only and never receives the API token
        #   - drive: none; it is session-only, never receives the API token, and
        #     logs in on its first request (see below)
        # Connections are NOT established at construction time — we must call
        # initialize() eagerly here so callers don't hang on the first
        # authenticated request. The MCP servers do this at startup; the
        # API service mirrors that contract. If initialize() raises (auth
        # failure, network error, etc.) the exception propagates so callers
        # see a clear error instead of a hang.
        if product == "network":
            from unifi_core.auth import UniFiAuth
            from unifi_core.network.managers.connection_manager import (
                ConnectionManager as NetCM,
            )

            cm: Any = NetCM(
                host=host,
                username=creds.get("username") or "",
                password=creds.get("password") or "",
                port=port,
                site=site or "default",
                verify_ssl=controller.verify_tls,
                auth=UniFiAuth(api_key=creds.get(token) or None, **late),
                **console,
                **late,
            )
            # Negotiate the same independent auth routes as the MCP runtime.
            return await self._require_initialized(cm, product, vault_login=vault_login)
        if product == "protect":
            from unifi_core.protect.managers.connection_manager import (
                ProtectConnectionManager as ProtectCM,
            )

            cm = ProtectCM(
                host=host,
                username=creds["username"],
                password=creds["password"],
                port=port,
                verify_ssl=controller.verify_tls,
                api_key=creds.get(token),
                **console,
                **late,
            )
            return await self._require_initialized(cm, product, vault_login=vault_login)
        if product == "access":
            from unifi_core.access.managers.connection_manager import (
                AccessConnectionManager as AccessCM,
            )

            cm = AccessCM(
                host=host,
                username=creds["username"],
                password=creds["password"],
                port=port,
                verify_ssl=controller.verify_tls,
                api_key=creds.get(token),
                **console,
                **late,
            )
            return await self._require_initialized(cm, product, vault_login=vault_login)
        if product == "innerspace":
            from unifi_core.innerspace.managers.connection_manager import InnerSpaceConnectionManager

            # Session only: a stored API token belongs to the other products and
            # is never passed here. No tls_env_prefix: the API reads no
            # INNERSPACE settings, so the manager neither warns nor hints at them.
            try:
                cm = InnerSpaceConnectionManager(
                    host=host,
                    username=creds.get("username") or "",
                    password=creds.get("password") or "",
                    port=port,
                    verify_ssl=controller.verify_tls,
                    **console,
                    **late,
                )
            except ValueError:
                # The manager's text is fixed; it never carries the address.
                raise ControllerInitializationFailed(
                    "Failed to initialize innerspace controller connection: the controller address is not a valid "
                    "console host and port"
                ) from None
            return await self._require_initialized(cm, product, vault_login=vault_login, keep_on_failure=keep_failed)
        if product == "drive":
            from unifi_core.drive.managers.connection_manager import DriveConnectionManager

            # Session only: a stored API token belongs to the other products and
            # is never passed here. No tls_env_prefix: the API reads no DRIVE
            # settings. The Drive client has no initialize(): it logs in on its
            # first request and pauses logins on its own escalating cool-down
            # after a rejection, so a cached manager is never re-created to log
            # in again. The probe proves the login with one read instead, and heals
            # a cached client whose login is paused (reconnect_blocked) once it does.
            username = creds.get("username") or ""
            password = creds.get("password") or ""
            if not (username and (password or creds.get("password_ref"))):
                # Never core's unconfigured text, which names the MCP server's settings.
                raise ControllerInitializationFailed(DRIVE_NO_LOGIN)
            return DriveConnectionManager(
                host=host,
                username=username,
                password=password,
                port=port,
                verify_ssl=controller.verify_tls,
                **console,
                **late,
            )
        raise UnknownProduct(f"unknown product '{product}'")

    def _builders_for(self, product: str) -> dict[str, Callable[..., Any]]:
        """Lazy-load (and cache) the per-product domain manager builder map."""
        cached = self._builder_cache.get(product)
        if cached is not None:
            return cached
        builder_factory = _PRODUCT_BUILDERS.get(product)
        if builder_factory is None:
            raise UnknownProduct(f"unknown product '{product}'")
        builders = builder_factory()
        self._builder_cache[product] = builders
        return builders

    async def get_domain_manager(
        self,
        session: AsyncSession,
        controller_id: str,
        product: str,
        attr_name: str,
        *,
        site: str | None = None,
    ) -> Any:
        """Resolve a per-controller domain manager by its runtime attribute name.

        ``attr_name`` matches the singleton attribute used by the MCP runtime
        modules (e.g. ``client_manager`` from ``unifi_network_mcp.runtime``).

        Network managers are cached on
        (controller_id, product, attr_name, site). Other products use a null
        site scope. Does NOT take the per-controller lock here —
        get_connection_manager already serializes the slow path
        (initialize()), and the rest of this function is a synchronous builder
        call. Recheck the domain cache after awaiting the connection so concurrent
        first-use callers share one manager and one listener startup task.

        Acquiring the lock here would deadlock — it's non-reentrant and
        get_connection_manager acquires the same lock.
        """
        await self._take_read_slot(controller_id, product)
        site_scope = self._site_scope(product, site)
        key = (controller_id, product, attr_name, site_scope)
        await self._drop_if_unchecked(session, controller_id)
        await self._read_login(controller_id, product)
        cached = self._domain_cache.get(key)
        if cached is not None:
            return cached
        builders = self._builders_for(product)
        builder = builders.get(attr_name)
        if builder is None:
            raise UnknownManager(f"product '{product}' has no domain manager named '{attr_name}'")
        cm = await self.get_connection_manager(
            session,
            controller_id,
            product,
            site=site_scope,
        )
        # Another waiter may have populated the domain cache while connection
        # initialization yielded. Reuse it before creating a background owner.
        cached = self._domain_cache.get(key)
        if cached is not None:
            return cached
        if product == "network" and attr_name == "firewall_manager":
            # Legacy firewall route methods delegate to the guarded manager. Reuse
            # the factory-cached instance so its network dependency and cache policy
            # match all other route entry points for this controller/site.
            traffic_route_manager = await self.get_domain_manager(
                session,
                controller_id,
                product,
                "traffic_route_manager",
                site=site_scope,
            )
            # Awaiting the dependency yielded, so another caller may now own this
            # manager. Preserve the single-instance factory contract.
            cached = self._domain_cache.get(key)
            if cached is not None:
                return cached
            instance = builder(cm, traffic_route_manager=traffic_route_manager)
        elif product == "network" and attr_name == "traffic_route_manager":
            network_manager = await self.get_domain_manager(
                session,
                controller_id,
                product,
                "network_manager",
                site=site_scope,
            )
            cached = self._domain_cache.get(key)
            if cached is not None:
                return cached
            instance = builder(cm, network_manager=network_manager)
        else:
            instance = builder(cm)
        self._domain_cache[key] = instance
        if attr_name == "event_manager" and callable(getattr(instance, "start_listening", None)):
            # Uncharged: a listener started while a bounded read runs must never draw on its budget.
            self._listener_tasks[id(instance)] = create_uncharged_task(
                self._start_listener(instance), name="api-event-listener"
            )
        return instance

    async def get_event_reader(
        self,
        session: AsyncSession,
        controller_id: str,
        product: str,
        *,
        site: str | None = None,
    ) -> Any:
        """An event manager for one bounded, one-shot read, never starting a listener.

        Reuses the cached event manager when a route already built one (its
        listener is already owned by the factory). Otherwise builds an uncached
        instance on the cached connection: bounded evidence collection must not
        leave a background websocket listener behind.
        """
        # A cached reader still reads the controller: take the slot first.
        await self._take_read_slot(controller_id, product)
        site_scope = self._site_scope(product, site)
        key = (controller_id, product, "event_manager", site_scope)
        cached = self._domain_cache.get(key)
        if cached is not None:
            return cached
        builder = self._builders_for(product).get("event_manager")
        if builder is None:
            raise UnknownManager(f"product '{product}' has no domain manager named 'event_manager'")
        cm = await self.get_connection_manager(session, controller_id, product, site=site_scope)
        # A route may have built the cached manager while the connection initialized.
        return self._domain_cache.get(key) or builder(cm)

    async def probe_controller(self, controller_id: str) -> dict:
        """Live connectivity probe across all products the controller advertises.

        Constructs an isolated ConnectionManager for each product (including
        initialize() and the network round-trip), then closes it without touching
        cached production request sessions. Per-product latency + success/failure.

        Returns:
            {
              "ok": <bool — all products succeeded>,
              "products": {<product>: {"ok": bool, "latency_ms": int, "error": <str|None>}, ...},
              "latency_ms": <int — sum of per-product latencies>,
              "error_kind": <"not_found" | None>,
              "last_probed_at": <iso8601 utc str>,
            }

        If the controller does not exist, returns:
            {"ok": False, "error_kind": "not_found", "products": {},
             "latency_ms": 0, "last_probed_at": iso8601}

        This method does NOT cache the constructed connection and leaves
        healthy cached sessions untouched — a health probe must not interrupt
        in-flight production requests. The one exception: cached connections
        whose auth circuit latched are dropped after their product probes ok,
        so production traffic recovers as soon as credentials work again.
        """
        async with self._sm() as session:
            controller = await session.get(Controller, controller_id)
            if controller is None:
                return {
                    "ok": False,
                    "error_kind": "not_found",
                    "products": {},
                    "latency_ms": 0,
                    "last_probed_at": datetime.now(timezone.utc).isoformat(),
                }
            products = [p for p in controller.product_kinds.split(",") if p]

        # A probe is somebody asking to try now, so it does not wait out an earlier failed read.
        probe_logins: _VaultLogins = {}

        # Probes construct isolated managers and must not disrupt cached
        # production request sessions.
        per_product: dict[str, dict] = {}
        total_latency = 0
        all_ok = True
        for product in products:
            start = time.perf_counter()
            cm = None
            try:
                async with self._sm() as session:
                    cm = await self._construct_connection_manager(
                        session, controller_id, product, vault_logins=probe_logins
                    )
                await self._prove_login(cm, product)
                latency = int((time.perf_counter() - start) * 1000)
                per_product[product] = {"ok": True, "latency_ms": latency, "error": None}
                total_latency += latency
            except Exception as exc:
                latency = int((time.perf_counter() - start) * 1000)
                per_product[product] = {"ok": False, "latency_ms": latency, "error": str(exc)}
                total_latency += latency
                all_ok = False
            finally:
                if cm is not None:
                    try:
                        await self._close_connection_manager(cm)
                    except Exception as exc:
                        logger.warning("Failed to close %s probe connection: %s", product, exc)
                        previous = per_product.get(product, {})
                        per_product[product] = {
                            "ok": False,
                            "latency_ms": previous.get("latency_ms", 0),
                            "error": f"Probe cleanup failed: {exc}",
                        }
                        all_ok = False

        if self._probe_read_a_better_login(controller_id, probe_logins):
            # Every cached connection of this controller waits for the one it cannot use.
            await self.invalidate_controller(controller_id)
        else:
            await self._heal_blocked_connections(controller_id, per_product)

        return {
            "ok": all_ok,
            "products": per_product,
            "latency_ms": total_latency,
            "error_kind": None,
            "last_probed_at": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def _prove_login(cm: Any, product: str) -> None:
        """Log a lazily connecting client in for the probe.

        Drive connects on its first request, so constructing it proves nothing.
        One read of the console's system endpoint logs in, through the probe's
        own client, without reading anything from the Drive application.
        """
        if product == "drive":
            from unifi_core.drive.managers.system_manager import DriveSystemManager

            await DriveSystemManager(cm).get_system_info()

    def _probe_read_a_better_login(self, controller_id: str, probe_logins: _VaultLogins) -> bool:
        """Whether the cached connections wait to read a login that the probe has read."""
        _, cached = self._vault_logins.get(controller_id, (b"", None))
        _, probed = probe_logins.get(controller_id, (b"", None))
        if cached is None or probed is None or not probed.values:
            return False
        refused = any(
            key[0] == controller_id and getattr(cm, "reconnect_blocked", False)
            for key, cm in self._connection_cache.items()
        )
        return cached.failed or (refused and cached.values != probed.values)

    async def _heal_blocked_connections(self, controller_id: str, per_product: dict[str, dict]) -> None:
        """Drop cached connections whose auth circuit latched once a probe proves auth works.

        A successful isolated probe means credentials and reachability are good
        again; keeping a cached connection that latched its reconnect block
        would leave production requests failing until the block's cool-down
        expires. Healthy cached connections are left untouched.
        """
        async with self._locks[controller_id]:
            healable = [
                key
                for key, cached in self._connection_cache.items()
                if key[0] == controller_id
                and getattr(cached, "reconnect_blocked", False)
                and per_product.get(key[1], {}).get("ok")
            ]
            if not healable:
                return
            # A controller id covers every product and site on one console, so
            # sweeping by it alone would stop a healthy Protect listener to heal a
            # blocked Network one. Sweep synchronously with the pops, same
            # invariant as invalidate_controller.
            healed = set(healable)
            dropped = [
                self._domain_cache.pop(k)
                for k in [k for k in self._domain_cache if self._connection_key_for(k) in healed]
            ]
            removed = [self._connection_cache.pop(k) for k in healable]
            try:
                await self._stop_domain_managers(dropped)
            finally:
                await self._close_connection_managers(removed, "auth-blocked")
            logger.info(
                "Probe succeeded; dropping %d auth-blocked cached connection(s) for controller %s",
                len(removed),
                controller_id,
            )

    async def _drop_if_unchecked(self, session: AsyncSession, controller_id: str) -> None:
        """Rebuild an unchecked controller's managers once more than one controller exists."""
        if controller_id in self._unchecked and await controller_count(session) > 1:
            await self.invalidate_controller(controller_id)

    async def invalidate_controller(self, controller_id: str) -> None:
        """Drop all cached managers for a controller and dispose their sessions."""
        async with self._locks[controller_id]:
            self._unchecked.discard(controller_id)
            self._vault_logins.pop(controller_id, None)
            # Sweep both caches synchronously (no awaits between the sweeps) so
            # the lock-free read paths can never observe a half-invalidated
            # state: a domain-cache miss followed by a connection-cache hit on
            # an entry still awaiting close would rebuild a domain manager
            # around a disposed session and its pre-rotation credentials.
            dropped = [self._domain_cache.pop(k) for k in [k for k in self._domain_cache if k[0] == controller_id]]
            removed = [
                self._connection_cache.pop(k) for k in [k for k in self._connection_cache if k[0] == controller_id]
            ]
            try:
                await self._stop_domain_managers(dropped)
            finally:
                await self._close_connection_managers(removed, "invalidated controller")
