# Permission System — Protect Server

All tools are always visible and discoverable. Authorization happens at call time through two concepts: **Permission Mode** and **Policy Gates**.

## Permission Mode

Controls how the server handles mutating tool calls globally.

| Variable | Scope | Values | Default |
|----------|-------|--------|---------|
| `UNIFI_TOOL_PERMISSION_MODE` | All servers | `confirm`, `bypass` | `confirm` |
| `UNIFI_PROTECT_TOOL_PERMISSION_MODE` | Protect only | `confirm`, `bypass` | inherits global |

- **`confirm`** (default) returns a preview unless the caller sends `confirm=true`. For ordinary single-console writes, the caller can do this on the first call unless preview tokens are required. Configure human approval in your client.
- **`bypass`** confirms eligible writes automatically. Policy gates still apply. Writes with multiple consoles configured need a target-bound preview token. Tools that erase data or can break reachability always require an explicit confirmation and preview token.

The server-specific variable takes priority over the global one.

## Policy Gates

Fine-grained authorization over which mutations are permitted. Most specific rule wins.

| Specificity | Pattern | Example |
|-------------|---------|---------|
| Global action | `UNIFI_POLICY_<ACTION>` | `UNIFI_POLICY_DELETE=false` |
| Server + action | `UNIFI_POLICY_PROTECT_<ACTION>` | `UNIFI_POLICY_PROTECT_UPDATE=true` |
| Server + category + action | `UNIFI_POLICY_PROTECT_<CATEGORY>_<ACTION>` | `UNIFI_POLICY_PROTECT_CAMERAS_UPDATE=true` |

Actions: `CREATE`, `UPDATE`, `DELETE`

Accepted values: `true`, `1`, `yes`, `on` (case-insensitive). Unset means the next less-specific rule applies.

## Read-Only Mode

