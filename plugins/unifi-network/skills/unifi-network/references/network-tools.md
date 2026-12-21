# Network Server Tool Reference (225 tools)

Complete reference for `unifi_*` tools. All read tools are always available. Mutating tools require permissions (see main skill for details). Permission variables use the server's config keys (`CLIENT_GROUPS`, `FIREWALL_POLICIES`, `OON_POLICIES`), not the `permission_category` shorthand in `tools_manifest.json` (`client_group`, `firewall`, `oon_policy`); a denied tool's error names the exact variable to set.

## Table of Contents
- [Meta-Tools](#meta-tools)
- [Clients](#clients)
- [Devices](#devices)
- [Firewall](#firewall)
- [Gateway Settings](#gateway-settings)
- [Networks & WLANs](#networks--wlans)
- [DNS Records](#dns-records)
- [Port Forwarding](#port-forwarding)
- [NAT Rules](#nat-rules)
- [QoS / Traffic Shaping](#qos--traffic-shaping)
- [Traffic Flows](#traffic-flows)
- [Traffic Routes](#traffic-routes)
- [VPN](#vpn)
- [Routing](#routing)
- [MAC ACL Rules](#mac-acl-rules)
- [Events & Alarms](#events--alarms)
- [Incident Evidence](#incident-evidence)
- [Statistics](#statistics)
- [Hotspot / Vouchers](#hotspot--vouchers)
- [User Groups](#user-groups)
- [System](#system)
- [Common Scenarios](#common-scenarios)

---

## Meta-Tools

Always available, regardless of registration mode.

| Tool | Purpose |
|------|---------|
| `unifi_tool_index` | Discover tools (names+descriptions by default; pass `include_schemas` for full schemas) |
| `unifi_execute` | Execute any tool by name (essential in lazy mode) |
| `unifi_batch` | Run several tools as jobs: writes one at a time in submission order, reads concurrently up to a cap |
| `unifi_batch_status` | Check job status: `queued` (with its `position` among the writes ahead), `running`, `done`, `error` or `cancelled` |
| `unifi_batch_cancel` | Cancel jobs that are still `queued`; a running or finished job is reported, not cancelled |

---

## Clients

<!-- AUTO:tools:clients -->
13 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_client_details` | Read | Returns client data for one client by MAC address. |
| `unifi_list_blocked_clients` | Read | Lists clients/devices currently blocked from the network. |
| `unifi_list_clients` | Read | Returns connected clients with mac, name, hostname, ip, status (online/offline), connection type (wired/wireless), and for wireless clien... |
| `unifi_lookup_by_ip` | Read | Quick IP-to-client lookup. |
| `unifi_authorize_guest` | Mutate | Authorize a guest client to access the guest network by MAC address |
| `unifi_block_client` | Mutate | Block a client/device from the network by MAC address |
| `unifi_force_reconnect_client` | Mutate | Force a client to reconnect to the network (kick) by MAC address |
| `unifi_forget_client` | Mutate | Remove/forget a client from the controller's known client history by MAC address. |
| `unifi_rename_client` | Mutate | Rename a client/device in the Unifi Network controller by MAC address |
| `unifi_set_client_fixed_ap` | Mutate | Enable or disable a wireless client's fixed access-point association. |
| `unifi_set_client_ip_settings` | Mutate | Set fixed IP address and/or local DNS record for a client device. |
| `unifi_unauthorize_guest` | Mutate | Revoke authorization for a guest client by MAC address |
| `unifi_unblock_client` | Mutate | Unblock a previously blocked client/device by MAC address |
<!-- /AUTO:tools:clients -->

**Tips:**
- `unifi_lookup_by_ip` is the fastest way to find a specific client when you know its IP
- `unifi_list_clients` returns all currently connected clients — for historical, use events
- MAC addresses are the primary identifier for client operations (format: `AA:BB:CC:DD:EE:FF`)
- `unifi_set_client_ip_settings` saves a fixed IP on the network whose subnet holds it (or `network_id`); the preview warns when that isn't the client's last network. To release a fixed IP while its local DNS record is on, set `local_dns_record_enabled=false` in the same call

---

## Devices

<!-- AUTO:tools:devices -->
23 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_device_details` | Read | Returns device data for one device by MAC address. |
| `unifi_get_device_radio` | Read | Get radio configuration and live statistics for a device with radios (AP, or UDM/gateway with built-in WiFi). |
| `unifi_get_pdu_outlets` | Read | Return per-outlet state for a UniFi Smart Power PDU (UP6 / USP-Strip). |
| `unifi_get_rf_scan_results` | Read | Get RF spectrum scan results for an access point. |
| `unifi_get_speedtest_status` | Read | Check the status of a running speedtest on the gateway. |
| `unifi_list_available_channels` | Read | List allowed RF channels for the site's regulatory domain. |
| `unifi_list_devices` | Read | Returns adopted device inventory with MAC, name, model, IP, firmware version, uptime, status (online/offline/upgrading/etc), device_categ... |
| `unifi_list_rogue_aps` | Read | List neighboring/rogue APs detected by your access points. |
| `unifi_adopt_device` | Mutate | Adopt a pending device into the Unifi Network by MAC address |
| `unifi_force_provision_device` | Mutate | Force re-provision a device, pushing the current configuration from the controller to the device. |
| `unifi_locate_device` | Mutate | Toggle device locate mode (LED blinking) to physically identify a device. |
| `unifi_reboot_device` | Mutate | Reboot a specific device by MAC address |
| `unifi_rename_device` | Mutate | Rename a device in the Unifi Network controller by MAC address |
| `unifi_set_device_ip_settings` | Mutate | Set an adopted device's IP settings: DHCP, or a static address with netmask, gateway and DNS. |
| `unifi_set_device_led` | Mutate | Set the LED override state on a specific device. |
| `unifi_set_device_outdoor_mode` | Mutate | Set an access point's outdoor mode override, which decides the channels it may use (in ETSI countries outdoor APs may not use 5 GHz chann... |
| `unifi_set_outlet_state` | Mutate | Set per-outlet relay state (on/off) and optionally cycle_enabled on a UniFi Smart Power PDU (UP6 / USP-Strip). |
| `unifi_set_site_leds` | Mutate | Toggle all device LEDs site-wide on or off. |
| `unifi_toggle_device` | Mutate | Enable or disable a device without unadopting it. |
| `unifi_trigger_rf_scan` | Mutate | Trigger an RF spectrum scan on an access point. |
| `unifi_trigger_speedtest` | Mutate | Trigger a speedtest on the gateway device. |
| `unifi_update_device_radio` | Mutate | Update radio settings for a specific band on a device with radios (AP, or UDM/gateway with built-in WiFi). |
| `unifi_upgrade_device` | Mutate | Initiate a firmware upgrade for a device by MAC address (uses cached firmware by default) |
<!-- /AUTO:tools:devices -->

**Tips:**
- Pass `status='pending'` to `unifi_list_devices` to find devices waiting for adoption
- Rebooting interrupts service for connected clients — warn the user
- Radio changes affect all clients on that AP

---

## Firewall

<!-- AUTO:tools:firewall -->
22 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_compare_firewall_snapshots` | Read | Compare two firewall snapshots from unifi_save_firewall_snapshot and return only what changed: records added and removed (whole), and for... |
| `unifi_get_firewall_group_details` | Read | Get detailed configuration for a specific firewall group by ID. |
| `unifi_get_firewall_policy_details` | Read | Get detailed configuration for a specific firewall policy by ID. |
| `unifi_get_firewall_policy_order` | Read | Get the order of the user-defined firewall policies between two zones through the V2 API, as V2 policy IDs split into before_predefined_i... |
| `unifi_get_firewall_policy_ordering` | Read | Get user-defined firewall policy ordering for a source/destination firewall zone pair. |
| `unifi_list_firewall_groups` | Read | List firewall groups (address and port groups) used as reusable objects in firewall policies. |
| `unifi_list_firewall_policies` | Read | List firewall policies configured on the Unifi Network controller. |
| `unifi_list_firewall_zones` | Read | List controller firewall zones (V2 API) with the network IDs assigned to each (networks; resolve them with unifi_list_networks). |
| `unifi_list_legacy_firewall_rules` | Read | List legacy pre-zone-based firewall rules from the UniFi controller. |
| `unifi_save_firewall_snapshot` | Read | Read the whole firewall configuration fresh (policies, zones, firewall groups, legacy rules) and keep it on the server as a snapshot. |
| `unifi_create_firewall_group` | Mutate | Create a new firewall group (address or port group). |
| `unifi_create_firewall_policy` | Mutate | Create a V2 zone-based firewall policy with schema validation. |
| `unifi_create_firewall_zone` | Mutate | Create a new firewall zone. |
| `unifi_delete_firewall_group` | Mutate | Delete a firewall group. |
| `unifi_delete_firewall_policy` | Mutate | Delete a firewall policy by ID. |
| `unifi_delete_firewall_zone` | Mutate | Delete a firewall zone by ID. |
| `unifi_reorder_firewall_policies` | Mutate | Reorder user-defined firewall policies for a source/destination firewall zone pair. |
| `unifi_set_firewall_policy_order` | Mutate | Reorder the user-defined firewall policies between two zones through the V2 API, with a read-back of the applied order. |
| `unifi_toggle_firewall_policy` | Mutate | Enable or disable a specific firewall policy by ID. |
| `unifi_update_firewall_group` | Mutate | Update an existing firewall group. |
| `unifi_update_firewall_policy` | Mutate | Update specific fields of an existing V2 zone-based firewall policy by ID. |
| `unifi_update_firewall_zone` | Mutate | Rename an existing firewall zone by ID. |
<!-- /AUTO:tools:firewall -->

**Tips:**
- Use `unifi_create_firewall_policy` for all V2 zone-based firewall creates. Discover zone IDs with `unifi_list_firewall_zones` and network IDs with `unifi_list_networks` first; never hardcode them. See the `firewall-manager` skill for worked examples.
- Always list existing policies first to understand current rule set before adding new ones
- Zone IDs come from `unifi_list_firewall_zones` — don't guess them

---

## Gateway Settings

Gateway-wide security / NAT / connection-tracking settings (the controller's `usg` singleton).

<!-- AUTO:tools:gateway_settings -->
2 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_gateway_settings` | Read | Get the gateway (USG) settings: security (GeoIP filtering, SYN cookies, ICMP redirects, DNS verification), NAT/UPnP (UPnP, NAT-PMP, MSS c... |
| `unifi_update_gateway_settings` | Mutate | Update gateway (USG) settings. |
<!-- /AUTO:tools:gateway_settings -->

**Tips:**
- `unifi_update_gateway_settings` is confirm-gated: call with `confirm=false` first to preview the change and any security/reachability warnings, then re-call with `confirm=true`.
- Pass only the fields you want to change; current values (including the nested `dns_verification` object) are preserved via deep-merge.

---

## Networks & WLANs

<!-- AUTO:tools:network -->
16 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_ap_group_details` | Read | Get details of a specific AP group by ID, including member APs and WLANs. |
| `unifi_get_network_details` | Read | Get details for a specific network by ID. |
| `unifi_get_wlan_details` | Read | Get details for a specific WLAN by ID. |
| `unifi_list_ap_groups` | Read | List all AP groups configured on the controller. |
| `unifi_list_networks` | Read | Returns configured networks (LAN, WAN, VLAN-only) with name, purpose, IP subnet, VLAN ID, DHCP settings, and enabled state. |
| `unifi_list_wlans` | Read | List configured Wireless LANs (WLANs) on the Unifi Network controller. |
| `unifi_create_ap_group` | Mutate | Create a new AP group to control which APs broadcast which SSIDs. |
| `unifi_create_network` | Mutate | Create a new network (LAN/VLAN) with schema validation. |
| `unifi_create_wlan` | Mutate | Create a new Wireless LAN (WLAN/SSID) with schema validation. |
| `unifi_delete_ap_group` | Mutate | Delete an AP group by ID. |
| `unifi_delete_network` | Mutate | Delete a LAN/VLAN network by ID. |
| `unifi_delete_wlan` | Mutate | Delete a WLAN/SSID by ID. |
| `unifi_toggle_wlan` | Mutate | Toggle a WLAN/SSID on or off. |
| `unifi_update_ap_group` | Mutate | Update an existing AP group's configuration. |
| `unifi_update_network` | Mutate | Update specific fields of an existing network (LAN/VLAN). |
| `unifi_update_wlan` | Mutate | Update specific fields of an existing WLAN (SSID). |
<!-- /AUTO:tools:network -->

**Tips:**
- Network creation is disabled by default — requires `UNIFI_POLICY_NETWORK_NETWORKS_CREATE=true`
- WLAN creation similarly requires `UNIFI_POLICY_NETWORK_WLANS_CREATE=true`
- Networks and WLANs are related but separate: a WLAN connects to a network

---

## DNS Records

Manage static DNS A/AAAA/CNAME/MX/TXT/NS/SRV records on the controller's local DNS resolver.

<!-- AUTO:tools:dns -->
5 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_dns_record_details` | Read | Get details for a specific DNS record by ID. |
| `unifi_list_dns_records` | Read | List all static DNS records configured on the controller. |
| `unifi_create_dns_record` | Mutate | Create a new static DNS record. |
| `unifi_delete_dns_record` | Mutate | Delete a static DNS record. |
| `unifi_update_dns_record` | Mutate | Update an existing DNS record. |
<!-- /AUTO:tools:dns -->

---

## Dynamic DNS

Manage the controller's native Dynamic DNS provider entries (Settings → Internet → Dynamic DNS).

<!-- AUTO:tools:dynamic_dns -->
5 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_dynamic_dns_entry_details` | Read | Get details for a specific Dynamic DNS entry by ID. |
| `unifi_list_dynamic_dns` | Read | List all Dynamic DNS provider entries configured on the controller. |
| `unifi_create_dynamic_dns` | Mutate | Create a new Dynamic DNS provider entry. |
| `unifi_delete_dynamic_dns` | Mutate | Delete a Dynamic DNS entry. |
| `unifi_update_dynamic_dns` | Mutate | Update an existing Dynamic DNS entry. |
<!-- /AUTO:tools:dynamic_dns -->

---

## NAT Rules

<!-- AUTO:tools:nat -->
6 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_nat_rule` | Read | Get a NAT rule from the V2 controller API. |
| `unifi_list_nat_rules` | Read | List NAT rules from the V2 controller API. |
| `unifi_create_nat_rule` | Mutate | Create an IPv4 V2 NAT rule (DNAT, SNAT or MASQUERADE) with verified readback; disabled by default. |
| `unifi_delete_nat_rule` | Mutate | Delete a manual V2 NAT rule and verify its absence. |
| `unifi_toggle_nat_rule` | Mutate | Set a manual V2 NAT rule's enabled state explicitly; setting its current state is a no-op. |
| `unifi_update_nat_rule` | Mutate | Update a manual V2 NAT rule with verified fresh readback. |
<!-- /AUTO:tools:nat -->

## Port Forwarding

<!-- AUTO:tools:port_forwards -->
7 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_port_forward` | Read | Get a specific port forwarding rule by ID from your Unifi Network controller. |
| `unifi_list_port_forwards` | Read | List all port forwarding rules on your Unifi Network controller. |
| `unifi_create_port_forward` | Mutate | Create a new port forwarding rule on your Unifi Network controller using schema validation. |
| `unifi_create_simple_port_forward` | Mutate | Create a port forward using a simplified schema. |
| `unifi_delete_port_forward` | Mutate | Delete a port forwarding rule by ID. |
| `unifi_toggle_port_forward` | Mutate | Toggle a port forwarding rule on or off on your Unifi Network controller. |
| `unifi_update_port_forward` | Mutate | Update specific fields of an existing port forwarding rule using schema validation. |
<!-- /AUTO:tools:port_forwards -->

---

## QoS / Traffic Shaping

<!-- AUTO:tools:qos -->
6 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_qos_rule_details` | Read | Get details for a specific QoS rule by ID. |
| `unifi_list_qos_rules` | Read | List all QoS rules on the Unifi Network controller for the current site. |
| `unifi_create_qos_rule` | Mutate | Create a new QoS rule on the Unifi Network controller. |
| `unifi_create_simple_qos_rule` | Mutate | Create a QoS rule using a simplified high-level schema. |
| `unifi_toggle_qos_rule_enabled` | Mutate | Enable or disable a specific QoS rule by ID. |
| `unifi_update_qos_rule` | Mutate | Update specific fields of an existing QoS rule. |
<!-- /AUTO:tools:qos -->

---

## Traffic Flows

<!-- AUTO:tools:traffic_flows -->
2 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_traffic_flow_statistics` | Read | Aggregated UniFi Traffic Flows summary (Insights > Flows 'Flow Summary'). |
| `unifi_get_traffic_flows` | Read | Query historical UniFi Traffic Flows (Insights > Flows). |
<!-- /AUTO:tools:traffic_flows -->

---

## Traffic Routes

<!-- AUTO:tools:traffic_routes -->
5 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_traffic_route_details` | Read | Get detailed information for a specific traffic route by ID. |
| `unifi_list_traffic_routes` | Read | List all traffic routes (policy-based routing rules) for the current site. |
| `unifi_create_traffic_route` | Mutate | Create a narrowly scoped Traffic Route (policy-based route). |
| `unifi_toggle_traffic_route` | Mutate | Toggle a traffic route on/off by ID. |
| `unifi_update_traffic_route` | Mutate | Update a traffic route's settings. |
<!-- /AUTO:tools:traffic_routes -->

---

## VPN

<!-- AUTO:tools:vpn -->
10 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_teleport_settings` | Read | Get the site's Teleport VPN settings: whether Teleport is enabled and its client address range (subnet_cidr, gateway-address form such as... |
| `unifi_get_vpn_client_details` | Read | Get details for a specific VPN client by ID. |
| `unifi_get_vpn_server_details` | Read | Get details for a specific VPN server by ID. |
| `unifi_list_vpn_clients` | Read | List all configured VPN clients (Wireguard, OpenVPN, etc). |
| `unifi_list_vpn_servers` | Read | List all configured VPN servers (Wireguard, OpenVPN, L2TP, etc). |
| `unifi_delete_vpn_client` | Mutate | Delete a VPN client configuration by ID. |
| `unifi_update_teleport_settings` | Mutate | Change the Teleport VPN client address range (subnet_cidr), for example to move it off a range that collides with networks remote clients... |
| `unifi_update_vpn_client_state` | Mutate | Enable or disable a specific VPN client by ID. |
| `unifi_update_vpn_server_alternate_address` | Mutate | Update the advertised alternate hostname or IPv4 address for a WireGuard VPN server. |
| `unifi_update_vpn_server_state` | Mutate | Enable or disable a specific VPN server by ID. |
<!-- /AUTO:tools:vpn -->

**Tips:**
- VPN client mutations are enabled by default; VPN server mutations are disabled
- State changes take effect immediately — active tunnels will be disrupted

---

## Routing

<!-- AUTO:tools:routing -->
5 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_route_details` | Read | Get detailed information about a specific static route by its ID |
| `unifi_list_active_routes` | Read | List all active routes from the device routing table. |
| `unifi_list_routes` | Read | List all user-defined static routes for the current site. |
| `unifi_create_route` | Mutate | Create a new static route for advanced routing configuration. |
| `unifi_update_route` | Mutate | Update an existing static route's properties. |
<!-- /AUTO:tools:routing -->

---

## Matter & Thread

<!-- AUTO:tools:matter -->
2 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_list_matter_nodes` | Read | List Matter nodes commissioned through the UniFi Network console (Network 11+). |
| `unifi_list_thread_networks` | Read | List Thread networks detected by the UniFi Network console (Network 11+), including border routers, channel, extended PAN ID, and Matter ... |
<!-- /AUTO:tools:matter -->

**Tips:**
- Read-only, Network 11 or later; needs a local session login (an API key alone is refused)

---

## MAC ACL Rules

<!-- AUTO:tools:acl -->
6 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_acl_rule_details` | Read | Get detailed configuration for a specific MAC ACL rule by ID. |
| `unifi_list_acl_rules` | Read | List MAC ACL rules (Policy Engine) for Layer 2 access control. |
| `unifi_create_acl_rule` | Mutate | Create a new MAC ACL rule for Layer 2 access control within a VLAN. |
| `unifi_delete_acl_rule` | Mutate | Delete a MAC ACL rule. |
| `unifi_set_acl_rule_order` | Mutate | Reorder the MAC ACL rule chain for one network. |
| `unifi_update_acl_rule` | Mutate | Update an existing MAC ACL rule. |
<!-- /AUTO:tools:acl -->

**Tips:**
- This is the only category with a delete tool — requires `UNIFI_POLICY_NETWORK_ACL_RULES_DELETE=true`
- Order is `acl_index` (lower is evaluated first). To reorder a whole chain, pass every rule ID from `unifi_list_acl_rules` in the new order to `unifi_set_acl_rule_order`; it previews first. To move one rule, set its `acl_index` with `unifi_update_acl_rule`.

---

## Content Filtering

<!-- AUTO:tools:content_filtering -->
5 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_content_filter_details` | Read | Get detailed configuration for a specific content filtering profile by ID. |
| `unifi_list_content_filters` | Read | List content filtering profiles. |
| `unifi_create_content_filter` | Mutate | Create a content filtering profile with a non-empty blocked_categories list and exactly one non-empty client_macs or network_ids scope. |
| `unifi_delete_content_filter` | Mutate | Delete a content filtering profile. |
| `unifi_update_content_filter` | Mutate | Update an existing content filtering profile. |
<!-- /AUTO:tools:content_filtering -->

**Tips:**
- Profiles apply DNS-based category blocking (FAMILY, MALWARE, PHISHING, etc.) and safe search
- Target by client MACs (per-device) or network IDs (per-VLAN)
- Use `unifi_get_content_filter_details` to fetch the current profile before updating

---

## Switch Management

<!-- AUTO:tools:switch -->
15 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_lldp_neighbors` | Read | Get LLDP neighbor discovery table for a switch. |
| `unifi_get_port_profile_details` | Read | Get detailed configuration for a specific port profile by ID. |
| `unifi_get_port_stats` | Read | Get live port statistics for a switch. |
| `unifi_get_switch_capabilities` | Read | Get switch hardware capabilities including max ACL rules, max VLANs, max aggregation sessions, max mirror sessions, STP config, and jumbo... |
| `unifi_get_switch_ports` | Read | Get port assignments for a specific switch. |
| `unifi_list_port_profiles` | Read | List all port profiles (port configurations) on the controller. |
| `unifi_configure_port_aggregation` | Mutate | Configure link aggregation (LACP/LAG) on a switch. |
| `unifi_configure_port_mirror` | Mutate | Configure port mirroring on a switch. |
| `unifi_create_port_profile` | Mutate | Create a new port profile. |
| `unifi_delete_port_profile` | Mutate | Delete a port profile. |
| `unifi_power_cycle_port` | Mutate | Power cycle PoE on a specific switch port. |
| `unifi_set_jumbo_frames` | Mutate | Enable or disable jumbo frames on a switch. |
| `unifi_set_switch_port_profile` | Mutate | Assign port profiles and other per-port overrides on a switch. |
| `unifi_update_port_profile` | Mutate | Update an existing port profile. |
| `unifi_update_switch_stp` | Mutate | Update STP (Spanning Tree Protocol) configuration for a switch. |
<!-- /AUTO:tools:switch -->

**Tips:**
- Use `unifi_list_devices` to find switch MAC addresses (required for most switch tools)
- Port override tools merge by `port_idx`: send only the ports to change, each with every field it should keep (read them with `unifi_get_switch_ports`); other ports keep their overrides. Clear a port's override with `remove_port_idxs`, and check the preview's current and proposed entries before confirming
- System profiles (`attr_no_delete=true`) cannot be deleted
- Port mirroring is limited by `switch_caps.max_mirror_sessions` (typically 1)
- Link aggregation requires consecutive ports at the same speed

---

## Client Groups

<!-- AUTO:tools:client_groups -->
5 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_client_group_details` | Read | Get detailed configuration for a specific client group by ID. |
| `unifi_list_client_groups` | Read | List client groups (network member groups). |
| `unifi_create_client_group` | Mutate | Create a new client group (network member group). |
| `unifi_delete_client_group` | Mutate | Delete a client group. |
| `unifi_update_client_group` | Mutate | Update an existing client group. |
<!-- /AUTO:tools:client_groups -->

**Tips:**
- Client groups organize devices by MAC address for use in OON policies and firewall rules
- Delete requires `UNIFI_POLICY_NETWORK_CLIENT_GROUPS_DELETE=true`

---

## OON Policies

<!-- AUTO:tools:oon -->
6 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_oon_policy_details` | Read | Get detailed configuration for a specific OON policy by ID. |
| `unifi_list_oon_policies` | Read | List OON (Object-Oriented Network) policies. |
| `unifi_create_oon_policy` | Mutate | Create a new OON (Object-Oriented Network) policy for internet access scheduling, app blocking, bandwidth limiting, or VPN routing. |
| `unifi_delete_oon_policy` | Mutate | Delete an OON policy. |
| `unifi_toggle_oon_policy` | Mutate | Toggle an OON policy on or off. |
| `unifi_update_oon_policy` | Mutate | Update an existing OON policy. |
<!-- /AUTO:tools:oon -->

**Tips:**
- OON policies control internet scheduling (bedtime blackouts), app blocking, QoS, and VPN routing
- Policies can target specific MACs (target_type=CLIENTS) or client groups (target_type=GROUPS)
- Use `unifi_toggle_oon_policy` for quick enable/disable without sending the full object
- Delete requires `UNIFI_POLICY_NETWORK_OON_POLICIES_DELETE=true`

---

## DPI Application Lookup

<!-- AUTO:tools:dpi -->
2 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_list_dpi_applications` | Read | List DPI applications available for use in firewall rules and OON policies. |
| `unifi_list_dpi_categories` | Read | List DPI application categories (e.g., 'Instant messengers', 'Peer-to-peer networks', 'Media streaming services'). |
<!-- /AUTO:tools:dpi -->

**Tips:**
- Requires `UNIFI_API_KEY` or `UNIFI_NETWORK_API_KEY` (official integration API)
- As of Network App 10.1.85, only categories 0-1 (IM, P2P) are populated (~2,100 apps)
- Categories 4+ (streaming, social media) are not yet available — add via UI and read back IDs
- Use `search` parameter on `unifi_list_dpi_applications` for name-based lookup

---

## Events & Alarms

<!-- AUTO:tools:events -->
7 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_event_types` | Read | Get recently observed exact event keys for filtering events. |
| `unifi_list_alarms` | Read | Returns active alarms (security alerts, connectivity issues, firmware warnings). |
| `unifi_list_events` | Read | Returns timestamped event log entries (client connects/disconnects, device state changes, firmware updates, config changes) sorted newest... |
| `unifi_recent_events` | Read | Get recent events from the in-memory websocket buffer. |
| `unifi_subscribe_events` | Read | Returns a handle describing how to subscribe to live network events. |
| `unifi_archive_alarm` | Mutate | Archive (resolve/dismiss) a specific alarm by its ID |
| `unifi_archive_all_alarms` | Mutate | Archive (resolve/dismiss) all active alarms |
<!-- /AUTO:tools:events -->

**Tips:**
- Use `unifi_get_event_types` first to understand what event types are available for filtering
- Events are the primary audit trail for network changes

---

## Incident Evidence

<!-- AUTO:tools:incident_evidence -->
1 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_incident_evidence` | Read | Collects bounded, read-only Network event evidence for one incident window. |
<!-- /AUTO:tools:incident_evidence -->

---

## Statistics

<!-- AUTO:tools:stats -->
15 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_alerts` | Read | Get recent alerts from the Unifi Network controller |
| `unifi_get_anomalies` | Read | Get network anomaly detection events. |
| `unifi_get_client_dpi_traffic` | Read | Get per-client DPI traffic data by application or category. |
| `unifi_get_client_sessions` | Read | Get client association sessions (connect time, disconnect time, duration, AP), newest first, for one client or all clients. |
| `unifi_get_client_stats` | Read | Get a client's traffic time-series from the controller's per-client report. |
| `unifi_get_client_wifi_details` | Read | Get detailed WiFi statistics for a single wireless client including signal, noise, satisfaction, tx/rx rates, retries, roam count, channe... |
| `unifi_get_dashboard` | Read | Get the pre-aggregated site dashboard. |
| `unifi_get_device_stats` | Read | Returns historical traffic time-series (rx/tx bytes, client counts) for one device by MAC or _id. |
| `unifi_get_dpi_stats` | Read | List the DPI restriction rules (per-application and per-category block or rate-limit rules) and the restriction groups that bundle them. |
| `unifi_get_gateway_stats` | Read | Get gateway WAN/LAN performance history including bandwidth, CPU, and memory utilization. |
| `unifi_get_ips_events` | Read | Get IPS/IDS security events (intrusion detection/prevention alerts). |
| `unifi_get_network_stats` | Read | Get network statistics from the Unifi Network controller |
| `unifi_get_site_dpi_traffic` | Read | Get actual DPI traffic data by application or category for the entire site. |
| `unifi_get_speedtest_results` | Read | Get historical speedtest results including download, upload (Mbps), and latency (ms). |
| `unifi_get_top_clients` | Read | Rank clients by traffic inside a time window — the first call when working an upload or egress spike ('who sent data between 02:00 and 05... |
<!-- /AUTO:tools:stats -->

**Tips:**
- `unifi_get_top_clients` is the fastest way to find bandwidth hogs
- DPI stats show application-level breakdown (streaming, social media, gaming, etc.)
- Stats tools accept time range parameters for historical data

---

## Hotspot / Vouchers

<!-- AUTO:tools:hotspot -->
4 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_voucher_details` | Read | Get detailed information about a specific voucher by its ID |
| `unifi_list_vouchers` | Read | List hotspot vouchers for the current site. |
| `unifi_create_voucher` | Mutate | Create hotspot voucher(s) for guest network access. |
| `unifi_revoke_voucher` | Mutate | Revoke/delete a hotspot voucher by its ID, preventing further use |
<!-- /AUTO:tools:hotspot -->

**Tips:**
- Vouchers are one-time or multi-use codes for guest captive portal
- You can set duration, bandwidth limits, and data quotas per voucher

---

## User Groups

<!-- AUTO:tools:usergroups -->
4 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_usergroup_details` | Read | Get detailed information about a specific user group by its ID |
| `unifi_list_usergroups` | Read | List all user groups (bandwidth profiles) for the current site. |
| `unifi_create_usergroup` | Mutate | Create a new user group (bandwidth profile) with optional speed limits. |
| `unifi_update_usergroup` | Mutate | Update an existing user group's name or bandwidth limits. |
<!-- /AUTO:tools:usergroups -->

---

## System

<!-- AUTO:tools:system,config -->
19 tools.

| Tool | Type | Description |
|------|------|-------------|
| `unifi_get_autobackup_settings` | Read | Get auto-backup settings (enabled state, schedule, retention count, cloud backup). |
| `unifi_get_mdns_settings` | Read | Get site-wide mDNS service settings and read-only network scope. |
| `unifi_get_mgmt_settings` | Read | Get the site's device management (mgmt) settings, read-only: device SSH state and user name, password-auth flag, authorised-key count, wh... |
| `unifi_get_network_health` | Read | Returns per-subsystem health for WAN, WWW, LAN, WLAN, and VPN: status, device counts (gateways/switches/APs, adopted, disconnected, pendi... |
| `unifi_get_site_settings` | Read | Get current site settings: site identity, regulatory country code, timezone, connectivity monitor (enabled, uplink type) and NTP servers. |
| `unifi_get_snmp_settings` | Read | Get current SNMP settings for the site: v1/v2c enabled state and community string, SNMPv3 enabled state and user name. |
| `unifi_get_system_info` | Read | Returns controller version, uptime, hostname, device and client counts, update availability, and console CPU and memory usage. |
| `unifi_get_threat_management_settings` | Read | Get site-wide threat management (IDS/IPS) and traffic identification settings. |
| `unifi_get_threat_posture` | Read | Get CyberSecure threat posture for HOUR, DAY, WEEK, or MONTH, including allowlisted gateway signature status. |
| `unifi_list_backups` | Read | List available backups on the controller. |
| `unifi_list_ips_suppressions` | Read | List IPS signature suppressions (one entry per signature and target, with scope global, source, destination, or both) and detection exclu... |
| `unifi_create_backup` | Mutate | Create a new backup of the controller configuration. |
| `unifi_create_ips_suppression` | Mutate | Suppress an IPS signature for all traffic, or for one address or CIDR subnet in one direction, and verify persistence. |
| `unifi_delete_backup` | Mutate | Delete a backup file from the controller. |
| `unifi_delete_ips_suppression` | Mutate | Remove an IPS signature's suppression, or one of its targets, and verify persistence. |
| `unifi_update_autobackup_settings` | Mutate | Update auto-backup settings. |
| `unifi_update_mdns_settings` | Mutate | Update site-wide mDNS service mode, predefined services, or custom services. |
| `unifi_update_snmp_settings` | Mutate | Update SNMP settings for the site: v1/v2c (enabled, community) and SNMPv3 (enabled_v3, username, x_password). |
| `unifi_update_threat_management_settings` | Mutate | Update site-wide IPS mode/category selection or traffic identification settings and verify persistence. |
<!-- /AUTO:tools:system,config -->

**Tips:**
- `unifi_get_network_health` is the best "is everything OK?" check
- `unifi_get_system_info` tells you controller version and capabilities

---

## Common Scenarios

### "Who's eating all the bandwidth?"
1. `unifi_get_top_clients` → find the top bandwidth consumers
2. `unifi_get_client_details(mac_address="...")` → identify the device
3. `unifi_get_site_dpi_traffic` → see what applications and categories are using bandwidth

### "Client can't connect to WiFi"
1. `unifi_list_clients` → see if client appears at all
2. `unifi_lookup_by_ip(ip_address="...")` → quick lookup if IP is known
3. `unifi_list_blocked_clients` → check if it's been blocked
4. `unifi_list_wlans` → verify SSID is active
5. `unifi_list_events` → look for connection failure events

### "Set up a guest network"
1. `unifi_list_networks` → see existing networks
2. `unifi_create_network(network_data={"name": "Guest", "purpose": "vlan-only", "vlan": 100})` → create VLAN
3. `unifi_create_wlan(wlan_data={"name": "Guest WiFi", "networkconf_id": "...", "security": "open"})` → create SSID
4. `unifi_create_voucher(...)` → create access codes

### "Open a port for a game server"
1. `unifi_lookup_by_ip(ip_address="192.168.1.50")` → confirm the server is on the network
2. `unifi_create_simple_port_forward(rule={"name": "Game Server", "ext_port": "25565", "to_ip": "192.168.1.50"})` → create rule
3. `unifi_list_firewall_policies` → verify no firewall rule blocks it

### "Network health check"
```
unifi_batch(operations=[
    {"tool": "unifi_get_system_info"},
    {"tool": "unifi_get_network_health"},
    {"tool": "unifi_list_devices"},
    {"tool": "unifi_get_alerts"},
    {"tool": "unifi_get_top_clients"}
])
```

### "What happened in the last hour?"
1. `unifi_list_events(within_hours=1, start=0)` → recent events
2. `unifi_list_alarms` → any active alarms
3. `unifi_get_alerts` → system alerts
