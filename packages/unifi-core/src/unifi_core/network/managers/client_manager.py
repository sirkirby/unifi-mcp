import asyncio
import ipaddress
import logging
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, List, Optional

from aiohttp import ClientError
from aiounifi.errors import RequestError, ResponseError
from aiounifi.models.api import ApiRequest, ApiRequestV2
from aiounifi.models.client import Client

from unifi_core.exceptions import (
    UniFiAuthError,
    UniFiMalformedResponseError,
    UniFiNotFoundError,
    UniFiOperationError,
    UniFiValidationError,
)
from unifi_core.mac import canonical_mac, looks_like_mac, mac_equal, normalize_mac
from unifi_core.network.managers.connection_manager import (
    REST_USER_ROW_CAP,
    ConnectionManager,
    controller_error_code,
    response_status,
)
from unifi_core.network.models._actions import CLIENT_NOTE_MAX_LENGTH
from unifi_core.network.operator_path import connection_source_address, parse_address
from unifi_core.operation_gate import WriteRequestTimeout
from unifi_core.request_paths import object_id
from unifi_core.write_verification import settle_readback, verify_write

logger = logging.getLogger("unifi-network-mcp")

CACHE_PREFIX_CLIENTS = "clients"

# V2 active-client list as the Network UI requests it to include Thread end devices.
MATTER_THREAD_ACTIVE_CLIENTS_PATH = "/clients/active?includeMatterThreadClients=true"
MATTER_THREAD_CLIENT_TYPE = "MATTER_THREAD"

# The only ``purpose`` the controller accepts for a virtual network override
# (``api.err.NetworkAssignedAsVlanOverrideIsNotCorporate``).
OVERRIDE_NETWORK_PURPOSE = "corporate"


def _matter_thread_session_required(env_prefix: str | None) -> str:
    """Fixed text naming where the session credentials go.

    The ``UNIFI_*`` variables are named only for a caller that reads them (an
    MCP server passes its prefix); the API server keeps credentials on the
    controller record instead.
    """
    if isinstance(env_prefix, str) and env_prefix:
        where = f"Configure UNIFI_{env_prefix}_USERNAME and UNIFI_{env_prefix}_PASSWORD."
    else:
        where = "Add a username and password to this controller's configuration."
    return f"Matter/Thread client inventory requires Network session authentication. {where}"


UNKNOWN_USER_CODE = "api.err.UnknownUser"


class FixedApValidationError(ValueError):
    """Value-free validation failure safe to surface to fixed-AP callers."""


class FixedApAuthError(UniFiAuthError):
    """Fixed guidance for the session-only fixed-AP mutation."""


class FixedApNotFoundError(UniFiOperationError):
    """Identifier-free category for an unavailable fixed-AP target."""


class FixedApOperationError(UniFiOperationError):
    """Identifier-free fixed-AP operation or readback failure."""


