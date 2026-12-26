# Permission System

The UniFi MCP permission system gives you precise control over how tools behave — from fully interactive with confirmation prompts, to fully automated, to hard read-only enforcement — without hiding tools from agents.

## Core Concept

All tools are always visible and discoverable. Authorization is checked at **call time**, not at registration time. This means agents can always see what tools exist and get clear, actionable errors when a policy gate blocks an action.

There are two independent concepts:

| Concept | What it controls |
|---------|-----------------|
| **Permission Mode** | How tools handle a change when the caller omits `confirm` |
| **Policy Gates** | Hard on/off switches that disable specific actions entirely |

### Site Manager: nothing to gate

The Site Manager server is read-only. Its nine domain tools only read, are annotated `readOnlyHint: true`, and need no permission mode, confirmation, preview token or policy gate; `UNIFI_POLICY_*` variables have no Site Manager actions to act on. What limits it instead is the account behind its API key, which can read every console on the account.

Its `sitemanager_tool_index` and `sitemanager_read` are read-only, and `sitemanager_read` runs all nine tools, so a client that approves only read-only tools can use it. It has nothing to change, so it lists no change or disrupt tool. `sitemanager_load_tools` is not read-only. The default `lazy` mode also lists all nine tools directly. See [Site Manager permissions](../apps/sitemanager/docs/permissions.md).

### InnerSpace: reads and gated writes

The InnerSpace server has 24 domain tools. Its nine read tools only read and are annotated `readOnlyHint: true`. Its 15 write tools change the layout (walls, wall types, attenuation objects and their types, floor plan settings, the project unit). Their policy gates are `UNIFI_POLICY_INNERSPACE_<CATEGORY>_<ACTION>` with categories `WALLS`, `WALL_TYPES`, `ATTENUATION`, `FLOOR_PLANS` and `PROJECT`; removals and the plan scale replacement are `DELETE` actions. Of its meta-tools, `innerspace_tool_index` and `innerspace_read` are read-only, while `innerspace_change`, `innerspace_disrupt` and `innerspace_load_tools` are not. The console account whose login the server uses limits both reads and writes. See [InnerSpace permissions](../apps/innerspace/docs/permissions.md).

### Drive: five writes, gated like the console servers

The Drive server's eighteen reads need no confirmation. Its five writes follow the rest of this page: they preview with `confirm=false`, apply with `confirm=true`, honor `UNIFI_DRIVE_TOOL_PERMISSION_MODE` (falling back to `UNIFI_TOOL_PERMISSION_MODE`), and can be switched off with policy gates in the `file_services`, `nfs_connections` and `shared_drives` categories, for example `UNIFI_POLICY_DRIVE_NFS_CONNECTIONS_DELETE=false`. None of them changes stored data: they turn SMB, NFS or Time Machine on or off, change which hosts may mount shared drives over NFS, and create an empty shared drive. See [Drive permissions](../apps/drive/docs/permissions.md).

The rest of this page applies to the Network, Protect, Access, InnerSpace and Drive servers and, where stated, the API server.

---

## Permission Mode

Every mutating MCP tool implements preview-then-confirm. Call it with `confirm=false`, review the proposed change, then repeat the same arguments with `confirm=true` and the `preview_token` if one was returned. Permission mode controls what happens when the caller omits `confirm`. It leaves reads unchanged.

