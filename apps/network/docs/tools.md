# Tool Catalog

The UniFi Network MCP server exposes 225 tools, all prefixed with `unifi_`. Read-only tools are always available. Mutating tools are controlled by the [permission system](permissions.md).

Standard MCP clients should use `tools/list` for currently registered tools. For compact manifest-backed metadata in lazy workflows, call the `unifi_tool_index` compatibility meta-tool at runtime, or inspect `src/unifi_network_mcp/tools_manifest.json`. In `meta_only` mode, the index initially contains only meta-tools; running a known domain tool lazily registers its module, so later index results can include those loaded tools.

## Meta-Tools

By default, all registration modes include these tools.

- `unifi_tool_index` — Discover tools (names+descriptions by default; use `category`/`search`/`include_schemas` to filter)
- `unifi_read` — Run read-only tools by name, one `tool` or up to 25 in `calls`, together (marked read-only)
- `unifi_change` — Run one ordinary create or edit tool by name
- `unifi_disrupt` — Run one delete, or a tool that interrupts service or changes who gets in or what is protected (marked destructive)
- `unifi_get_support_bundle` -- Generate a sanitized [support bundle](../../../docs/support-bundles.md) for review. The default summary uses only local and cached data.

In lazy mode, an additional meta-tool is available:

- `unifi_load_tools` -- Load named tools into `tools/list` for direct calls

## Firewall (22 tools)

- `unifi_list_firewall_policies` — List all firewall policies
- `unifi_get_firewall_policy_details` — Get policy details by ID
- `unifi_toggle_firewall_policy` — Enable/disable a policy
- `unifi_create_firewall_policy` — Create a V2 zone-based policy with schema validation
- `unifi_update_firewall_policy` — Update policy fields
- `unifi_delete_firewall_policy` -- Delete a firewall policy by ID (confirm required)
- `unifi_get_firewall_policy_order` — Get the order of the user policies between two zones (V2 API, session credentials)
- `unifi_set_firewall_policy_order` — Preview, then reorder the user policies between two zones with read-back verification (V2 API, session credentials)
- `unifi_get_firewall_policy_ordering` -- Get the Integration API policy UUIDs for a zone pair (API key and session required)
- `unifi_reorder_firewall_policies` -- Reorder policies for a zone pair (API key, session and confirmation required). Rearrange the UUIDs in the returned `ordering` and pass both lists as `ordered_firewall_policy_ids`. Use only Integration API UUIDs.
- `unifi_list_firewall_zones` — List firewall zones (V2 API)
- `unifi_create_firewall_zone` — Create a custom firewall zone
- `unifi_update_firewall_zone` — Rename a custom firewall zone
- `unifi_delete_firewall_zone` — Delete a custom firewall zone
- `unifi_list_legacy_firewall_rules` — List legacy pre-zone-based firewall rules (V1 API)
- `unifi_list_firewall_groups` — List firewall groups (address and port groups)
- `unifi_get_firewall_group_details` — Get firewall group details by ID
- `unifi_create_firewall_group` — Create a new address or port group
- `unifi_update_firewall_group` — Update an existing group
- `unifi_delete_firewall_group` — Delete a group
- `unifi_save_firewall_snapshot` — Read the whole firewall fresh and keep it on the server as a snapshot; returns its ID and counts
- `unifi_compare_firewall_snapshots` — Compare two snapshots, or one against the firewall now, and return only what changed

Snapshots cover policies, zones, firewall groups and legacy rules. They live in the server's memory only: up to 20, for 24 hours or until the server restarts. Both snapshots in a comparison must come from the same console and site.

## Gateway Settings (2 tools)

