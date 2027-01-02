"""Pydantic input models for Network action tools and simplified create paths.

Action tools (block/unblock client, reboot device, set outlet, etc.) and
simplified create tools (simple QoS rule, simple port forward) take typed
action parameters rather than a round-trip domain object.  Each input class
lives here.

The class-level ``__action_input__`` flag marks these as out-of-scope for
the cross-layer field-symmetry test — they have no Strawberry read shape to
compare against.  Tools import the relevant input class and validate kwargs
via ``ToolInput(**kwargs)`` at the top of the body.
"""

from __future__ import annotations

from ipaddress import IPv4Address
from typing import ClassVar, Dict, List, Literal, Optional

from pydantic import ConfigDict, Field, ValidationInfo, field_validator, model_validator

from unifi_core.core_model import CoreModel
from unifi_core.mac import looks_like_mac

CLIENT_NOTE_MAX_LENGTH = 1000  # The controller refuses a longer one (api.err.ClientNoteTooLong).

# ---------------------------------------------------------------------------
# Client actions
# ---------------------------------------------------------------------------


class BlockClientInput(CoreModel):
    """Input for ``unifi_block_client``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the client to block (AA:BB:CC:DD:EE:FF)")


class UnblockClientInput(CoreModel):
    """Input for ``unifi_unblock_client``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the client to unblock (AA:BB:CC:DD:EE:FF)")


class RenameClientInput(CoreModel):
    """Input for ``unifi_rename_client``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the client to rename (AA:BB:CC:DD:EE:FF)")
    name: str = Field(description="New display name for the client")


class UpdateClientInput(CoreModel):
    """Input for ``unifi_update_client``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the client to update (AA:BB:CC:DD:EE:FF)")
    name: Optional[str] = Field(default=None, description="New display name; an empty string clears it")
    note: Optional[str] = Field(
        default=None, max_length=CLIENT_NOTE_MAX_LENGTH, description="New note; an empty string clears it"
    )
    create_if_missing: bool = Field(
        default=False, description="Create the client when the controller does not know the MAC address yet"
    )


class ForceReconnectClientInput(CoreModel):
    """Input for ``unifi_force_reconnect_client``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the client to force-reconnect (AA:BB:CC:DD:EE:FF)")


class AuthorizeGuestInput(CoreModel):
    """Input for ``unifi_authorize_guest``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the guest client (AA:BB:CC:DD:EE:FF)")
    minutes: int = Field(default=1440, ge=1, description="Authorization duration in minutes (minimum 1)")
    up_kbps: Optional[int] = Field(default=None, ge=1, description="Upload bandwidth cap in Kbps")
    down_kbps: Optional[int] = Field(default=None, ge=1, description="Download bandwidth cap in Kbps")
    bytes_quota: Optional[int] = Field(default=None, ge=1, description="Total data quota in bytes")


class UnauthorizeGuestInput(CoreModel):
    """Input for ``unifi_unauthorize_guest``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the guest client (AA:BB:CC:DD:EE:FF)")


class ForgetClientInput(CoreModel):
    """Input for ``unifi_forget_client``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the client to forget (AA:BB:CC:DD:EE:FF)")


class SetClientIpSettingsInput(CoreModel):
    """Input for ``unifi_set_client_ip_settings``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the client (AA:BB:CC:DD:EE:FF)")
    use_fixedip: Optional[bool] = Field(default=None, description="Enable/disable fixed IP (DHCP reservation)")
    fixed_ip: Optional[str] = Field(default=None, description="Static IP to assign (only used when use_fixedip=True)")
    local_dns_record_enabled: Optional[bool] = Field(
        default=None, description="Enable/disable local DNS record (UniFi Network 7.2+)"
    )
    local_dns_record: Optional[str] = Field(
        default=None,
        description="Local DNS hostname (only used when local_dns_record_enabled=True)",
    )
    virtual_network_override_enabled: Optional[bool] = Field(
        default=None, description="Enable/disable the virtual network override"
    )
    virtual_network_override_id: Optional[str] = Field(
        default=None,
        description="Corporate network _id for the client (required when virtual_network_override_enabled=True)",
    )


class SetClientFixedApInput(CoreModel):
    """Input for ``unifi_set_client_fixed_ap``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the wireless client (AA:BB:CC:DD:EE:FF)")
    fixed_ap_enabled: bool = Field(description="Enable or disable association to a specific access point")
    fixed_ap_mac: Optional[str] = Field(
        default=None,
        description=(
            "MAC address of the access point, required when fixed_ap_enabled is true. "
            "Ignored when disabling; the controller retains the inactive AP MAC."
        ),
    )

    @field_validator("mac_address", "fixed_ap_mac")
    @classmethod
    def validate_mac(cls, value: Optional[str], info: ValidationInfo) -> Optional[str]:
        if value == "" and info.field_name == "fixed_ap_mac":
            return None
        if value is not None and not looks_like_mac(value):
            raise ValueError("must be a valid MAC address")
        return value

    @model_validator(mode="after")
    def require_access_point_when_enabled(self) -> "SetClientFixedApInput":
        if self.fixed_ap_enabled and not self.fixed_ap_mac:
            raise ValueError("fixed_ap_mac is required when fixed_ap_enabled is true")
        if not self.fixed_ap_enabled:
            self.fixed_ap_mac = None
        return self