| Mode | Behavior |
|------|----------|
| `confirm` (default) | Unconfirmed changes return a preview. An agent can send `confirm=true` on the first call for ordinary single-console changes unless preview tokens are required |
| `bypass` | Eligible writes confirm automatically. Multi-console writes still need a preview token. An explicit `confirm=false` returns a preview, and `reachability` and `erases_data` tools always preview ([Risk classes](#risk-classes)) |

### How Confirmation Works

When mode is `confirm` and a mutating tool is called without `confirm=true`:

```json
{
  "success": true,
  "requires_confirmation": true,
  "action": "update",
  "resource_type": "network",
  "resource_name": "IoT VLAN",
  "preview": {
    "current": {"name": "IoT VLAN"},
    "proposed": {"name": "IoT Devices"}
  },
  "message": "Will update network 'IoT VLAN'. Set confirm=true to execute."
}
```

The agent reviews the preview and re-calls with `confirm=true` to apply the change.

### Permission Mode Environment Variables

Resolution order: most specific wins.

| Variable | Scope | Example |
|----------|-------|---------|
| `UNIFI_TOOL_PERMISSION_MODE` | Global (all servers) | `confirm` or `bypass` |
| `UNIFI_<SERVER>_TOOL_PERMISSION_MODE` | Per-server | `UNIFI_NETWORK_TOOL_PERMISSION_MODE=bypass` |

### Preview Tokens (opt-in)

For ordinary writes with one console configured, the server accepts `confirm=true` without proof of a prior preview by default. To enforce the two steps, keep `confirm` mode and set `UNIFI_REQUIRE_PREVIEW_TOKEN=true`. The server then requires a token issued for the same tool and arguments. A token proves that the client requested a preview. Configure approval prompts in the client if a person must review the change.

```json
{
  "success": true,
  "requires_confirmation": true,
  "preview": {"current": {"name": "IoT VLAN"}, "proposed": {"name": "IoT Devices"}},
  "preview_token": "kQ4m...",
  "preview_token_expires_in": 300,
  "message": "Will update name on network 'IoT VLAN'. Set confirm=true to execute. Send the preview_token from this response with confirm=true."
}
```

A token is single use and expires after `UNIFI_PREVIEW_TOKEN_TTL_SECONDS`. Any presented token is spent, including one refused for changed arguments, so a changed request needs a new preview. Tokens are held in process memory and do not survive a restart. A token is a server-side, single-use secret that is not bound to a client or session: on a shared HTTP server, any client that holds it can redeem it within its lifetime. Every mutating tool gains an optional `preview_token` argument while the mode is on; the committed tool manifests are generated with it off.

| Variable | Scope | Example |
|----------|-------|---------|
| `UNIFI_REQUIRE_PREVIEW_TOKEN` | Global (all servers) | `true` |
| `UNIFI_<SERVER>_REQUIRE_PREVIEW_TOKEN` | Per-server, wins over global | `UNIFI_NETWORK_REQUIRE_PREVIEW_TOKEN=true` |
| `UNIFI_PREVIEW_TOKEN_TTL_SECONDS` | All servers | `300` (default), clamped to 10 to 3600 |

The mode applies to tool calls on the Network, Protect, Access, InnerSpace and Drive MCP servers, including calls made through `unifi_read`, `unifi_change` and `unifi_disrupt`. The API server's action endpoint does not read these variables: it requires its own preview token for `erases_data` and `reachability` actions only (see [Risk classes on the API server](#risk-classes-on-the-api-server)). The setting is read at startup. An unrecognized value counts as `true`. For eligible single-console operations, `bypass` overrides this optional token setting and the server logs a warning when both are set. Multi-console writes still need a target-bound preview token. Tools marked `erases_data` or `reachability` always require a preview and explicit confirmation.

What a token proves is narrow: the server produced a preview for exactly this request. It does not prove a human read it, because an agent can call the preview and then execute with its token. It guarantees that a preview always exists for a client to show, and that the executed request is the one that was previewed. Human approval still belongs to the MCP client.

---

## Policy Gates

Policy gates are hard boundaries that disable specific actions regardless of permission mode. A denied tool is still visible in the tool index — it returns a clear error explaining exactly which variable to set to re-enable it.

**Error example:**
```
Update is disabled by policy for networks. Set UNIFI_POLICY_NETWORK_NETWORKS_UPDATE=true to enable.
```

### Actions

| Action | Covers |
|--------|--------|
| `CREATE` | Adding new resources |
| `UPDATE` | Modifying existing resources |
| `DELETE` | Removing resources |
| `DESTRUCTIVE` | Tools that erase data, on top of their action gate; see [Risk classes](#risk-classes) |

### Policy Gate Environment Variables

Three-level hierarchy — most specific wins. If no gate is set for an action, it is allowed.

| Variable Pattern | Scope | Example |
|-----------------|-------|---------|
| `UNIFI_POLICY_<ACTION>` | Global — all servers, all categories | `UNIFI_POLICY_DELETE=false` |
| `UNIFI_POLICY_<SERVER>_<ACTION>` | Per-server — all categories on that server | `UNIFI_POLICY_NETWORK_UPDATE=false` |
| `UNIFI_POLICY_<SERVER>_<CATEGORY>_<ACTION>` | Per-server, per-category | `UNIFI_POLICY_NETWORK_NETWORKS_UPDATE=true` |

**Accepted values:** `true`, `1`, `yes`, `on` (case-insensitive) to allow; `false`, `0`, `no`, `off` to deny.

### Example: selectively re-enabling within a broad deny

```bash
# Deny all updates globally
UNIFI_POLICY_UPDATE=false

# But allow firewall policy updates on the network server
UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_UPDATE=true
```

The most specific variable wins, so the category-level override takes effect.

The API server (`POST /v1/actions/{tool}`) applies these gates to the InnerSpace write actions only, previews included: a denied action answers HTTP 403 with the same text and writes a `denied` audit row. For the Network, Protect and Access actions the API server applies read-only mode, not the policy gates.

The Claude Code plugins expose only the server-level gates
(`UNIFI_POLICY_<SERVER>_<ACTION>`) as plugin options, and default each one to
`false`, so a fresh plugin install makes no changes until you allow them. The
Network and Protect plugins, whose servers have data-erasing changes, also offer
the server-level destructive gate, **Allow data-erasing changes**, off by default.
Per-category overrides are not available there. Allow the action server-wide with confirmation mode
on, or keep it off. Codex, OpenClaw and directly launched servers accept every
level.

### Risk classes

Every create, update or delete tool declares a risk class at registration:
`none`, `reachability` (a wrong call can cut a device off from the
controller) or `erases_data` (every confirmed call destroys data). The tool
index and the manifests show it as `risk`, and where a destructive gate applies
its variables as `destructive_gate`. Today only Network has `reachability` and
`erases_data` tools; the [Network permissions](../apps/network/docs/permissions.md#risk-classes)
page lists them.

- An `erases_data` tool is off by default. It needs its action gate and the
  destructive gate: `UNIFI_POLICY_<SERVER>_<CATEGORY>_DESTRUCTIVE`, then
  `UNIFI_POLICY_<SERVER>_DESTRUCTIVE`, denied unless one is `true`. There is no
  global level, the action gates never open it, and read-only mode wins. With
  the gate closed both the preview and the confirmed call are refused.
- `erases_data` and `reachability` tools never skip the preview: bypass mode
  does not confirm them, every confirmed call needs the `preview_token` from
  the tool's own preview whatever `UNIFI_REQUIRE_PREVIEW_TOKEN` says, and
  they run only through `*_disrupt`, one at a time.
- A routine tool can also refuse one dangerous input unless its category's
  destructive gate is open; its index entry lists that gate in
  `destructive_gate`.

### Risk classes on the API server

The API server enforces each action's risk class from its MCP server's manifest, for every product. `GET /v1/catalog/tools` lists `risk` for every write and `destructive_gate` where one applies.

- An `erases_data` action is refused with HTTP 403, preview included, until its destructive gate is open. The variables are the MCP server's (`UNIFI_POLICY_<SERVER>_<CATEGORY>_DESTRUCTIVE`, then `UNIFI_POLICY_<SERVER>_DESTRUCTIVE`) with the same rules: no global level, the action gates never open it, and read-only mode wins. The denial writes a `denied` audit row with `destructive_gate`.
- An `erases_data` or `reachability` action confirms only with the `preview_token` from its own preview, bound to the action, controller, site, arguments and API key. A token is single use and expires after five minutes. A missing or refused token answers HTTP 428.
- A `reachability` preview reads the controller and carries core's `reachability` block. An action with a `destructive_gate` and risk `none` runs core's input check in its preview. Core's refusal answers HTTP 409 with core's reason, at the preview and at the confirm.
- The API server has no batch endpoint.

---

## Read-Only Mode

Read-only mode denies every action that is not a read, whatever the policy gates say. No `UNIFI_POLICY_*` variable re-enables an action while it is on. It is off by default.

It covers the Network, Protect, Access, InnerSpace and Drive MCP servers and the API server (`POST /v1/actions/{tool}`). Every tool stays listed; calls to non-read tools return an error naming read-only mode. The API server refuses mutation previews (`confirm=false`) as well as confirmed calls with HTTP 403 and writes a `denied` audit row; read actions are unaffected.

**Error example:**
```
Update is disabled for networks: the network server is in read-only mode, which no policy gate overrides.
```

| Variable | Scope | Values |
|----------|-------|--------|
| `UNIFI_READ_ONLY` | Global (all servers) | `true`/`false` |
| `UNIFI_<SERVER>_READ_ONLY` | Per-server (`NETWORK`, `PROTECT`, `ACCESS`, `INNERSPACE`, `DRIVE`); overrides global | `true`/`false` |

The API server resolves the per-server variable from the action's product, so `UNIFI_PROTECT_READ_ONLY=true` also blocks `protect_*` mutations on the API.

**Accepted values:** `true`, `1`, `yes`, `on` (case-insensitive) turn it on; `false`, `0`, `no`, `off` turn it off; unset or empty defers to the next level. Any other value turns read-only mode on and logs a warning, so a misspelt attempt to enable it never leaves mutations allowed.

---

## Effect Limit

`UNIFI_MAX_EFFECT` sets the most an MCP server's tools may do. It sits between read-only mode and no limit, using the effect each tool already has: the one that decides whether `unifi_read`, `unifi_change` or `unifi_disrupt` runs it.

| Value | Tools that run |
|-------|----------------|
| `read` | Those that only read |
| `change` | Those, and ordinary changes such as renaming a client |
| `disrupt` (default) | All of them, including those that can delete something, interrupt service, or change who gets in or what is protected |

It only takes away. Read-only mode, policy gates, previews and confirmation still apply, and none of them can raise the limit. A tool over the limit is refused before its preview. Every tool stays listed; the tool index marks the refused ones `over_limit`.

**Error example:**
```
unifi_reboot_device can delete something, interrupt service, or change who gets in or what is protected, and this server is set to run only tools that read or make ordinary changes. Its owner decides that, with UNIFI_MAX_EFFECT or the home container's setup. Nothing was sent.
```

It applies to the server that reads it, and has no per-server name. Any other value stops the server from starting. The API server does not use it; use read-only mode or policy gates there. The [home container](../apps/home/README.md#what-bots-may-do) sets it for each app from your answers.

---

## Practical Scenarios

### Zero config (default)
All tools work. Mutations require a confirmation step before executing. Safest option for interactive use with an LLM.

```bash
# No variables needed — this is the default
```

### Power user: skip confirmation prompts
```bash
UNIFI_TOOL_PERMISSION_MODE=bypass
```

### Enterprise read-only: block all mutations
```bash
UNIFI_READ_ONLY=true
```
Unlike setting `UNIFI_POLICY_CREATE/UPDATE/DELETE=false`, no more specific policy gate can re-enable an action, and the API server is covered too.

### Lock down deletes only
```bash
UNIFI_POLICY_DELETE=false
```

### Multi-server: different modes per server
```bash
# Network server: no confirmation prompts
UNIFI_NETWORK_TOOL_PERMISSION_MODE=bypass

# Protect server: keep human-in-the-loop (default confirm)
# (no variable needed — confirm is the default)
```

### Workflow automation (n8n, Make, Zapier)
```bash
UNIFI_TOOL_PERMISSION_MODE=bypass
```

Or in a Claude Desktop / MCP client config:
```json
{
  "mcpServers": {
    "unifi-network": {
      "command": "uv",
      "args": ["run", "unifi-network-mcp"],
      "env": {
        "UNIFI_HOST": "192.168.1.1",
        "UNIFI_USERNAME": "admin",
        "UNIFI_PASSWORD": "your-password",
        "UNIFI_TOOL_PERMISSION_MODE": "bypass"
      }
    }
  }
}
```

---

## Key Behavioral Difference from the Old System

| | Old system | New system |
|---|------------|------------|
| Denied tools visible to agents? | No — hidden at registration | Yes — always visible |
| Where is access checked? | At server startup (registration) | At call time |
| Agent feedback on denied action | Tool doesn't exist | Clear error with fix instructions |
| Restart after changing the launcher environment? | Yes | Yes — the new process must inherit it |

Call-time enforcement means a denied tool stays discoverable and receives a
fresh policy check on every invocation. It does not let a running process see
environment changes made later in its parent shell or container configuration.

---

## Backwards Compatibility

Legacy environment variables are honored with a deprecation warning logged to stderr.

| Legacy variable | Maps to | Deprecation guidance |
|----------------|---------|---------------------|
| `UNIFI_AUTO_CONFIRM=true` | `UNIFI_TOOL_PERMISSION_MODE=bypass` | Use `UNIFI_TOOL_PERMISSION_MODE=bypass` |
| `UNIFI_PERMISSIONS_<CAT>_<ACTION>=true/false` | `UNIFI_POLICY_<SERVER>_<CAT>_<ACTION>=true/false` | Use `UNIFI_POLICY_` prefix pattern |

Example migration:
```bash
# Old
UNIFI_AUTO_CONFIRM=true
UNIFI_PERMISSIONS_NETWORKS_CREATE=false

# New
UNIFI_TOOL_PERMISSION_MODE=bypass
UNIFI_POLICY_NETWORK_NETWORKS_CREATE=false
```

---

## Confirmation System Details

### Per-call override
Pass `confirm=true` in any mutating tool call to execute immediately, regardless of the global permission mode.

### Three levels of confirmation control

| Level | How | When to use |
|-------|-----|-------------|
| Per-call | `confirm=true` argument | LLM explicitly confirms a single operation |
| Per-session | System prompt instructs the agent | User's standing instruction for the session |
| Per-environment | `UNIFI_TOOL_PERMISSION_MODE=bypass` | Automation, no human in the loop |

---

## Troubleshooting

### "Action is disabled by policy" error
The relevant policy gate is set to `false`. The error message includes the exact
variable to set. Enable it, restart the server so it inherits the updated
environment, and re-call the tool.

### Mutation executed without asking for confirmation
`UNIFI_TOOL_PERMISSION_MODE` (or the server-specific variant) is set to `bypass`, or the legacy `UNIFI_AUTO_CONFIRM=true` is present. Remove or set to `confirm` to re-enable the preview step.

### Tool not appearing in tool index at all
Policy gates never remove tools from registration or discovery. Index contents
depend on the registration mode: `lazy` uses the generated manifest for the
full catalog, `eager` indexes the registered catalog, and `meta_only` initially
indexes only meta-tools. Executing a known domain tool in `meta_only` lazily
registers its module, so later index results can include those loaded tools. If
a tool is missing in `lazy` mode, the relevant manifest may be stale. From the
repository root, run `make -C apps/network manifest`,
`make -C apps/protect manifest`, or `make -C apps/access manifest` for the
affected server (each server directory under `apps/` has a `manifest` target).

### A `UNIFI_POLICY_` variable not taking effect
At startup each server compares every `UNIFI_POLICY_*` variable with the gates its tools
register and logs a warning naming each variable no gate matches, with the closest valid
names. Check stderr for `[policy] Unrecognized env var`. The `<CATEGORY>` segment is the
server's config key from its `permissions.md` (`CAMERAS`, `CLIENT_GROUPS`), not the
`permission_category` shorthand in `tools_manifest.json` (`camera`, `client_group`).

### Legacy variables not taking effect
Ensure the variable name matches the old format exactly (`UNIFI_PERMISSIONS_<CAT>_<ACTION>`). Check stderr logs for the deprecation warning confirming the variable was detected. If the new `UNIFI_POLICY_` variable is also set, the new one takes precedence.

---

## Related Documentation

- [Configuration Guide](../apps/network/docs/configuration.md)
- [Security Policy](../SECURITY.md)
- [Tool Index API](tool-index.md)
