import asyncio
import logging
import math
import time
from copy import deepcopy
from dataclasses import replace
from typing import Any, Dict, List, Optional

import aiohttp
from aiounifi.models.api import ApiRequest, ApiRequestV2
from aiounifi.models.site import Site  # Import Site model

from unifi_core.exceptions import UniFiMalformedResponseError, UniFiValidationError
from unifi_core.network.managers.connection_manager import (
    SANITIZED_CORE_ERRORS,
    ConnectionManager,
    SettingsControllerRejection,
    sanitized_controller_error,
)
from unifi_core.network.models.ips_suppression import (
    IpsSuppressionCreate,
    IpsSuppressionDelete,
    IpsSuppressions,
    apply_suppression_create,
    apply_suppression_delete,
    ips_suppressions_from_controller,
    signature_suppressions,
)
from unifi_core.network.models.mdns import (
    MdnsSettings,
    mdns_from_controller,
    mdns_to_controller_update,
    validate_mdns_service_selection,
)
from unifi_core.network.models.system import autobackup_prune_refusal
from unifi_core.network.models.threat_management import (
    ThreatManagementSettings,
    ThreatManagementValidationError,
    merge_threat_management_update,
    threat_management_from_controller,
    threat_management_to_controller_update,
)
from unifi_core.network.models.threat_posture import ThreatPosture, threat_posture_from_controller
from unifi_core.operation_gate import write_request_bound
from unifi_core.policy_gate import PolicyGateChecker
from unifi_core.redaction import collect_secret_values, sanitize_exception
from unifi_core.request_paths import object_id
from unifi_core.write_verification import WriteVerificationResult, failed_write, noop_write, verify_write

logger = logging.getLogger("unifi-network-mcp")


def _backup_failure(operation: str, error: Exception) -> Exception:
    """Log a failed backup command by operation and class only; return its sanitized replacement.

    aiounifi's error text quotes the request URL (with the controller's address),
    so neither the log line nor the raised error repeats it. Raise the result
    ``from None`` so the original is not chained onto it either.
    """
    sanitized = sanitized_controller_error(error, "backup")
    logger.error("Error %s: %s", operation, str(sanitized))
    return sanitized


CACHE_PREFIX_SYSINFO = "system_info"
CACHE_PREFIX_SETTINGS = "settings"
CACHE_PREFIX_SITES = "sites"
CACHE_PREFIX_ADMINS = "admin_users"

# A restore uploads the whole backup and the controller checks it before it
# answers, which can outlast the session's five-minute default. It gets an
# explicit limit of its own, ten minutes, so a dead controller cannot hang it.
RESTORE_TIMEOUT_SECONDS = 600.0