`UNIFI_PROTECT_READ_ONLY=true` (or the global `UNIFI_READ_ONLY=true`) denies every create, update and delete on this server, previews included, whatever the policy gates say. Every tool stays listed. The server variable wins over the global one; an unrecognized value turns read-only mode on. See [Read-Only Mode](../../../docs/permissions.md#read-only-mode).

## Protect Categories

Ordinary create, update and delete gates default to allowed. Other limits still apply. Operations affect physical security hardware, so consider denying the categories you do not use.

The `<CATEGORY>` segment is the config key in the left column. `tools_manifest.json`
records a singular shorthand per tool (`camera`, `light`, `chime`) that the server maps
to these keys in `unifi_protect_mcp/categories.py`; a variable built from the shorthand,
such as `UNIFI_POLICY_PROTECT_CAMERA_UPDATE`, is never read. A denied tool's error names
the exact variable to set.

| Category | Create | Update | Delete | Notes |
|----------|--------|--------|--------|-------|
| `ai` | — | `UNIFI_POLICY_PROTECT_AI_UPDATE` | — | NVR-wide AI policy switches (object indexing, AI summary, speech to text, face and plate recognition) |
| `alarm` | `UNIFI_POLICY_PROTECT_ALARM_CREATE` | `UNIFI_POLICY_PROTECT_ALARM_UPDATE` | `UNIFI_POLICY_PROTECT_ALARM_DELETE` | Arm/disarm profiles, create/update/delete alarm rules, fire webhook alarms |
| `cameras` | — | `UNIFI_POLICY_PROTECT_CAMERAS_UPDATE` | — | IR, HDR, recording, RTSP, detection area names, PTZ, reboot |
| `chimes` | — | `UNIFI_POLICY_PROTECT_CHIMES_UPDATE` | — | Volume, repeat, trigger |
| `events` | — | `UNIFI_POLICY_PROTECT_EVENTS_UPDATE` | — | Acknowledge/favorite |
| `lights` | — | `UNIFI_POLICY_PROTECT_LIGHTS_UPDATE` | — | Brightness, sensitivity, duration |
| `liveviews` | `UNIFI_POLICY_PROTECT_LIVEVIEWS_CREATE` | — | `UNIFI_POLICY_PROTECT_LIVEVIEWS_DELETE` | Not supported by uiprotect API |
| `recognition` | — | `UNIFI_POLICY_PROTECT_RECOGNITION_UPDATE` | `UNIFI_POLICY_PROTECT_RECOGNITION_DELETE` | Known Face and Known License Plate update, merge, delete |
| `recordings` | — | — | `UNIFI_POLICY_PROTECT_RECORDINGS_DELETE` | Not supported by API |
| `sensors` | — | `UNIFI_POLICY_PROTECT_SENSORS_UPDATE` | — | Sensor name and detection settings |
| `system` | — | `UNIFI_POLICY_PROTECT_SYSTEM_UPDATE` | — | Viewer name and liveview |

Read-only tools (list, get, snapshots, streams, analytics) are always available with no policy configuration required.

## Risk Classes

Every create, update or delete tool declares a risk class, shown as `risk` in
`protect_tool_index`. Every Protect write tool is routine (`none`): none erases data.
The API server's action endpoint runs the same AI policy check ([details](../../../docs/permissions.md#risk-classes-on-the-api-server)).
`protect_delete_recording` deletes nothing; the Protect API has no recording delete, so
it reports that and changes no footage.

One routine tool has inputs that need the destructive gate. `protect_update_ai_policy`
refuses to turn **off** face recognition (`faceRecognitionLegacy`), plate recognition
(`lprLegacy`) or object indexing (`objectIndexing`): turning one off may discard the
library or index it has built, and Protect does not document whether it is kept. Both the
preview and the confirmed call are refused unless the `ai` destructive gate is open:

```bash
UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE=true   # this category only
UNIFI_POLICY_PROTECT_DESTRUCTIVE=true      # or every Protect category
```

There is no global variable, the create, update and delete gates never open it, and
read-only mode still wins. Turning any policy on, turning off AI summaries, speech to text
or deep understanding, and a policy that is already off stay routine. The tool's
`protect_tool_index` entry lists the gate's variables in `destructive_gate`.

## Common Scenarios

### Zero config (default)

No configuration needed. Reads run immediately. An unconfirmed change returns a preview when policy allows it. This is the safest default.

### Restrict to camera and device control only

```bash
UNIFI_POLICY_PROTECT_CREATE=false
UNIFI_POLICY_PROTECT_UPDATE=false
UNIFI_POLICY_PROTECT_DELETE=false
UNIFI_POLICY_PROTECT_CAMERAS_UPDATE=true
UNIFI_POLICY_PROTECT_LIGHTS_UPDATE=true
UNIFI_POLICY_PROTECT_CHIMES_UPDATE=true
UNIFI_POLICY_PROTECT_RECOGNITION_UPDATE=true
```

### Lock down deletes and creates

```bash
UNIFI_POLICY_PROTECT_DELETE=false
UNIFI_POLICY_PROTECT_CREATE=false
```

### Automatic confirmation for eligible writes

```bash
UNIFI_PROTECT_TOOL_PERMISSION_MODE=bypass
UNIFI_POLICY_PROTECT_UPDATE=true
```

### Claude Desktop example

```json
{
  "env": {
    "UNIFI_POLICY_PROTECT_CAMERAS_UPDATE": "true",
    "UNIFI_POLICY_PROTECT_LIGHTS_UPDATE": "true"
  }
}
```

## Confirmation Flow

When `UNIFI_PROTECT_TOOL_PERMISSION_MODE=confirm` (default), use this two-step pattern to review a change:

1. Call without `confirm` — returns a preview of the change, no mutation occurs
2. Repeat the call with `confirm=true` and the preview token when required

This applies even when a policy gate permits the action.

With `UNIFI_PROTECT_REQUIRE_PREVIEW_TOKEN=true` (or the global `UNIFI_REQUIRE_PREVIEW_TOKEN=true`), each preview returns a `preview_token`, and the call with `confirm=true` must send it back with the same arguments. A token is single use and expires after `UNIFI_PREVIEW_TOKEN_TTL_SECONDS` (default 300). With more than one console configured, every change needs the token from its own preview whatever this setting says. See [Preview Tokens](../../../docs/permissions.md#preview-tokens-opt-in).

## Meta-tools and read-only clients

`protect_read`, `protect_change` and `protect_disrupt` run a Protect tool by name, each one only
for its own kind. `protect_read` runs lookups and is annotated `readOnlyHint: true`.
`protect_change` runs one ordinary create or edit. `protect_disrupt` runs one delete, or
anything that interrupts service or changes who gets in or what is protected, and is
annotated `destructiveHint: true`. `protect_tool_index` shows which one runs each tool in
its `run_with` field. `protect_load_tools` is annotated `readOnlyHint: false`.

A tool sent to the wrong one is refused with `refused: "wrong_tool"` and a `run_with`
field naming the right one. Nothing is sent. Calls through them skip no check on the
server: they reach the named tool's policy gate and confirmation flow exactly as a
direct call does, and bypass mode injects `confirm=true` the same way.

What they give you is a client-side allowlist that can tell the kinds apart. A client
that permits only `readOnlyHint: true` tools can call `protect_read` and nothing else, so it
cannot change anything. You can allow `protect_read` always, ask before `protect_change`, and ask
or block `protect_disrupt`. Approving a `protect_change` or `protect_disrupt` call means approving
its `tool` and `arguments`. See [MCP discovery and meta-tools](../../../docs/tool-index.md#read-change-and-disrupt).

For a client that should only read:

- Set `UNIFI_POLICY_PROTECT_CREATE`, `UNIFI_POLICY_PROTECT_UPDATE` and
  `UNIFI_POLICY_PROTECT_DELETE` to `false`. That boundary is on the server and holds
  whatever the client permits.
- Set `UNIFI_TOOL_REGISTRATION_MODE=eager`, so every read tool is listed with its own
  `readOnlyHint: true` and the client need not use `protect_read`. In the default lazy
  mode only the tools in `LAZY_DIRECT_TOOLS` are listed directly
  ([details](../../../docs/incident-evidence.md#read-only-clients-in-lazy-mode)).

## Backwards Compatibility

The following deprecated variables are still accepted but will be removed in a future release:

| Deprecated | Equivalent |
|------------|-----------|
| `UNIFI_AUTO_CONFIRM=true` | `UNIFI_TOOL_PERMISSION_MODE=bypass` |
| `UNIFI_PERMISSIONS_<CAT>_<ACTION>=true` | `UNIFI_POLICY_PROTECT_<CAT>_<ACTION>=true` |

A deprecated variable is read only when no new-style variable for the same setting is set, and the server logs a deprecation warning at startup.