# ---------------------------------------------------------------------------
# Device actions
# ---------------------------------------------------------------------------


class LocateDeviceInput(CoreModel):
    """Input for ``unifi_locate_device``."""

    __action_input__: ClassVar[bool] = True

    device_mac: str = Field(description="MAC address of the device (from unifi_list_devices)")
    enabled: bool = Field(description="True to start LED blinking, False to stop")


class RebootDeviceInput(CoreModel):
    """Input for ``unifi_reboot_device``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the device to reboot (AA:BB:CC:DD:EE:FF)")


class AdoptDeviceInput(CoreModel):
    """Input for ``unifi_adopt_device``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the pending device to adopt (AA:BB:CC:DD:EE:FF)")


class UpgradeDeviceInput(CoreModel):
    """Input for ``unifi_upgrade_device``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the device to upgrade (AA:BB:CC:DD:EE:FF)")


class RenameDeviceInput(CoreModel):
    """Input for ``unifi_rename_device``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the device to rename (AA:BB:CC:DD:EE:FF)")
    name: str = Field(description="New display name for the device")


class SetDeviceLedInput(CoreModel):
    """Input for ``unifi_set_device_led``."""

    __action_input__: ClassVar[bool] = True

    device_mac: str = Field(description="MAC address of the device (from unifi_list_devices)")
    led_state: str = Field(description="LED override state: 'on', 'off', or 'default'")


class SetDeviceIpSettingsInput(CoreModel):
    """Input for ``unifi_set_device_ip_settings``."""

    __action_input__: ClassVar[bool] = True

    device_mac: str = Field(description="MAC address of the device (from unifi_list_devices)")
    mode: Literal["dhcp", "static"] = Field(description="'dhcp', or 'static' to give the device a fixed address")
    ip: Optional[str] = Field(default=None, description="Static IPv4 address (static mode)")
    netmask: Optional[str] = Field(default=None, description="Netmask, dotted or prefix length (static mode)")
    gateway: Optional[str] = Field(default=None, description="Default gateway, inside the ip's subnet (static mode)")
    dns1: Optional[str] = Field(default=None, description="Primary DNS server; '' clears it (static mode)")
    dns2: Optional[str] = Field(default=None, description="Secondary DNS server; '' clears it (static mode)")

    @field_validator("device_mac")
    @classmethod
    def validate_mac(cls, value: str) -> str:
        if not looks_like_mac(value):
            raise ValueError("must be a valid MAC address")
        return value


class SetDeviceManagementNetworkInput(CoreModel):
    """Input for ``unifi_set_device_management_network``."""

    __action_input__: ClassVar[bool] = True

    device_mac: str = Field(description="MAC address of the device (from unifi_list_devices)")
    network_id: str = Field(description="Target management network ID (from unifi_list_networks)")
    external_dhcp_ack: bool = Field(
        default=False,
        description=(
            "Acknowledge that a VLAN-only target has external DHCP on the device's uplink and a working route "
            "back to the controller; Core can verify neither"
        ),
    )

    @field_validator("device_mac")
    @classmethod
    def validate_mac(cls, value: str) -> str:
        if not looks_like_mac(value):
            raise ValueError("must be a valid MAC address")
        return value

    @field_validator("network_id")
    @classmethod
    def validate_network_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value


class SetDeviceOutdoorModeInput(CoreModel):
    """Input for ``unifi_set_device_outdoor_mode``."""

    __action_input__: ClassVar[bool] = True

    device_mac: str = Field(description="MAC address of the access point (from unifi_list_devices)")
    mode: Literal["default", "on", "off"] = Field(
        description="Outdoor mode override: 'default' (the model's own setting), 'on' or 'off'"
    )

    @field_validator("device_mac")
    @classmethod
    def validate_mac(cls, value: str) -> str:
        if not looks_like_mac(value):
            raise ValueError("must be a valid MAC address")
        return value


