"""VPN management for UniFi Network MCP server.

VPN configurations are stored in the networkconf API endpoint alongside regular
networks. They're identified by the 'purpose' field (vpn-client, vpn-server,
remote-user-vpn) and/or 'vpn_type' field (wireguard-client, openvpn-server, etc).

Note: UniFi is developing a dedicated VPN API but it's not yet complete.
This implementation uses the networkconf endpoint which is the reliable approach.
"""

import logging
import re
from copy import deepcopy
from dataclasses import replace
from typing import Any, Dict, List, Tuple

from aiounifi.errors import Forbidden, NoPermission, TwoFaTokenRequired, Unauthorized
from aiounifi.models.api import ApiRequest

from unifi_core.exceptions import UniFiMalformedResponseError, UniFiNotFoundError, UniFiValidationError
from unifi_core.merge import deep_merge
from unifi_core.network.managers.connection_manager import (
    ConnectionManager,
    SettingsControllerRejection,
    controller_error_code,
    response_status,
)
from unifi_core.network.models.teleport import (
    TeleportSettings,
    teleport_from_controller,
    teleport_subnet_conflicts,
    teleport_to_controller_update,
)
from unifi_core.network.models.vpn import (
    ALTERNATE_ADDRESS_KEYS,
    VpnAlternateAddressError,
    VpnServerSession,
    alternate_address_to_controller_update,
    alternate_address_view,
    is_vpn_network,
    validate_alternate_address_update,
    vpn_server_session_from_controller,
)
from unifi_core.network.operator_path import connection_source_address, vpn_server_path_refusal
from unifi_core.request_paths import object_id
from unifi_core.write_verification import WriteVerificationResult, failed_write, noop_write, verify_write

logger = logging.getLogger("unifi-network-mcp")

CACHE_PREFIX_VPN_CONFIGS = "vpn_configs"
CACHE_PREFIX_NETWORKS = "networks"
# Same key the generic SystemManager.get_settings cache uses for a section.
CACHE_PREFIX_SETTINGS = "settings"


def classify_vpn_type(purpose: str, vpn_type: str) -> Tuple[bool, bool]:
    """Classify VPN configuration as client or server.

    Args:
        purpose: The purpose field from VPN config
        vpn_type: The vpn_type field from VPN config

    Returns:
        Tuple of (is_client, is_server)
    """
    purpose = str(purpose).lower() if purpose else ""
    vpn_type = str(vpn_type).lower() if vpn_type else ""

    is_client = purpose == "vpn-client" or "client" in vpn_type or vpn_type in {"wireguard-client", "openvpn-client"}

    is_server = (
        purpose in {"vpn-server", "remote-user-vpn"}
        or "server" in vpn_type
        or vpn_type in {"wireguard-server", "openvpn-server"}
    )

    return is_client, is_server


def _is_active_vpn_server_session(session: Dict[str, Any], server_id: str) -> bool:
    """Whether a raw remote-user record is active and belongs to the selected server."""
    return session.get("network_id") == server_id and session.get("up") is True


