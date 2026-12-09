import copy
import logging
from dataclasses import replace
from typing import Any, Dict, List, Optional

from aiounifi.errors import Forbidden, NoPermission, TwoFaTokenRequired, Unauthorized
from aiounifi.models.api import ApiRequest
from aiounifi.models.device import Device

from unifi_core.exceptions import UniFiMalformedResponseError, UniFiNotFoundError, UniFiValidationError
from unifi_core.mac import looks_like_mac, mac_equal, normalize_mac
from unifi_core.network.managers.connection_manager import (
    ConnectionManager,
    controller_error_code,
    response_status,
)
from unifi_core.network.managers.event_manager import _legacy_rows
from unifi_core.network.models.devices import (
    OUTDOOR_MODES,
    antenna_change,
    device_disable_refusal,
    ip_settings_change,
    ip_settings_view,
    management_network_change,
    management_uplink_check,
    normalize_radio_channel,
    normalize_radio_ht,
)
from unifi_core.network.reachability import assess_device_ip, assess_outlet, assess_radio, read_topology
from unifi_core.request_paths import object_id
from unifi_core.write_verification import WriteVerificationResult, failed_write, noop_write, verify_write

logger = logging.getLogger("unifi-network-mcp")

CACHE_PREFIX_DEVICES = "devices"
CACHE_PREFIX_ROGUE_APS = "rogue_aps"
CACHE_PREFIX_RF_SCAN = "rf_scan"
CACHE_PREFIX_CHANNELS = "available_channels"
_ANTENNA_KEYS = ("id", "name", "default")