def _console_device(info: Dict[str, Any], devices: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The managed device that hosts this controller, if there is one.

    ``/stat/sysinfo`` names the console's hardware in ``ubnt_device_type`` and its
    addresses in ``ip_addrs``. A device must match both. A remote site can reuse
    the controller's address range, so an address alone could report a gateway's
    CPU and memory as the controller's; a USG or UXG has a model that cannot host
    Network. A controller that names no hardware has no console to report.
    """
    model = info.get("ubnt_device_type")
    if not model:
        return None
    addresses = set(info.get("ip_addrs") or [])
    for device in devices:
        if device.get("model") != model:
            continue
        for network in device.get("network_table") or []:
            if isinstance(network, dict) and network.get("ip") in addresses:
                return device
    return None


def _percent(value: Any) -> Optional[float]:
    """A ``system-stats`` reading as a finite number; the controller sends them as strings.

    ``float()`` also accepts ``"NaN"``, ``"Infinity"`` and ``"1e1000"``, none of
    which JSON or a GraphQL ``Float`` can carry.
    """
    try:
        reading = float(value)
    except (TypeError, ValueError):
        return None
    return reading if math.isfinite(reading) else None


class SystemManager:
    """Manages system, site, and user operations on the Unifi Controller."""

    def __init__(self, connection_manager: ConnectionManager):
        """Initialize the System Manager.

        Args:
            connection_manager: The shared ConnectionManager instance.
        """
        self._connection = connection_manager

    async def summarize_support_file(
        self,
        path: str,
        interface: str,
        boot: str = "all",
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        """Read the operator-selected archive off the event loop without using the controller."""
        from unifi_core.network.support_file import summarize_support_file

        return await asyncio.to_thread(summarize_support_file, path, interface, boot, start, end)

    async def get_system_info(self) -> Dict[str, Any]:
        """Get system information including version, uptime, etc."""
        cache_key = f"{CACHE_PREFIX_SYSINFO}_{self._connection.site}"
        cached_data = self._connection.get_cached(cache_key, timeout=15)
        if cached_data is not None:
            return cached_data

        try:
            api_request = ApiRequest(method="get", path="/stat/sysinfo")
            response = await self._connection.request(api_request)
            if isinstance(response, list) and len(response) > 0:
                info = response[0] if isinstance(response[0], dict) else {}
            elif isinstance(response, dict):
                info = response
            else:
                info = {}
            if info:
                self._connection.remember_controller_versions(info)
                info = {**info, **await self._live_system_fields(info)}
            self._connection._update_cache(cache_key, info, timeout=15)
            return info
        except Exception as e:
            logger.error("Error getting system info: %s", e)
            raise

    async def _live_system_fields(self, info: Dict[str, Any]) -> Dict[str, Any]:
        """Counts and console usage that ``/stat/sysinfo`` does not carry.

        Each comes from a list of its own and is left out when that list cannot be
        read, so a failed list never costs the caller the rest of the system info.
        """
        if getattr(self._connection, "integration_inventory_only", False) is True:
            return {}

        fields: Dict[str, Any] = {}
        clients = await self._collection_records("clients")
        if clients is not None:
            fields["num_clients"] = len(clients)

        devices = await self._collection_records("devices")
        if devices is not None:
            fields["num_devices"] = len(devices)
            console = _console_device(info, devices)
            stats = console.get("system-stats") if console else None
            if isinstance(stats, dict):
                for field, key in (("cpu_percent", "cpu"), ("memory_percent", "mem")):
                    reading = _percent(stats.get(key))
                    if reading is not None:
                        fields[field] = reading
        return fields

    async def _collection_records(self, name: str) -> Optional[List[Dict[str, Any]]]:
        """The raw records of a freshly refreshed collection, or ``None`` if the refresh gave no list."""
        try:
            if await self._connection.refresh_handler(name) is False:
                return None
            return [item.raw for item in getattr(self._connection.controller, name).values()]
        except Exception as e:
            logger.debug("Could not read %s for system info: %s", name, type(e).__name__)
            return None

    async def get_controller_status(self) -> Dict[str, Any]:
        """Get status information about the controller."""
        try:
            api_request = ApiRequest(method="get", path="/stat/status")
            response = await self._connection.request(api_request)
            if isinstance(response, list) and len(response) > 0:
                return response[0] if isinstance(response[0], dict) else {}
            elif isinstance(response, dict):
                return response
            return {}
        except Exception as e:
            logger.error("Error getting controller status: %s", e)
            raise

    async def create_backup(self) -> Optional[Dict[str, Any]]:
        """Create a backup of the controller configuration.

        Returns:
            Dict with backup metadata including download URL, or None on failure.
        """
        try:
            api_request = ApiRequest(method="post", path="/cmd/backup", data={"cmd": "backup"})
            response = await self._connection.request(api_request)
            if isinstance(response, list) and response:
                logger.info("Backup creation requested successfully.")
                return response[0]
            if isinstance(response, dict) and response.get("url"):
                logger.info("Backup creation requested successfully.")
                return response
            logger.error("Unexpected backup response: %s", type(response).__name__)
            return None
        except SANITIZED_CORE_ERRORS:
            # Already fixed text; the class and its attributes (a cut-off write's
            # ``request_sent``) are what the caller acts on.
            raise
        except Exception as e:
            raise _backup_failure("creating a backup", e) from None

    async def restore_backup(self, backup_data: bytes) -> bool:
        """Restore a controller configuration from backup.

        Args:
            backup_data: Backup data as bytes

        Returns:
            bool: True if successful, False otherwise
        """
        if not await self._connection.ensure_connected() or not self._connection.controller:
            raise ConnectionError("Not connected to controller")
        try:
            form = aiohttp.FormData()
            form.add_field(
                "file",
                backup_data,
                filename="backup.unf",
                content_type="application/octet-stream",
            )

            restore_url = f"{self._connection.url_base}/api/s/{self._connection.site}/cmd/restore"
            logger.info("Attempting to restore backup via POST to %s", restore_url)

            # Its own explicit limit, replacing the session's five-minute default.
            # No tool or action calls this yet. One that does must design its
            # operation-gate hold explicitly: inside a held write the gate's hold
            # budget still ends it earlier.
            restore_timeout = aiohttp.ClientTimeout(total=RESTORE_TIMEOUT_SECONDS)
            async with (
                write_request_bound(),
                self._connection.controller.session.post(restore_url, data=form, timeout=restore_timeout) as response,
            ):
                if response.status == 200:
                    logger.info("Backup restoration initiated successfully.")
                    self._connection._invalidate_cache()
                    self._connection._initialized = False
                    return True
                else:
                    response_text = await response.text()
                    logger.error("Error restoring backup: HTTP %s, Response: %s", response.status, response_text)
                    return False
        except Exception as e:
            logger.error("Exception during backup restore: %s", e)
            raise

    async def list_backups(self) -> List[Dict[str, Any]]:
        """List available backups on the controller.

        Returns:
            List of backup dicts with filename, datetime, size, etc.
        """
        try:
            api_request = ApiRequest(method="post", path="/cmd/backup", data={"cmd": "list-backups"})
            response = await self._connection.request(api_request)
            if isinstance(response, list):
                return response
            if isinstance(response, dict):
                return response.get("data", [])
            return []
        except SANITIZED_CORE_ERRORS:
            # Already fixed text; the class and its attributes (a cut-off write's
            # ``request_sent``) are what the caller acts on.
            raise
        except Exception as e:
            raise _backup_failure("listing backups", e) from None

    async def delete_backup(self, filename: str) -> bool:
        """Delete a backup file from the controller.

        Args:
            filename: Backup filename (from list_backups).

        Returns:
            True on success, False on failure.
        """
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/backup",
                data={"cmd": "delete-backup", "filename": filename},
            )
            await self._connection.request(api_request)
            logger.info("Backup '%s' deleted successfully.", filename)
            return True
        except SANITIZED_CORE_ERRORS:
            # Already fixed text; the class and its attributes (a cut-off write's
            # ``request_sent``) are what the caller acts on.
            raise
        except Exception as e:
            raise _backup_failure(f"deleting backup '{filename}'", e) from None

    async def get_autobackup_settings(self) -> Dict[str, Any]:
        """Get auto-backup settings from the controller.

        Returns:
            Dict with autobackup_enabled, cron schedule, retention, cloud settings.
        """
        try:
            settings_list = await self.get_settings("super_mgmt")
            if not settings_list:
                return {}
            settings = settings_list[0]
            return {
                "autobackup_enabled": settings.get("autobackup_enabled", False),
                "autobackup_cron_expr": settings.get("autobackup_cron_expr"),
                "autobackup_days": settings.get("autobackup_days"),
                "autobackup_max_files": settings.get("autobackup_max_files"),
                "autobackup_timezone": settings.get("autobackup_timezone"),
                "autobackup_cloud_enabled": settings.get("autobackup_cloud_enabled", False),
            }
        except Exception as e:
            logger.error("Error getting auto-backup settings: %s", type(e).__name__)
            raise

    async def check_autobackup_retention(self, settings: Dict[str, Any]) -> None:
        """Refuse a retention change that would delete existing auto backups.

        Allowed when the Network ``system`` destructive gate is open, the gate
        that also enables deleting a backup directly.

        Raises:
            UniFiValidationError: The change would prune backups and the gate is closed.
        """
        if not any(key in settings for key in ("autobackup_days", "autobackup_max_files")):
            return
        if PolicyGateChecker("network").check_destructive("system"):
            return
        current = await self.get_autobackup_settings()
        backups = await self.list_backups()
        reason = autobackup_prune_refusal(current, settings, backups, time.time())
        if reason:
            raise UniFiValidationError(reason)

    async def update_autobackup_settings(self, settings: Dict[str, Any]) -> bool:
        """Update auto-backup settings on the controller.

        A retention change that would delete existing auto backups is refused
        unless the destructive gate is open (:meth:`check_autobackup_retention`).

        Args:
            settings: Dict of auto-backup fields to update.

        Returns:
            True on success, False on failure.

        Raises:
            UniFiValidationError: The retention change is refused.
        """
        await self.check_autobackup_retention(settings)
        try:
            # update_settings handles cache invalidation with correct site-qualified key
            return await self.update_settings("super_mgmt", settings)
        except Exception as e:
            logger.error("Error updating auto-backup settings: %s", type(e).__name__)
            raise

    async def _fresh_mdns_record(self) -> Dict[str, Any]:
        """Fetch the singleton record without the generic settings cache."""
        try:
            response = await self._connection.request(ApiRequest(method="get", path="/get/setting/mdns"))
            if (
                not isinstance(response, list)
                or len(response) != 1
                or not isinstance(response[0], dict)
                or not isinstance(response[0].get("_id"), str)
                or not response[0]["_id"]
            ):
                raise ValueError("invalid singleton")
            return response[0]
        except Exception as exc:
            logger.error("Failed to read mDNS settings: %s", type(exc).__name__)
            raise RuntimeError("Failed to read mDNS settings") from None

    async def get_mdns_settings(self) -> MdnsSettings:
        """Read site-wide mDNS services and read-only network scope."""
        record = await self._fresh_mdns_record()
        try:
            return mdns_from_controller(record)
        except Exception as exc:
            logger.error("Failed to shape mDNS settings: %s", type(exc).__name__)
            raise RuntimeError("Failed to read mDNS settings") from None

    async def update_mdns_settings(self, update_data: Dict[str, Any]) -> WriteVerificationResult:
        """Merge service fields into a fresh full record and verify the write."""
        updates = mdns_to_controller_update(update_data)
        try:
            session_ready = await self._connection.ensure_session_connected()
        except Exception as exc:
            logger.error("Failed to prepare mDNS session: %s", type(exc).__name__)
            raise RuntimeError("Updating mDNS settings requires Network session authentication") from None
        if not session_ready:
            raise RuntimeError("Updating mDNS settings requires Network session authentication")
        before = await self._fresh_mdns_record()
        merged = deepcopy(before)
        merged.update(updates)
        try:
            validate_mdns_service_selection(merged)
        except ValueError as exc:
            return failed_write(str(exc), operation="update_mdns_settings")
        try:
            public_before = mdns_from_controller(before).model_dump()
        except Exception as exc:
            logger.error("Failed to shape mDNS settings: %s", type(exc).__name__)
            raise RuntimeError("Failed to read mDNS settings") from None
        if all(before.get(key) == value for key, value in updates.items()):
            return noop_write(operation="update_mdns_settings", resource=public_before)

        cache_key = f"{CACHE_PREFIX_SETTINGS}_mdns_{self._connection.site}"
        try:
            await self._connection.request(ApiRequest(method="put", path="/set/setting/mdns", data=merged))
        except Exception as exc:
            logger.error("Failed to update mDNS settings: %s", type(exc).__name__)
            if isinstance(exc, SettingsControllerRejection):
                return failed_write(
                    f"Controller rejected mDNS settings update ({exc.code})",
                    operation="update_mdns_settings",
                )
            return failed_write(
                "mDNS write outcome uncertain; inspect settings before another update",
                operation="update_mdns_settings",
                mutation_applied=None,
                metadata={"outcome_uncertain": True},
            )
        finally:
            self._connection._invalidate_cache(cache_key)

        # ConnectionManager unwraps V1 responses to body["data"]. Even [] is
        # a returned write; only the fresh readback can establish persistence.
        try:
            after = await self._fresh_mdns_record()
            public_after = mdns_from_controller(after).model_dump()
        except Exception:
            return failed_write(
                "mDNS write outcome uncertain; readback failed",
                operation="update_mdns_settings",
                mutation_applied=None,
                metadata={"outcome_uncertain": True},
            )

        scope = {key: before[key] for key in ("enabled_for", "enabled_for_network_ids") if key in before}
        result = verify_write(
            operation="update_mdns_settings",
            requested={**updates, **scope},
            before=before,
            after=after,
        )
        return replace(result, resource=public_after)

    async def get_threat_management_settings(self) -> ThreatManagementSettings:
        """Read site-wide threat management (IPS/IDS) and traffic identification (DPI) settings."""
        try:
            ips_list = await self.get_settings("ips")
            dpi_list = await self.get_settings("dpi")
            ips = ips_list[0] if ips_list and isinstance(ips_list[0], dict) else {}
            dpi = dpi_list[0] if dpi_list and isinstance(dpi_list[0], dict) else {}
            return threat_management_from_controller(ips, dpi)
        except Exception as exc:
            logger.error("Failed to read threat management settings: %s", type(exc).__name__)
            raise RuntimeError("Failed to read threat management settings") from None

    async def list_ips_suppressions(self) -> IpsSuppressions:
        """Read suppressions uncached, so an audit sees a change just made in the UI."""
        try:
            response = await self._connection.request(ApiRequest(method="get", path="/get/setting/ips_suppression"))
            if not isinstance(response, list) or len(response) != 1:
                raise ValueError("Invalid settings singleton")
            return ips_suppressions_from_controller(response[0])
        except Exception as exc:
            logger.error("Failed to read IPS suppressions: %s", type(exc).__name__)
            raise RuntimeError("Failed to read IPS suppressions; check controller compatibility") from None

    async def preview_ips_suppression_change(
        self, request: IpsSuppressionCreate | IpsSuppressionDelete
    ) -> Dict[str, Any]:
        """The signature's entries now and after the change; never writes."""
        await self._require_ips_suppression_session()
        before = await self._fresh_threat_record("ips_suppression")
        after = self._apply_suppression_change(before, request)
        return {
            "current": self._signature_entries(before, request),
            "after": self._signature_entries(after, request),
        }

    async def create_ips_suppression(self, request: IpsSuppressionCreate) -> WriteVerificationResult:
        """Suppress a signature for all traffic or for one target, save the section once, then verify."""
        return await self._write_ips_suppressions("create_ips_suppression", request)

    async def delete_ips_suppression(self, request: IpsSuppressionDelete) -> WriteVerificationResult:
        """Remove a signature's suppression or one of its targets, save the section once, then verify."""
        return await self._write_ips_suppressions("delete_ips_suppression", request)

    async def _require_ips_suppression_session(self) -> None:
        """Writing the section needs a Network session; an API key alone reads it but cannot save it."""
        message = "Changing IPS suppressions requires Network session authentication"
        try:
            ready = await self._connection.ensure_session_connected()
        except Exception as exc:
            logger.error("Failed to prepare IPS suppression session: %s", type(exc).__name__)
            raise RuntimeError(message) from None
        if not ready:
            raise RuntimeError(message)

    @staticmethod
    def _apply_suppression_change(
        record: Dict[str, Any], request: IpsSuppressionCreate | IpsSuppressionDelete
    ) -> Dict[str, Any]:
        if isinstance(request, IpsSuppressionCreate):
            return apply_suppression_create(record, request)
        return apply_suppression_delete(record, request)

    @staticmethod
    def _signature_entries(
        record: Dict[str, Any], request: IpsSuppressionCreate | IpsSuppressionDelete
    ) -> List[Dict[str, Any]]:
        return signature_suppressions(ips_suppressions_from_controller(record), request.signature_id, request.gid)

    async def _write_ips_suppressions(
        self, operation: str, request: IpsSuppressionCreate | IpsSuppressionDelete
    ) -> WriteVerificationResult:
        """Change one fresh copy of the section, post it whole, and verify the signature's entries read back."""
        await self._require_ips_suppression_session()
        before = await self._fresh_threat_record("ips_suppression")
        merged = self._apply_suppression_change(before, request)
        public_before = self._signature_entries(before, request)
        if merged == before:
            return noop_write(operation=operation, resource={"suppressions": public_before})
        wanted = self._signature_entries(merged, request)
        try:
            await self._connection.request(ApiRequest(method="post", path="/set/setting/ips_suppression", data=merged))
        except Exception as exc:
            logger.error("Failed to change IPS suppressions: %s", type(exc).__name__)
            if isinstance(exc, SettingsControllerRejection):
                return failed_write(
                    f"Controller rejected the IPS suppression change ({exc.code})",
                    operation=operation,
                )
            return failed_write(
                "IPS suppression write outcome uncertain; list suppressions before another change",
                operation=operation,
                mutation_applied=None,
                metadata={"outcome_uncertain": True},
            )
        finally:
            self._connection._invalidate_cache(f"{CACHE_PREFIX_SETTINGS}_ips_suppression_{self._connection.site}")
        try:
            after = await self._fresh_threat_record("ips_suppression")
            public_after = self._signature_entries(after, request)
        except Exception:
            return failed_write(
                "IPS suppression write outcome uncertain; readback failed",
                operation=operation,
                mutation_applied=None,
                metadata={"outcome_uncertain": True},
            )
        return verify_write(
            operation=operation,
            requested={"suppressions": wanted},
            before={"suppressions": public_before},
            after={"suppressions": public_after},
        )

    async def _fresh_threat_record(self, section: str) -> Dict[str, Any]:
        """Read a known singleton without trusting cached settings for a write."""
        if section not in {"ips", "dpi", "ips_suppression"}:
            raise ValueError("Unsupported threat management section")
        try:
            response = await self._connection.request(ApiRequest(method="get", path=f"/get/setting/{section}"))
            if (
                not isinstance(response, list)
                or len(response) != 1
                or not isinstance(response[0], dict)
                or not isinstance(response[0].get("_id"), str)
                or not response[0]["_id"]
            ):
                raise ValueError("Invalid settings singleton")
            return response[0]
        except Exception as exc:
            logger.error("Failed to read threat management record: %s", type(exc).__name__)
            raise RuntimeError("Failed to read threat management settings; check controller compatibility") from None

    async def _prepare_threat_update(self, update_data: Dict[str, Any]) -> tuple[str, Dict[str, Any], Dict[str, Any]]:
        updates = threat_management_to_controller_update(update_data)
        try:
            ready = await self._connection.ensure_session_connected()
        except Exception as exc:
            logger.error("Failed to prepare threat management session: %s", type(exc).__name__)
            raise RuntimeError("Updating threat management requires Network session authentication") from None
        if not ready:
            raise RuntimeError("Updating threat management requires Network session authentication")
        section = "ips" if set(updates) & {"ips_mode", "enabled_categories"} else "dpi"
        before = await self._fresh_threat_record(section)
        supported = None
        if section == "ips" and updates.get("ips_mode", before.get("ips_mode")) != "disabled":
            memory = before.get("memory_optimized")
            if type(memory) is not bool:
                raise ThreatManagementValidationError(
                    "Cannot validate IPS categories: controller memory optimization state is unknown"
                )
            try:
                rows = await self._connection.request(
                    ApiRequestV2(
                        method="get",
                        path=f"/settings/ips/available-categories?memoryOptimized={str(memory).lower()}",
                    )
                )
                if (
                    not isinstance(rows, list)
                    or not rows
                    or any(
                        not isinstance(row, dict) or not isinstance(row.get("value"), str) or not row["value"]
                        for row in rows
                    )
                ):
                    raise ValueError("Invalid category catalog")
                supported = {row["value"] for row in rows}
            except Exception as exc:
                logger.error("Failed to read IPS category catalog: %s", type(exc).__name__)
                raise RuntimeError("Cannot validate IPS categories; check controller catalog support") from None
        return section, before, merge_threat_management_update(updates, before, supported)

    @staticmethod
    def _public_threat_record(section: str, record: Dict[str, Any]) -> Dict[str, Any]:
        model = threat_management_from_controller(**{section: record}).model_dump()
        keys = (
            {"ips_mode", "enabled", "advanced_filtering_preference", "enabled_categories", "enabled_networks"}
            if section == "ips"
            else {"traffic_identification_enabled", "device_fingerprinting_enabled"}
        )
        return {key: value for key, value in model.items() if key in keys}

    async def preview_threat_management_settings(self, update_data: Dict[str, Any]) -> Dict[str, Any]:
        """Return validated public before/after state; never write during preview."""
        section, before, updates = await self._prepare_threat_update(update_data)
        after = {**before, **updates}
        return {
            "section": section,
            "current": self._public_threat_record(section, before),
            "after": self._public_threat_record(section, after),
        }

    async def update_threat_management_settings(self, update_data: Dict[str, Any]) -> WriteVerificationResult:
        """Merge into one fresh settings record, save once, then verify persistence."""
        operation = "update_threat_management_settings"
        if not threat_management_to_controller_update(update_data):
            return noop_write(operation=operation)
        section, before, updates = await self._prepare_threat_update(update_data)
        public_before = self._public_threat_record(section, before)
        if all(type(before.get(key)) is type(value) and before.get(key) == value for key, value in updates.items()):
            return noop_write(operation=operation, resource=public_before)
        merged = deepcopy(before)
        merged.update(updates)
        try:
            await self._connection.request(ApiRequest(method="post", path=f"/set/setting/{section}", data=merged))
        except Exception as exc:
            logger.error("Failed to update threat management: %s", type(exc).__name__)
            if isinstance(exc, SettingsControllerRejection):
                return failed_write(f"Controller rejected threat management update ({exc.code})", operation=operation)
            return failed_write(
                "Threat management write outcome uncertain; inspect settings before another update",
                operation=operation,
                mutation_applied=None,
                metadata={"outcome_uncertain": True},
            )
        finally:
            self._connection._invalidate_cache(f"{CACHE_PREFIX_SETTINGS}_{section}_{self._connection.site}")
        try:
            after = await self._fresh_threat_record(section)
        except Exception:
            return failed_write(
                "Threat management write outcome uncertain; readback failed",
                operation=operation,
                mutation_applied=None,
                metadata={"outcome_uncertain": True},
            )
        public_after = self._public_threat_record(section, after)
        public_wanted = self._public_threat_record(section, merged)
        # Category/network order is not meaningful. Automatic category selection
        # is controller-owned; protected network membership must still be preserved.
        if section == "ips" and merged.get("advanced_filtering_preference") == "auto":
            public_wanted.pop("enabled_categories", None)

        def comparison(record: Dict[str, Any]) -> Dict[str, Any]:
            return {
                key: sorted(value)
                if key in {"enabled_categories", "enabled_networks"} and isinstance(value, list)
                else value
                for key, value in record.items()
            }

        result = verify_write(
            operation=operation,
            requested=comparison(public_wanted),
            before=comparison(public_before),
            after=comparison(public_after),
        )
        targeted = set(updates)
        if section == "ips":
            targeted.add("enabled")
        else:
            names = {
                "enabled": "traffic_identification_enabled",
                "fingerprintingEnabled": "device_fingerprinting_enabled",
            }
            targeted = {names[key] for key in updates}
        collateral = sorted((set(result.dropped_fields) | set(result.coerced_fields)) - targeted)
        if collateral:
            result = replace(
                result,
                error=(
                    "Controller accepted the threat management update but also changed preserved field(s): "
                    + ", ".join(collateral)
                    + ". The mutation was not rolled back; inspect details_after_attempt before another update."
                ),
                metadata={"collateral_changed_fields": collateral},
            )
        # Never expose controller secrets or unknown settings, even when redaction is disabled.
        return replace(result, resource=public_after)

    async def get_threat_posture(self, period: str = "DAY") -> ThreatPosture:
        """Read a CyberSecure summary and gateway signatures using the Network session."""
        if period not in ("HOUR", "DAY", "WEEK", "MONTH") or type(period) is not str:
            raise ValueError("Invalid threat posture period; use HOUR, DAY, WEEK, or MONTH")
        try:
            session_ready = await self._connection.ensure_session_connected()
        except Exception as exc:
            logger.error("Failed to prepare threat posture session: %s", type(exc).__name__)
            raise RuntimeError("Failed to prepare Network session for threat posture") from None
        if not session_ready:
            raise RuntimeError("Threat posture requires Network session authentication")
        try:
            summary = await self._connection.request(
                ApiRequestV2(method="get", path=f"/cybersecure/summary?period={period}")
            )
        except Exception as exc:
            logger.error("Failed to request threat posture summary: %s", type(exc).__name__)
            raise RuntimeError("Failed to read threat posture summary; check Network session and controller") from None
        if not isinstance(summary, list) or len(summary) != 1 or not isinstance(summary[0], dict):
            logger.error("Failed to read threat posture summary: unexpected envelope")
            raise RuntimeError("Unexpected threat posture summary response; check controller compatibility")
        try:
            if self._connection.controller is None:
                raise RuntimeError("Network controller session unavailable")
            if await self._connection.refresh_handler("devices") is False:
                raise UniFiMalformedResponseError("Unexpected response shape from /stat/device")
            controller = self._connection.controller
            if controller is None:
                raise RuntimeError("Network controller session unavailable")
            devices = list(controller.devices.values())
            return threat_posture_from_controller(period, summary[0], devices)
        except Exception as exc:
            logger.error("Failed to read threat posture: %s", type(exc).__name__)
            raise RuntimeError(
                "Failed to read threat posture; check Network session and controller compatibility"
            ) from None

    async def check_firmware_updates(self) -> Dict[str, Any]:
        """Check for firmware updates for devices."""
        try:
            api_request = ApiRequest(
                method="get",
                path=f"/api/s/{self._connection.site}/stat/fwupdate/latest-version",
            )
            response = await self._connection.request(api_request)
            if isinstance(response, list) and len(response) > 0:
                return response[0] if isinstance(response[0], dict) else {}
            elif isinstance(response, dict):
                return response
            return {}
        except Exception as e:
            logger.error("Error checking firmware updates: %s", e)
            raise

    async def upgrade_controller(self) -> bool:
        """Upgrade the controller to the latest version (requires confirmation)."""
        logger.warning("Initiating controller upgrade. This is a potentially disruptive operation.")
        try:
            api_request = ApiRequest(method="post", path="/cmd/system", data={"cmd": "upgrade"})
            response = await self._connection.request(api_request)

            success = isinstance(response, dict) and response.get("meta", {}).get("rc") == "ok"
            if success:
                logger.info("Controller upgrade initiated successfully.")
                self._connection._initialized = False
            else:
                logger.error("Error initiating controller upgrade: %s", response)

            return success
        except Exception as e:
            logger.error("Error upgrading controller: %s", e)
            raise

    async def reboot_controller(self) -> bool:
        """Reboot the controller (requires confirmation)."""
        logger.warning("Initiating controller reboot. This is a potentially disruptive operation.")
        try:
            api_request = ApiRequest(method="post", path="/cmd/system", data={"cmd": "reboot"})
            response = await self._connection.request(api_request)

            success = isinstance(response, dict) and response.get("meta", {}).get("rc") == "ok"
            if success:
                logger.info("Controller reboot initiated successfully.")
                self._connection._initialized = False
            else:
                logger.error("Error initiating controller reboot: %s", response)

            return success
        except Exception as e:
            logger.error("Error rebooting controller: %s", e)
            raise

    async def get_settings(self, section: str) -> List[Dict[str, Any]]:  # API returns list
        """Get system settings for a specific section.

        Args:
            section: Settings section (e.g., "super", "guest_access", "mgmt")

        Returns:
            List containing the settings dictionary (usually just one element)
        """
        cache_key = f"{CACHE_PREFIX_SETTINGS}_{section}_{self._connection.site}"
        cached_data = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            # An empty section reads every section.
            path = f"/get/setting/{object_id(section, 'settings section')}" if section else "/get/setting/"
            api_request = ApiRequest(method="get", path=path)
            response = await self._connection.request(api_request)
            settings_list = response if isinstance(response, list) else []
            self._connection._update_cache(cache_key, settings_list)
            return settings_list
        except Exception as e:
            logger.error("Error getting %s settings: %s", section, type(e).__name__)
            raise

    async def update_settings(self, section: str, settings_data: Dict[str, Any]) -> bool:
        """Update system settings for a specific section.

        Args:
            section: Settings section (e.g., "super", "guest_access", "mgmt")
            settings_data: Dictionary with updated settings (should include _id if modifying existing)

        Returns:
            bool: True if successful, False otherwise
        """
        try:
            current_settings_list = await self.get_settings(section)
            if not current_settings_list or not isinstance(current_settings_list[0], dict):
                logger.warning(
                    "Could not get current settings for section '%s' to update, proceeding without _id check.", section
                )
                settings_id = None
            else:
                settings_id = current_settings_list[0].get("_id")

            if "_id" not in settings_data and settings_id:
                settings_data["_id"] = settings_id
            elif "_id" not in settings_data:
                logger.warning(
                    "Attempting to update settings section '%s' without an _id. This might not work as expected.",
                    section,
                )

            if "key" not in settings_data:
                settings_data["key"] = section

            endpoint = f"/set/setting/{object_id(section, 'settings section')}"

            api_request = ApiRequest(method="put", path=endpoint, data=settings_data)
            response = await self._connection.request(api_request)

            self._connection._invalidate_cache(f"{CACHE_PREFIX_SETTINGS}_{section}_{self._connection.site}")

            success = isinstance(response, dict) and response.get("meta", {}).get("rc") == "ok"
            if not success and isinstance(response, list) and len(response) > 0:
                success = True

            if success:
                logger.info("%s settings updated successfully", section)
            else:
                # Controller-only secrets in a response cannot be scrubbed using
                # the submitted values. Keep the response out of logs entirely.
                logger.error("Error updating %s settings: controller rejected update", section)

            return success
        except Exception as e:
            # The transport scrubs its own errors; repeat here so the manager
            # holds the contract on its own.
            sanitize_exception(e, collect_secret_values(settings_data))
            logger.error("Error updating %s settings: %s", section, type(e).__name__)
            raise

    async def get_network_health(self) -> List[Dict[str, Any]]:
        """Return a summary of the controller network health.

        The official UniFi Network controller exposes a convenient endpoint that aggregates
        overall health information (WAN connectivity, number of devices, users, etc.) at
        `/stat/health`.  Unlike other ``/stat/*`` endpoints that wrap a single dict in a list,
        this endpoint returns a **multi-element list** — one dict per subsystem (wan, lan,
        wlan, vpn, etc.).

        This helper wraps that call and caches the result for a short period because the data
        is fairly volatile but still expensive to compute for the controller.
        """

        cache_key = f"health_{self._connection.site}"
        cached_data: Optional[List[Dict[str, Any]]] = self._connection.get_cached(cache_key, timeout=10)
        if cached_data is not None:
            return cached_data

        try:
            api_request = ApiRequest(
                method="get",
                path="/stat/health",
            )
            response = await self._connection.request(api_request)

            if isinstance(response, list):
                health = response
            elif isinstance(response, dict):
                health = [response]
            else:
                health = []

            self._connection._update_cache(cache_key, health, timeout=10)
            return health
        except Exception as e:
            logger.error("Error getting network health: %s", e)
            raise

    async def get_site_settings(self) -> Dict[str, Any]:
        """Retrieve all site-level configuration sections in a single response.

        UniFi exposes site-level settings as a flat collection of section
        objects (one per subsystem: ``super_identity``, ``country``, ``mgmt``,
        ``locale``, ``ntp``, ``connectivity``, ``guest_access``, ``snmp``,
        and ~35 others). The controller does **not** expose a single
        aggregated "site" section — fetching ``/get/setting/site`` returns
        ``api.err.Invalid``.

        This method fetches the unfiltered ``/get/setting`` endpoint and
        returns a dict keyed by each section's ``key`` discriminator so
        callers can index directly (e.g. ``result["super_identity"]["name"]``).
        ``raw`` retains the original list for callers that need ordering or
        sections without a ``key`` field.
        """
        try:
            settings_list = await self.get_settings("")
            keyed: Dict[str, Any] = {}
            for entry in settings_list:
                if isinstance(entry, dict):
                    section_key = entry.get("key")
                    if section_key:
                        keyed[section_key] = entry
            return {"raw": settings_list, "sections": keyed}
        except Exception as e:
            logger.error("Error getting site settings: %s", e)
            raise

    async def get_sites(self) -> List[Site]:  # Changed return type
        """Get a list of all sites in the controller."""
        cache_key = CACHE_PREFIX_SITES
        cached_data: Optional[List[Site]] = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            api_request = ApiRequest(method="get", path="/api/self/sites")
            response = await self._connection.request(api_request)
            sites_data = response if isinstance(response, list) else []
            sites: List[Site] = [Site(raw_site) for raw_site in sites_data]
            self._connection._update_cache(cache_key, sites)
            return sites
        except Exception as e:
            logger.error("Error getting sites: %s", e)
            raise

    async def get_site_details(self, site_identifier: str) -> Optional[Site]:  # Changed return type
        """Get detailed information for a specific site by ID, name, or description.

        Args:
            site_identifier: ID (_id), name, or description (desc) of the site.

        Returns:
            Site object if found, None otherwise.
        """
        sites = await self.get_sites()
        site: Optional[Site] = next(
            (
                s
                for s in sites
                if s.site_id == site_identifier  # Use site_id property
                or s.name == site_identifier
                or s.description == site_identifier
            ),
            None,
        )

        if not site:
            logger.warning("Site '%s' not found.", site_identifier)
        return site

    async def get_current_site(self) -> Optional[Site]:  # Changed return type
        """Get information about the currently configured site for the connection."""
        return await self.get_site_details(self._connection.site)

    async def create_site(self, name: str, description: Optional[str] = None) -> Optional[Site]:  # Changed return type
        """Create a new site.

        Args:
            name: Name for the new site (will be formatted: lowercase, underscores).
            description: Optional description for the site.

        Returns:
            The created site data if successful, None otherwise.
        """
        try:
            formatted_name = name.lower().replace(" ", "_").replace("-", "_")
            site_desc = description or name

            sites = await self.get_sites()
            if any(s.name == formatted_name for s in sites):
                logger.error("Site with internal name '%s' already exists", formatted_name)
                return None
            if any(s.description == site_desc for s in sites):
                logger.warning(
                    "Site with description '%s' already exists, but proceeding with unique internal name.", site_desc
                )

            payload = {"cmd": "add-site", "name": formatted_name, "desc": site_desc}

            api_request = ApiRequest(method="post", path="/cmd/sitemgr", data=payload)
            response = await self._connection.request(api_request)

            self._connection._invalidate_cache(CACHE_PREFIX_SITES)

            if isinstance(response, dict) and response.get("meta", {}).get("rc") == "ok":
                logger.info("Site '%s' (internal: '%s') created successfully.", site_desc, formatted_name)
                await asyncio.sleep(1.5)
                new_site_details: Optional[Site] = await self.get_site_details(formatted_name)
                if not new_site_details:
                    logger.warning("Could not fetch details of newly created site immediately.")
                return new_site_details
            else:
                logger.error("Error creating site: %s", response)
                return None
        except Exception as e:
            logger.error("Error creating site '%s': %s", name, e)
            raise

    async def update_site(self, site_id: str, description: str) -> bool:
        """Update a site's description.
        Note: Changing the internal 'name' of a site is usually not supported or advised.

        Args:
            site_id: _id of the site to update.
            description: New description for the site.

        Returns:
            bool: True if successful, False otherwise.
        """
        try:
            site = await self.get_site_details(site_id)
            if not site:
                logger.warning("Site '%s' not found.", site_id)
                return False
            site_internal_id = site.site_id
            if not site_internal_id:
                logger.error("Site found for '%s' but has no _id property.", site_id)
                return False

            payload = {
                "cmd": "update-site",
                "site": site_internal_id,
                "desc": description,
            }

            api_request = ApiRequest(method="post", path="/cmd/sitemgr", data=payload)
            response = await self._connection.request(api_request)

            self._connection._invalidate_cache(CACHE_PREFIX_SITES)

            success = isinstance(response, dict) and response.get("meta", {}).get("rc") == "ok"
            if success:
                logger.info("Site %s description updated successfully.", site_id)
            else:
                logger.error("Error updating site %s: %s", site_id, response)

            return success
        except Exception as e:
            logger.error("Error updating site %s: %s", site_id, e)
            raise

    async def delete_site(self, site_id: str) -> bool:
        """Delete a site.

        Args:
            site_id: _id of the site to delete.

        Returns:
            bool: True if successful, False otherwise.
        """
        try:
            site = await self.get_site_details(site_id)
            if not site:
                return False
            site_internal_id = site.site_id
            if not site_internal_id:
                logger.error("Site found for '%s' but has no _id property.", site_id)
                return False

            # Don't allow deleting the default site
            if site.name == "default":
                logger.error("Cannot delete the default site.")
                return False

            payload = {
                "cmd": "delete-site",
                "site": site_internal_id,  # API requires _id
            }

            api_request = ApiRequest(method="post", path="/cmd/sitemgr", data=payload)
            response = await self._connection.request(api_request)

            self._connection._invalidate_cache(CACHE_PREFIX_SITES)

            success = isinstance(response, dict) and response.get("meta", {}).get("rc") == "ok"
            if success:
                logger.info("Site %s deleted successfully.", site_id)
                # If deleting the current site, switch back to default?
                if self._connection.site == site.name:
                    logger.warning(
                        "Deleted the current site '%s'. Consider switching to another site (e.g., default).",
                        self._connection.site,
                    )
                    # Optionally switch automatically: await self.switch_site("default")
            else:
                logger.error("Error deleting site %s: %s", site_id, response)

            return success
        except Exception as e:
            logger.error("Error deleting site %s: %s", site_id, e)
            raise

    async def switch_site(self, site_identifier: str) -> bool:
        """Switch the active site for the connection manager.

        Args:
            site_identifier: ID (_id), name, or description of the site to switch to.

        Returns:
            bool: True if site switch was successful, False otherwise.
        """
        try:
            site = await self.get_site_details(site_identifier)
            if not site:
                return False

            site_name = site.name
            if not site_name:
                logger.error("Site identified by '%s' has no internal name, cannot switch.", site_identifier)
                return False

            await self._connection.set_site(site_name)
            return True
        except Exception as e:
            logger.error("Error switching to site '%s': %s", site_identifier, e)
            raise

    async def get_admin_users(self) -> List[Dict[str, Any]]:
        """Get a list of admin users for the controller."""
        cache_key = CACHE_PREFIX_ADMINS
        cached_data = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            api_request = ApiRequest(method="get", path="/api/stat/admin")
            response = await self._connection.request(api_request)
            admins = response if isinstance(response, list) else []
            self._connection._update_cache(cache_key, admins)
            return admins
        except Exception as e:
            logger.error("Error getting admin users: %s", e)
            raise

    async def get_admin_user_details(self, user_identifier: str) -> Optional[Dict[str, Any]]:
        """Get detailed information for a specific admin user by ID or name.

        Args:
            user_identifier: ID (_id) or name of the admin user.

        Returns:
            Admin user dictionary if found, None otherwise.
        """
        admin_users = await self.get_admin_users()
        user = next(
            (u for u in admin_users if u.get("_id") == user_identifier or u.get("name") == user_identifier),
            None,
        )
        if not user:
            logger.warning("Admin user '%s' not found.", user_identifier)
        return user

    async def create_admin_user(
        self,
        name: str,
        password: str,
        email: Optional[str] = None,
        is_super: bool = False,
        site_access: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Create a new admin user.

        Args:
            name: Username for the new admin.
            password: Password for the new admin.
            email: Optional email for the admin.
            is_super: Whether the user is a super admin.
            site_access: List of site _ids the user has access to (if not super admin).

        Returns:
            The created admin user data if successful, None otherwise.
        """
        try:
            admin_users = await self.get_admin_users()
            if any(u.get("name") == name for u in admin_users):
                logger.error("Admin user with name '%s' already exists", name)
                return None

            payload = {
                "cmd": "create-admin",
                "name": name,
                "x_password": password,
                "email": email or "",
                "is_super": is_super,
            }

            if not is_super and site_access is not None:
                payload["site_access"] = site_access
            elif not is_super:
                logger.warning(
                    "Creating non-super admin '%s' without site_access. They may have no site access initially.", name
                )

            api_request = ApiRequest(method="post", path="/cmd/sitemgr", data=payload)
            response = await self._connection.request(api_request)

            self._connection._invalidate_cache(CACHE_PREFIX_ADMINS)

            if isinstance(response, dict) and response.get("meta", {}).get("rc") == "ok":
                logger.info("Admin user '%s' created successfully.", name)
                self._connection._invalidate_cache(CACHE_PREFIX_ADMINS)
                created_user_data = None
                if "data" in response and isinstance(response["data"], list) and len(response["data"]) > 0:
                    created_user_data = response["data"][0]
                if created_user_data:
                    return created_user_data  # Return the dict

                logger.warning("Admin user creation reported success, but could not extract details.")
                return {"success": True}  # Return simple success dict
            else:
                logger.error("Error creating admin user '%s': %s", name, response)
                return None
        except Exception as e:
            logger.error("Error creating admin user '%s': %s", name, e)
            raise

    async def update_admin_user(
        self,
        user_id: str,
        name: Optional[str] = None,
        password: Optional[str] = None,
        email: Optional[str] = None,
        is_super: Optional[bool] = None,
        site_access: Optional[List[str]] = None,
    ) -> bool:
        """Update an admin user.

        Args:
            user_id: _id of the admin user to update.
            name: New username.
            password: New password.
            email: New email.
            is_super: New super admin status.
            site_access: New list of site _ids the user has access to.

        Returns:
            bool: True if successful, False otherwise.
        """
        try:
            user = await self.get_admin_user_details(user_id)
            if not user:
                return False
            admin_internal_id = user.get("_id")
            if not admin_internal_id:
                logger.error("Admin user found for '%s' but has no _id.", user_id)
                return False

            payload = {"cmd": "update-admin", "admin_id": admin_internal_id}
            if name is not None:
                if name != user.get("name"):
                    admins = await self.get_admin_users()
                    if any(u.get("name") == name and u.get("_id") != admin_internal_id for u in admins):
                        logger.error("Cannot rename admin: Username '%s' already exists.", name)
                        return False
                payload["name"] = name
            if password is not None:
                payload["x_password"] = password
            if email is not None:
                payload["email"] = email
            if is_super is not None:
                payload["is_super"] = is_super
            if site_access is not None:
                current_is_super = user.get("is_super", False) if is_super is None else is_super
                if not current_is_super:
                    payload["site_access"] = site_access
                else:
                    logger.info("Ignoring site_access update for super admin.")

            if len(payload) <= 2:  # Only cmd and admin_id
                logger.warning("No fields provided to update for admin user %s", user_id)
                return False

            api_request = ApiRequest(method="post", path="/cmd/sitemgr", data=payload)
            response = await self._connection.request(api_request)

            self._connection._invalidate_cache(CACHE_PREFIX_ADMINS)

            success = isinstance(response, dict) and response.get("meta", {}).get("rc") == "ok"
            if success:
                logger.info("Admin user %s updated successfully.", user_id)
                self._connection._invalidate_cache(CACHE_PREFIX_ADMINS)
                return True
            else:
                logger.error("Error updating admin user %s: %s", user_id, response)
                return False
        except Exception as e:
            logger.error("Error updating admin user %s: %s", user_id, e)
            raise

    async def delete_admin_user(self, user_id: str) -> bool:
        """Delete an admin user.

        Args:
            user_id: _id of the admin user to delete.

        Returns:
            bool: True if successful, False otherwise.
        """
        try:
            user = await self.get_admin_user_details(user_id)
            if not user:
                return False
            admin_internal_id = user.get("_id")
            if not admin_internal_id:
                logger.error("Admin user found for '%s' but has no _id.", user_id)
                return False

            if user.get("name") == self._connection.username:
                logger.error("Cannot delete the currently configured admin user for this connection.")
                return False

            api_request = ApiRequest(method="delete", path=f"/api/stat/admin/{object_id(user_id, 'admin user')}")
            response = await self._connection.request(api_request)

            success = isinstance(response, dict) and response.get("meta", {}).get("rc") == "ok"
            if success:
                logger.info("Admin user %s deleted successfully.", user_id)
                self._connection._invalidate_cache(CACHE_PREFIX_ADMINS)
                return True
            else:
                logger.error("Error deleting admin user %s: %s", user_id, response)
                return False
        except Exception as e:
            logger.error("Error deleting admin user %s: %s", user_id, e)
            raise

    async def invite_admin_user(
        self,
        email: str,
        is_super: bool = False,
        site_access: Optional[List[str]] = None,
    ) -> bool:
        """Send an invite to a new admin user.

        Args:
            email: Email address to send the invite to.
            is_super: Whether the invited user should be a super admin.
            site_access: List of site _ids the user will have access to.

        Returns:
            bool: True if successful, False otherwise.
        """
        try:
            payload = {
                "cmd": "invite-admin",
                "email": email,
                "for_super": is_super,
            }
            if site_access:
                logger.warning("Site access payload structure for invite is assumed, verify API requirements.")

            api_request = ApiRequest(method="post", path="/cmd/sitemgr", data=payload)
            response = await self._connection.request(api_request)

            success = isinstance(response, dict) and response.get("meta", {}).get("rc") == "ok"
            if success:
                logger.info("Admin invitation sent successfully to %s.", email)
                return True
            else:
                logger.error("Error sending admin invitation to %s: %s", email, response)
                return False
        except Exception as e:
            logger.error("Error inviting admin user %s: %s", email, e)
            raise

    async def get_current_admin_user(self) -> Optional[Dict[str, Any]]:  # Keep as Dict
        """Get information about the currently logged in admin user (based on connection username)."""
        return await self.get_admin_user_details(self._connection.username)