class ClientManager:
    """Manages client-related operations on the Unifi Controller."""

    def __init__(
        self,
        connection_manager: ConnectionManager,
        *,
        readback_sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ):
        """Initialize the Client Manager.

        Args:
            connection_manager: The shared ConnectionManager instance.
            readback_sleep: How to wait between read-backs while a write
                settles; tests pass a fake so they never sleep.
        """
        self._connection = connection_manager
        self._readback_sleep = readback_sleep

    async def get_clients(self, include_offline: bool = False) -> List[Client | dict[str, Any]]:
        """Get clients for the current site.

        The default preserves the online-only ``/stat/sta`` contract.  Set
        ``include_offline`` to select the authoritative all/historical client
        path used by public list views without duplicating that branch in each
        application surface.
        """
        if include_offline:
            all_clients = await self.get_all_clients()
            # /rest/user records carry no live state (is_online, uptime, essid,
            # signal), so a client that is connected right now would otherwise be
            # reported offline. Overlay the live /stat/sta record where one exists.
            try:
                online_clients = await self.get_clients()
            except Exception as overlay_e:
                logger.debug("Live client overlay skipped: %s", type(overlay_e).__name__)
                return all_clients
            return self._overlay_live_records(all_clients, online_clients)
        if getattr(self._connection, "has_api_key", False) is True:
            await self._connection.initialize()
            if self._connection.integration_inventory_only:
                return await self._connection.public_inventory("clients")
        if not await self._connection.ensure_connected() or not self._connection.controller:
            raise ConnectionError("Not connected to controller")
        cache_key = f"{CACHE_PREFIX_CLIENTS}_online_{self._connection.site}"
        cached_data: Optional[List[Client | dict[str, Any]]] = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            if await self._connection.refresh_handler("clients") is False:
                raise UniFiMalformedResponseError("Unexpected response shape from /stat/sta")
            clients: List[Client | dict[str, Any]] = list(self._connection.controller.clients.values())
            # Fallback rationale:
            # - Some controller models/versions may not populate the collection
            #   via controller.clients.update().
            # - UniFi API semantics: active/online clients are served from
            #   /stat/sta, while historical/all clients are under /rest/user.
            #   Therefore for "online" we fallback to GET /stat/sta.
            if not clients:
                try:
                    raw_clients = await self._connection.request(ApiRequest(method="get", path="/stat/sta"))
                    if isinstance(raw_clients, list) and raw_clients:
                        # Cache raw dicts; tool layer handles dict or Client
                        self._connection._update_cache(cache_key, raw_clients)
                        return raw_clients
                except Exception as fallback_e:
                    logger.debug("Raw clients fallback failed: %s", type(fallback_e).__name__)
            self._connection._update_cache(cache_key, clients)
            return clients
        except Exception as e:
            logger.error("Error getting online clients: %s", type(e).__name__)
            raise

    async def get_all_clients(self) -> List[Client | dict[str, Any]]:
        """Get list of all clients (including offline/historical) for the current site."""
        if getattr(self._connection, "has_api_key", False) is True:
            await self._connection.initialize()
            if self._connection.integration_inventory_only:
                from unifi_core.exceptions import UniFiAuthError

                raise UniFiAuthError(
                    "Historical/offline clients require Network session authentication on this controller. "
                    "Use include_offline=false for public connected-client inventory."
                )
        if not await self._connection.ensure_connected() or not self._connection.controller:
            raise ConnectionError("Not connected to controller")
        cache_key = f"{CACHE_PREFIX_CLIENTS}_all_{self._connection.site}"
        cached_data: Optional[List[Client | dict[str, Any]]] = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            if await self._connection.refresh_handler("clients_all") is False:
                raise UniFiMalformedResponseError("Unexpected response shape from /rest/user")
            all_clients: List[Client | dict[str, Any]] = list(self._connection.controller.clients_all.values())
            # Fallback rationale:
            # - When the clients_all collection is empty, query the canonical
            #   UniFi endpoint for all/historical client records.
            # - UniFi API semantics: GET /rest/user returns all known clients
            #   (legacy naming "user" == client record), not only currently
            #   connected. This complements GET /stat/sta used for online-only.
            if not all_clients:
                try:
                    raw_all = await self._connection.request(ApiRequest(method="get", path="/rest/user"))
                    if isinstance(raw_all, list) and raw_all:
                        self._connection._update_cache(cache_key, raw_all)
                        return raw_all
                except Exception as fallback_e:
                    logger.debug("Raw all-clients fallback failed: %s", type(fallback_e).__name__)
            self._connection._update_cache(cache_key, all_clients)
            return all_clients
        except Exception as e:
            logger.error("Error getting all clients: %s", type(e).__name__)
            raise

    @classmethod
    def _overlay_live_records(cls, all_clients: List[Any], online_clients: List[Any]) -> List[Any]:
        """Merge live /stat/sta fields over the matching /rest/user records.

        Records without a live counterpart are returned unchanged. Live records
        missing from the historical list are appended so no connected client is
        dropped from the combined view.
        """
        live_by_mac: dict[str, dict] = {}
        for client in online_clients:
            mac = normalize_mac(cls._mac_of(client))
            raw = cls._raw_of(client)
            if mac and raw:
                live_by_mac[mac] = raw
        if not live_by_mac:
            return all_clients
        merged: List[Any] = []
        for client in all_clients:
            live = live_by_mac.pop(normalize_mac(cls._mac_of(client)) or "", None)
            merged.append({**cls._raw_of(client), **live} if live is not None else client)
        merged.extend(live_by_mac.values())
        return merged

    @classmethod
    def _ip_of(cls, c: Any) -> Optional[str]:
        """Current IP of a client record, falling back to its last known IP.

        /stat/sta reports ``ip``; /rest/user (offline/historical) reports only
        ``last_ip``.
        """
        raw = cls._raw_of(c)
        if raw:
            return raw.get("ip") or raw.get("last_ip")
        ip = getattr(c, "ip", None)
        return ip if isinstance(ip, str) else None

    @staticmethod
    def _mac_of(c: Any) -> Optional[str]:
        if isinstance(c, dict):
            return c.get("mac")
        raw = getattr(c, "raw", None)
        if isinstance(raw, dict):
            return raw.get("mac")
        return getattr(c, "mac", None)

    @staticmethod
    def _raw_of(c: Any) -> dict:
        if c is None:
            return {}
        if isinstance(c, dict):
            return c
        raw = getattr(c, "raw", None)
        return raw if isinstance(raw, dict) else {}

    async def get_client_details(self, client_mac: str, *, existence_only: bool = False) -> Any:
        """Get detailed information for a specific client by MAC address.

        Returns a merged view combining /stat/sta (live data: fresh
        timestamps, uptime, signal, traffic) with /rest/user (stable
        user-table fields: _id, noted, fixed_ip, alias). For currently-
        connected clients, the result has the best of both endpoints; for
        offline clients (not in /stat/sta) it falls back to just /rest/user.

        Each endpoint is queried independently so a transient failure on
        one does not block the lookup. Whenever the /rest/user scan misses a
        MAC-shaped identifier, the authoritative per-MAC GET /stat/user/<mac>
        is consulted (see ``REST_USER_ROW_CAP``). With ``existence_only`` a
        live /stat/sta record is proof enough and the per-MAC request is
        skipped; callers that need ``_id`` leave it off.

        Returns:
            An object with stable ``.mac`` and ``.raw`` attributes so
            callers (rename_client, set_client_ip_settings, etc.) can
            uniformly access the raw payload regardless of which endpoint
            it came from.

        Raises:
            UniFiNotFoundError: The controller reports the MAC unknown, or
                nothing found it.
            UniFiOperationError: The lists missed and the per-MAC lookup
                failed for another reason, so existence is undetermined.
            Original underlying exception: Both list endpoints failed
                (e.g., controller offline), re-raised so callers see the
                real cause instead of a misleading not-found.
        """
        client_mac = normalize_mac(client_mac) or client_mac
        active_record: Optional[Any] = None
        active_error: Optional[Exception] = None
        try:
            active = await self.get_clients()
            for c in active:
                if mac_equal(self._mac_of(c), client_mac):
                    active_record = c
                    break
        except Exception as e:
            active_error = e
            logger.debug("/stat/sta fetch failed during get_client_details: %s", type(e).__name__)

        user_record: Optional[Any] = None
        user_error: Optional[Exception] = None
        try:
            all_clients = await self.get_all_clients()
            for c in all_clients:
                if mac_equal(self._mac_of(c), client_mac):
                    user_record = c
                    break
        except Exception as e:
            user_error = e
            logger.debug("/rest/user fetch failed during get_client_details: %s", type(e).__name__)

        lookup_error: Optional[Exception] = None
        path_mac = canonical_mac(client_mac)
        # A live record already proves existence; only callers that need the
        # user-table fields (``_id``) pay for the per-MAC request then.
        live_is_enough = existence_only and active_record is not None
        if user_record is None and path_mac is not None and not live_is_enough:
            try:
                user_record = await self._get_user_by_mac(path_mac)
            except Exception as e:
                if response_status(e) == 404:
                    # aiounifi raises ResponseError for HTTP 404 and 429 alike;
                    # only the reported status decides (never the URL or body
                    # text). A 404 means the controller does not serve
                    # /stat/user, which is no answer, so the lists' verdict
                    # stands.
                    logger.debug("/stat/user is not served by this controller: %s", type(e).__name__)
                else:
                    lookup_error = e
                    logger.debug("/stat/user lookup failed during get_client_details: %s", type(e).__name__)

        if active_record is None and user_record is None:
            if lookup_error is not None and controller_error_code(lookup_error) == UNKNOWN_USER_CODE:
                # The per-MAC endpoint is authoritative: the controller has no
                # record for this MAC, whatever the list scans did.
                raise UniFiNotFoundError("client", client_mac)
            if active_error is not None and user_error is not None:
                # Both list endpoints failed — surface the underlying
                # connectivity/outage error rather than misreporting it as a
                # not-found.
                raise active_error
            if lookup_error is not None:
                raise UniFiOperationError(
                    f"client '{client_mac}' could not be resolved through the online (/stat/sta) or "
                    f"user (/rest/user, capped at {REST_USER_ROW_CAP} rows) lists, and the per-MAC "
                    f"lookup (/stat/user) failed with {type(lookup_error).__name__}; "
                    "existence could not be determined"
                ) from lookup_error
            raise UniFiNotFoundError("client", client_mac)

        active_raw = self._raw_of(active_record)
        user_raw = self._raw_of(user_record)

        if active_raw and user_raw:
            # /stat/sta wins for overlapping keys (live data trumps stale snapshot);
            # /rest/user supplies stable user-table fields (_id, noted, fixed_ip,
            # local_dns_record, usergroup_id) that /stat/sta sometimes omits.
            merged_raw = {**user_raw, **active_raw}
            return SimpleNamespace(mac=client_mac, raw=merged_raw)

        # Single-source: normalize to the same `.mac`/`.raw` contract so all
        # callers can rely on attribute access without runtime type checks.
        single = active_record if active_record is not None else user_record
        single_raw = active_raw or user_raw
        if isinstance(single, dict):
            return SimpleNamespace(mac=single.get("mac"), raw=single)
        if not hasattr(single, "raw") or not isinstance(getattr(single, "raw", None), dict):
            return SimpleNamespace(mac=self._mac_of(single), raw=single_raw)
        return single

    async def get_client_by_identifier(self, identifier: str, *, existence_only: bool = False) -> Any:
        """Get a client by MAC address or by the ``_id`` the client list reports.

        A MAC-shaped identifier takes :meth:`get_client_details` unchanged.
        Anything else is matched exactly against the ``_id`` of the online
        (/stat/sta) and user-table (/rest/user) records, the two sources the
        client list draws its ``_id`` from, and the match is then looked up by
        its MAC, so both forms return the same merged record.

        Raises:
            UniFiNotFoundError: No client has this MAC or ``_id``; the error
                names the identifier as given.
            Original underlying exception: Both list endpoints failed, so
                whether the ``_id`` exists could not be determined.
        """
        if looks_like_mac(identifier):
            return await self.get_client_details(identifier, existence_only=existence_only)
        list_errors: List[Exception] = []
        for source in (self.get_clients, self.get_all_clients):
            try:
                records = await source()
            except Exception as e:
                list_errors.append(e)
                logger.debug("Client list fetch failed during identifier resolution: %s", type(e).__name__)
                continue
            for record in records:
                raw = self._raw_of(record)
                if raw.get("_id") == identifier and raw.get("mac"):
                    return await self.get_client_details(raw["mac"], existence_only=existence_only)
        if len(list_errors) == 2:
            raise list_errors[0]
        raise UniFiNotFoundError("client", identifier)

    async def _get_user_by_mac(self, path_mac: str) -> Optional[dict]:
        """Fetch one user-table record via GET /stat/user/<mac>, or ``None`` for an empty list.

        A reply that is not a list of records (a non-JSON page from a proxy or
        a restarting controller decodes to nothing) is a failed lookup, raised
        as :class:`UniFiOperationError` so it is never read as a not-found.
        Controller errors propagate as raised; the caller decides whether
        ``api.err.UnknownUser`` means not-found.
        """
        response = await self._connection.request(
            ApiRequest(method="get", path=f"/stat/user/{object_id(path_mac, 'client MAC')}")
        )
        if not isinstance(response, list) or (response and not isinstance(response[0], dict)):
            raise UniFiOperationError(f"/stat/user reply had unexpected shape {type(response).__name__}")
        if not response:
            logger.debug("/stat/user answered with no record")
            return None
        return response[0]

    async def check_block_client(self, client_mac: str) -> None:
        """Refuse blocking the client this server connects to the controller from.

        The client's address (``ip``, else ``last_ip``) is compared with the
        local address this host routes to the controller from
        (:func:`connection_source_address`). Behind NAT or a tunnel the two can
        differ, and then nothing is refused.

        Raises:
            UniFiNotFoundError: If the client does not exist.
            UniFiValidationError: The client is this server's own host.
        """
        client = await self.get_client_details(normalize_mac(client_mac) or client_mac, existence_only=True)
        raw = client if isinstance(client, dict) else getattr(client, "raw", None)
        raw = raw if isinstance(raw, dict) else {}
        address = parse_address(raw.get("ip") or raw.get("last_ip"))
        if address is not None and address == await connection_source_address(self._connection):
            raise UniFiValidationError(
                f"Refusing to block this client: its address {address} is the one this server uses to reach the "
                "controller, so blocking it would cut this server off."
            )

    async def block_client(self, client_mac: str) -> bool:
        """Block a client by MAC address.

        Refuses the client this server connects from (:meth:`check_block_client`).

        Raises:
            UniFiNotFoundError: If the client does not exist.
            UniFiValidationError: The client is this server's own host.
        """
        client_mac = normalize_mac(client_mac) or client_mac
        await self.check_block_client(client_mac)  # raises on miss
        try:
            # Construct ApiRequest
            api_request = ApiRequest(
                method="post",
                path="/cmd/stamgr",
                data={"mac": client_mac, "cmd": "block-sta"},
            )
            # Call the updated request method
            await self._connection.request(api_request)
            logger.info("Block command sent for client [redacted]")
            self._connection._invalidate_cache(f"{CACHE_PREFIX_CLIENTS}")  # Invalidate all client caches
            return True
        except Exception as e:
            logger.error("Error blocking client [redacted]: %s", type(e).__name__)
            raise

    async def unblock_client(self, client_mac: str) -> bool:
        """Unblock a client by MAC address.

        Raises:
            UniFiNotFoundError: If the client does not exist.
        """
        client_mac = normalize_mac(client_mac) or client_mac
        await self.get_client_details(client_mac, existence_only=True)  # raises on miss
        try:
            # Construct ApiRequest
            api_request = ApiRequest(
                method="post",
                path="/cmd/stamgr",
                data={"mac": client_mac, "cmd": "unblock-sta"},
            )
            # Call the updated request method
            await self._connection.request(api_request)
            logger.info("Unblock command sent for client [redacted]")
            self._connection._invalidate_cache(f"{CACHE_PREFIX_CLIENTS}")
            return True
        except Exception as e:
            logger.error("Error unblocking client [redacted]: %s", type(e).__name__)
            raise

    async def rename_client(self, client_mac: str, name: str) -> bool:
        """Set a client's display name. See :meth:`update_client`."""
        await self.update_client(client_mac, name=name)
        return True

    async def update_client(
        self,
        client_mac: str,
        name: Optional[str] = None,
        note: Optional[str] = None,
        create_if_missing: bool = False,
    ) -> dict[str, str]:
        """Set a client's display name, its note or both, creating its user record when it has none.

        ``None`` leaves a field as it is and an empty string clears it. Returns the
        values the given fields held, read from the controller just before the write.
        Another client can still edit the record between that read and verification.

        A MAC the controller does not know is refused, because it may be
        mistyped. ``create_if_missing`` creates its record instead, so a device
        can be prepared before it first connects. Another client editing the
        same controller can still create the record between the lookup and the
        POST.

        Raises:
            ValueError: Neither field is given, the note is too long, or a client
                to create has an invalid MAC or no name.
            UniFiNotFoundError: If the client does not exist and
                ``create_if_missing`` is off.
            UniFiOperationError: The record could not be read, so nothing was written, or
                it does not hold the change afterwards.
        """
        changes = {field: value for field, value in {"name": name, "note": note}.items() if value is not None}
        if not changes:
            raise ValueError("Give a name, a note or both.")
        if len(changes.get("note", "")) > CLIENT_NOTE_MAX_LENGTH:
            raise ValueError(f"A client's note can have at most {CLIENT_NOTE_MAX_LENGTH} characters.")
        client_mac = normalize_mac(client_mac) or client_mac
        try:
            try:
                await self.get_client_details(client_mac, existence_only=True)  # raises on miss
            except UniFiNotFoundError:
                if not create_if_missing:
                    raise
                path_mac = canonical_mac(client_mac)
                if path_mac is None:
                    raise ValueError("The client MAC address is not valid.") from None
                if not (name or "").strip():
                    raise ValueError("A name is required to create a client.") from None
                client_mac = path_mac
            record = await self._user_record(client_mac)
            previous = {field: (record or {}).get(field) or "" for field in changes}
            if record is None:
                # Without a record there is nothing to clear.
                changes = {field: value for field, value in changes.items() if value}
                if not changes:
                    return previous
                await self._create_user_record(client_mac, changes.get("name"))
                record = await self._confirm_user_record(client_mac, {k: v for k, v in changes.items() if k == "name"})
                if "note" not in changes:
                    return previous
            client_id = record.get("_id")
            if not client_id:
                raise UniFiOperationError("the client's saved record has no _id, so nothing was written")

            # Only the changed fields: the controller merges them into the record, and a full
            # record could undo a change made since it was read.
            try:
                await self._put_client_update(client_id, changes)
            except WriteRequestTimeout:
                # The operation gate has exhausted its budget, including for reads.
                raise
            except (OSError, ClientError, RequestError):
                # The controller may already have applied the change. Never replay it.
                self._connection._invalidate_cache(CACHE_PREFIX_CLIENTS)
                try:
                    await self._confirm_user_record(client_mac, changes)
                except WriteRequestTimeout:
                    raise
                except Exception:
                    raise UniFiOperationError(
                        "Client update outcome uncertain. Re-read the client before retrying."
                    ) from None
            else:
                self._connection._invalidate_cache(CACHE_PREFIX_CLIENTS)
                await self._confirm_user_record(client_mac, changes)
            logger.info("Client update verified for [redacted]")
            return previous
        except Exception as e:
            logger.error("Error updating client [redacted]: %s", type(e).__name__)
            raise

    async def _put_client_update(self, client_id: str, changes: dict[str, str]) -> None:
        """Use the legacy route only when the REST route or method is unsupported."""
        path_id = object_id(client_id, "client")
        try:
            await self._connection.request(ApiRequest(method="put", path=f"/rest/user/{path_id}", data=changes))
        except ResponseError as error:
            if response_status(error) not in {404, 405}:
                raise
            await self._connection.request(ApiRequest(method="put", path=f"/upd/user/{path_id}", data=changes))

    async def force_reconnect_client(self, client_mac: str) -> bool:
        """Force a client to reconnect (kick).

        Raises:
            UniFiNotFoundError: If the client does not exist.
        """
        client_mac = normalize_mac(client_mac) or client_mac
        await self.get_client_details(client_mac, existence_only=True)  # raises on miss
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/stamgr",
                data={"mac": client_mac, "cmd": "kick-sta"},
            )
            await self._connection.request(api_request)
            logger.info("Force reconnect (kick) command sent for client [redacted]")
            self._connection._invalidate_cache(f"{CACHE_PREFIX_CLIENTS}")
            return True
        except Exception as e:
            logger.error("Error forcing reconnect for client [redacted]: %s", type(e).__name__)
            raise

    async def forget_client(self, client_mac: str) -> bool:
        """Forget a known client: delete its user-table record.

        The controller answers ``forget-sta`` with ``rc: ok`` whether or not
        it removed anything, and a client that appears only in historical
        statistics has no user-table record to remove. So the record is
        looked up per MAC before and after the command, and success means it
        existed and is gone.

        Raises:
            UniFiNotFoundError: The controller has no known-client record for
                the MAC, so nothing was sent.
            UniFiOperationError: The controller still lists the client after
                accepting the command and a short settle wait.
        """
        client_mac = normalize_mac(client_mac) or client_mac
        path_mac = canonical_mac(client_mac)
        if path_mac is None or not await self._is_known_client(path_mac):
            raise UniFiNotFoundError(
                "client",
                client_mac,
                f"client '{client_mac}' has no known-client record, so there is nothing to forget. "
                "A client that appears only in historical statistics cannot be removed through this API.",
            )
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/stamgr",
                data={"macs": [client_mac], "cmd": "forget-sta"},
            )
            await self._connection.request(api_request)
            logger.info("Forget command sent for client [redacted]")
            self._connection._invalidate_cache(f"{CACHE_PREFIX_CLIENTS}")
        except Exception as e:
            logger.error("Error forgetting client [redacted]: %s", type(e).__name__)
            raise
        settled = await settle_readback(
            lambda: self._user_record(path_mac), lambda record: record is None, sleep=self._readback_sleep
        )
        if not settled.matched:
            logger.warning(
                "Forget read-back still listed the client after %d reads over %.1fs",
                settled.reads,
                settled.waited_seconds,
            )
            raise UniFiOperationError(
                f"the controller accepted the forget command but still lists client '{client_mac}' after "
                f"waiting {settled.waited_seconds:.1f}s; the forget may not have applied. "
                "Re-read the client before retrying."
            )
        return True

    async def _user_record(self, path_mac: str) -> Optional[dict]:
        """The controller's user-table record for the MAC, or ``None`` when it has none.

        Reads ``/stat/user/<mac>``; a controller that does not serve it (404) is
        read through the user table itself, uncached. Raises
        :class:`UniFiOperationError` when the answer cannot be established.
        """
        try:
            return await self._get_user_by_mac(path_mac)
        except Exception as e:
            if controller_error_code(e) == UNKNOWN_USER_CODE:
                return None
            if response_status(e) != 404:
                raise
        users = await self._connection.request(ApiRequest(method="get", path="/rest/user"))
        if not isinstance(users, list) or not all(isinstance(user, dict) for user in users):
            raise UniFiOperationError(
                f"/rest/user reply had unexpected shape {type(users).__name__}; "
                "whether the client is known could not be determined"
            )
        record = next((user for user in users if mac_equal(user.get("mac"), path_mac)), None)
        if record is None and len(users) >= REST_USER_ROW_CAP:
            # A full window can leave the record out although the controller keeps it.
            raise UniFiOperationError(
                f"/rest/user returned its {REST_USER_ROW_CAP}-row cap without this client; "
                "whether the client is known could not be determined"
            )
        return record

    async def _is_known_client(self, path_mac: str) -> bool:
        """Whether the controller has a user-table record for the MAC, read per MAC."""
        return await self._user_record(path_mac) is not None

    async def lacks_user_record(self, client_mac: str) -> bool:
        """Whether the controller lists the client but keeps no user record for it.

        A host with a static address that never asks for DHCP is like this. Its
        ``/stat/sta`` record still carries an ``_id``, which no ``/rest/user``
        record has, so a PUT to it is refused (``api.err.IdInvalid``). A lookup
        that gives no answer is ``False``: it does not prove the record missing.
        """
        path_mac = canonical_mac(client_mac)
        if path_mac is None:
            return False
        try:
            if any(mac_equal(self._mac_of(c), path_mac) for c in await self.get_all_clients()):
                return False
        except Exception as e:
            logger.debug("/rest/user fetch failed during the user record check: %s", type(e).__name__)
        try:
            return await self._user_record(path_mac) is None
        except Exception as e:
            logger.debug("User record check gave no answer: %s", type(e).__name__)
            return False

    async def _create_user_record(self, client_mac: str, name: Optional[str]) -> None:
        """Create a user record for a client that :meth:`lacks_user_record`.

        Other settings need a PUT afterwards: a new record that already holds
        the address the client is using is refused
        (``api.err.FixedIpAlreadyUsedByClient``).
        """
        body = {"mac": client_mac, "noted": True, **({"name": name} if name else {})}
        await self._connection.request(ApiRequest(method="post", path="/rest/user", data=body))
        logger.info("User record created for client [redacted]")
        self._connection._invalidate_cache(f"{CACHE_PREFIX_CLIENTS}")

    async def _confirm_user_record(self, client_mac: str, settings: dict[str, Any]) -> dict[str, Any]:
        """Return the client's saved record once it holds ``settings``.

        Raises:
            UniFiOperationError: It does not exist, or does not hold them,
                after a short settle wait.
        """

        def verify(record: dict[str, Any]):
            # Cleared fields and disabled settings can be omitted from the saved record.
            return verify_write(
                operation="update",
                requested=settings,
                after=record,
                absent_value_defaults={
                    "name": "",
                    "note": "",
                    "use_fixedip": False,
                    "fixed_ip": "",
                    "local_dns_record_enabled": False,
                    "local_dns_record": "",
                    "virtual_network_override_enabled": False,
                },
            )

        settled = await settle_readback(
            lambda: self._saved_user_record(client_mac),
            lambda record: record is not None and verify(record).success,
            sleep=self._readback_sleep,
        )
        record = settled.value
        if record is None:
            problem = "the controller does not list it"
        elif settled.matched:
            return record
        else:
            result = verify(record)
            problem = (
                f"it does not hold the requested {', '.join(sorted(result.dropped_fields + result.coerced_fields))}"
            )
        raise UniFiOperationError(
            f"the controller accepted the write to the saved record of client '{client_mac}', but after waiting "
            f"{settled.waited_seconds:.1f}s {problem}. Re-read the client before retrying."
        )

    async def _saved_user_record(self, client_mac: str) -> Optional[dict]:
        """The client's record as ``/rest/user`` saves it, or ``None``.

        ``/stat/user/<mac>`` overlays live fields on an online client: its
        ``network_id`` is the network the client is on now, not the one its
        reservation is saved on.
        """
        record = await self._user_record(client_mac)
        if record is None or not record.get("_id"):
            return None
        rows = await self._connection.request(
            ApiRequest(method="get", path=f"/rest/user/{object_id(record['_id'], 'client')}")
        )
        return rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None

    async def get_matter_thread_clients(self) -> List[dict[str, Any]]:
        """Get connected Matter-over-Thread clients for the current site.

        Thread end devices never appear in ``/stat/sta`` or ``/rest/user``. The
        Network UI (verified on Network 11.0) reads them from the V2 active-client
        list with ``includeMatterThreadClients=true``, where they carry
        ``type == "MATTER_THREAD"`` and no MAC address. Only those records are
        returned; the wired/Wi-Fi records in the same response stay with
        :meth:`get_clients`. Requires a Network session (V2 API); an API-key
        route is never used for this session-only endpoint.

        Errors carry fixed text and the exception class only, so controller
        response text (device names, addresses) never reaches the caller.
        """
        if not await self._connection.ensure_session_connected():
            raise UniFiAuthError(_matter_thread_session_required(getattr(self._connection, "tls_env_prefix", None)))
        cache_key = f"{CACHE_PREFIX_CLIENTS}_matter_thread_{self._connection.site}"
        cached_data: Optional[List[dict[str, Any]]] = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data
        try:
            response = await self._connection.request(
                ApiRequestV2(method="get", path=MATTER_THREAD_ACTIVE_CLIENTS_PATH)
            )
        except Exception as e:
            logger.error("Error getting Matter/Thread clients: %s", type(e).__name__)
            raise UniFiOperationError(
                f"Failed to list Matter/Thread clients ({type(e).__name__}). "
                "Verify controller availability and Network session permissions."
            ) from None
        if not isinstance(response, list):
            logger.warning("Matter/Thread client list returned an unexpected response shape")
            raise UniFiOperationError(
                "Failed to list Matter/Thread clients: the controller returned an unexpected response shape. "
                "Verify that this Network version supports Matter/Thread client inventory."
            )
        thread_clients = [
            record
            for record in response
            if isinstance(record, dict) and record.get("type") == MATTER_THREAD_CLIENT_TYPE
        ]
        self._connection._update_cache(cache_key, thread_clients)
        return thread_clients

    async def get_client_inventory(self, filter_type: str = "all", include_offline: bool = False) -> dict[str, Any]:
        """Client records for a public client list, by connection type.

        ``filter_type="thread"`` reads only the Matter/Thread end devices.
        Otherwise the wired/Wi-Fi records come from :meth:`get_clients`; for
        ``"all"`` the Thread end devices are also read, best effort, so the list
        can report how many there are without mixing MAC-less records into a
        MAC-keyed list. ``thread_clients`` is ``None`` when they were not read.
        """
        if filter_type == "thread":
            return {"clients": [], "thread_clients": await self.get_matter_thread_clients()}
        clients = await self.get_clients(include_offline=include_offline)
        thread_clients: Optional[List[dict[str, Any]]] = None
        if filter_type == "all" and not (
            getattr(self._connection, "has_api_key", False) is True
            and getattr(self._connection, "integration_inventory_only", False) is True
        ):
            try:
                thread_clients = await self.get_matter_thread_clients()
            except Exception as thread_e:
                logger.debug("Matter/Thread client count skipped: %s", type(thread_e).__name__)
        return {"clients": clients, "thread_clients": thread_clients}

    async def get_blocked_clients(self) -> List[Client | dict[str, Any]]:
        """Get a list of currently blocked clients."""
        all_clients = await self.get_all_clients()
        # The raw /rest/user fallback (also cached) returns dictionaries.
        return [c for c in all_clients if (c.get("blocked", False) if isinstance(c, dict) else c.blocked)]

    async def authorize_guest(
        self,
        client_mac: str,
        minutes: int,
        up_kbps: Optional[int] = None,
        down_kbps: Optional[int] = None,
        bytes_quota: Optional[int] = None,
    ) -> bool:
        """Authorize a guest client.

        Raises:
            UniFiNotFoundError: If the client does not exist.
        """
        client_mac = normalize_mac(client_mac) or client_mac
        await self.get_client_details(client_mac, existence_only=True)  # raises on miss
        try:
            payload = {"mac": client_mac, "cmd": "authorize-guest", "minutes": minutes}
            if up_kbps is not None:
                payload["up"] = up_kbps
            if down_kbps is not None:
                payload["down"] = down_kbps
            if bytes_quota is not None:
                payload["bytes"] = bytes_quota

            # Construct ApiRequest
            api_request = ApiRequest(method="post", path="/cmd/stamgr", data=payload)
            # Call the updated request method
            await self._connection.request(api_request)
            logger.info("Authorize command sent for guest [redacted] for %s minutes", minutes)
            self._connection._invalidate_cache(f"{CACHE_PREFIX_CLIENTS}")
            return True
        except Exception as e:
            logger.error("Error authorizing guest [redacted]: %s", type(e).__name__)
            raise

    async def unauthorize_guest(self, client_mac: str) -> bool:
        """Unauthorize (de-authorize) a guest client.

        Raises:
            UniFiNotFoundError: If the client does not exist.
        """
        client_mac = normalize_mac(client_mac) or client_mac
        await self.get_client_details(client_mac, existence_only=True)  # raises on miss
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/stamgr",
                data={"mac": client_mac, "cmd": "unauthorize-guest"},
            )
            await self._connection.request(api_request)
            logger.info("Unauthorize command sent for guest [redacted]")
            self._connection._invalidate_cache(f"{CACHE_PREFIX_CLIENTS}")
            return True
        except Exception as e:
            logger.error("Error unauthorizing guest [redacted]: %s", type(e).__name__)
            raise

    async def get_client_by_ip(self, ip_address: str) -> Optional[Client | dict[str, Any]]:
        """Get client information by IP address.

        Searches online clients first, then falls back to all clients
        (including offline/historical) to avoid stale IP matches.

        Args:
            ip_address: The IP address to search for.

        Returns:
            Client object if found, None otherwise.
        """
        import re

        if not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$", ip_address):
            return None

        # Search online clients first to avoid stale IP assignments
        online_clients = await self.get_clients()
        match = next((c for c in online_clients if self._ip_of(c) == ip_address), None)
        if match:
            return match

        # Fallback to all clients (including offline/historical). Historical
        # records report the address as ``last_ip``; when several once held it,
        # the most recently seen one is the least stale answer.
        all_clients = await self.get_all_clients()
        candidates = [c for c in all_clients if self._ip_of(c) == ip_address]
        if not candidates:
            return None

        def _last_seen(c: Any) -> float:
            value = self._raw_of(c).get("last_seen")
            return float(value) if isinstance(value, (int, float)) else 0.0

        return max(candidates, key=_last_seen)

    @staticmethod
    def _ip_settings_payload(
        use_fixedip: Optional[bool],
        fixed_ip: Optional[str],
        local_dns_record_enabled: Optional[bool],
        local_dns_record: Optional[str],
    ) -> dict:
        """The PUT body for an IP settings change, holding only the fields given."""
        payload: dict = {}
        if use_fixedip is not None:
            payload["use_fixedip"] = use_fixedip
            if use_fixedip and fixed_ip:
                payload["fixed_ip"] = fixed_ip
            elif not use_fixedip:
                payload["fixed_ip"] = ""
        elif fixed_ip is not None:
            # If only fixed_ip provided, assume enabling
            payload["use_fixedip"] = True
            payload["fixed_ip"] = fixed_ip

        if local_dns_record_enabled is not None:
            payload["local_dns_record_enabled"] = local_dns_record_enabled
            if local_dns_record_enabled and local_dns_record:
                payload["local_dns_record"] = local_dns_record
            elif not local_dns_record_enabled:
                payload["local_dns_record"] = ""
        elif local_dns_record is not None:
            # If only local_dns_record provided, assume enabling
            payload["local_dns_record_enabled"] = True
            payload["local_dns_record"] = local_dns_record
        return payload

    async def resolve_fixed_ip_network(self, fixed_ip: str, network_id: Optional[str] = None) -> dict[str, str]:
        """Return the configured network a fixed IP reservation belongs to.

        With *network_id*, that network must exist and its subnet must hold the
        address. Without it, exactly one configured network's subnet must hold
        it. A reservation outside its client's network is kept by the
        controller but never applied, and some controllers refuse one without
        a ``network_id`` (``api.err.InvalidNetworkId``).

        Returns:
            ``network_id``, ``name`` and ``subnet`` of the network.

        Raises:
            ValueError: An invalid address, an unknown network, or not exactly
                one network holding the address.
        """
        try:
            address = ipaddress.IPv4Address(str(fixed_ip).strip())
        except ValueError:
            raise ValueError("The fixed IP is not a valid IPv4 address.") from None
        response = await self._connection.request(ApiRequest(method="get", path="/rest/networkconf"))
        records = (
            response if isinstance(response, list) else response.get("data", []) if isinstance(response, dict) else []
        )
        networks = []
        for record in records:
            if not isinstance(record, dict) or not record.get("_id"):
                continue
            try:
                subnet = ipaddress.ip_interface(record["ip_subnet"]).network if record.get("ip_subnet") else None
            except ValueError:
                subnet = None
            networks.append((record, subnet))

        def described(record: dict, subnet: Any) -> dict[str, str]:
            return {"network_id": str(record["_id"]), "name": str(record.get("name") or ""), "subnet": str(subnet)}

        if network_id is not None:
            match = next(((r, s) for r, s in networks if r["_id"] == network_id), None)
            if match is None:
                raise ValueError(f"No network with id {network_id} exists.")
            record, subnet = match
            if subnet is None or address not in subnet:
                raise ValueError(f"The fixed IP is not in network {record.get('name') or network_id!r}'s subnet.")
            return described(record, subnet)
        holding = [(r, s) for r, s in networks if s is not None and address in s]
        if not holding:
            raise ValueError("No configured network contains the fixed IP; check the address or the network's subnet.")
        if len(holding) > 1:
            raise ValueError(f"The fixed IP is in {len(holding)} networks' subnets; pass network_id to choose one.")
        return described(*holding[0])

    async def resolve_client_network(self, network_id: str) -> dict[str, str]:
        """Return the configured network a virtual network override can use.

        Returns:
            ``network_id`` and ``name`` of the network.

        Raises:
            ValueError: An unknown network, or one that is not corporate
                (guest, WAN, VPN).
            UniFiOperationError: The network list could not be read.
        """
        records = await self._connection.request(ApiRequest(method="get", path="/rest/networkconf"))
        if not isinstance(records, list):
            raise UniFiOperationError(
                f"/rest/networkconf reply had unexpected shape {type(records).__name__}; "
                "whether the network exists could not be determined"
            )
        record = next((r for r in records if isinstance(r, dict) and r.get("_id") == network_id), None)
        if record is None:
            raise ValueError(f"No network with id {network_id} exists.")
        if record.get("purpose") != OVERRIDE_NETWORK_PURPOSE:
            raise ValueError(
                f"Network {record.get('name') or network_id!r} is not a corporate network; "
                "the controller accepts no guest, WAN or VPN network as an override."
            )
        return {"network_id": network_id, "name": str(record.get("name") or "")}

    async def _network_override_payload(self, enabled: Optional[bool], network_id: Optional[str]) -> dict[str, Any]:
        """The PUT body for a virtual network override change, holding only the fields given."""
        if enabled is None and network_id is None:
            return {}
        if enabled is False:
            return {"virtual_network_override_enabled": False}
        # If only the network is provided, assume enabling
        if not network_id:
            raise ValueError("A network id is required to enable the virtual network override.")
        network = await self.resolve_client_network(network_id)
        return {"virtual_network_override_enabled": True, "virtual_network_override_id": network["network_id"]}

    async def set_client_ip_settings(
        self,
        client_mac: str,
        use_fixedip: Optional[bool] = None,
        fixed_ip: Optional[str] = None,
        local_dns_record_enabled: Optional[bool] = None,
        local_dns_record: Optional[str] = None,
        network_id: Optional[str] = None,
        virtual_network_override_enabled: Optional[bool] = None,
        virtual_network_override_id: Optional[str] = None,
    ) -> bool:
        """Set fixed IP, local DNS record and/or virtual network override for a client.

        Uses the UniFi REST API endpoint PUT /rest/user/{client_id}, after a
        POST /rest/user for a client without a user record. Local DNS records require UniFi Network 7.2+.
        Verify the saved fields after writing. Another client may edit them between requests.

        A new fixed IP is sent with the ``network_id`` of the network that
        holds it (see :meth:`resolve_fixed_ip_network`). Releasing a fixed IP
        while the client's local DNS record is on is refused unless the same
        call turns the record off, because the controller rejects that release
        (``api.err.LocalDnsRecordRequiresFixedIp``).

        The virtual network override is read back from its own two fields: the
        client's ``network`` and ``network_id`` describe its connection, not the
        setting. A Wi-Fi client changes network when it reconnects. For a wired
        client the controller saves the override, but the client stays in the
        network of its switch port. The controller also rejects an override
        while the client has a fixed IP outside that network
        (``api.err.InvalidFixedIP``).

        Args:
            client_mac: MAC address of the client to update.
            use_fixedip: Enable (True) or disable (False) fixed IP.
            fixed_ip: The fixed IP address to assign (required if use_fixedip=True).
            local_dns_record_enabled: Enable (True) or disable (False) local DNS.
            local_dns_record: The DNS hostname to assign (e.g., "mydevice.local").
            network_id: Network the fixed IP belongs to. When setting a fixed
                IP and enabling an override together, both network IDs must
                agree. If omitted, use the override set in this call or
                resolve the network from the address.
            virtual_network_override_enabled: Enable (True) or disable (False)
                the virtual network override.
            virtual_network_override_id: Network to place the client in
                (required if virtual_network_override_enabled=True).

        Returns:
            True if the update was successful, False otherwise.

        Raises:
            ValueError: The fixed IP has no single network, the release
                would leave a local DNS record without a fixed IP, a client
                with no user record would get a fixed IP flag or a local DNS
                record without a fixed IP address, or the override network is
                missing, unknown, not a corporate one, or does not hold the
                client's fixed IP.
            UniFiOperationError: The saved record does not hold the settings.
        """
        client_mac = normalize_mac(client_mac) or client_mac
        try:
            # The live station's _id can differ from the saved user record's _id.
            client = await self.get_client_details(client_mac, existence_only=True)
            override = await self._network_override_payload(
                virtual_network_override_enabled, virtual_network_override_id
            )
            payload = {
                **self._ip_settings_payload(use_fixedip, fixed_ip, local_dns_record_enabled, local_dns_record),
                **override,
            }
            if not payload:
                logger.warning("No IP settings provided for [redacted]")
                return False
            if payload.get("use_fixedip") is True and payload.get("fixed_ip"):
                override_id = override.get("virtual_network_override_id")
                if network_id is not None and override_id is not None and network_id != override_id:
                    raise ValueError("The fixed IP network must match the virtual network override.")
                network = await self.resolve_fixed_ip_network(
                    payload["fixed_ip"], network_id if network_id is not None else override_id
                )
                payload["network_id"] = network["network_id"]
            record = await self._user_record(client_mac)
            if override.get("virtual_network_override_enabled") and "use_fixedip" not in payload:
                saved = record or {}
                if saved.get("use_fixedip") and saved.get("fixed_ip"):
                    await self.resolve_fixed_ip_network(saved["fixed_ip"], override["virtual_network_override_id"])
            if payload.get("use_fixedip") is False:
                # The controller rejects a release that leaves a local DNS record on
                # (api.err.LocalDnsRecordRequiresFixedIp): check the state this change
                # produces, including the stored DNS flag when the caller leaves it alone.
                dns_enabled = payload.get("local_dns_record_enabled")
                if dns_enabled is None:
                    dns_enabled = bool((record or {}).get("local_dns_record_enabled"))
                if dns_enabled:
                    raise ValueError(
                        "Releasing the fixed IP would leave a local DNS record enabled, which the controller "
                        "refuses. Pass local_dns_record_enabled=false to turn the record off in the same change, "
                        "or keep the fixed IP."
                    )

            if record is None:
                # Nothing is saved yet, so a setting being turned off needs no record.
                enabling = {key: value for key, value in payload.items() if value}
                if (enabling.get("local_dns_record_enabled") or enabling.get("use_fixedip")) and not enabling.get(
                    "fixed_ip"
                ):
                    # Such a client has no fixed IP to keep, and the controller refuses a local
                    # DNS record without one (api.err.LocalDnsRecordRequiresFixedIp).
                    raise ValueError(
                        "This client has no saved record, so it has no fixed IP yet. Give the fixed IP address in "
                        "the same change; the controller also refuses a local DNS record without one."
                    )
                if enabling:
                    # No name: the hostname saved as one would stay after the device changes it.
                    await self._create_user_record(client_mac, None)
                    record = await self._confirm_user_record(client_mac, {})
                    path = f"/rest/user/{object_id(record['_id'], 'client')}"
                    # The POST without a name was saved unnoted; mark it noted here, best effort:
                    # some controllers keep a record unnoted and still honour its settings.
                    settings = {**enabling, "noted": True}
                    try:
                        await self._connection.request(ApiRequest(method="put", path=path, data=settings))
                    except Exception as e:
                        reason = controller_error_code(e) or type(e).__name__
                        raise UniFiOperationError(
                            f"a saved record was created for client '{client_mac}', but saving "
                            f"{', '.join(sorted(enabling))} on it failed ({reason})"
                        ) from e
                    self._connection._invalidate_cache(f"{CACHE_PREFIX_CLIENTS}")
                    await self._confirm_user_record(client_mac, enabling)
                return True

            client_id = record.get("_id")
            if not client_id:
                logger.error("Cannot set IP settings for [redacted]: Missing saved _id")
                return False

            # If client is not "noted" (known), mark it first to enable IP config
            if not record.get("noted"):
                logger.info("Client [redacted] not noted, marking as known first")
                note_payload = {"noted": True}
                hostname = self._raw_of(client).get("hostname")
                if not record.get("name") and hostname:
                    note_payload["name"] = hostname
                try:
                    note_request = ApiRequest(
                        method="put",
                        path=f"/rest/user/{object_id(client_id, 'client')}",
                        data=note_payload,
                    )
                    await self._connection.request(note_request)
                except Exception as note_err:
                    logger.warning("Could not mark client as noted: %s", type(note_err).__name__)

            api_request = ApiRequest(
                method="put",
                path=f"/rest/user/{object_id(client_id, 'client')}",
                data=payload,
            )
            try:
                await self._connection.request(api_request)
            finally:
                self._connection._invalidate_cache(CACHE_PREFIX_CLIENTS)
            await self._confirm_user_record(client_mac, payload)
            logger.info("IP settings verified for client [redacted]")
            return True
        except Exception as e:
            logger.error("Error setting IP settings for [redacted]: %s", type(e).__name__)
            raise

    @staticmethod
    def _is_access_point(raw: dict[str, Any]) -> bool:
        """Return whether an adopted legacy device record is an access point."""
        if raw.get("adopted") is not True:
            return False
        if raw.get("is_access_point") is True:
            return True
        device_type = raw.get("type", "")
        if not isinstance(device_type, str) or not device_type.startswith("uap"):
            return False
        return raw.get("is_access_point") is not False

    async def set_client_fixed_ap(
        self,
        client_mac: str,
        fixed_ap_enabled: bool,
        fixed_ap_mac: Optional[str] = None,
    ) -> dict[str, Any]:
        """Pin a wireless client to an access point through its legacy user record.

        The controller accepts this only through the session-authenticated
        ``/rest/user/{id}`` surface. The write starts from a freshly read user
        record, preserving unrelated settings, and verifies the persisted
        fixed-AP state rather than trusting the PUT acknowledgement. The
        read-back is retried for a few seconds before a mismatch is reported,
        because a read made right after the PUT can still show the old record.
        """
        client_mac = canonical_mac(client_mac)
        ap_mac = canonical_mac(fixed_ap_mac) if fixed_ap_mac is not None else None
        if client_mac is None or (fixed_ap_mac is not None and ap_mac is None):
            raise FixedApValidationError("Client and access point MAC addresses must be valid")
        if fixed_ap_enabled and ap_mac is None:
            raise FixedApValidationError("An access point MAC address is required when enabling fixed AP")

        # API-key-only legacy inventory must never be promoted into a write.
        # ``ensure_connected`` rejects an already-active key route, but can
        # initialize before that check; this dedicated guard never treats a
        # key route as session-authenticated.
        if not await self._connection.ensure_session_connected():
            raise FixedApAuthError(
                "Fixed AP updates require Network session authentication. No client mutation was attempted."
            )

        try:
            client = await self.get_client_details(client_mac)
            initial = self._raw_of(client)
            if initial.get("is_wired") is not False:
                raise FixedApValidationError("Fixed AP requires a client whose wireless connection is verified")

            # /stat/user is the authoritative user record for the legacy PUT;
            # do not mutate a cache or a merged live-client snapshot.
            persisted = await self._get_user_by_mac(client_mac)
            if persisted is None:
                raise UniFiNotFoundError("client", client_mac)
            client_id = persisted.get("_id")
            if not client_id:
                raise FixedApNotFoundError("Fixed AP update requires a persisted client record with an identifier.")

            if fixed_ap_enabled:
                if await self._connection.refresh_handler("devices") is False:
                    raise UniFiMalformedResponseError("Unexpected response shape from /stat/device")
                devices = list(self._connection.controller.devices.values())
                access_point = next(
                    (self._raw_of(device) for device in devices if mac_equal(self._mac_of(device), ap_mac)),
                    None,
                )
                if access_point is None or not self._is_access_point(access_point):
                    raise UniFiNotFoundError("access point", ap_mac)

            # Mark a not-yet-noted client as known first, best effort: Network
            # 10.6 keeps the record unnoted yet still honours the fixed AP, and
            # the read-back below is what verifies the outcome. Re-read before
            # the final full-record PUT so that it cannot undo the note; a read
            # made right after the PUT can still show the old record, so give
            # it a short settle wait.
            if not persisted.get("noted"):
                noted = dict(persisted)
                noted["noted"] = True
                await self._connection.request(
                    ApiRequest(method="put", path=f"/rest/user/{object_id(client_id, 'client')}", data=noted)
                )
                settled_note = await settle_readback(
                    lambda: self._get_user_by_mac(client_mac),
                    lambda record: record is not None and bool(record.get("noted")),
                    sleep=self._readback_sleep,
                )
                persisted = settled_note.value
                if persisted is None:
                    raise FixedApOperationError("Controller did not return the client before fixed AP update")
                if not settled_note.matched:
                    logger.info("Controller kept client [redacted] unnoted; continuing with the fixed AP update")

            update = dict(persisted)
            update["fixed_ap_enabled"] = fixed_ap_enabled
            # The controller retains the inactive AP when disabling the pin.
            # Empty-string and null MAC values are rejected on Network 10.6.
            if fixed_ap_enabled:
                update["fixed_ap_mac"] = ap_mac
            await self._connection.request(
                ApiRequest(method="put", path=f"/rest/user/{object_id(client_id, 'client')}", data=update)
            )
            self._connection._invalidate_cache(f"{CACHE_PREFIX_CLIENTS}")

            def applied(record: Optional[dict]) -> bool:
                if record is None or record.get("fixed_ap_enabled") is not fixed_ap_enabled:
                    return False
                return not fixed_ap_enabled or mac_equal(record.get("fixed_ap_mac"), ap_mac)

            # A read made right after the PUT can still show the old record
            # (seen on Network 11.0), so the read-back gets a short settle wait.
            settled = await settle_readback(
                lambda: self._get_user_by_mac(client_mac), applied, sleep=self._readback_sleep
            )
            readback = settled.value
            if not settled.matched:
                logger.warning(
                    "Fixed AP read-back did not match after %d reads over %.1fs", settled.reads, settled.waited_seconds
                )
                if readback is None:
                    raise FixedApOperationError("Controller did not return the client after fixed AP update")
                raise FixedApOperationError(
                    "Controller accepted the fixed AP update, but the client read back after waiting "
                    f"{settled.waited_seconds:.1f}s did not show the requested settings; the update may not have "
                    "applied. Re-read the client before retrying."
                )
            logger.info("Fixed AP setting updated for client [redacted]")
            return {
                "success": True,
                "fixed_ap_enabled": readback.get("fixed_ap_enabled"),
                "fixed_ap_mac": readback.get("fixed_ap_mac") or None,
            }
        except FixedApNotFoundError:
            raise
        except UniFiNotFoundError:
            raise FixedApNotFoundError(
                "Fixed AP update target was not found. Confirm the client and adopted access point are in this site."
            ) from None
        except (FixedApAuthError, FixedApValidationError, FixedApOperationError):
            raise
        except Exception as exc:
            logger.error("Failed to set fixed AP for client [redacted]: %s", type(exc).__name__)
            raise FixedApOperationError(f"Fixed AP update failed ({type(exc).__name__}).") from None
