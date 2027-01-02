# Permission System — Access Server

All tools are always visible and discoverable. Authorization happens at call time through two concepts: **Permission Mode** and **Policy Gates**.

## Permission Mode

Controls how the server handles mutating tool calls globally.

| Variable | Scope | Values | Default |
|----------|-------|--------|---------|
| `UNIFI_TOOL_PERMISSION_MODE` | All servers | `confirm`, `bypass` | `confirm` |
| `UNIFI_ACCESS_TOOL_PERMISSION_MODE` | Access only | `confirm`, `bypass` | inherits global |

- **`confirm`** (default) returns a preview unless the caller sends `confirm=true`. For ordinary single-console writes, the caller can do this on the first call unless preview tokens are required. Configure human approval in your client.
- **`bypass`** confirms eligible writes automatically. Policy gates still apply. Writes with multiple consoles configured need a target-bound preview token. Tools that erase data or can break reachability always require an explicit confirmation and preview token.

The server-specific variable takes priority over the global one.

## Policy Gates

Fine-grained authorization over which mutations are permitted. Most specific rule wins.

| Specificity | Pattern | Example |
|-------------|---------|---------|
| Global action | `UNIFI_POLICY_<ACTION>` | `UNIFI_POLICY_DELETE=false` |
| Server + action | `UNIFI_POLICY_ACCESS_<ACTION>` | `UNIFI_POLICY_ACCESS_CREATE=true` |
| Server + category + action | `UNIFI_POLICY_ACCESS_<CATEGORY>_<ACTION>` | `UNIFI_POLICY_ACCESS_DOORS_UPDATE=true` |

Actions: `CREATE`, `UPDATE`, `DELETE`

Accepted values: `true`, `1`, `yes`, `on` (case-insensitive). Unset means the next less-specific rule applies.

## Read-Only Mode

