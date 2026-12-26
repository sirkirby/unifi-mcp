# Permission System — Network Server

All tools are always visible and discoverable. Authorization happens at call time through two concepts: **Permission Mode** and **Policy Gates**.

## Permission Mode

Controls how the server handles mutating tool calls globally.

| Variable | Scope | Values | Default |
|----------|-------|--------|---------|
| `UNIFI_TOOL_PERMISSION_MODE` | All servers | `confirm`, `bypass` | `confirm` |
| `UNIFI_NETWORK_TOOL_PERMISSION_MODE` | Network only | `confirm`, `bypass` | inherits global |

- **`confirm`** (default) returns a preview unless the caller sends `confirm=true`. For ordinary single-console writes, the caller can do this on the first call unless preview tokens are required. Configure human approval in your client.
- **`bypass`** confirms eligible writes automatically. Policy gates still apply. Writes with multiple consoles configured need a target-bound preview token. Tools that erase data or can break reachability always require an explicit confirmation and preview token.

The server-specific variable takes priority over the global one.

## Policy Gates

Fine-grained authorization over which mutations are permitted. Most specific rule wins.

| Specificity | Pattern | Example |
|-------------|---------|---------|
| Global action | `UNIFI_POLICY_<ACTION>` | `UNIFI_POLICY_DELETE=false` |
| Server + action | `UNIFI_POLICY_NETWORK_<ACTION>` | `UNIFI_POLICY_NETWORK_CREATE=true` |
| Server + category + action | `UNIFI_POLICY_NETWORK_<CATEGORY>_<ACTION>` | `UNIFI_POLICY_NETWORK_DEVICES_UPDATE=true` |

Actions: `CREATE`, `UPDATE`, `DELETE`

Accepted values: `true`, `1`, `yes`, `on` (case-insensitive). Unset means the next less-specific rule applies.

## Read-Only Mode