class DeviceManager:
    """Manages device-related operations on the Unifi Controller."""

    def __init__(self, connection_manager: ConnectionManager):
        """Initialize the Device Manager.

        Args:
            connection_manager: The shared ConnectionManager instance.
        """
        self._connection = connection_manager

    async def get_devices(self) -> List[Device | dict[str, Any]]:
        """Get list of devices for the current site."""
        if getattr(self._connection, "has_api_key", False) is True:
            await self._connection.initialize()
            if self._connection.integration_inventory_only:
                return await self._connection.public_inventory("devices")
        if not await self._connection.ensure_connected() or not self._connection.controller:
            raise ConnectionError("Not connected to controller")
        cache_key = f"{CACHE_PREFIX_DEVICES}_{self._connection.site}"
        cached_data: Optional[List[Device]] = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            if await self._connection.refresh_handler("devices") is False:
                raise UniFiMalformedResponseError("Unexpected response shape from /stat/device")
            devices: List[Device] = list(self._connection.controller.devices.values())
            self._connection._update_cache(cache_key, devices)
            return devices
        except Exception as e:
            logger.error("Error getting devices: %s", type(e).__name__)
            raise

    async def get_device_details(self, device_mac: str) -> Device:
        """Get detailed information for a specific device by MAC address.

        Raises:
            UniFiNotFoundError: If the device does not exist.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        devices = await self.get_devices()
        if getattr(self._connection, "integration_inventory_only", False) is True:
            from unifi_core.exceptions import UniFiAuthError

            raise UniFiAuthError(
                "Full device details and device mutations require Network session authentication on this controller."
            )
        device: Optional[Device] = next((d for d in devices if mac_equal(d.mac, device_mac)), None)
        if device is None:
            raise UniFiNotFoundError("device", device_mac)
        return device

    async def get_device_by_identifier(self, identifier: str) -> Device:
        """Get a device by MAC address or by the ``_id`` the device list reports.

        A MAC-shaped identifier takes :meth:`get_device_details` unchanged.
        Anything else is matched exactly against each listed device's ``_id``
        (an ObjectId, or a UUID on Network 11) and then looked up by that
        device's MAC, so both forms return the same record.

        Raises:
            UniFiNotFoundError: No device has this MAC or ``_id``; the error
                names the identifier as given.
        """
        if looks_like_mac(identifier):
            return await self.get_device_details(identifier)
        for device in await self.get_devices():
            raw = getattr(device, "raw", device)
            if isinstance(raw, dict) and raw.get("_id") == identifier and raw.get("mac"):
                return await self.get_device_details(raw["mac"])
        raise UniFiNotFoundError("device", identifier)

    async def reboot_device(self, device_mac: str) -> bool:
        """Reboot a device by MAC address.

        Raises:
            UniFiNotFoundError: If the device does not exist.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        await self.get_device_details(device_mac)  # existence check; raises on miss
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/devmgr",
                data={"mac": device_mac, "cmd": "restart"},
            )
            await self._connection.request(api_request)
            logger.info("Reboot command sent for device [redacted]")
            self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)
            return True
        except Exception as e:
            logger.error("Error rebooting device [redacted]: %s", type(e).__name__)
            raise

    async def rename_device(self, device_mac: str, name: str) -> bool:
        """Rename a device.

        Raises:
            UniFiNotFoundError: If the device does not exist.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        try:
            device = await self.get_device_details(device_mac)  # raises on miss
            if "_id" not in device.raw:
                logger.error("Cannot rename device [redacted]: missing _id in raw payload.")
                return False
            device_id = device.raw["_id"]

            api_request = ApiRequest(
                method="put", path=f"/rest/device/{object_id(device_id, 'device')}", data={"name": name}
            )
            await self._connection.request(api_request)
            logger.info("Rename command sent for device [redacted] to '[redacted]'")
            self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)
            return True
        except Exception as e:
            logger.error("Error renaming device [redacted] to '[redacted]': %s", type(e).__name__)
            raise

    async def adopt_device(self, device_mac: str) -> bool:
        """Adopt a device by MAC address.

        Raises:
            UniFiNotFoundError: If the device does not exist.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        await self.get_device_details(device_mac)  # existence check; raises on miss
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/devmgr",
                data={"mac": device_mac, "cmd": "adopt"},
            )
            await self._connection.request(api_request)
            logger.info("Adopt command sent for device [redacted]")
            self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)
            return True
        except Exception as e:
            logger.error("Error adopting device [redacted]: %s", type(e).__name__)
            raise

    async def upgrade_device(self, device_mac: str) -> bool:
        """Start firmware upgrade for a device by MAC address.

        Raises:
            UniFiNotFoundError: If the device does not exist.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        await self.get_device_details(device_mac)  # existence check; raises on miss
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/devmgr",
                data={"mac": device_mac, "cmd": "upgrade"},
            )
            await self._connection.request(api_request)
            logger.info("Upgrade command sent for device [redacted]")
            self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)
            return True
        except Exception as e:
            logger.error("Error upgrading device [redacted]: %s", type(e).__name__)
            raise

    async def locate_device(self, device_mac: str, enabled: bool = True) -> bool:
        """Enable or disable device locate (LED blinking).

        Args:
            device_mac: MAC address of the device.
            enabled: True to start blinking, False to stop.

        Returns:
            True on success, False on failure.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        try:
            cmd = "set-locate" if enabled else "unset-locate"
            api_request = ApiRequest(
                method="post",
                path="/cmd/devmgr",
                data={"cmd": cmd, "mac": device_mac},
            )
            await self._connection.request(api_request)
            logger.info("Locate %s for device [redacted]", "enabled" if enabled else "disabled")
            return True
        except Exception as e:
            logger.error("Error setting locate mode on device [redacted]: %s", type(e).__name__)
            raise

    async def force_provision(self, device_mac: str) -> bool:
        """Force re-provision a device.

        Args:
            device_mac: MAC address of the device.

        Returns:
            True on success, False on failure.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/devmgr",
                data={"cmd": "force-provision", "mac": device_mac},
            )
            await self._connection.request(api_request)
            logger.info("Force provision command sent for device [redacted]")
            return True
        except Exception as e:
            logger.error("Error force provisioning device [redacted]: %s", type(e).__name__)
            raise

    async def get_device_radio(self, device_mac: str) -> Optional[Dict[str, Any]]:
        """Get focused radio configuration and live stats for a device with radios.

        Returns None if the device exists but has no radios.

        Raises:
            UniFiNotFoundError: If the device does not exist.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        device = await self.get_device_details(device_mac)  # raises on miss
        if "radio_table" not in device.raw:
            return None

        stats_by_name: Dict[str, Dict[str, Any]] = {s["name"]: s for s in device.raw.get("radio_table_stats", [])}
        radios: List[Dict[str, Any]] = []
        for radio in device.raw.get("radio_table", []):
            entry: Dict[str, Any] = {
                "name": radio.get("name"),
                "radio": radio.get("radio"),
                "channel": normalize_radio_channel(radio.get("channel")),
                "ht": normalize_radio_ht(radio.get("ht")),
                "tx_power_mode": radio.get("tx_power_mode"),
                "tx_power": radio.get("tx_power"),
                "min_rssi_enabled": radio.get("min_rssi_enabled"),
                "min_rssi": radio.get("min_rssi"),
                "max_txpower": radio.get("max_txpower"),
                "min_txpower": radio.get("min_txpower"),
                "has_dfs": radio.get("has_dfs"),
                "nss": radio.get("nss"),
                "is_11ax": radio.get("is_11ax", False),
                "is_11be": radio.get("is_11be", False),
            }
            if "antenna_id" in radio:
                entry["antenna_id"] = radio.get("antenna_id")
            if stats := stats_by_name.get(radio.get("name", "")):
                entry["current_tx_power"] = stats.get("tx_power")
                entry["current_channel"] = normalize_radio_channel(stats.get("channel"))
                entry["cu_total"] = stats.get("cu_total")
                entry["cu_self_tx"] = stats.get("cu_self_tx")
                entry["cu_self_rx"] = stats.get("cu_self_rx")
                entry["satisfaction"] = stats.get("satisfaction")
                entry["num_sta"] = stats.get("num_sta")
                entry["tx_retries"] = stats.get("tx_retries")
                entry["tx_packets"] = stats.get("tx_packets")
            radios.append(entry)

        result: Dict[str, Any] = {
            "mac": device_mac,
            "name": device.raw.get("name", device.raw.get("model", "Unknown")),
            "model": device.raw.get("model", ""),
            "radios": radios,
        }
        antennas = [option for option in device.raw.get("antenna_table") or [] if isinstance(option, dict)]
        if antennas:
            # Each option's gain is keyed per radio (wifi0_gain, ...); keep them all.
            result["antennas"] = [
                {key: value for key, value in option.items() if key in _ANTENNA_KEYS or key.endswith("_gain")}
                for option in antennas
            ]
        return result

    async def preview_radio_antenna(self, device_mac: str, antenna_id: int) -> Dict[str, Any]:
        """Check a device-wide antenna choice and describe it, without writing.

        Returns :func:`antenna_change` for the device's current record.

        Raises:
            UniFiNotFoundError: If the device does not exist.
            UniFiValidationError: The device has no antenna_table, or the id is
                not one of its antennas.
        """
        device = await self.get_device_details(device_mac)  # raises on miss
        try:
            return antenna_change(device.raw, antenna_id)
        except ValueError as e:
            raise UniFiValidationError(str(e)) from None

    @staticmethod
    def _radio_entry(device_raw: Dict[str, Any], radio_id: str) -> Optional[Dict[str, Any]]:
        return next(
            (e for e in device_raw.get("radio_table", []) if e.get("radio") == radio_id or e.get("name") == radio_id),
            None,
        )

    async def assess_radio_update(self, device_mac: str, radio_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        """The ``reachability`` block for a radio change (:func:`assess_radio`).

        The minimum-RSSI threshold judged is the one the radio ends up with:
        the update's values over the radio's current ones.

        Raises:
            UniFiNotFoundError: If the device does not exist.
            UniFiValidationError: The threshold would disconnect a mesh device uplinking through this radio.
        """
        device = await self.get_device_details(device_mac)  # raises on miss
        entry = self._radio_entry(device.raw, radio_id) or {}
        effective = dict(updates)
        if "min_rssi_enabled" in updates or "min_rssi" in updates:
            effective["min_rssi_enabled"] = updates.get("min_rssi_enabled", entry.get("min_rssi_enabled"))
            effective["min_rssi"] = updates.get("min_rssi", entry.get("min_rssi"))
        band = entry.get("radio") or (radio_id if radio_id in ("na", "ng", "6e") else None)
        return assess_radio(await read_topology(self._connection), device.raw, band, effective)

    async def assess_outlet_state(self, device_mac: str, outlet_index: int, relay_state: bool) -> Dict[str, Any]:
        """The ``reachability`` block for an outlet change (:func:`assess_outlet`); never refuses.

        Raises:
            UniFiNotFoundError: If the device does not exist.
        """
        device = await self.get_device_details(device_mac)  # raises on miss
        topology = await read_topology(self._connection, clients=False, networks=False)
        return assess_outlet(topology, device.raw, outlet_index, relay_state)

    async def update_device_radio(self, device_mac: str, radio_id: str, updates: Dict[str, Any]) -> bool:
        """Update radio settings for a specific band on a device with radios.

        Args:
            device_mac: MAC address of the device.
            radio_id: Radio identifier -- either the band code ("na", "ng", "6e")
                      or the internal name ("wifi0", "wifi1").
            updates: Dict of radio_table fields to update (e.g. tx_power_mode, channel).
                ``antenna_id`` is device-wide: it is checked against the
                device's antenna_table and written to every radio, and left
                alone when every radio already uses that antenna.

        Returns:
            True on success (including an antenna-only update that changes
            nothing, which sends no request), False on failure.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        try:
            device = await self.get_device_details(device_mac)  # raises on miss
            if "_id" not in device.raw:
                logger.error("Cannot update radio for [redacted]: missing _id in raw payload.")
                return False
            device_id = device.raw["_id"]

            updates = dict(updates)
            antenna = None
            if "antenna_id" in updates:
                try:
                    change = antenna_change(device.raw, updates.pop("antenna_id"))
                except ValueError as e:
                    raise UniFiValidationError(str(e)) from None
                antenna = None if change["unchanged"] else change["antenna_id"]

            radio_table = copy.deepcopy(device.raw.get("radio_table", []))
            matched = False
            for entry in radio_table:
                if entry.get("radio") == radio_id or entry.get("name") == radio_id:
                    entry.update(updates)
                    matched = True
                    break

            if not matched:
                logger.error("Radio '%s' not found on device [redacted].", radio_id)
                return False
            if updates:
                await self.assess_radio_update(device_mac, radio_id, updates)  # raises on refusal
            if not updates and antenna is None:
                logger.info("Radio '%s' on device [redacted] already uses the requested antenna.", radio_id)
                return True
            if antenna is not None:
                # The controller keeps one antenna selection on every radio.
                for entry in radio_table:
                    entry["antenna_id"] = antenna
                updates["antenna_id"] = antenna

            api_request = ApiRequest(
                method="put",
                path=f"/rest/device/{object_id(device_id, 'device')}",
                data={"radio_table": radio_table},
            )
            await self._connection.request(api_request)
            logger.info("Radio '%s' updated on device [redacted]: %s", radio_id, list(updates.keys()))
            self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)
            return True
        except Exception as e:
            logger.error("Error updating radio '%s' on device [redacted]: %s", radio_id, type(e).__name__)
            raise

    async def trigger_speedtest(self, gateway_mac: str) -> bool:
        """Trigger a speed test on the gateway.

        Args:
            gateway_mac: MAC address of the gateway device.

        Returns:
            True on success, False on failure.
        """
        gateway_mac = normalize_mac(gateway_mac) or gateway_mac
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/devmgr",
                data={"mac": gateway_mac, "cmd": "speedtest"},
            )
            await self._connection.request(api_request)
            logger.info("Speedtest triggered on gateway [redacted]")
            return True
        except Exception as e:
            logger.error("Error triggering speedtest on [redacted]: %s", type(e).__name__)
            raise

    async def get_speedtest_status(self, gateway_mac: str) -> Dict[str, Any]:
        """Get the status of a running speed test.

        Args:
            gateway_mac: MAC address of the gateway device.

        Returns:
            Dict with speedtest status fields, or empty dict on failure.
        """
        gateway_mac = normalize_mac(gateway_mac) or gateway_mac
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/devmgr",
                data={"mac": gateway_mac, "cmd": "speedtest-status"},
            )
            response = await self._connection.request(api_request)
            return response if isinstance(response, dict) else {}
        except Exception as e:
            logger.error("Error getting speedtest status for [redacted]: %s", type(e).__name__)
            raise

    async def list_rogue_aps(self, within_hours: int = 24) -> List[Dict[str, Any]]:
        """List detected rogue access points.

        Args:
            within_hours: Only return rogue APs seen within this many hours.

        Returns:
            List of rogue AP dicts.
        """
        cache_key = f"{CACHE_PREFIX_ROGUE_APS}_{within_hours}_{self._connection.site}"
        cached_data: Optional[List[Dict[str, Any]]] = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            api_request = ApiRequest(
                method="post",
                path="/stat/rogueap",
                data={"within": within_hours},
            )
            response = await self._connection.request(api_request)
            result = _legacy_rows(response, "/stat/rogueap")
            self._connection._update_cache(cache_key, result, timeout=300)
            return result
        except Exception as e:
            logger.error("Error listing rogue APs: %s", type(e).__name__)
            raise

    async def trigger_rf_scan(self, ap_mac: str) -> bool:
        """Trigger an RF spectrum scan on an access point.

        Args:
            ap_mac: MAC address of the AP to scan.

        Returns:
            True on success, False on failure.
        """
        ap_mac = normalize_mac(ap_mac) or ap_mac
        try:
            api_request = ApiRequest(
                method="post",
                path="/cmd/devmgr",
                data={"cmd": "spectrum-scan", "mac": ap_mac},
            )
            await self._connection.request(api_request)
            logger.info("RF scan triggered on AP [redacted]")
            return True
        except Exception as e:
            logger.error("Error triggering RF scan on [redacted]: %s", type(e).__name__)
            raise

    async def get_rf_scan_results(self, ap_mac: str) -> List[Dict[str, Any]]:
        """Get RF spectrum scan results for an access point.

        Args:
            ap_mac: MAC address of the AP.

        Returns:
            List of scan result dicts.
        """
        ap_mac = normalize_mac(ap_mac) or ap_mac
        cache_key = f"{CACHE_PREFIX_RF_SCAN}_{ap_mac}_{self._connection.site}"
        cached_data: Optional[List[Dict[str, Any]]] = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            api_request = ApiRequest(
                method="get",
                path=f"/stat/spectrum-scan/{object_id(ap_mac, 'AP MAC')}",
            )
            response = await self._connection.request(api_request)
            result = _legacy_rows(response, "/stat/spectrum-scan/{mac}")
            self._connection._update_cache(cache_key, result, timeout=60)
            return result
        except Exception as e:
            logger.error("Error getting RF scan results for [redacted]: %s", type(e).__name__)
            raise

    async def list_available_channels(self) -> List[Dict[str, Any]]:
        """List available wireless channels for the current site.

        Returns:
            List of channel info dicts.
        """
        cache_key = f"{CACHE_PREFIX_CHANNELS}_{self._connection.site}"
        cached_data: Optional[List[Dict[str, Any]]] = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            api_request = ApiRequest(
                method="get",
                path="/stat/current-channel",
            )
            response = await self._connection.request(api_request)
            result = _legacy_rows(response, "/stat/current-channel")
            self._connection._update_cache(cache_key, result, timeout=3600)
            return result
        except Exception as e:
            logger.error("Error listing available channels: %s", type(e).__name__)
            raise

    async def set_device_led_override(self, device_mac: str, led_override: str) -> bool:
        """Set LED override state on a device.

        Args:
            device_mac: MAC address of the device.
            led_override: LED state - "on", "off", or "default".

        Returns:
            True on success, False on failure.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        try:
            device = await self.get_device_details(device_mac)
            if not device or "_id" not in device.raw:
                logger.error("Cannot set LED override for [redacted]: Not found or missing ID.")
                return False
            device_id = device.raw["_id"]

            api_request = ApiRequest(
                method="put",
                path=f"/rest/device/{object_id(device_id, 'device')}",
                data={"led_override": led_override},
            )
            await self._connection.request(api_request)
            logger.info("LED override set to '%s' for device [redacted]", led_override)
            self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)
            return True
        except Exception as e:
            logger.error("Error setting LED override on device [redacted]: %s", type(e).__name__)
            raise

    async def _outdoor_mode_device(self, device_mac: str) -> Device:
        device = await self.get_device_details(device_mac)  # raises on miss
        if "outdoor_mode_override" not in device.raw:
            raise UniFiValidationError(
                "This device does not report outdoor_mode_override; outdoor mode applies only to "
                "access points that support it."
            )
        return device

    async def get_device_outdoor_mode(self, device_mac: str) -> Dict[str, Any]:
        """Return a device's outdoor mode override as ``{mac, name, model, outdoor_mode_override}``.

        Raises:
            UniFiNotFoundError: If the device does not exist.
            UniFiValidationError: The device does not report
                ``outdoor_mode_override`` (not an access point, or a model
                without the setting).
        """
        device = await self._outdoor_mode_device(device_mac)
        return {
            "mac": device.raw.get("mac", device_mac),
            "name": device.raw.get("name") or device.raw.get("model"),
            "model": device.raw.get("model"),
            "outdoor_mode_override": device.raw.get("outdoor_mode_override"),
        }

    async def set_device_outdoor_mode(self, device_mac: str, mode: str) -> bool:
        """Set an access point's outdoor mode override, which decides the channels it may use.

        Args:
            device_mac: MAC address of the access point.
            mode: "default" (the model's own setting), "on" or "off".

        Returns:
            True on success, including when the mode is already set (no
            request is sent then), False when the record has no ``_id``.

        Raises:
            UniFiNotFoundError: If the device does not exist.
            UniFiValidationError: ``mode`` is not a valid value, or the device
                does not report ``outdoor_mode_override``.
        """
        if mode not in OUTDOOR_MODES:
            raise UniFiValidationError(f"mode is not an outdoor mode. Must be one of: {', '.join(OUTDOOR_MODES)}")
        device = await self._outdoor_mode_device(device_mac)
        if device.raw.get("outdoor_mode_override") == mode:
            logger.info("Outdoor mode override on device [redacted] is already set to the requested mode")
            return True
        if "_id" not in device.raw:
            logger.error("Cannot set outdoor mode for [redacted]: missing _id in raw payload.")
            return False
        try:
            api_request = ApiRequest(
                method="put",
                path=f"/rest/device/{object_id(device.raw['_id'], 'device')}",
                data={"outdoor_mode_override": mode},
            )
            await self._connection.request(api_request)
            logger.info("Outdoor mode override updated for device [redacted]")
            self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)
            return True
        except Exception as e:
            logger.error("Error setting outdoor mode on device [redacted]: %s", type(e).__name__)
            raise

    async def _management_network_change(
        self, device_mac: str, network_id: str, *, external_dhcp_ack: bool = False
    ) -> tuple[Device, List[Dict[str, Any]], Dict[str, Any]]:
        """Build a fresh preview with target-DHCP and best-effort uplink checks."""
        if not await self._connection.ensure_session_connected():
            raise UniFiValidationError("Changing a device management network requires Network session authentication")
        device = await self.get_device_details(device_mac)
        response = await self._connection.request(ApiRequest(method="get", path="/rest/networkconf"))
        networks = response.get("data") if isinstance(response, dict) else response
        if not isinstance(networks, list) or not all(isinstance(item, dict) for item in networks):
            raise UniFiMalformedResponseError("Controller returned an invalid network list response")
        try:
            change = management_network_change(device.raw, networks, network_id, external_dhcp_ack=external_dhcp_ack)
        except ValueError as exc:
            raise UniFiValidationError(str(exc)) from None

        target = next(network for network in networks if network.get("_id") == network_id)
        upstream_raw = None
        uplink = device.raw.get("uplink") or device.raw.get("last_uplink")
        if isinstance(uplink, dict) and uplink.get("type") == "wire" and uplink.get("uplink_mac"):
            try:
                upstream = await self.get_device_details(uplink["uplink_mac"])
                upstream_raw = upstream.raw
            except Exception as exc:
                logger.error("Failed to read device uplink for management-network preview: %s", type(exc).__name__)
        uplink_check = management_uplink_check(device.raw, upstream_raw, target)
        warnings = [uplink_check["warning"]] if uplink_check.get("warning") else []
        if external_dhcp_ack and target.get("purpose") == "vlan-only":
            warnings.append("External DHCP on the target VLAN was acknowledged but cannot be verified.")
        return (
            device,
            networks,
            {
                "mac": device.raw.get("mac", device_mac),
                "name": device.raw.get("name") or device.raw.get("model"),
                "model": device.raw.get("model"),
                **change,
                "can_confirm": uplink_check["status"] != "blocked",
                "uplink_check": uplink_check,
                "warnings": warnings,
            },
        )

    async def preview_device_management_network(
        self, device_mac: str, network_id: str, *, external_dhcp_ack: bool = False
    ) -> Dict[str, Any]:
        """Describe a management-network change without writing to the device."""
        _, _, preview = await self._management_network_change(
            device_mac, network_id, external_dhcp_ack=external_dhcp_ack
        )
        return preview

    async def set_device_management_network(
        self, device_mac: str, network_id: str, *, external_dhcp_ack: bool = False
    ) -> WriteVerificationResult:
        """Change only ``mgmt_network_id`` and verify the stored setting on a fresh read."""
        verification = {"verification_scope": "controller_saved_setting", "reachability": "not_verified"}
        try:
            device, networks, preview = await self._management_network_change(
                device_mac, network_id, external_dhcp_ack=external_dhcp_ack
            )
        except (UniFiValidationError, UniFiNotFoundError) as exc:
            return failed_write(str(exc), operation="update", mutation_applied=False)
        except Exception as exc:
            logger.error("Failed to prepare device management network update: %s", type(exc).__name__)
            return failed_write(
                "Failed to prepare device management network update; no changes were applied",
                operation="update",
                mutation_applied=False,
            )
        if preview["unchanged"]:
            return noop_write(resource=preview["current"], metadata=verification)
        if not preview["can_confirm"]:
            return failed_write(preview["uplink_check"]["detail"], operation="update", mutation_applied=False)
        device_id = device.raw.get("_id")
        if not device_id:
            return failed_write("Device record has no ID; no changes were applied", operation="update")

        try:
            await self._connection.request(
                ApiRequest(
                    method="put",
                    path=f"/rest/device/{object_id(device_id, 'device')}",
                    data={"mgmt_network_id": network_id},
                )
            )
        except Exception as exc:
            logger.error("Failed to update device management network: %s", type(exc).__name__)
            if (
                isinstance(exc, (Forbidden, NoPermission, TwoFaTokenRequired, Unauthorized))
                or controller_error_code(exc) is not None
                or response_status(exc) in {400, 401, 403, 404, 405, 409, 422, 429}
            ):
                return failed_write("Controller rejected device management network update", operation="update")
            return failed_write(
                "Device management network write outcome uncertain; inspect the device before another update",
                operation="update",
                mutation_applied=None,
            )
        finally:
            self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)

        try:
            after_device = await self.get_device_details(device_mac)
            after_change = management_network_change(
                after_device.raw, networks, network_id, external_dhcp_ack=external_dhcp_ack
            )
        except Exception as exc:
            logger.error("Failed to read back device management network: %s", type(exc).__name__)
            return failed_write(
                "Device management network write outcome uncertain; readback failed",
                operation="update",
                mutation_applied=None,
            )
        result = verify_write(
            operation="update",
            requested={"mgmt_network_id": network_id},
            before={"mgmt_network_id": preview["current"]["mgmt_network_id"]},
            after={"mgmt_network_id": after_change["current"]["mgmt_network_id"]},
            metadata=verification,
        )
        return replace(result, resource=after_change["current"])

    async def get_device_ip_settings(self, device_mac: str) -> Dict[str, Any]:
        """Return a device's IP settings as ``{mac, name, model, ip, ip_settings}``.

        ``ip`` is the address the controller sees the device at; ``ip_settings``
        is :func:`ip_settings_view` of its ``config_network``.

        Raises:
            UniFiNotFoundError: If the device does not exist.
            UniFiValidationError: The device reports no ``config_network``.
        """
        device = await self.get_device_details(device_mac)  # raises on miss
        config = device.raw.get("config_network")
        if not isinstance(config, dict):
            raise UniFiValidationError("This device reports no IP settings (config_network).")
        return {
            "mac": device.raw.get("mac", device_mac),
            "name": device.raw.get("name") or device.raw.get("model"),
            "model": device.raw.get("model"),
            "ip": device.raw.get("ip"),
            "ip_settings": ip_settings_view(config),
        }

    async def _ip_settings_change(self, device_mac: str, mode: str, fields: Dict[str, Any]) -> tuple[Device, Dict]:
        device = await self.get_device_details(device_mac)  # raises on miss
        try:
            change = ip_settings_change(device.raw, mode, **fields)
        except ValueError as e:
            raise UniFiValidationError(str(e)) from None
        address = change["requested"].get("ip")
        if address and address != change["current"].get("ip"):
            own_mac = normalize_mac(device.raw.get("mac")) or device.raw.get("mac")
            for other in await self.get_devices():
                raw = other.raw if hasattr(other, "raw") else other
                if raw.get("ip") == address and not mac_equal(raw.get("mac"), own_mac):
                    raise UniFiValidationError(
                        f"ip {address} is already the address of another adopted device "
                        f"({raw.get('name') or raw.get('model') or 'unnamed'})."
                    )
        return device, change

    async def preview_device_ip_settings(self, device_mac: str, mode: str, **fields: Any) -> Dict[str, Any]:
        """Check a device IP settings change and describe it, without writing.

        Takes the ``ip``, ``netmask``, ``gateway``, ``dns1`` and ``dns2``
        keywords of :func:`ip_settings_change`. Returns its result plus the
        device's ``mac``, ``name``, ``model`` and current address ``ip``.

        Also returns ``reachability``, :func:`assess_device_ip`'s block.

        Raises:
            UniFiNotFoundError: If the device does not exist.
            UniFiValidationError: :func:`ip_settings_change` refuses the change,
                the requested static ip is another adopted device's address, or
                it is outside the device's management network.
        """
        device, change = await self._ip_settings_change(device_mac, mode, fields)
        reachability = assess_device_ip(await read_topology(self._connection), device.raw, change)
        return {
            "mac": device.raw.get("mac", device_mac),
            "name": device.raw.get("name") or device.raw.get("model"),
            "model": device.raw.get("model"),
            "ip": device.raw.get("ip"),
            **change,
            "reachability": reachability,
        }

    async def set_device_ip_settings(self, device_mac: str, mode: str, **fields: Any) -> bool:
        """Set a device's IP settings (``config_network``): DHCP, or a static address.

        A wrong static address can leave the device unreachable until it is
        reset, so callers should preview first. Takes the same arguments as
        :meth:`preview_device_ip_settings`.

        Returns:
            True on success, including when nothing changes (no request is
            sent then), False when the record has no ``_id``.

        Raises:
            UniFiNotFoundError: If the device does not exist.
            UniFiValidationError: The change is refused; see
                :meth:`preview_device_ip_settings`.
        """
        device, change = await self._ip_settings_change(device_mac, mode, fields)
        if change["unchanged"]:
            logger.info("IP settings on device [redacted] are already as requested")
            return True
        assess_device_ip(await read_topology(self._connection), device.raw, change)  # raises on refusal
        if "_id" not in device.raw:
            logger.error("Cannot set IP settings for [redacted]: missing _id in raw payload.")
            return False
        try:
            api_request = ApiRequest(
                method="put",
                path=f"/rest/device/{object_id(device.raw['_id'], 'device')}",
                data={"config_network": change["config_network"]},
            )
            await self._connection.request(api_request)
            logger.info("IP settings set to '%s' for device [redacted]", change["requested"].get("mode"))
            self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)
            return True
        except Exception as e:
            logger.error("Error setting IP settings on device [redacted]: %s", type(e).__name__)
            raise

    async def check_device_disable(self, device_mac: str) -> None:
        """Refuse disabling a device that others depend on.

        Raises:
            UniFiNotFoundError: The device does not exist.
            UniFiValidationError: The device is the gateway, or another device
                uplinks through it; see :func:`device_disable_refusal`.
        """
        device = await self.get_device_details(normalize_mac(device_mac) or device_mac)
        site_devices = [d.raw if hasattr(d, "raw") else d for d in await self.get_devices()]
        reason = device_disable_refusal(device.raw, [d for d in site_devices if isinstance(d, dict)])
        if reason:
            raise UniFiValidationError(reason)

    async def set_device_disabled(self, device_mac: str, disabled: bool) -> bool:
        """Enable or disable a device without unadopting it.

        Disabling is refused for the gateway and for a device other devices
        uplink through (:meth:`check_device_disable`). Enabling is never refused.

        Args:
            device_mac: MAC address of the device.
            disabled: True to disable, False to enable.

        Returns:
            True on success, False on failure.

        Raises:
            UniFiValidationError: Disabling is refused.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        try:
            device = await self.get_device_details(device_mac)
            if not device or "_id" not in device.raw:
                logger.error("Cannot set disabled state for [redacted]: Not found or missing ID.")
                return False
            if disabled:
                await self.check_device_disable(device_mac)
            device_id = device.raw["_id"]

            api_request = ApiRequest(
                method="put",
                path=f"/rest/device/{object_id(device_id, 'device')}",
                data={"disabled": disabled},
            )
            await self._connection.request(api_request)
            logger.info("Device [redacted] %s", "disabled" if disabled else "enabled")
            self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)
            return True
        except Exception as e:
            logger.error("Error setting disabled state on device [redacted]: %s", type(e).__name__)
            raise

    @staticmethod
    def _is_pdu(raw: Dict[str, Any]) -> bool:
        """Return True if the raw device payload represents a Smart Power PDU.

        Mirrors the classification used by ``unifi_list_devices`` so the same
        devices the controller surfaces as ``device_category=pdu`` are accepted
        here.
        """
        device_type = raw.get("type", "")
        if device_type.startswith("usp"):
            return True
        if device_type.startswith("uap"):
            is_ap = raw.get("is_access_point")
            if is_ap is False:
                return True
            if is_ap is None:
                model = (raw.get("model") or "").upper()
                return any(model.startswith(p) for p in ("UP1", "UP6", "USP"))
        return False

    async def get_pdu_outlets(self, device_mac: str) -> Optional[Dict[str, Any]]:
        """Return per-outlet state for a Smart Power PDU.

        Combines the device's sensed ``outlet_table`` with the controller's
        desired-state ``outlet_overrides`` so callers can see both what the
        hardware reports and what the controller intends.

        Returns ``None`` if the device exists but is not a PDU.

        Raises:
            UniFiNotFoundError: If the device does not exist.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        device = await self.get_device_details(device_mac)  # raises on miss
        if not self._is_pdu(device.raw):
            return None

        overrides_by_index: Dict[int, Dict[str, Any]] = {
            int(o["index"]): o for o in device.raw.get("outlet_overrides", []) if "index" in o
        }
        outlets: List[Dict[str, Any]] = []
        for outlet in device.raw.get("outlet_table", []):
            index = outlet.get("index")
            if index is None:
                continue
            override = overrides_by_index.get(int(index), {})
            outlets.append(
                {
                    "index": int(index),
                    "name": override.get("name") or outlet.get("name") or f"Outlet {index}",
                    "has_relay": outlet.get("has_relay"),
                    "has_metering": outlet.get("has_metering"),
                    # Sensed (live) state from the strip itself
                    "relay_state": outlet.get("relay_state"),
                    "cycle_enabled": outlet.get("cycle_enabled"),
                    # Controller desired state (only present when an override exists)
                    "override_relay_state": override.get("relay_state"),
                    "override_cycle_enabled": override.get("cycle_enabled"),
                    "has_override": bool(override),
                }
            )

        return {
            "mac": device_mac,
            "name": device.raw.get("name", device.raw.get("model", "Unknown")),
            "model": device.raw.get("model", ""),
            "outlets": outlets,
        }

    async def set_outlet_state(
        self,
        device_mac: str,
        outlet_index: int,
        relay_state: bool,
        cycle_enabled: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        """Set per-outlet relay / cycle state on a UP6 / USP-Strip PDU.

        Preserves all other outlets' overrides verbatim -- only the entry whose
        ``index`` matches ``outlet_index`` is modified. If no override exists
        for that index yet, one is appended using the outlet's current
        ``outlet_table`` entry as the seed.

        Args:
            device_mac: MAC address of the PDU.
            outlet_index: 1-based outlet index.
            relay_state: True to power the outlet on, False to power it off.
            cycle_enabled: Optional override for the per-outlet "power cycle on
                power loss" toggle. ``None`` keeps the current value.

        Returns:
            Dict describing the outlet that was modified, or ``None`` if the
            device is not a PDU or has no outlet at that index.

        Raises:
            UniFiNotFoundError: If the device does not exist.
        """
        device_mac = normalize_mac(device_mac) or device_mac
        if outlet_index < 1:
            raise ValueError("outlet_index must be >= 1.")
        device = await self.get_device_details(device_mac)  # raises on miss
        if not self._is_pdu(device.raw):
            return None
        if "_id" not in device.raw:
            logger.error("Cannot set outlet state on [redacted]: missing _id in raw payload.")
            return None
        device_id = device.raw["_id"]

        outlet_table = device.raw.get("outlet_table", [])
        sensed = next(
            (o for o in outlet_table if o.get("index") is not None and int(o["index"]) == outlet_index),
            None,
        )
        if sensed is None:
            logger.error("Outlet index %s not found on PDU [redacted].", outlet_index)
            return None
        if sensed.get("has_relay") is False:
            raise ValueError(
                f"Outlet {outlet_index} ('{sensed.get('name')}') on PDU {device_mac} "
                "does not have a controllable relay (has_relay=false)."
            )

        overrides: List[Dict[str, Any]] = copy.deepcopy(device.raw.get("outlet_overrides", []))

        target = next(
            (o for o in overrides if o.get("index") is not None and int(o["index"]) == outlet_index),
            None,
        )
        if target is None:
            target = {
                "index": outlet_index,
                "name": sensed.get("name") or f"Outlet {outlet_index}",
                "relay_state": relay_state,
                "cycle_enabled": (
                    cycle_enabled if cycle_enabled is not None else bool(sensed.get("cycle_enabled", False))
                ),
            }
            overrides.append(target)
        else:
            target["relay_state"] = relay_state
            if cycle_enabled is not None:
                target["cycle_enabled"] = cycle_enabled

        api_request = ApiRequest(
            method="put",
            path=f"/rest/device/{object_id(device_id, 'device')}",
            data={"outlet_overrides": overrides},
        )
        await self._connection.request(api_request)
        logger.info(
            "Outlet %s on PDU [redacted] set to relay_state=%s cycle_enabled=%s (preserved %d sibling overrides)",
            outlet_index,
            relay_state,
            target.get("cycle_enabled"),
            max(len(overrides) - 1, 0),
        )
        self._connection._invalidate_cache(CACHE_PREFIX_DEVICES)
        return {
            "outlet_index": outlet_index,
            "name": target.get("name"),
            "relay_state": target["relay_state"],
            "cycle_enabled": target.get("cycle_enabled"),
            "siblings_preserved": max(len(overrides) - 1, 0),
        }

    async def set_site_led_enabled(self, enabled: bool) -> bool:
        """Toggle all device LEDs site-wide.

        Args:
            enabled: True to enable LEDs, False to disable.

        Returns:
            True on success, False on failure.
        """
        try:
            api_request = ApiRequest(
                method="put",
                path="/set/setting/mgmt",
                data={"led_enabled": enabled},
            )
            await self._connection.request(api_request)
            logger.info("Site LEDs %s", "enabled" if enabled else "disabled")
            return True
        except Exception as e:
            logger.error("Error setting site LED state: %s", type(e).__name__)
            raise