`UNIFI_ACCESS_READ_ONLY=true` (or the global `UNIFI_READ_ONLY=true`) denies every create, update and delete on this server, previews included, whatever the policy gates say. Every tool stays listed. The server variable wins over the global one; an unrecognized value turns read-only mode on. See [Read-Only Mode](../../../docs/permissions.md#read-only-mode).

## Access Categories

Ordinary create, update and delete gates default to allowed. Other limits still apply. Operations control physical security hardware (doors, locks and credential assignments), so consider denying the categories you do not use.

| Category | Create | Update | Delete | Notes |
|----------|--------|--------|--------|-------|
| `credentials` | `UNIFI_POLICY_ACCESS_CREDENTIALS_CREATE` | — | `UNIFI_POLICY_ACCESS_CREDENTIALS_DELETE` | NFC, PIN, mobile credentials |
| `devices` | — | `UNIFI_POLICY_ACCESS_DEVICES_UPDATE` | — | Device settings and reboot |
| `doors` | — | `UNIFI_POLICY_ACCESS_DOORS_UPDATE` | — | Lock/unlock physical doors |
| `events` | — | — | — | System-generated, read-only |
| `policies` | — | `UNIFI_POLICY_ACCESS_POLICIES_UPDATE` | — | Access policy assignment; schedules are read under this category |
| `system` | — | — | — | System info, read-only |
| `visitors` | `UNIFI_POLICY_ACCESS_VISITORS_CREATE` | — | `UNIFI_POLICY_ACCESS_VISITORS_DELETE` | Time-bounded visitor passes |

Read-only tools (list, get, status, activity summaries) are always available with no policy configuration required.

## Risk Classes

Every create, update or delete tool declares a risk class, shown as `risk` in
`access_tool_index`. Every Access write tool is routine (`none`): none erases data or
needs a destructive gate.

`access_update_device_config` refuses keys that could strand a hub or reader, in the
preview and on confirm, and lists the keys it will write instead:

- network settings (keys naming an IP, netmask, subnet, gateway, DNS, VLAN, DHCP, MTU,
  uplink or hostname);
- the device's pairing identity, `cert_fingerprint` and `nacl_public_key`;
- read-only telemetry, the `power_*` and `wiring_state*` keys.

## Common Scenarios

### Zero config (default)

No configuration needed. Reads run immediately. An unconfirmed change returns a preview when policy allows it. This is the safest default.

### Restrict to door control only

```bash
UNIFI_POLICY_ACCESS_CREATE=false
UNIFI_POLICY_ACCESS_UPDATE=false
UNIFI_POLICY_ACCESS_DELETE=false
UNIFI_POLICY_ACCESS_DOORS_UPDATE=true
```

### Lock down everything except visitor and credential management

```bash
UNIFI_POLICY_ACCESS_CREATE=false
UNIFI_POLICY_ACCESS_UPDATE=false
UNIFI_POLICY_ACCESS_DELETE=false
UNIFI_POLICY_ACCESS_VISITORS_CREATE=true
UNIFI_POLICY_ACCESS_VISITORS_DELETE=true
UNIFI_POLICY_ACCESS_CREDENTIALS_CREATE=true
UNIFI_POLICY_ACCESS_CREDENTIALS_DELETE=true
```

### Full access management (doors, credentials, policies, visitors)

```bash
UNIFI_POLICY_ACCESS_DOORS_UPDATE=true
UNIFI_POLICY_ACCESS_CREDENTIALS_CREATE=true
UNIFI_POLICY_ACCESS_CREDENTIALS_DELETE=true
UNIFI_POLICY_ACCESS_VISITORS_CREATE=true
UNIFI_POLICY_ACCESS_VISITORS_DELETE=true
UNIFI_POLICY_ACCESS_POLICIES_UPDATE=true
```

### Automatic confirmation for eligible writes

```bash
UNIFI_ACCESS_TOOL_PERMISSION_MODE=bypass
UNIFI_POLICY_ACCESS_CREATE=true
UNIFI_POLICY_ACCESS_UPDATE=true
UNIFI_POLICY_ACCESS_DELETE=true
```

### Claude Desktop example

```json
{
  "env": {
    "UNIFI_POLICY_ACCESS_DOORS_UPDATE": "true",
    "UNIFI_POLICY_ACCESS_CREDENTIALS_CREATE": "true"
  }
}
```

## Confirmation Flow

When `UNIFI_ACCESS_TOOL_PERMISSION_MODE=confirm` (default), use this two-step pattern to review a change:

1. Call without `confirm` — returns a preview of the change, no mutation occurs
2. Repeat the call with `confirm=true` and the preview token when required

This applies even when a policy gate permits the action.

With `UNIFI_ACCESS_REQUIRE_PREVIEW_TOKEN=true` (or the global `UNIFI_REQUIRE_PREVIEW_TOKEN=true`), each preview returns a `preview_token`, and the call with `confirm=true` must send it back with the same arguments. A token is single use and expires after `UNIFI_PREVIEW_TOKEN_TTL_SECONDS` (default 300). With more than one console configured, every change needs the token from its own preview whatever this setting says. See [Preview Tokens](../../../docs/permissions.md#preview-tokens-opt-in).

## Meta-tools and read-only clients

`access_read`, `access_change` and `access_disrupt` run a Access tool by name, each one only
for its own kind. `access_read` runs lookups and is annotated `readOnlyHint: true`.
`access_change` runs one ordinary create or edit. `access_disrupt` runs one delete, or
anything that interrupts service or changes who gets in or what is protected, and is
annotated `destructiveHint: true`. `access_tool_index` shows which one runs each tool in
its `run_with` field. `access_load_tools` is annotated `readOnlyHint: false`.

A tool sent to the wrong one is refused with `refused: "wrong_tool"` and a `run_with`
field naming the right one. Nothing is sent. Calls through them skip no check on the
server: they reach the named tool's policy gate and confirmation flow exactly as a
direct call does, and bypass mode injects `confirm=true` the same way.

What they give you is a client-side allowlist that can tell the kinds apart. A client
that permits only `readOnlyHint: true` tools can call `access_read` and nothing else, so it
cannot change anything. You can allow `access_read` always, ask before `access_change`, and ask
or block `access_disrupt`. Approving a `access_change` or `access_disrupt` call means approving
its `tool` and `arguments`. See [MCP discovery and meta-tools](../../../docs/tool-index.md#read-change-and-disrupt).

For a client that should only read:

- Set `UNIFI_POLICY_ACCESS_CREATE`, `UNIFI_POLICY_ACCESS_UPDATE` and
  `UNIFI_POLICY_ACCESS_DELETE` to `false`. That boundary is on the server and holds
  whatever the client permits.
- Set `UNIFI_TOOL_REGISTRATION_MODE=eager`, so every read tool is listed with its own
  `readOnlyHint: true` and the client need not use `access_read`. In the default lazy
  mode no domain tool is listed directly.

## Backwards Compatibility

The following deprecated variables are still accepted but will be removed in a future release:

| Deprecated | Equivalent |
|------------|-----------|
| `UNIFI_AUTO_CONFIRM=true` | `UNIFI_TOOL_PERMISSION_MODE=bypass` |
| `UNIFI_PERMISSIONS_<CAT>_<ACTION>=true` | `UNIFI_POLICY_ACCESS_<CAT>_<ACTION>=true` |

A deprecated variable is read only when no new-style variable for the same setting is set, and the server logs a deprecation warning at startup.