`UNIFI_NETWORK_READ_ONLY=true` (or the global `UNIFI_READ_ONLY=true`) denies every create, update and delete on this server, previews included, whatever the policy gates say. Every tool stays listed. The server variable wins over the global one; an unrecognized value turns read-only mode on. See [Read-Only Mode](../../../docs/permissions.md#read-only-mode).

## Network Categories

The `<CATEGORY>` segment is the config key in the left column. `tools_manifest.json`
records a shorthand per tool (`client_group`, `firewall`, `oon_policy`) that the server
maps to these keys in `unifi_network_mcp/categories.py`; a variable built from the
shorthand, such as `UNIFI_POLICY_NETWORK_CLIENT_GROUP_DELETE`, is never read. A denied
tool's error names the exact variable to set. A dash means no tool gates on that
action, so the variable has no effect.

`categories.py` also defines `dpi`, `guests` and `vpn`, but no tool gates on them, so
their variables have no effect and the server warns about them at startup. VPN tools
gate on `vpn_clients` and `vpn_servers`.

| Category | Create | Update | Delete |
|----------|--------|--------|--------|
| `acl_rules` | `UNIFI_POLICY_NETWORK_ACL_RULES_CREATE` | `UNIFI_POLICY_NETWORK_ACL_RULES_UPDATE` | `UNIFI_POLICY_NETWORK_ACL_RULES_DELETE` |
| `client_groups` | `UNIFI_POLICY_NETWORK_CLIENT_GROUPS_CREATE` | `UNIFI_POLICY_NETWORK_CLIENT_GROUPS_UPDATE` | `UNIFI_POLICY_NETWORK_CLIENT_GROUPS_DELETE` |
| `clients` | — | `UNIFI_POLICY_NETWORK_CLIENTS_UPDATE` | — |
| `content_filters` | `UNIFI_POLICY_NETWORK_CONTENT_FILTERS_CREATE` | `UNIFI_POLICY_NETWORK_CONTENT_FILTERS_UPDATE` | `UNIFI_POLICY_NETWORK_CONTENT_FILTERS_DELETE` |
| `devices` | `UNIFI_POLICY_NETWORK_DEVICES_CREATE` | `UNIFI_POLICY_NETWORK_DEVICES_UPDATE` | — |
| `dns` | `UNIFI_POLICY_NETWORK_DNS_CREATE` | `UNIFI_POLICY_NETWORK_DNS_UPDATE` | `UNIFI_POLICY_NETWORK_DNS_DELETE` |
| `dynamic_dns` | `UNIFI_POLICY_NETWORK_DYNAMIC_DNS_CREATE` | `UNIFI_POLICY_NETWORK_DYNAMIC_DNS_UPDATE` | `UNIFI_POLICY_NETWORK_DYNAMIC_DNS_DELETE` |
| `events` | — | `UNIFI_POLICY_NETWORK_EVENTS_UPDATE` | — |
| `firewall_policies` | `UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_CREATE` | `UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_UPDATE` | `UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_DELETE` |
| `gateway_settings` | — | `UNIFI_POLICY_NETWORK_GATEWAY_SETTINGS_UPDATE` | — |
| `nat_rules` | `UNIFI_POLICY_NETWORK_NAT_RULES_CREATE` | `UNIFI_POLICY_NETWORK_NAT_RULES_UPDATE` | `UNIFI_POLICY_NETWORK_NAT_RULES_DELETE` |
| `networks` | `UNIFI_POLICY_NETWORK_NETWORKS_CREATE` | `UNIFI_POLICY_NETWORK_NETWORKS_UPDATE` | `UNIFI_POLICY_NETWORK_NETWORKS_DELETE` |
| `oon_policies` | `UNIFI_POLICY_NETWORK_OON_POLICIES_CREATE` | `UNIFI_POLICY_NETWORK_OON_POLICIES_UPDATE` | `UNIFI_POLICY_NETWORK_OON_POLICIES_DELETE` |
| `port_forwards` | `UNIFI_POLICY_NETWORK_PORT_FORWARDS_CREATE` | `UNIFI_POLICY_NETWORK_PORT_FORWARDS_UPDATE` | `UNIFI_POLICY_NETWORK_PORT_FORWARDS_DELETE` |
| `qos_rules` | `UNIFI_POLICY_NETWORK_QOS_RULES_CREATE` | `UNIFI_POLICY_NETWORK_QOS_RULES_UPDATE` | — |
| `routes` | `UNIFI_POLICY_NETWORK_ROUTES_CREATE` | `UNIFI_POLICY_NETWORK_ROUTES_UPDATE` | — |
| `snmp` | — | `UNIFI_POLICY_NETWORK_SNMP_UPDATE` | — |
| `switch` | `UNIFI_POLICY_NETWORK_SWITCH_CREATE` | `UNIFI_POLICY_NETWORK_SWITCH_UPDATE` | `UNIFI_POLICY_NETWORK_SWITCH_DELETE` |
| `system` | `UNIFI_POLICY_NETWORK_SYSTEM_CREATE` | `UNIFI_POLICY_NETWORK_SYSTEM_UPDATE` | `UNIFI_POLICY_NETWORK_SYSTEM_DELETE` |
| `traffic_routes` | `UNIFI_POLICY_NETWORK_TRAFFIC_ROUTES_CREATE` | `UNIFI_POLICY_NETWORK_TRAFFIC_ROUTES_UPDATE` | — |
| `usergroups` | `UNIFI_POLICY_NETWORK_USERGROUPS_CREATE` | `UNIFI_POLICY_NETWORK_USERGROUPS_UPDATE` | — |
| `vouchers` | `UNIFI_POLICY_NETWORK_VOUCHERS_CREATE` | — | `UNIFI_POLICY_NETWORK_VOUCHERS_DELETE` |
| `vpn_clients` | — | `UNIFI_POLICY_NETWORK_VPN_CLIENTS_UPDATE` | `UNIFI_POLICY_NETWORK_VPN_CLIENTS_DELETE` |
| `vpn_servers` | — | `UNIFI_POLICY_NETWORK_VPN_SERVERS_UPDATE` | — |
| `wlans` | `UNIFI_POLICY_NETWORK_WLANS_CREATE` | `UNIFI_POLICY_NETWORK_WLANS_UPDATE` | `UNIFI_POLICY_NETWORK_WLANS_DELETE` |

## Risk Classes

Every create, update or delete tool declares a risk class. `unifi_tool_index` shows it
as `risk`, and for a data-erasing tool the variables that enable it as `destructive_gate`.
The API server's action endpoint enforces the same classes and gates ([details](../../../docs/permissions.md#risk-classes-on-the-api-server)).

### Tools that erase data (`erases_data`)

| Tool | Category | Enable with |
|------|----------|-------------|
| `unifi_delete_backup` | `system` | `UNIFI_POLICY_NETWORK_SYSTEM_DESTRUCTIVE` or `UNIFI_POLICY_NETWORK_DESTRUCTIVE` |
| `unifi_forget_client` | `clients` | `UNIFI_POLICY_NETWORK_CLIENTS_DESTRUCTIVE` or `UNIFI_POLICY_NETWORK_DESTRUCTIVE` |

These tools are **off by default**. They need their action gate
(`UNIFI_POLICY_NETWORK_SYSTEM_DELETE` for a backup, `UNIFI_POLICY_NETWORK_CLIENTS_UPDATE`
for forgetting a client, allowed when unset) *and* the destructive gate,
which denies unless one of its variables is `true`. The category variable wins over
the server one. There is no global `UNIFI_POLICY_DESTRUCTIVE`, `UNIFI_POLICY_NETWORK_DELETE=true`
never enables it, and read-only mode still wins. When the gate is closed both the
preview and the confirmed call are refused, and the error names the variable.

The destructive gate also guards one input of a routine tool:
`unifi_update_autobackup_settings` refuses a change to `autobackup_max_files` or
`autobackup_days` that would make the controller prune auto backups it holds now (more
of them than the new count, or older than the new retention) unless the `system`
destructive gate is open. The tool registers `destructive_inputs=True`, so its
index entry lists the gate's variables in `destructive_gate`
(`unifi_tool_index`), and the tool itself stays ungated.

**Upgrading:** `unifi_delete_backup` worked with the `system` delete gate alone before
this release. To keep deleting backups, set `UNIFI_POLICY_NETWORK_SYSTEM_DESTRUCTIVE=true`.
`unifi_forget_client`, which deletes a client's name, notes, fixed IP settings and
historical stats, worked with the `clients` update gate alone. To keep forgetting
clients, set `UNIFI_POLICY_NETWORK_CLIENTS_DESTRUCTIVE=true`.

### Tools that can cut a device off (`reachability`)

`unifi_set_device_ip_settings`, `unifi_update_network`, `unifi_delete_network`,
`unifi_update_device_radio`, `unifi_set_outlet_state`,
`unifi_set_switch_port_profile`, `unifi_configure_port_aggregation`,
`unifi_configure_port_mirror`, `unifi_update_port_profile` and
`unifi_delete_port_profile`.

They need no extra variable, but bypass mode never confirms them: every confirmed call
needs the `preview_token` from that tool's own preview. They run through `unifi_disrupt`, one at a time.
Call the tool with `confirm=false`, read the preview, then repeat the same arguments
with `confirm=true` and the token.

Each preview carries a `reachability` block: the target, its management address now and
after, the devices, ports and clients it affects, whether it touches `operator_path` (the
path this server's host and the controller use), the device's uplink parent and
dependents, the checks passed, a warning and the recovery path. Anything the controller
does not report, such as what a PDU outlet powers, reads `"unknown"`.

The preview and the confirmed call both refuse targets they can tell are unsafe:

- `unifi_set_device_ip_settings`: a static address outside the device's management
  network (its `mgmt_network_id`, else the default LAN).
- `unifi_update_device_radio`: a minimum RSSI above the uplink signal of a mesh device
  that uplinks through that radio.
- `unifi_set_switch_port_profile`, `unifi_configure_port_aggregation`,
  `unifi_configure_port_mirror`: changing (beyond its name), aggregating or mirroring onto
  a port that is the switch's uplink, another device's uplink, or the port this server's
  host or the controller is plugged into.
- `unifi_update_port_profile` (beyond a rename) and `unifi_delete_port_profile`: a profile
  one of those ports uses.
- `unifi_update_network` (addressing, VLAN, purpose, or disabling) and
  `unifi_delete_network`: a network that devices are managed on, or that carries this
  server's host or the controller.
- `unifi_set_outlet_state` is never refused; its block says what the outlet powers is
  unknown.

### Refused inputs of routine tools

Some routine (`none`) tools refuse the specific inputs that could lock you out. The
preview and the confirmed call both refuse, and say why. No variable lifts these.

- `unifi_toggle_device`: disabling a gateway, or a device other devices uplink through.
  Re-enabling is never refused.
- Firewall policies (create, update, toggle on): an enabled BLOCK or REJECT policy from
  the Internal or VPN zone to the Gateway zone that matches any source and destination,
  any source port, TCP or all protocols, not IPv6-only, on any port or a port list or
  range covering SSH 22, HTTPS 443 or inform 8080. A policy narrowed to specific clients,
  networks, IPs or a port group is not judged.
- MAC ACL rules (create, update): an enabled BLOCK rule whose source and destination
  both match a UniFi device managed on the rule's network. An empty MAC list matches
  every MAC, so a deny-all on the management network is refused and a deny-all on a
  network with no managed devices is not.
- `unifi_block_client`: blocking the client whose address is the one this server's host
  routes to the controller from. Behind NAT the controller sees another address, and
  nothing is refused.
- `unifi_update_vpn_server_state`: disabling the VPN server whose client pool holds the
  address this server's host routes to the controller from.
- Static routes (create, update, enable): an enabled route whose destination lies inside
  one of the site's LAN subnets. A wider destination loses to the connected route and
  passes.
- Traffic routes (create, update, toggle on): an enabled IP route whose addresses or
  ranges overlap a LAN subnet. An enabled route whose destinations are unchanged is not
  re-judged.

## Common Scenarios

### Zero config (default)

No configuration needed. Reads run immediately. An unconfirmed change returns a preview when policy allows it. This is the safest default.

### Restrict to firewall and routing changes only

```bash
UNIFI_POLICY_NETWORK_CREATE=false
UNIFI_POLICY_NETWORK_UPDATE=false
UNIFI_POLICY_NETWORK_DELETE=false
UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_CREATE=true
UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_UPDATE=true
UNIFI_POLICY_NETWORK_TRAFFIC_ROUTES_UPDATE=true
UNIFI_POLICY_NETWORK_PORT_FORWARDS_CREATE=true
UNIFI_POLICY_NETWORK_PORT_FORWARDS_UPDATE=true
```

### Lock down deletes only

```bash
UNIFI_POLICY_NETWORK_DELETE=false
```

### Automatic confirmation for eligible writes

```bash
UNIFI_NETWORK_TOOL_PERMISSION_MODE=bypass
UNIFI_POLICY_NETWORK_CREATE=true
UNIFI_POLICY_NETWORK_UPDATE=true
UNIFI_POLICY_NETWORK_DELETE=true
```

### Claude Desktop example

```json
{
  "env": {
    "UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_CREATE": "true",
    "UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_UPDATE": "true",
    "UNIFI_POLICY_NETWORK_DEVICES_UPDATE": "true"
  }
}
```

## Confirmation Flow

When `UNIFI_NETWORK_TOOL_PERMISSION_MODE=confirm` (default), use this two-step pattern to review a change:

1. Call without `confirm` — returns a preview of the change, no mutation occurs
2. Repeat the call with `confirm=true` and the preview token when required

This applies even when a policy gate permits the action.

With `UNIFI_NETWORK_REQUIRE_PREVIEW_TOKEN=true` (or the global `UNIFI_REQUIRE_PREVIEW_TOKEN=true`), each preview returns a `preview_token`, and the call with `confirm=true` must send it back with the same arguments. A token is single use and expires after `UNIFI_PREVIEW_TOKEN_TTL_SECONDS` (default 300). With more than one console configured, every change needs the token from its own preview whatever this setting says. See [Preview Tokens](../../../docs/permissions.md#preview-tokens-opt-in).

## Meta-tools and read-only clients

`unifi_read`, `unifi_change` and `unifi_disrupt` run a Network tool by name, each one only
for its own kind. `unifi_read` runs lookups and is annotated `readOnlyHint: true`.
`unifi_change` runs one ordinary create or edit. `unifi_disrupt` runs one delete, or
anything that interrupts service or changes who gets in or what is protected, and is
annotated `destructiveHint: true`. `unifi_tool_index` shows which one runs each tool in
its `run_with` field. `unifi_load_tools` is annotated `readOnlyHint: false`.

A tool sent to the wrong one is refused with `refused: "wrong_tool"` and a `run_with`
field naming the right one. Nothing is sent. Calls through them skip no check on the
server: they reach the named tool's policy gate and confirmation flow exactly as a
direct call does, and bypass mode injects `confirm=true` the same way.

What they give you is a client-side allowlist that can tell the kinds apart. A client
that permits only `readOnlyHint: true` tools can call `unifi_read` and nothing else, so it
cannot change anything. You can allow `unifi_read` always, ask before `unifi_change`, and ask
or block `unifi_disrupt`. Approving a `unifi_change` or `unifi_disrupt` call means approving
its `tool` and `arguments`. See [MCP discovery and meta-tools](../../../docs/tool-index.md#read-change-and-disrupt).

For a client that should only read:

- Set `UNIFI_POLICY_NETWORK_CREATE`, `UNIFI_POLICY_NETWORK_UPDATE` and
  `UNIFI_POLICY_NETWORK_DELETE` to `false`. That boundary is on the server and holds
  whatever the client permits.
- Set `UNIFI_TOOL_REGISTRATION_MODE=eager`, so every read tool is listed with its own
  `readOnlyHint: true` and the client need not use `unifi_read`. In the default lazy
  mode only the tools in `LAZY_DIRECT_TOOLS` are listed directly
  ([details](../../../docs/incident-evidence.md#read-only-clients-in-lazy-mode)).
- To drop the meta-tools altogether, also set `UNIFI_META_TOOLS_ENABLED=false` with
  `UNIFI_ENABLED_CATEGORIES` or `UNIFI_ENABLED_TOOLS`.

## Backwards Compatibility

The following deprecated variables are still accepted but will be removed in a future release:

| Deprecated | Equivalent |
|------------|-----------|
| `UNIFI_AUTO_CONFIRM=true` | `UNIFI_TOOL_PERMISSION_MODE=bypass` |
| `UNIFI_PERMISSIONS_<CAT>_<ACTION>=true` | `UNIFI_POLICY_NETWORK_<CAT>_<ACTION>=true` |

A deprecated variable is read only when no new-style variable for the same setting is set, and the server logs a deprecation warning at startup.
