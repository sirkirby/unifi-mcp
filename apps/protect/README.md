<!-- mcp-name: io.github.sirkirby/unifi-protect-mcp -->
# UniFi Protect MCP Server

<p align="center">
  <img src="https://raw.githubusercontent.com/sirkirby/unifi-mcp/main/assets/hero-protect.svg" alt="UniFi Protect MCP Server" width="720">
</p>

MCP server exposing UniFi Protect tools for AI assistants and other MCP-capable
clients. Query cameras, events, smart detections, Find Anything detection
search, recordings, lights, sensors, chimes, Known Faces, license plates, and
the Alarm Manager with safe-by-default permissions and preview-before-confirm
for all mutations.

Software integrating over HTTP, including automation services and MCP adapters,
should use [`unifi-api-server`](https://github.com/sirkirby/unifi-mcp/tree/main/apps/api) for REST and GraphQL reads, actions,
and SSE events.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/sirkirby/unifi-mcp/blob/main/LICENSE)
[![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-blue.svg)](https://www.python.org/downloads/)

[Configuration](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/configuration.md) · [Tool catalog](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/tools.md) · [Permissions](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/permissions.md) · [Troubleshooting](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/troubleshooting.md)

## Install

### Claude Code (recommended)

The plugin installs the MCP server, an agent skill for tool discovery, and a guided setup command:

```
/plugin marketplace add sirkirby/unifi-mcp
/plugin install unifi-protect@unifi-plugins
```

Then run the interactive setup to configure your controller connection:

```
/unifi-protect:unifi-protect-setup
```

This walks you through entering your controller host, credentials, and permission preferences. Credentials are given as a file or command provider, never typed into chat. Setup saves the result as the plugin's Claude Code options, which apply in every project; a password or API key entered as an option is stored in the system keychain. Start a new Claude Code session after setup to connect.

Upgrading from a plugin version before 1.0.0, which kept settings in the project's `.claude/settings.local.json`? Follow the [plugin upgrade guide](https://github.com/sirkirby/unifi-mcp/blob/main/docs/plugin-upgrade.md).

### Codex

Register the marketplace, then install `unifi-protect` from Codex's `/plugins` UI:

```bash
codex plugin marketplace add sirkirby/unifi-mcp
```

After installing, ask Codex to use the UniFi Protect setup skill. The plugin supplies the server and reads your private settings from `~/.config/unifi-mcp/protect.env`. Use `--refresh` once to migrate a pre-1.0 Codex entry. See [installation](https://github.com/sirkirby/unifi-mcp/blob/main/docs/agent-install.md) and [plugin upgrades](https://github.com/sirkirby/unifi-mcp/blob/main/docs/plugin-upgrade.md).

### PyPI / Docker

```bash
# PyPI
uvx unifi-protect-mcp@latest
# or: pip install unifi-protect-mcp

# Docker
docker pull ghcr.io/sirkirby/unifi-protect-mcp:latest

# From source
git clone https://github.com/sirkirby/unifi-mcp.git
cd unifi-mcp && uv sync
```

## Usage Examples

Once connected, just ask your AI agent in natural language:

> "List all cameras that detected motion in the last hour"

> "Show me smart detection events from the front door camera today — people and vehicles only"

> "Find driveway detections for white vans this week"

> "Which cameras have the most motion events this week? Any unusual patterns?"

> "Are there any cameras offline or with degraded connections?"

> "Show me all recording events from the driveway camera between 2 AM and 5 AM last night"

> "What sensors triggered alerts today and what were the readings?"

Preview a change with `confirm=false`, review it, then repeat with `confirm=true` and any returned preview token. For ordinary single-console writes, the server accepts confirmation on the first call by default. To enforce both steps, keep `confirm` mode and set `UNIFI_REQUIRE_PREVIEW_TOKEN=true`. Set approval prompts in the client. See [permissions](https://github.com/sirkirby/unifi-mcp/blob/main/docs/permissions.md).

## Configure

Set these variables in the server's process environment. The plugin setup skill already does this for Codex and OpenClaw; in Claude Code the plugin maps its options onto these variables. The server does not automatically load `.env` or working-directory YAML files; load a trusted env file explicitly in your launcher (Docker `env_file:` is supported), or select custom YAML with an absolute `CONFIG_PATH`. See [configuration](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/configuration.md) for migration examples.

With no controller host configured, the server still starts in setup mode: it tells the client how to configure it, offers only the read-only `protect_setup_status` tool, and makes no controller connections.

```bash
# Server-specific variables (recommended)
UNIFI_PROTECT_HOST=192.168.1.1      # Controller IP or hostname
UNIFI_PROTECT_USERNAME=admin         # Local admin username
UNIFI_PROTECT_PASSWORD=your-password # Admin password
# Optional:
# UNIFI_PROTECT_API_KEY=             # Required for public settings (HDR, mic volume, lights, sensors, viewers), high_quality snapshots and webhook alarms
# UNIFI_PROTECT_PORT=443             # Controller HTTPS port
# UNIFI_PROTECT_VERIFY_SSL=false     # SSL certificate verification
# UNIFI_PROTECT_SSL_FINGERPRINT=      # Pin the controller certificate by SHA-256
```

Camera HDR and microphone volume, plus floodlight power, brightness, PIR sensitivity,
and duration now use the Protect public Integration API with `uiprotect` 16.x.
Set `UNIFI_PROTECT_API_KEY` (or the shared `UNIFI_API_KEY`, when Protect runs on the
console named by `UNIFI_HOST`) and restart
the server before using these settings. Session credentials remain required for
other Protect operations. Missing keys or incompatible public device IDs fail
before any settings in the request are written.

Microphone volume updates accept **1–100**; zero is rejected by the public API.
Existing HDR aliases are preserved: `true`/`on`/`normal` mean `auto`, `false`
means `off`, and `always`/`superHdr` select public HDR `on`. Light brightness
remains 1–6, sensitivity 0–100, and duration 15–900 seconds. `light_on` and
`is_light_on` are equivalent inputs and control forced illumination; turning
forced illumination off does not disable motion-triggered lighting.

Settings updates retain preview/confirmation and policy gates. Requests are
validated before writing; controller failures can still leave a partial update.
Failed updates return an error with the settings that applied, so callers can
inspect the current state before retrying.

**Fallback:** The shared `UNIFI_*` variables (e.g., `UNIFI_HOST`) also work. The server checks for `UNIFI_PROTECT_*` first and falls back to `UNIFI_*` if the server-specific variable is not set. For single-controller setups, the shared variables are all you need. On newer server releases, the shared username, password and API key are used only when `UNIFI_PROTECT_HOST` is unset or names the same console as `UNIFI_HOST`; a server pointed at another console needs its own `UNIFI_PROTECT_*` credentials (see [Configuration](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/configuration.md)).

### MCP response size

For tool results that already provide structured output, `adaptive` is the default response mode. It classifies each request by the canonical date-based `protocolVersion` advertised during MCP initialization, not by the client's product name or application version. Requests advertising MCP `2025-06-18` or later receive concise `content` plus the full result once in `structuredContent`; requests advertising an earlier revision (such as `2024-11-05` or `2025-03-26`), or whose revision metadata is missing or malformed, keep full compatibility JSON in `content`. Set `UNIFI_PROTECT_MCP_CONTENT_MODE` to `compat` to force the duplicated compatibility form, or to `compact` to force concise text plus full structured output outside a negotiated request. This server-specific variable overrides `UNIFI_MCP_CONTENT_MODE`; use `compat` for any client that consumes the full result only from `content`, regardless of its advertised revision.

The lazy-loading meta-tools (`*_tool_index`, `*_read`, `*_change`, `*_disrupt`, and lazy-only `*_load_tools`) remain content-only; they are not the pre-`2025-06-18` protocol category described above. For structured inner results, `*_read`, `*_change` and `*_disrupt` expose one normalized JSON payload in `content` rather than a nested transport pair; content-only results remain unchanged. Response modes do not convert these meta-tools to `structuredContent`.

When Network is enabled alongside Protect, its largest source responses are independently bounded: `unifi_get_dashboard` defaults to `summary=true`, and `unifi_list_rogue_aps` defaults to a summarized page of at most 100 records; `summary=false` restores the full selected data.

> **AI-powered alarms need SuperAdmin.** The alarm-rule tools (`protect_alarm_list_rules` / `protect_alarm_get_rule` / `protect_alarm_create_rule` / `protect_alarm_update_rule` / `protect_alarm_delete_rule`) transparently use the modern UniFi-OS Alarm Manager when the account is **SuperAdmin**, and fall back to the classic automations view otherwise. The modern path surfaces and manages AI-powered alarms (e.g. AI Natural Language); the legacy path cannot see those rules and responses include a standard MCP `_meta` notice when the view is limited. Grant the account SuperAdmin on the console hosting Protect to view/manage AI alarms. Blast radius: on a standalone UNVR this is contained to Protect; on a combined UDM console SuperAdmin also grants Network/UniFi-OS control.

### Sensitive response fields

Protect tools redact secret-bearing stream fields by default before returning data to MCP clients. This includes RTSP/RTSPS stream aliases and URLs from `protect_get_camera_streams`. Disable redaction for a trusted local administration process with `UNIFI_PROTECT_REDACT_SENSITIVE_FIELDS=false` or the global `UNIFI_REDACT_SENSITIVE_FIELDS=false` policy flag when raw stream values are required.

## Run

```bash
# stdio transport (default -- for Claude Desktop, LM Studio, etc.)
unifi-protect-mcp

# Docker
docker run -i --rm \
  -e UNIFI_PROTECT_HOST=192.168.1.1 \
  -e UNIFI_PROTECT_USERNAME=admin \
  -e UNIFI_PROTECT_PASSWORD=secret \
  ghcr.io/sirkirby/unifi-protect-mcp:latest
```

### Claude Desktop

Add to `claude_desktop_config.json`:

```jsonc
{
  "mcpServers": {
    "unifi-protect": {
      "command": "uvx",
      "args": ["unifi-protect-mcp"],
      "env": {
        "UNIFI_PROTECT_HOST": "192.168.1.1",
        "UNIFI_PROTECT_USERNAME": "admin",
        "UNIFI_PROTECT_PASSWORD": "your-password"
      }
    }
  }
}
```

## Features

- **Cameras** -- list, inspect, snapshot, RTSP streams, PTZ control, settings, recording toggle, reboot, crossing line and smart-detect zone names
- **Events** -- query historical events, smart detections (person/vehicle/animal/package), Find Anything detection search, thumbnails
- **Real-time streaming** -- websocket event buffer with MCP resource subscriptions and polling
- **Recordings** -- status, availability, clip export with timelapse support
- **Known Faces and License Plates** -- list, update, merge, and remove face and license-plate recognition groups
- **Devices** -- lights (brightness, PIR sensitivity), sensors (temperature, humidity, motion), chimes (volume, trigger)
- **Liveviews** -- list and inspect multi-camera layouts
- **Alarm Manager** -- arm profiles, arm/disarm, alarm rules, trigger and action catalog, webhook alarms
- **AI** -- AI Keys and AI Ports, NVR AI policies and AI settings
- **Incident evidence** -- bounded, read-only event evidence for one incident window
- **System** -- NVR info, health metrics, firmware status, connected viewers

## Agent Skills

Besides its core, setup and support skills, the Protect plugin ships one workflow skill:

### Security Digest

Cross-product event intelligence that generates a concise security summary across all connected UniFi systems.

- **Sources:** Protect camera events, Access door events, Network firewall activity
- **Severity classification:** Events are classified by time-of-day context (business hours vs. after hours vs. overnight) and event type (person detection, vehicle, door access, firewall block, etc.)
- **Cross-product correlation:** Five review heuristics surface patterns that span products, each evaluated only when its sources are configured:
  - Motion at an entry camera with no corresponding badge-in
  - A new or unknown network device near a person detection
  - Access denied at a door followed by continued motion
  - A network device going offline as cameras disconnect
  - An after-hours badge-in with no approach motion before it
- **Activity counts:** Aggregated totals across all sources for quick at-a-glance awareness

Invoke via the skill command after installing the plugin:

```
/unifi-protect:security-digest
```

## Event Improvements

### camera_name in Event Responses

All event-related tools now include `camera_name` alongside `camera_id` in every event object. The name is resolved from bootstrap data cached at startup — no extra API calls required.

Affected tools: `protect_list_events`, `protect_list_smart_detections`, `protect_recent_events`

Before:
```json
{ "camera_id": "abc123", "type": "motion", ... }
```

After:
```json
{ "camera_id": "abc123", "camera_name": "Front Door", "type": "motion", ... }
```

This eliminates the need to call `protect_list_cameras` separately just to map IDs to names.

### Compact Mode

`protect_list_events` and `protect_list_smart_detections` accept a `compact=true` parameter that strips low-signal fields from responses: `thumbnail_id`, `category`, `sub_category`, and `is_favorite`. This produces responses roughly 40% smaller.

```python
# Standard call
protect_list_events(limit=50)

# Compact — recommended for digests, summaries, and context-constrained workflows
protect_list_events(limit=50, compact=True)
```

Compact mode is the recommended default when building summaries or feeding events into downstream prompts where token budget matters.

## Documentation

- [Configuration](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/configuration.md) -- Full env var reference, YAML config, Protect-specific options
- [Permissions](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/permissions.md) -- Permission system, category defaults, how to enable mutations
- [Tool Catalog](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/tools.md) -- All 71 tools, including meta-tools, organized by category
- [Event Streaming](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/events.md) -- Real-time event architecture, MCP resources, polling
- [Troubleshooting and support bundles](https://github.com/sirkirby/unifi-mcp/blob/main/apps/protect/docs/troubleshooting.md) -- Reviewed support evidence, connection issues, SSL, missing tools

## Development

```bash
cd apps/protect
make test         # Run tests
make lint         # Lint
make format       # Format
make manifest     # Regenerate tools_manifest.json
make pre-commit   # All of the above
```

See the root [CONTRIBUTING.md](https://github.com/sirkirby/unifi-mcp/blob/main/CONTRIBUTING.md) for the full monorepo workflow.

## License

[MIT](https://github.com/sirkirby/unifi-mcp/blob/main/LICENSE)