class ForceProvisionDeviceInput(CoreModel):
    """Input for ``unifi_force_provision_device``."""

    __action_input__: ClassVar[bool] = True

    device_mac: str = Field(description="MAC address of the device (from unifi_list_devices)")


# ---------------------------------------------------------------------------
# Switch / port actions
# ---------------------------------------------------------------------------


class SetSwitchPortProfileInput(CoreModel):
    """Input for ``unifi_set_switch_port_profile``."""

    __action_input__: ClassVar[bool] = True

    device_mac: str = Field(description="MAC address of the switch")
    port_overrides: List[Dict] = Field(
        description="Complete list of port overrides. Each entry needs port_idx (int) and portconf_id (str)"
    )


class SetOutletStateInput(CoreModel):
    """Input for ``unifi_set_outlet_state``."""

    __action_input__: ClassVar[bool] = True

    mac_address: str = Field(description="MAC address of the PDU (AA:BB:CC:DD:EE:FF)")
    outlet_index: int = Field(ge=1, description="1-based outlet index on the strip")
    relay_state: bool = Field(description="True to power on, False to power off")
    cycle_enabled: Optional[bool] = Field(default=None, description="Optional per-outlet power-cycle-on-loss toggle")


class ConfigurePortAggregationInput(CoreModel):
    """Input for ``unifi_configure_port_aggregation``."""

    __action_input__: ClassVar[bool] = True

    device_mac: str = Field(description="MAC address of the switch")
    port_overrides: List[Dict] = Field(
        description=(
            "Complete port overrides array. The master port must have "
            "op_mode='aggregate', aggregate_members=[...], and lag_idx=<int>"
        )
    )


class ConfigurePortMirrorInput(CoreModel):
    """Input for ``unifi_configure_port_mirror``."""

    __action_input__: ClassVar[bool] = True

    device_mac: str = Field(description="MAC address of the switch")
    port_overrides: List[Dict] = Field(
        description=(
            "Complete port overrides array. The source port must have "
            "op_mode='mirror' and mirror_port_idx='<destination_port_idx>'"
        )
    )


# ---------------------------------------------------------------------------
# Site actions
# ---------------------------------------------------------------------------


class SetJumboFramesInput(CoreModel):
    """Input for ``unifi_set_jumbo_frames``."""

    __action_input__: ClassVar[bool] = True

    device_mac: str = Field(description="MAC address of the switch")
    enabled: bool = Field(description="True to enable jumbo frames, False to disable")


class SetSiteLedsInput(CoreModel):
    """Input for ``unifi_set_site_leds``."""

    __action_input__: ClassVar[bool] = True

    enabled: bool = Field(description="True to enable all site LEDs, False to disable them")


# ---------------------------------------------------------------------------
# Voucher action
# ---------------------------------------------------------------------------


class CreateVoucherInput(CoreModel):
    """Input for ``unifi_create_voucher`` with shared defaults and bounds."""

    __action_input__: ClassVar[bool] = True

    expire_minutes: int = Field(default=1440, ge=1, description="Voucher validity after activation")
    count: int = Field(default=1, ge=1, le=10000, description="Number of vouchers to create")
    quota: int = Field(default=1, description="Usage quota per voucher")
    note: Optional[str] = None
    up_limit_kbps: Optional[int] = None
    down_limit_kbps: Optional[int] = None
    bytes_limit_mb: Optional[int] = None


class RevokeVoucherInput(CoreModel):
    """Input for ``unifi_revoke_voucher``."""

    __action_input__: ClassVar[bool] = True

    voucher_id: str = Field(description="Unique identifier (_id) of the voucher to revoke")


# ---------------------------------------------------------------------------
# Simplified create inputs (replace legacy validator calls in create tools)
# ---------------------------------------------------------------------------


class _QosTarget(CoreModel):
    """Nested target selector for QosRuleSimpleInput."""

    type: str = Field(description="Selector kind: 'ip' or 'subnet'")
    value: str = Field(description="IP address or CIDR subnet")