Gateway-wide security / NAT / connection-tracking settings (the controller's `usg` singleton).

- `unifi_get_gateway_settings` — Read gateway settings: GeoIP filtering, SYN cookies, ICMP redirects, DNS verification, UPnP/NAT-PMP, MSS clamp, ALG modules, hardware offloading, conntrack timeouts
- `unifi_update_gateway_settings` — Update gateway settings (confirm-gated; deep-merges a partial update, preserving nested sub-objects and untouched keys)

## Content Filtering (5 tools)

- `unifi_list_content_filters` — List content filtering profiles with category/targeting summary
- `unifi_get_content_filter_details` — Get full profile config (categories, MACs, networks, safe search)
- `unifi_create_content_filter` — Create a scoped profile, disabled by default
- `unifi_update_content_filter` — Update profile fields and schedules while preserving other settings
- `unifi_delete_content_filter` — Delete a profile (requires delete permission)

Profiles can be created through these tools. New profiles are disabled by default and require a client or network scope.

## NAT Rules (6 tools)

- `unifi_list_nat_rules` — List V2 NAT rules with explicit nulls for unknown fields
- `unifi_get_nat_rule` — Get one V2 NAT rule by its scoped ID
- `unifi_create_nat_rule` — Create an IPv4 rule, disabled by default, and verify persistence
- `unifi_update_nat_rule` — Merge partial changes into a manual rule and verify persistence
- `unifi_toggle_nat_rule` — Set a manual rule's enabled state explicitly
- `unifi_delete_nat_rule` — Delete a manual rule and verify its absence

These tools require Network session credentials. NAT rule IDs cannot be used with port-forward or Integration API tools. Mutations require confirmation and support verified IPv4 DNAT, SNAT, and MASQUERADE fields; see the [NAT write guidance](../README.md#v2-nat-rules). A successful readback confirms stored configuration, not traffic enforcement. Use the [scoped DNS redirect recipe](../../../plugins/unifi-network/skills/firewall-auditor/references/dns-redirect.md) for packet verification.

## mDNS Settings (2 tools)

- `unifi_get_mdns_settings` — Read site-wide mDNS service settings and network scope
- `unifi_update_mdns_settings` — Update service mode and service lists, then verify persistence

The update preserves network scope. Each supplied service list replaces the entire list; changes require confirmation and may affect service discovery. An uncertain write returns `mutation_applied: null`; read settings before retrying.

Mode `all` requires both service lists to be empty. Mode `custom` requires at least one predefined or custom service; provide the mode and lists together when switching between these modes.

## Threat Management Settings (6 tools)

- `unifi_get_threat_management_settings` — Read site-wide threat management (IDS/IPS) and traffic identification (DPI) settings
- `unifi_update_threat_management_settings` -- Preview, then update IPS or traffic identification settings
- `unifi_get_threat_posture` -- Get the CyberSecure summary and gateway signature status
- `unifi_list_ips_suppressions` -- List suppressed signatures and detection exclusions
- `unifi_create_ips_suppression` -- Suppress a signature globally or for a target (confirm required)
- `unifi_delete_ips_suppression` -- Remove a suppression or one of its targets (confirm required)

See [Threat Management updates](#threat-management-updates) below for scope and verification details.

`unifi_get_threat_management_settings` returns the following fields.

- `ips_mode`: raw controller mode code (`disabled`, `ids`, `ips`, `ipsInline`, or unknown raw string)
- `enabled`: normalized boolean (`true` for active modes `ids`/`ips`/`ipsInline`, `false` for `disabled`, `null` if mode is unknown or missing)
- `enabled_categories`: list of raw threat category codes (`null` when absent from controller)
- `enabled_networks`: list of protected network IDs (`null` when absent from controller)
- `traffic_identification_enabled`: DPI traffic identification flag (strict boolean, `null` if missing or malformed)
- `device_fingerprinting_enabled`: device fingerprinting flag (strict boolean, `null` if missing or malformed)

Controller secrets (such as `utm_token`) and unverified fields are excluded.

### Threat Management updates

`unifi_get_threat_posture` returns the controller's CyberSecure summary for `HOUR`,
`DAY` (default), `WEEK`, or `MONTH`, plus gateway signature status. Missing values
remain null. Signature and summary timestamps use Unix milliseconds. The typed
settings read also exposes the controller's category selection preference.

`unifi_list_ips_suppressions` lists signature suppressions and detection exclusions
from the `ips_suppression` settings section (verified on Network 11.0):

- `suppressions`: one entry per signature and target, with `signature_id`, `signature`,
  `category`, `scope` (`global`, `source`, `destination`, `both`, or null if unknown),
  `mode` and `target`. The raw `suppression_type` and `direction` are kept.
- `exclusions`: addresses excluded from all detection, with the same scope and target fields.

The controller records no creation time. A missing or unreadable section is an error,
never an empty list.

`unifi_create_ips_suppression` suppresses one signature (`signature_id`, with `gid`
defaulting to 1) for all traffic (`scope: global`) or for one `target` in one direction
(`source`, `destination`, `both`). A target is an IPv4 or IPv6 address or a CIDR subnet.
The change merges into the signature's existing suppression, and one already in place
changes nothing. A target for a signature suppressed for all traffic is refused. An
optional `signature` name and `category` code are stored with a new suppression, and the
controller refuses an unknown category.

`unifi_delete_ips_suppression` removes a signature's whole suppression, or one `target`
(optionally in one `scope`). Removing the last target removes the suppression.

Both preview the signature's live entries before and after, apply with `confirm=true`,
read the section back to verify, and need a Network session (an API key alone can read
suppressions but not change them).

`unifi_update_threat_management_settings` accepts partial `update_data`:

- IPS: `ips_mode` (`ids` detection, `ips` prevention, or `disabled`) and
  `enabled_categories` (the complete replacement list of controller category codes).
  `ipsInline` can only be preserved when the controller already uses it.
- Traffic Identification: `traffic_identification_enabled` and
  `device_fingerprinting_enabled` (strict booleans, only when supported).

Use separate calls for IPS and Traffic Identification. Category updates select
manual filtering and are validated against the gateway's current supported catalog.
Disabling IPS also disables filtering and clears its category selection. Re-enabling
manual inspection requires a nonempty category list and networks already configured
for protection in UniFi. This tool does not change protected network membership.

Always inspect the preview before confirming: changes can reduce inspection coverage
or pause identification while the gateway provisions them. MCP previews show live
before/after state; REST action previews show submitted arguments only. Confirmed
writes report persistence separately from acceptance. `collateral_changed_fields`
means the controller also changed a field that was meant to be preserved; inspect
actual settings before another update. A failed verification does not roll back a
write. This verifies configuration persistence, not detection of malicious traffic.

## OON Policies (6 tools)

- `unifi_list_oon_policies` — List OON policies with schedule and targeting summary
- `unifi_get_oon_policy_details` — Get full policy config (secure, qos, route, targets)
- `unifi_create_oon_policy` — Create a new OON policy
- `unifi_update_oon_policy` — Update an existing policy (full object replacement)
- `unifi_toggle_oon_policy` — Toggle a policy on/off
- `unifi_delete_oon_policy` — Delete a policy (requires delete permission)

## DPI Application Lookup (2 tools)

- `unifi_list_dpi_applications` — List/search DPI applications by name (requires API key)
- `unifi_list_dpi_categories` — List DPI application categories (requires API key)

> **Note:** DPI lookup requires `UNIFI_NETWORK_API_KEY` (or `UNIFI_API_KEY` on the `UNIFI_HOST` console).
> The catalogue has over 2,000 applications, so search by name.

## Client Groups (5 tools)

- `unifi_list_client_groups` — List all client groups (network member groups)
- `unifi_get_client_group_details` — Get group details by ID
- `unifi_create_client_group` — Create a new client group with MAC members
- `unifi_update_client_group` — Update an existing group
- `unifi_delete_client_group` — Delete a group (requires delete permission)

## MAC ACL Rules (6 tools)

- `unifi_list_acl_rules` — List MAC ACL rules, optionally filtered by network/VLAN
- `unifi_get_acl_rule_details` — Get rule details by ID
- `unifi_create_acl_rule` — Create a Layer 2 access control rule
- `unifi_update_acl_rule` — Update an existing rule
- `unifi_delete_acl_rule` — Delete a rule (requires delete permission)
- `unifi_set_acl_rule_order` — Reorder a network's rule chain

Rule order is each rule's `acl_index`: lower numbers are evaluated first. To reorder a whole chain, pass every rule ID from `unifi_list_acl_rules`, in the new order, to `unifi_set_acl_rule_order`: it checks the IDs against a fresh read, previews first, applies only with `confirm=true` and reads the order back. To move one rule, change its `acl_index` with `unifi_update_acl_rule`; leave gaps between index values (10, 20, 30) so one rule can move without renumbering the rest.

## Traffic Routes (5 tools)

- `unifi_list_traffic_routes` — List policy-based routing rules
- `unifi_get_traffic_route_details` — Get route details by ID
- `unifi_toggle_traffic_route` — Enable/disable a route
- `unifi_create_traffic_route` — Create with full schema
- `unifi_update_traffic_route` — Update route settings, including the target network or VPN

## Traffic Flows (2 tools)

- `unifi_get_traffic_flows` — Query historical UniFi Traffic Flows from Insights > Flows, with pagination and filters for time range, client, host, port, protocol, application, and direction; each flow includes IPS signature details when an IPS policy matched
- `unifi_get_traffic_flow_statistics` -- Get risk and region counts plus the top clients, destinations, applications and blocking policies

## Port Forwarding (7 tools)

- `unifi_list_port_forwards` — List all port forwarding rules
- `unifi_get_port_forward` — Get rule details by ID
- `unifi_toggle_port_forward` — Enable/disable a rule
- `unifi_create_port_forward` — Preview or create with full schema validation (requires confirmation)
- `unifi_create_simple_port_forward` — Preview or create with simplified schema (requires confirmation)
- `unifi_update_port_forward` — Update rule fields
- `unifi_delete_port_forward` — Delete a rule by ID (requires delete permission)

## QoS / Traffic Shaping (6 tools)

- `unifi_list_qos_rules` — List all QoS rules
- `unifi_get_qos_rule_details` — Get rule details by ID
- `unifi_toggle_qos_rule_enabled` — Enable/disable a rule
- `unifi_create_qos_rule` — Create with full schema
- `unifi_create_simple_qos_rule` — Create with simplified schema
- `unifi_update_qos_rule` — Update rule fields

## Networks, WLANs & AP Groups (16 tools)

- `unifi_list_networks` — List all networks (LAN, WAN, VLAN)
- `unifi_get_network_details` — Get network details by ID
- `unifi_create_network` — Create a network (LAN/VLAN); guest creation requires a verified built-in Hotspot zone
- `unifi_update_network` — Update network fields with exact post-write verification
- `unifi_delete_network` — Delete a network after a live-state preview
- `unifi_list_wlans` — List all wireless LANs
- `unifi_get_wlan_details` — Get WLAN details by ID
- `unifi_create_wlan` — Create a WLAN/SSID with exact post-write verification
- `unifi_update_wlan` — Update WLAN fields and report persisted/dropped/coerced fields
- `unifi_delete_wlan` — Delete a WLAN/SSID
- `unifi_toggle_wlan` — Toggle a WLAN's enabled state
- `unifi_list_ap_groups` — List AP groups
- `unifi_get_ap_group_details` — Get AP-group details by ID
- `unifi_create_ap_group` — Create an AP group
- `unifi_update_ap_group` — Update AP-group fields
- `unifi_delete_ap_group` — Delete an AP group

### Guest networks

Use `purpose="guest"` with the built-in Hotspot zone's `firewall_zone_id` from
`unifi_list_firewall_zones`. Use legacy V2 zone IDs, not Integration API UUIDs.
Guest previews verify the live zone; confirmed creates verify that both guest
purpose and the requested zone persisted. Missing, unrecognized, or non-Hotspot
zones fail before creation. Keep `network_isolation_enabled` false or omit it.

This path supports gateway-routed networks. Converting an existing network's
purpose to guest, switch-routed guest networks, and SD-WAN guest networks remain
unsupported. A failed post-write result can still identify a created resource;
inspect its `mutation_applied` state and resource ID before retrying or cleaning up.

## Switch Management (15 tools)

### Port Profiles
- `unifi_list_port_profiles` — List all port profiles (VLAN, isolation, PoE, STP settings)
- `unifi_get_port_profile_details` — Get full profile configuration by ID
- `unifi_create_port_profile` — Create a new port profile
- `unifi_update_port_profile` — Update an existing profile
- `unifi_delete_port_profile` — Delete a profile (system profiles protected)

### Switch Port Operations
- `unifi_get_switch_ports` — Get port assignments (which profile on which port)
- `unifi_get_port_stats` — Get live port statistics or Network 11 history for selected switch or gateway ports
- `unifi_get_lldp_neighbors` — Get LLDP neighbor discovery table
- `unifi_get_switch_capabilities` — Get hardware capabilities (max ACLs, VLANs, etc.)
- `unifi_set_switch_port_profile` — Assign port profiles to switch ports
- `unifi_power_cycle_port` — Power cycle PoE on a specific port

Call `unifi_get_port_stats` with `mac_address` alone for the live table. Add
`port_indices` for the last hour of history. To inspect an incident, supply
`start` and `end` up to 24 hours apart, as ISO 8601 timestamps with a UTC
offset or epoch seconds or milliseconds.

```json
{
  "mac_address": "02:00:00:00:00:01",
  "port_indices": [1, 2],
  "start": "2026-01-01T08:00:00Z",
  "end": "2026-01-01T09:00:00Z"
}
```

History requires access to the Network 11 `portBySiteByDevice.byPort` schema.
Each entry in `data.ports` includes `port_idx`, `covered_ms`, `samples` and
`gaps`. Sample start times fall in `[start, end)`. Each sample keeps the
controller's `timestamp_ms`, `duration_ms` and unrounded RX/TX counters for
bytes, packets, errors and drops. A shorter than five-minute sample or one
extending past the requested end is marked `partial`. Coverage counts only
time inside the request, by the returned samples. Gaps give the other ranges as
`start_ms` and `end_ms`. A sample that began before `start` is not returned, so
the first gap can be up to five minutes of time the controller did measure; ask
from a five-minute mark, or a little earlier, to include it. Any other gap or an
omitted counter means no measurement. A reported zero is a measurement. Counters alone cannot establish carrier state or link speed.

A port with no samples at all may be one the controller keeps no history for.
On a UDM Pro SE running Network 11.2, both WAN ports report nothing here while
the LAN ports do. Read WAN traffic with `unifi_get_gateway_stats` instead.

`unifi_set_switch_port_profile`, `unifi_configure_port_aggregation` and
`unifi_configure_port_mirror` take only the ports to change. Each entry, matched by
`port_idx`, replaces that port's whole override, so include every field the port
should keep (read them with `unifi_get_switch_ports`); other ports keep their
overrides, and `remove_port_idxs` clears a port's override. After the write the
switch is read back: a key it did not keep is named, the keys a replaced entry left
out are listed per port under `removed_override_keys`, and a pinned link the switch
has not confirmed yet is listed under `unconfirmed_links`.

An uplink can move to an equivalent port profile. The preview compares the current
and proposed profile settings with each port's overrides applied. It lists settings
that would change when it refuses an assignment, and refuses if it cannot read the
profile or the current settings. Keep any per-port overrides you still need in the
replacement entry. The switch may still reconfigure the link when the profile is assigned.

### Advanced Configuration
- `unifi_configure_port_mirror` — Configure port mirroring for packet capture
- `unifi_configure_port_aggregation` — Configure link aggregation (LACP/LAG)
- `unifi_update_switch_stp` — Update STP priority and version
- `unifi_set_jumbo_frames` — Enable/disable jumbo frames

## VPN (10 tools)

- `unifi_list_vpn_clients` — List VPN clients (WireGuard, OpenVPN)
- `unifi_get_vpn_client_details` — Get client details by ID
- `unifi_update_vpn_client_state` — Preview, then enable/disable a VPN client with read-back verification
- `unifi_delete_vpn_client` — Preview, then delete a VPN client
- `unifi_list_vpn_servers` — List VPN servers
- `unifi_get_vpn_server_details` — Get server details by ID
- `unifi_update_vpn_server_alternate_address` — Preview, then update a WireGuard server’s advertised address with read-back verification
- `unifi_update_vpn_server_state` — Preview, then enable/disable a VPN server with read-back verification
- `unifi_get_teleport_settings` — Get Teleport VPN settings: enabled state and client address range
- `unifi_update_teleport_settings` — Preview, then change the Teleport client address range with overlap check and read-back verification

## Devices (15 tools)

- `unifi_list_devices` — List all adopted devices
- `unifi_get_device_details` — Get full device object by MAC
- `unifi_get_device_radio` — Get radio config and stats for a device with radios
- `unifi_update_device_radio` — Update radio settings (TX power, channel, width, antenna selection)
- `unifi_set_device_outdoor_mode` — Preview, then set an AP's outdoor mode override (default/on/off), which decides its allowed channels
- `unifi_set_device_ip_settings` — Preview, then set a device's IP settings (DHCP or a static address); gateways are refused
- `unifi_reboot_device` — Reboot a device by MAC
- `unifi_rename_device` — Rename a device by MAC
- `unifi_adopt_device` — Adopt a pending device
- `unifi_upgrade_device` — Initiate firmware upgrade
- `unifi_locate_device` — Toggle LED blinking to locate any device
- `unifi_set_device_led` -- Override a device LED or restore the site default (confirm required)
- `unifi_set_site_leds` -- Turn device LEDs on or off site-wide (confirm required). Individual overrides take precedence.
- `unifi_toggle_device` -- Disable or enable an adopted device (confirm required). A disabled device stops passing traffic.
- `unifi_force_provision_device` — Force re-provision device configuration

## WiFi Scanning (4 tools)

- `unifi_list_available_channels` -- List channels, DFS requirements and power limits by band for the site's regulatory domain
- `unifi_list_rogue_aps` -- List nearby access points detected by the site's APs
- `unifi_trigger_rf_scan` -- Start a spectrum scan on an AP (confirm required). Scanning can briefly disconnect clients.
- `unifi_get_rf_scan_results` -- Check scan progress and read interference and utilization by channel

## Power Distribution (2 tools)

- `unifi_get_pdu_outlets` -- Compare reported and configured states for each Smart Power PDU outlet
- `unifi_set_outlet_state` -- Switch one PDU outlet on or off and optionally change `cycle_enabled`. Confirmation requires a [preview token](permissions.md#tools-that-can-cut-a-device-off-reachability).

## Clients (16 tools)

- `unifi_list_clients` — List connected clients
- `unifi_get_client_details` — Get full client object by MAC. Listed directly in lazy mode so read-only clients can tie a camera's MAC to its uplink (`ap_mac`, or `sw_mac` and `sw_port`).
- `unifi_get_client_wifi_details` -- Get a wireless client's signal, channel, data rates, retries and roaming statistics
- `unifi_get_client_sessions` -- List association sessions for one client or all clients, newest first
- `unifi_lookup_by_ip` — Quick IP-to-hostname lookup
- `unifi_list_blocked_clients` — List blocked clients
- `unifi_block_client` — Block a client by MAC
- `unifi_unblock_client` — Unblock a client by MAC
- `unifi_update_client` — Set a client's name, its note or both. `create_if_missing=true` prepares a client the controller has not seen yet
- `unifi_rename_client` — Deprecated, use `unifi_update_client`
- `unifi_force_reconnect_client` — Kick a client to force reconnection
- `unifi_authorize_guest` — Authorize a guest client
- `unifi_unauthorize_guest` — Revoke guest authorization
- `unifi_set_client_ip_settings` — Set fixed IP / local DNS record / virtual network override (Wi-Fi clients only: a wired client stays in its switch port's network)
- `unifi_set_client_fixed_ap` — Pin a wireless client to an adopted AP or disable the pin with persisted-state verification
- `unifi_forget_client` -- Permanently delete a client's record, including fixed IP settings and history. [Off by default](permissions.md#tools-that-erase-data-erases_data). Requires confirmation with a preview token.

## Events & Alarms (9 tools)

- `unifi_list_events` — List timestamped event log entries
- `unifi_get_anomalies` -- List network anomalies detected by the controller
- `unifi_get_ips_events` -- Read intrusion detection and prevention alerts
- `unifi_list_alarms` — List active alarms
- `unifi_archive_alarm` — Archive a specific alarm
- `unifi_archive_all_alarms` — Archive all active alarms
- `unifi_get_event_types` — Get exact event keys observed in the 1,000 most recent events within the last 7 days
- `unifi_recent_events` — Events from the in-memory websocket buffer, with listener state (`listening`, `attached`, `buffer_capacity`)
- `unifi_subscribe_events` — The event resource URIs (`network://events/stream` and `network://events/stream/summary`) plus listener state. The resources return the websocket buffer, newest first, and counts by event key; poll them every 5-10 seconds

### Grouped outages

`unifi_list_events` labels rows with `source_view="events"` and `unifi_list_alarms`
uses `source_view="alarms"`. On v2 controllers these correspond to
`/system-log/all` and `/system-log/critical`. Keep the view with the ID. The
same ID and timestamp can describe a group in one view and a different
primary device in the other. Each row carries its own message, severity and
actor MAC and IP when available.

For grouped rows, `affected_device_count` counts distinct MACs, including the
primary device once. The count is a lower bound when
`affected_device_count_partial=true`, which indicates an unreadable member
or more than 1,000 group entries. An absent count means the controller did
not provide a usable group.

Pass `include_affected_devices=true` to either tool for up to 25 devices per
group, primary first. Each entry in `affected_devices` has a MAC and, when
available, a name, IP and model. Check `affected_devices_truncated` before
treating that list as complete.

## Incident Evidence (1 tool)

- `unifi_get_incident_evidence` — Bounded, read-only event evidence for one incident window with per-source coverage and budget usage: a bounded `unifi-incident-evidence-view` by default, or the whole `unifi-incident-evidence` document with `detail="full"` (see [incident evidence](../../../docs/incident-evidence.md)). Listed directly in lazy mode so read-only clients can call it.

## Routing (5 tools)

- `unifi_list_routes` — List user-defined static routes
- `unifi_get_route_details` — Get route details by ID
- `unifi_create_route` — Create a static route
- `unifi_update_route` — Update a static route
- `unifi_list_active_routes` — List active routes from device routing table

## Hotspot / Vouchers (4 tools)

- `unifi_list_vouchers` — List vouchers with optional pagination, code/note search, and field projection
- `unifi_get_voucher_details` — Get voucher details by ID
- `unifi_create_voucher` — Create guest network voucher(s)
- `unifi_revoke_voucher` — Revoke a voucher (requires delete permission)

## User Groups (4 tools)

- `unifi_list_usergroups` — List bandwidth profiles
- `unifi_get_usergroup_details` — Get group details by ID
- `unifi_create_usergroup` — Create a bandwidth profile
- `unifi_update_usergroup` — Update group settings

## Statistics (10 tools)

- `unifi_get_network_stats` — Network-wide statistics
- `unifi_get_dashboard` -- Get the site dashboard summary or request full entries with `summary=false`
- `unifi_get_gateway_stats` -- Get historical WAN and LAN bandwidth, CPU and memory usage
- `unifi_get_client_stats` — Per-client traffic time-series with upload/download totals; optional absolute `start`/`end` window
- `unifi_get_device_stats` — Per-device traffic time-series
- `unifi_get_top_clients` — Clients ranked by traffic inside a window (`duration` or `start`/`end`), sortable by upload or download
- `unifi_get_dpi_stats` — DPI restriction rules and groups (configuration; for DPI traffic see `unifi_get_site_dpi_traffic`)
- `unifi_get_site_dpi_traffic` -- Get site-wide traffic by application or category (requires Traffic Identification)
- `unifi_get_client_dpi_traffic` -- Get traffic by application or category for one client (requires Traffic Identification)
- `unifi_get_alerts` — Recent alerts

On Network 11 controllers the historical and time-series statistics tools (`unifi_get_network_stats`, `unifi_get_gateway_stats`, `unifi_get_client_stats`, `unifi_get_device_stats`, `unifi_get_top_clients`, and `unifi_get_port_stats`) read `/v2/api/stats`, which needs a local Network account with the **Full Admin** role; a **Network: Read Only** account gets HTTP 403. The DPI configuration and traffic tools, `unifi_get_alerts`, and `unifi_get_dashboard` use other endpoints. `unifi_list_clients` and other inventory reads still work read-only.

## Gateway Speed Tests (3 tools)

- `unifi_trigger_speedtest` -- Start a gateway speed test and return immediately (confirm required)
- `unifi_get_speedtest_status` -- Check whether the gateway is still running the test
- `unifi_get_speedtest_results` -- Read past download speeds, upload speeds and latency. Each result identifies the WAN uplink.

## DNS Records (5 tools)

- `unifi_list_dns_records` — List all static DNS records
- `unifi_get_dns_record_details` — Get full record config by ID
- `unifi_create_dns_record` — Create a new DNS record (A, AAAA, CNAME, MX, TXT, SRV)
- `unifi_update_dns_record` — Update a record (partial updates preserved)
- `unifi_delete_dns_record` — Delete a record

## Dynamic DNS (5 tools)

- `unifi_list_dynamic_dns` -- List hostnames, providers and WAN interfaces
- `unifi_get_dynamic_dns_entry_details` -- Read one entry by ID with the provider password or token redacted
- `unifi_create_dynamic_dns` -- Configure a provider to keep a hostname updated (confirm required)
- `unifi_update_dynamic_dns` -- Change selected fields on an existing entry (confirm required)
- `unifi_delete_dynamic_dns` -- Remove a provider entry by ID (confirm required)

## System (11 tools)

- `unifi_get_system_info` — Controller version, uptime, resource usage
- `unifi_get_network_health` — Per-subsystem health (WAN, WWW, LAN, WLAN, VPN), including WAN connectivity-monitor availability and latency
- `unifi_get_site_settings` — Site identity, country, timezone, connectivity monitor and NTP servers
- `unifi_get_mgmt_settings` — Device management settings (device SSH, debug tools, auto-upgrade); stored credentials reported as present/absent
- `unifi_get_snmp_settings` — SNMP v1/v2c and SNMPv3 state (secrets redacted)
- `unifi_update_snmp_settings` — Update SNMP v1/v2c (enabled, community) and SNMPv3 (enabled_v3, username, x_password)
- `unifi_list_backups` — List available backups on the controller
- `unifi_create_backup` — Create a new backup of the controller configuration
- `unifi_delete_backup` — Delete a backup file from the controller
- `unifi_get_autobackup_settings` — Get auto-backup settings
- `unifi_update_autobackup_settings` — Update auto-backup settings

## Tool Registration Modes

| Mode | Initial Tokens | Behavior |
|------|---------------|----------|
| `lazy` (default) | ~2,000 | Meta-tools, `unifi_get_incident_evidence` and `unifi_get_client_details` registered; others load on first use |
| `eager` | ~48,000 | All tools registered immediately |
| `meta_only` | ~1,000 | Only meta-tools; use `unifi_read`, `unifi_change` and `unifi_disrupt` for everything |

Set via `UNIFI_TOOL_REGISTRATION_MODE`. Lazy mode is recommended for LLM clients.

## Matter & Thread (2 tools)

Read-only inventory for Network 11+ endpoints behind Settings > Matter (session authentication required):

- `unifi_list_thread_networks` — List detected Thread networks with their border routers, IEEE 802.15.4 channel, extended PAN ID, and Matter fabrics
- `unifi_list_matter_nodes` — List Matter nodes commissioned through the console (pairing/setup codes are never returned); `thread_client_id` links to client records returned by `unifi_list_clients(filter_type="thread")`