class VpnManager:
    """Manages VPN-related operations on the Unifi Controller.

    VPN configurations are retrieved from the networkconf API and filtered
    based on purpose and vpn_type fields.
    """

    def __init__(self, connection_manager: ConnectionManager):
        """Initialize the VPN Manager.

        Args:
            connection_manager: The shared ConnectionManager instance.
        """
        self._connection = connection_manager

    async def _get_all_network_configs(self) -> List[Dict[str, Any]]:
        """Get all network configurations from the controller.

        Returns:
            List of network configuration dictionaries
        """
        cache_key = f"{CACHE_PREFIX_NETWORKS}_{self._connection.site}"
        cached_data = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            api_request = ApiRequest(method="get", path="/rest/networkconf")
            response = await self._connection.request(api_request)

            # Handle known response formats and fail closed on malformed data.
            if isinstance(response, dict) and "data" in response:
                networks = response["data"]
            elif isinstance(response, list):
                networks = response
            else:
                raise RuntimeError("Controller returned an invalid networkconf response")
            if not isinstance(networks, list) or not all(isinstance(item, dict) for item in networks):
                raise RuntimeError("Controller returned malformed entries in the networkconf response")

            self._connection._update_cache(cache_key, networks)
            return networks
        except Exception as e:
            logger.error("Error fetching network configurations: %s", e)
            raise

    async def get_vpn_configs(self, include_clients: bool = True, include_servers: bool = True) -> List[Dict[str, Any]]:
        """Get VPN configurations from the controller.

        Args:
            include_clients: Whether to include VPN client configurations
            include_servers: Whether to include VPN server configurations

        Returns:
            List of VPN configuration dictionaries
        """
        cache_key = f"{CACHE_PREFIX_VPN_CONFIGS}_{self._connection.site}_{include_clients}_{include_servers}"
        cached_data = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            networks = await self._get_all_network_configs()
            vpn_configs = []

            for network in networks:
                if not is_vpn_network(network):
                    continue

                purpose = network.get("purpose", "")
                vpn_type = network.get("vpn_type", "")
                is_client, is_server = classify_vpn_type(purpose, vpn_type)

                if (include_clients and is_client) or (include_servers and is_server):
                    vpn_configs.append(network)
                    logger.debug(
                        "Found VPN config: %s (purpose=%s, vpn_type=%s, client=%s, server=%s)",
                        network.get("name", "unnamed"),
                        purpose,
                        vpn_type,
                        is_client,
                        is_server,
                    )

            logger.debug("Found %s VPN configurations", len(vpn_configs))
            self._connection._update_cache(cache_key, vpn_configs)
            return vpn_configs

        except Exception as e:
            logger.error("Error getting VPN configurations: %s", e)
            raise

    async def get_vpn_clients(self) -> List[Dict[str, Any]]:
        """Get list of VPN client configurations for the current site.

        Returns:
            List of VPN client configuration dictionaries
        """
        return await self.get_vpn_configs(include_clients=True, include_servers=False)

    async def _get_remote_user_sessions(self) -> List[Dict[str, Any]]:
        """Read remote-user VPN sessions from the dedicated statistics endpoint."""
        try:
            response = await self._connection.request(ApiRequest(method="get", path="/stat/remoteuservpn"))
            if not isinstance(response, list) or not all(isinstance(item, dict) for item in response):
                raise UniFiMalformedResponseError("Controller returned an invalid remote-user VPN response")
            return response
        except Exception as exc:
            logger.error("Error fetching remote-user VPN sessions: %s", type(exc).__name__)
            raise

    async def list_vpn_server_sessions(self, server_id: str) -> List[VpnServerSession]:
        """Return active remote-user sessions for one VPN server, without raw internal IDs or keys."""
        sessions = await self._get_remote_user_sessions()
        return [
            vpn_server_session_from_controller(session)
            for session in sessions
            if _is_active_vpn_server_session(session, server_id)
        ]

    async def get_vpn_server_connected_client_count(self, server_id: str) -> int:
        """Count active remote-user sessions belonging to one VPN server network ID."""
        sessions = await self._get_remote_user_sessions()
        return sum(_is_active_vpn_server_session(session, server_id) for session in sessions)

    async def get_vpn_servers(self) -> List[Dict[str, Any]]:
        """Get list of VPN server configurations for the current site.

        Returns:
            List of VPN server configuration dictionaries
        """
        return await self.get_vpn_configs(include_clients=False, include_servers=True)

    async def get_vpn_client_details(self, client_id: str) -> Dict[str, Any]:
        """Get detailed information for a specific VPN client.

        Raises:
            UniFiNotFoundError: If the client does not exist.
        """
        vpn_clients = await self.get_vpn_clients()
        client = next((c for c in vpn_clients if c.get("_id") == client_id), None)
        if client is None:
            raise UniFiNotFoundError("vpn_client", client_id)
        return client

    async def get_vpn_server_details(self, server_id: str) -> Dict[str, Any]:
        """Get detailed information for a specific VPN server.

        Raises:
            UniFiNotFoundError: If the server does not exist.
        """
        vpn_servers = await self.get_vpn_servers()
        server = next((s for s in vpn_servers if s.get("_id") == server_id), None)
        if server is None:
            raise UniFiNotFoundError("vpn_server", server_id)
        return server

    def _invalidate_vpn_caches(self) -> None:
        """Invalidate networkconf and every VPN classification cache."""
        self._connection._invalidate_cache(f"{CACHE_PREFIX_NETWORKS}_{self._connection.site}")
        for suffix in ["_True_True", "_True_False", "_False_True"]:
            self._connection._invalidate_cache(f"{CACHE_PREFIX_VPN_CONFIGS}_{self._connection.site}{suffix}")

    async def _update_vpn_config(
        self,
        config_id: str,
        update_data: Dict[str, Any],
        *,
        existing: Dict[str, Any] | None = None,
    ) -> WriteVerificationResult:
        """Fetch-merge-update a VPN config and verify exact persisted values."""
        try:
            if existing is None:
                networks = await self._get_all_network_configs()
                existing = next((n for n in networks if n.get("_id") == config_id), None)

            if not existing:
                raise UniFiNotFoundError("vpn_config", config_id)

            # Merge updates into existing config (deep merge preserves nested sub-objects)
            merged_data = deep_merge(existing, update_data)

            api_request = ApiRequest(
                method="put",
                path=f"/rest/networkconf/{object_id(config_id, 'VPN configuration')}",
                data=merged_data,
            )
            await self._connection.request(api_request)

            logger.info("Updated VPN configuration %s", config_id)

            self._invalidate_vpn_caches()
            try:
                networks = await self._get_all_network_configs()
                refetched = next((network for network in networks if network.get("_id") == config_id), None)
            except Exception as e:
                return failed_write(
                    f"Controller accepted the VPN update but the resource could not be re-read: {e}",
                    operation="update",
                    mutation_applied=True,
                    metadata={"vpn_id": config_id, "details_before_attempt": existing},
                )
            if refetched is None:
                return failed_write(
                    "Controller accepted the VPN update but the resource disappeared before verification",
                    operation="update",
                    mutation_applied=True,
                    metadata={"vpn_id": config_id, "details_before_attempt": existing},
                )
            return verify_write(
                operation="update",
                requested=update_data,
                before=existing,
                after=refetched,
                # Legacy networkconf omits default-true 'enabled' on persist;
                # absent means enabled, not a dropped write.
                absent_value_defaults={"enabled": True},
                metadata={"vpn_id": config_id},
            )

        except Exception as e:
            logger.error("Error updating VPN configuration %s: %s", config_id, e)
            raise

    async def update_vpn_client_state(self, client_id: str, enabled: bool) -> WriteVerificationResult:
        """Update a VPN client's enabled state and return exact write verification."""
        client = await self.get_vpn_client_details(client_id)  # raises on miss

        result = await self._update_vpn_config(client_id, {"enabled": enabled}, existing=client)
        if result.success:
            logger.info("VPN client %s %s", client.get("name", client_id), "enabled" if enabled else "disabled")
        return result

    async def delete_vpn_client(self, client_id: str) -> bool:
        """Delete a VPN client and verify its networkconf entry is absent."""
        client = await self.get_vpn_client_details(client_id)
        try:
            await self._connection.request(
                ApiRequest(method="delete", path=f"/rest/networkconf/{object_id(client_id, 'VPN client')}")
            )
            self._invalidate_vpn_caches()
            networks = await self._get_all_network_configs()
            if any(network.get("_id") == client_id for network in networks):
                raise RuntimeError("Controller accepted the delete request but the VPN client still exists")
            logger.info("Deleted VPN client %s", client.get("name", client_id))
            return True
        except Exception as e:
            logger.error("Error deleting VPN client %s: %s", client_id, e, exc_info=True)
            raise

    async def check_vpn_server_disable(self, server: Dict[str, Any]) -> None:
        """Refuse disabling the VPN server this server connects through (:func:`vpn_server_path_refusal`).

        Raises:
            UniFiValidationError: This server reaches the controller through ``server``.
        """
        reason = vpn_server_path_refusal(server, await connection_source_address(self._connection))
        if reason:
            raise UniFiValidationError(reason)

    async def update_vpn_server_state(self, server_id: str, enabled: bool) -> WriteVerificationResult:
        """Update a VPN server's enabled state and return exact write verification.

        Disabling the VPN server this server connects through is refused
        (:meth:`check_vpn_server_disable`); enabling never is.
        """
        server = await self.get_vpn_server_details(server_id)  # raises on miss
        if not enabled:
            await self.check_vpn_server_disable(server)

        result = await self._update_vpn_config(server_id, {"enabled": enabled}, existing=server)
        if result.success:
            logger.info("VPN server %s %s", server.get("name", server_id), "enabled" if enabled else "disabled")
        return result

    async def _fresh_alternate_address_server(self, server_id: str) -> Dict[str, Any]:
        """Uncached full record, with safe errors and a verified server-type boundary."""
        if not isinstance(server_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", server_id):
            raise VpnAlternateAddressError("Invalid VPN server identifier")
        try:
            response = await self._connection.request(ApiRequest(method="get", path="/rest/networkconf"))
            records = response.get("data") if isinstance(response, dict) else response
            if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
                raise ValueError("Malformed network configuration response")
            matches = [record for record in records if record.get("_id") == server_id]
        except Exception as exc:
            logger.error("Failed to read VPN alternate-address configuration: %s", type(exc).__name__)
            raise VpnAlternateAddressError("Failed to read VPN alternate-address configuration") from None
        if len(matches) != 1:
            raise VpnAlternateAddressError("VPN alternate-address target was not found or is ambiguous")
        record = matches[0]
        is_client, is_server = classify_vpn_type(record.get("purpose"), record.get("vpn_type"))
        # Other server forms exist in the UI, but their exact type discriminators
        # have not been verified for this operation. Do not widen by substring.
        if is_client or not is_server or record.get("vpn_type") != "wireguard-server":
            raise VpnAlternateAddressError("VPN alternate-address updates require a WireGuard VPN server")
        return record

    async def _prepare_alternate_address_update(
        self, server_id: str, update_data: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        updates = alternate_address_to_controller_update(update_data)
        try:
            session_ready = await self._connection.ensure_session_connected()
        except Exception as exc:
            logger.error("Failed to prepare VPN alternate-address session: %s", type(exc).__name__)
            raise VpnAlternateAddressError(
                "VPN alternate-address update requires Network session authentication"
            ) from None
        if not session_ready:
            raise VpnAlternateAddressError("VPN alternate-address update requires Network session authentication")
        before = await self._fresh_alternate_address_server(server_id)
        merged = deepcopy(before)
        merged.update(updates)
        if merged.get(ALTERNATE_ADDRESS_KEYS["alternate_address_enabled"]) is True:
            try:
                validate_alternate_address_update(
                    {"alternate_address": merged.get(ALTERNATE_ADDRESS_KEYS["alternate_address"])}
                )
            except VpnAlternateAddressError:
                raise VpnAlternateAddressError(
                    "Enabling the alternate address requires a valid alternate_address (supplied or already stored)."
                ) from None
        return before, merged, updates

    async def prepare_vpn_server_alternate_address(
        self, server_id: str, update_data: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Validate a real preview and expose only the public alternate-address fields."""
        before, merged, _ = await self._prepare_alternate_address_update(server_id, update_data)
        return alternate_address_view(before), alternate_address_view(merged)

    async def update_vpn_server_alternate_address(
        self, server_id: str, update_data: Dict[str, Any]
    ) -> WriteVerificationResult:
        """Fresh fetch, merge two verified fields, PUT once, and verify persistence.

        This method never retries or selects another credential after an uncertain
        write. API callers receive the same validation as MCP callers.
        """
        try:
            before, merged, updates = await self._prepare_alternate_address_update(server_id, update_data)
        except VpnAlternateAddressError as exc:
            return failed_write(str(exc), operation="update", mutation_applied=False)
        except Exception as exc:
            logger.error("Failed to prepare VPN alternate-address update: %s", type(exc).__name__)
            return failed_write(
                "Failed to prepare VPN alternate-address update; no changes were applied",
                operation="update",
                mutation_applied=False,
            )
        if all(
            key in before and type(before[key]) is type(value) and before[key] == value
            for key, value in updates.items()
        ):
            return noop_write(resource=alternate_address_view(before))
        try:
            await self._connection.request(
                ApiRequest(method="put", path=f"/rest/networkconf/{object_id(server_id, 'VPN server')}", data=merged)
            )
        except Exception as exc:
            logger.error("Failed to update VPN alternate-address configuration: %s", type(exc).__name__)
            if (
                isinstance(exc, (Forbidden, NoPermission, TwoFaTokenRequired, Unauthorized))
                or controller_error_code(exc) is not None
                or response_status(exc) in {400, 401, 403, 404, 405, 409, 422, 429}
            ):
                return failed_write("Controller rejected VPN alternate-address update", operation="update")
            return failed_write(
                "VPN alternate-address write outcome uncertain; inspect the server before another update",
                operation="update",
                mutation_applied=None,
            )
        finally:
            self._invalidate_vpn_caches()
        try:
            after = await self._fresh_alternate_address_server(server_id)
        except Exception:
            return failed_write(
                "VPN alternate-address write outcome uncertain; readback failed",
                operation="update",
                mutation_applied=None,
            )

        # Compare the actual types/values, not the tolerant public projection.
        def canonical(record: Dict[str, Any]) -> Dict[str, Any]:
            return {public: record[key] for public, key in ALTERNATE_ADDRESS_KEYS.items() if key in record}

        result = verify_write(
            operation="update",
            # Also verify stored alternate fields promised to be preserved,
            # especially the saved address when disabling the override.
            requested=canonical(merged),
            before=canonical(before),
            after=canonical(after),
        )
        return replace(result, resource=alternate_address_view(after))

    async def toggle_vpn_config(self, config_id: str) -> WriteVerificationResult:
        """Toggle a VPN configuration's enabled state.

        Args:
            config_id: ID of the VPN configuration to toggle

        Returns:
            Structured exact field-verification result
        """
        networks = await self._get_all_network_configs()
        config = next((n for n in networks if n.get("_id") == config_id), None)

        if not config or not is_vpn_network(config):
            raise UniFiNotFoundError("vpn_config", config_id)

        new_state = not config.get("enabled", True)
        if not new_state and classify_vpn_type(config.get("purpose"), config.get("vpn_type"))[1]:
            await self.check_vpn_server_disable(config)
        return await self._update_vpn_config(config_id, {"enabled": new_state}, existing=config)

    # ------------------------------------------------------------------
    # Teleport (site setting, not a networkconf record)
    # ------------------------------------------------------------------

    async def _fresh_teleport_records(self) -> List[Dict[str, Any]]:
        """Uncached Teleport setting records, with safe errors."""
        try:
            response = await self._connection.request(ApiRequest(method="get", path="/get/setting/teleport"))
            records = response.get("data") if isinstance(response, dict) else response
            if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
                raise ValueError("Malformed Teleport settings response")
            return records
        except Exception as exc:
            logger.error("Failed to read Teleport settings: %s", type(exc).__name__)
            raise RuntimeError("Failed to read Teleport settings") from None

    async def _fresh_teleport_record(self) -> Dict[str, Any]:
        """The singleton Teleport record; refuses when the site has none or several."""
        records = await self._fresh_teleport_records()
        if len(records) != 1 or not isinstance(records[0].get("_id"), str) or not records[0]["_id"]:
            raise RuntimeError(
                "No single Teleport settings record on this site; enable Teleport once in the UniFi UI first"
            )
        return records[0]

    async def _fresh_network_records(self) -> List[Dict[str, Any]]:
        """Uncached networkconf records for the Teleport overlap check."""
        try:
            response = await self._connection.request(ApiRequest(method="get", path="/rest/networkconf"))
            records = response.get("data") if isinstance(response, dict) else response
            if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
                raise ValueError("Malformed network configuration response")
            return records
        except Exception as exc:
            logger.error("Failed to read networks for the Teleport overlap check: %s", type(exc).__name__)
            raise RuntimeError("Failed to read networks for the Teleport overlap check") from None

    async def get_teleport_settings(self) -> TeleportSettings:
        """Read the Teleport setting; an empty view when the site has no record yet."""
        records = await self._fresh_teleport_records()
        return teleport_from_controller(records[0] if records else None)

    async def prepare_teleport_settings_update(
        self, update_data: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], Dict[str, Any], List[str]]:
        """Validate an update and return (current view, updates, overlapping network names) without writing.

        An unchanged range reports no conflicts and skips the network read,
        as ``update_teleport_settings`` treats it as a no-op.
        """
        updates = teleport_to_controller_update(update_data)
        before = await self._fresh_teleport_record()
        current = teleport_from_controller(before).model_dump()
        if before.get("subnet_cidr") == updates["subnet_cidr"]:
            return current, updates, []
        conflicts = teleport_subnet_conflicts(updates["subnet_cidr"], await self._fresh_network_records())
        return current, updates, conflicts

    async def update_teleport_settings(self, update_data: Dict[str, Any]) -> WriteVerificationResult:
        """Write a new Teleport client range into the full record and verify it.

        Refuses a range that overlaps a configured network. Teleport stays in
        its current enabled state; already-registered clients keep the
        addresses the controller recorded for them.
        """
        operation = "update_teleport_settings"
        updates = teleport_to_controller_update(update_data)
        try:
            session_ready = await self._connection.ensure_session_connected()
        except Exception as exc:
            logger.error("Failed to prepare Teleport session: %s", type(exc).__name__)
            raise RuntimeError("Updating Teleport settings requires Network session authentication") from None
        if not session_ready:
            raise RuntimeError("Updating Teleport settings requires Network session authentication")

        before = await self._fresh_teleport_record()
        public_before = teleport_from_controller(before).model_dump()
        if before.get("subnet_cidr") == updates["subnet_cidr"]:
            return noop_write(operation=operation, resource=public_before)

        conflicts = teleport_subnet_conflicts(updates["subnet_cidr"], await self._fresh_network_records())
        if conflicts:
            return failed_write(
                f"Teleport range overlaps configured network(s): {', '.join(conflicts)}",
                operation=operation,
                resource=public_before,
            )

        merged = deepcopy(before)
        merged.update(updates)
        cache_key = f"{CACHE_PREFIX_SETTINGS}_teleport_{self._connection.site}"
        try:
            await self._connection.request(ApiRequest(method="put", path="/set/setting/teleport", data=merged))
        except Exception as exc:
            logger.error("Failed to update Teleport settings: %s", type(exc).__name__)
            if isinstance(exc, SettingsControllerRejection):
                return failed_write(f"Controller rejected Teleport settings update ({exc.code})", operation=operation)
            return failed_write(
                "Teleport write outcome uncertain; inspect settings before another update",
                operation=operation,
                mutation_applied=None,
                metadata={"outcome_uncertain": True},
            )
        finally:
            self._connection._invalidate_cache(cache_key)

        try:
            after = await self._fresh_teleport_record()
        except Exception:
            return failed_write(
                "Teleport write outcome uncertain; readback failed",
                operation=operation,
                mutation_applied=None,
                metadata={"outcome_uncertain": True},
            )

        # The enabled flag must survive the write unchanged.
        preserved = {"enabled": before["enabled"]} if "enabled" in before else {}
        result = verify_write(operation=operation, requested={**updates, **preserved}, before=before, after=after)
        return replace(result, resource=teleport_from_controller(after).model_dump())