class QosRuleSimpleInput(CoreModel):
    """Input for the simplified QoS rule create path (``unifi_create_simple_qos_rule``)."""

    __action_input__: ClassVar[bool] = True

    name: str = Field(description="User-friendly name of the QoS rule")
    interface: str = Field(description="Target interface (e.g. 'wan', 'lan') — case-insensitive")
    direction: str = Field(description="Traffic direction: 'upload' or 'download'")
    limit_kbps: int = Field(ge=1, description="Bandwidth limit in kilobits per second")
    enabled: bool = Field(default=True, description="Enable rule (default true)")
    dscp_value: Optional[int] = Field(default=None, ge=0, le=63, description="DSCP value tag (0-63)")
    target: Optional[_QosTarget] = Field(
        default=None,
        description="Optional traffic selector. Omit to apply rule to all clients",
    )


def _validate_port_forward_destination(value: Optional[str], *, allow_empty: bool) -> Optional[str]:
    if value is None or value == "any" or (allow_empty and value == ""):
        return value
    try:
        IPv4Address(value)
    except ValueError as exc:
        raise ValueError("destination_ip must be an IPv4 address or 'any'") from exc
    return value


class PortForwardCreateInput(CoreModel):
    """Input for the full port-forward create path (``unifi_create_port_forward``)."""

    # extra="forbid" fails loudly on unknown keys (the silent-drop class this
    # module exists to prevent); lax field coercion is kept so long-accepted
    # payloads like {"enabled": "true"} keep working.
    model_config = ConfigDict(extra="forbid")
    __action_input__: ClassVar[bool] = True

    name: str = Field(description="Descriptive name for the port-forward rule")
    dst_port: str = Field(description="External (destination) port or range")
    destination_ip: Optional[str] = Field(
        default=None, description="WAN destination IPv4 address, or 'any'; omit for controller default"
    )
    fwd_port: str = Field(description="Internal (forward-to) port or range")
    fwd_ip: str = Field(description="Internal IP address to forward traffic to")
    protocol: str = Field(default="tcp_udp", description="Protocol: tcp, udp, or tcp_udp")
    enabled: bool = Field(default=True, description="Whether the rule is enabled initially")
    src_ip: Optional[str] = Field(default=None, description="Source IP/CIDR to match (empty = any)")
    log: bool = Field(default=False, description="Log rule matches")

    @field_validator("destination_ip")
    @classmethod
    def validate_destination_ip(cls, value: Optional[str]) -> Optional[str]:
        return _validate_port_forward_destination(value, allow_empty=False)


class PortForwardUpdateInput(CoreModel):
    """Input for the port-forward update path (``unifi_update_port_forward``).

    All fields are optional — only supplied fields are applied.
    """

    # extra="forbid" fails loudly on unknown keys (the silent-drop class this
    # module exists to prevent); lax field coercion is kept so long-accepted
    # payloads like {"enabled": "true"} keep working.
    model_config = ConfigDict(extra="forbid")
    __action_input__: ClassVar[bool] = True

    name: Optional[str] = Field(default=None, description="New name for the rule")
    dst_port: Optional[str] = Field(default=None, description="New external port or range")
    destination_ip: Optional[str] = Field(
        default=None, description="WAN destination IPv4 address, or 'any'; null/empty clears to any"
    )
    fwd_port: Optional[str] = Field(default=None, description="New internal port or range")
    fwd_ip: Optional[str] = Field(default=None, description="New internal IP address")
    protocol: Optional[str] = Field(default=None, description="New protocol: tcp, udp, or tcp_udp")
    enabled: Optional[bool] = Field(default=None, description="New enabled state")
    src_ip: Optional[str] = Field(default=None, description="New source IP/CIDR (empty string to remove)")
    log: Optional[bool] = Field(default=None, description="New logging state")

    @field_validator("destination_ip")
    @classmethod
    def validate_destination_ip(cls, value: Optional[str]) -> Optional[str]:
        return _validate_port_forward_destination(value, allow_empty=True)


class PortForwardSimpleInput(CoreModel):
    """Input for the simplified port-forward create path (``unifi_create_simple_port_forward``)."""

    # extra="forbid" fails loudly on unknown keys (the silent-drop class this
    # module exists to prevent); lax field coercion is kept so long-accepted
    # payloads like {"enabled": "true"} keep working.
    model_config = ConfigDict(extra="forbid")
    __action_input__: ClassVar[bool] = True

    name: str = Field(description="User-friendly name of the port forward rule")
    ext_port: str = Field(description="External (destination) port or range, e.g. '80' or '10000-10010'")
    to_ip: str = Field(description="Internal IP address to forward traffic to")
    int_port: Optional[str] = Field(
        default=None, description="Internal port to forward to (defaults to ext_port if omitted)"
    )
    protocol: str = Field(default="both", description="Protocol: 'tcp', 'udp', or 'both' (default both)")
    enabled: bool = Field(default=True, description="Enable rule (default true)")
