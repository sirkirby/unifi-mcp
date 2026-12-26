<!-- mcp-name: io.github.sirkirby/unifi-access-mcp -->
# UniFi Access MCP Server

<p align="center">
  <img src="https://raw.githubusercontent.com/sirkirby/unifi-mcp/main/assets/hero-access.svg" alt="UniFi Access MCP Server" width="720">
</p>

MCP server exposing UniFi Access tools for AI assistants and other MCP-capable
clients. Manage doors, credentials, access policies, visitors, events, and
devices with safe-by-default permissions and preview-before-confirm for all
mutations.

Software integrating over HTTP, including automation services and MCP adapters,
should use [`unifi-api-server`](https://github.com/sirkirby/unifi-mcp/tree/main/apps/api) for REST and GraphQL reads, actions,
and SSE events.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/sirkirby/unifi-mcp/blob/main/LICENSE)
[![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-blue.svg)](https://www.python.org/downloads/)

[Configuration](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/configuration.md) · [Tool catalog](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/tools.md) · [Permissions](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/permissions.md) · [Troubleshooting](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/troubleshooting.md)

## Install

### Claude Code (recommended)

The plugin installs the MCP server, an agent skill for tool discovery, and a guided setup command:

```
/plugin marketplace add sirkirby/unifi-mcp
/plugin install unifi-access@unifi-plugins
```

Then run the interactive setup to configure your controller connection:

```
/unifi-access:unifi-access-setup
```

This walks you through connecting to your Access controller, explains the dual-auth system (API key for reads, username/password for mutations), and configures permissions. Credentials are given as a file or command provider, never typed into chat. Setup saves the result as the plugin's Claude Code options, which apply in every project; a password or API key entered as an option is stored in the system keychain. Start a new Claude Code session after setup to connect.

Upgrading from a plugin version before 1.0.0, which kept settings in the project's `.claude/settings.local.json`? Follow the [plugin upgrade guide](https://github.com/sirkirby/unifi-mcp/blob/main/docs/plugin-upgrade.md).

### Codex

Register the marketplace, then install `unifi-access` from Codex's `/plugins` UI:

```bash
codex plugin marketplace add sirkirby/unifi-mcp
```

After installing, ask Codex to use the UniFi Access setup skill. The plugin supplies the server and reads your private settings from `~/.config/unifi-mcp/access.env`. Use `--refresh` once to migrate a pre-1.0 Codex entry. See [installation](https://github.com/sirkirby/unifi-mcp/blob/main/docs/agent-install.md) and [plugin upgrades](https://github.com/sirkirby/unifi-mcp/blob/main/docs/plugin-upgrade.md).

### PyPI / Docker

```bash
# PyPI
uvx unifi-access-mcp@latest
# or: pip install unifi-access-mcp

# Docker
docker pull ghcr.io/sirkirby/unifi-access-mcp:latest

# From source
git clone https://github.com/sirkirby/unifi-mcp.git
cd unifi-mcp && uv sync
```

## Usage Examples

Once connected, just ask your AI agent in natural language:

> "Who badged into the office today? Show me a timeline of all door access events"

> "List all access credentials that expire in the next 30 days"

> "Show me failed badge attempts at the server room this week — any patterns?"

> "Which doors had the most access events today?"

> "Create a visitor pass for John Smith with access to the main entrance from 9 AM to 5 PM tomorrow"

> "Audit door policies — which doors allow access outside business hours?"

Preview a change with `confirm=false`, review it, then repeat with `confirm=true` and any returned preview token. For ordinary single-console writes, the server accepts confirmation on the first call by default. To enforce both steps, keep `confirm` mode and set `UNIFI_REQUIRE_PREVIEW_TOKEN=true`. Set approval prompts in the client. See [permissions](https://github.com/sirkirby/unifi-mcp/blob/main/docs/permissions.md).

## Configure

Set these variables in the server's process environment. The plugin setup skill already does this for Codex and OpenClaw; in Claude Code the plugin maps its options onto these variables. The server does not automatically load `.env` or working-directory YAML files; load a trusted env file explicitly in your launcher (Docker `env_file:` is supported), or select custom YAML with an absolute `CONFIG_PATH`. See [configuration](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/configuration.md) for migration examples.

With no controller host configured, the server still starts in setup mode: it tells the client how to configure it, offers only the read-only `access_setup_status` tool, and makes no controller connections.

```bash
# Server-specific variables (recommended)
UNIFI_ACCESS_HOST=192.168.1.1      # Controller IP or hostname
UNIFI_ACCESS_USERNAME=admin         # Local admin username
UNIFI_ACCESS_PASSWORD=your-password # Admin password
# Optional:
# UNIFI_ACCESS_API_KEY=             # Official UniFi API key (dual auth)
# UNIFI_ACCESS_PORT=443             # Controller HTTPS port
# UNIFI_ACCESS_VERIFY_SSL=false     # SSL certificate verification
# UNIFI_ACCESS_SSL_FINGERPRINT=      # Pin the controller certificate by SHA-256
```

**Fallback:** The shared `UNIFI_*` variables (e.g., `UNIFI_HOST`) also work. The server checks for `UNIFI_ACCESS_*` first and falls back to `UNIFI_*` if the server-specific variable is not set. For single-controller setups, the shared variables are all you need. On newer server releases, the shared username, password and API key are used only when `UNIFI_ACCESS_HOST` is unset or names the same console as `UNIFI_HOST`; a server pointed at another console needs its own `UNIFI_ACCESS_*` credentials (see [Configuration](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/configuration.md)).

### MCP response size

For tool results that already provide structured output, `adaptive` is the default response mode. It classifies each request by the canonical date-based `protocolVersion` advertised during MCP initialization, not by the client's product name or application version. Requests advertising MCP `2025-06-18` or later receive concise `content` plus the full result once in `structuredContent`; requests advertising an earlier revision (such as `2024-11-05` or `2025-03-26`), or whose revision metadata is missing or malformed, keep full compatibility JSON in `content`. Set `UNIFI_ACCESS_MCP_CONTENT_MODE` to `compat` to force the duplicated compatibility form, or to `compact` to force concise text plus full structured output outside a negotiated request. This server-specific variable overrides `UNIFI_MCP_CONTENT_MODE`; use `compat` for any client that consumes the full result only from `content`, regardless of its advertised revision.

The lazy-loading meta-tools (`*_tool_index`, `*_read`, `*_change`, `*_disrupt`, and lazy-only `*_load_tools`) remain content-only; they are not the pre-`2025-06-18` protocol category described above. For structured inner results, `*_read`, `*_change` and `*_disrupt` expose one normalized JSON payload in `content` rather than a nested transport pair; content-only results remain unchanged. Response modes do not convert these meta-tools to `structuredContent`.

When Network is enabled alongside Access, its largest source responses are independently bounded: `unifi_get_dashboard` defaults to `summary=true`, and `unifi_list_rogue_aps` defaults to a summarized page of at most 100 records; `summary=false` restores the full selected data.

### Dual Authentication

The Access server supports two independent auth paths:

1. **API key** -- Uses `py-unifi-access` on the dedicated Access API port (default 12445). Required for visitor passes and the real-time event websocket. Door, device and system reads and door lock/unlock use it when it is configured.
2. **Local proxy session** -- Logs in via `/api/auth/login` on the UniFi OS Console (port 443) and proxies requests through `/proxy/access/api/v2/...`. Required for credentials, policies and schedules, users, door groups, device settings and reboot, the event log and activity summaries.

At least one path must be configured. When both are available, each tool selects the most appropriate path. Most mutating tools require the local proxy session.

## Secret redaction

Access tools redact credential secrets by default before returning data to MCP clients — credential `token` and `pin_code` values surface as `***REDACTED***` in reads, lists, and create previews. Disable redaction for a trusted local administration process with `UNIFI_ACCESS_REDACT_SENSITIVE_FIELDS=false` or the global `UNIFI_REDACT_SENSITIVE_FIELDS=false` policy flag when raw values are required. To preserve an existing secret on an update, omit the field rather than passing the `***REDACTED***` marker back (which is rejected).

## Run

```bash
# stdio transport (default -- for Claude Desktop, LM Studio, etc.)
unifi-access-mcp

# Docker
docker run -i --rm \
  -e UNIFI_ACCESS_HOST=192.168.1.1 \
  -e UNIFI_ACCESS_USERNAME=admin \
  -e UNIFI_ACCESS_PASSWORD=secret \
  ghcr.io/sirkirby/unifi-access-mcp:latest
```

### Claude Desktop

Add to `claude_desktop_config.json`:

```jsonc
{
  "mcpServers": {
    "unifi-access": {
      "command": "uvx",
      "args": ["unifi-access-mcp"],
      "env": {
        "UNIFI_ACCESS_HOST": "192.168.1.1",
        "UNIFI_ACCESS_USERNAME": "admin",
        "UNIFI_ACCESS_PASSWORD": "your-password"
      }
    }
  }
}
```

## Features

- **Doors** -- list, inspect, lock/unlock, door groups, real-time status
- **Policies** -- list, inspect, update access policies and schedules
- **Credentials** -- list, inspect, create, revoke NFC cards, PINs, mobile credentials
- **Visitors** -- list, inspect, create, delete visitor passes with time-bounded access
- **Events** -- query historical events, real-time websocket buffer, activity summaries
- **Devices** -- list, inspect, reboot access hubs, readers, relays, intercoms
- **System** -- controller info, health metrics, user listing

## Agent Skills

The Claude Code plugin ships with agent skills that teach AI assistants how to work with Access effectively:

- **UniFi Access** — core skill for door control, credentials, visitors, access policies, and event monitoring. Includes guidance on the dual-auth system, real-time event streaming via WebSocket buffer, and the preview-confirm flow for physical door operations.
- **Setup** — interactive configuration wizard that walks through controller connection, credential setup, and permission configuration.
- **Support** — guides you through generating and reviewing a sanitized support bundle before you share it.

Skills are automatically available when the plugin is installed.

## Cross-Product Skills

When the Access plugin is installed alongside the **Protect plugin**, the `security-digest` skill can incorporate door events into its analysis. Badge-ins, access-denied events, and after-hours access are correlated with camera motion and alerts from Protect to produce a richer security summary across your full UniFi deployment.

No additional configuration is required — if both plugins are active, the skill automatically pulls from both servers.

## Documentation

- [Configuration](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/configuration.md) -- Full env var reference, YAML config, Access-specific options
- [Permissions](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/permissions.md) -- Permission system, category defaults, how to enable mutations
- [Tool Catalog](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/tools.md) -- All 37 tools, including meta-tools, organized by category
- [Event Streaming](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/events.md) -- Real-time event architecture, WebSocket buffer, polling
- [Troubleshooting and support bundles](https://github.com/sirkirby/unifi-mcp/blob/main/apps/access/docs/troubleshooting.md) -- Reviewed support evidence, dual auth debugging, missing tools

## Development

```bash
cd apps/access
make test         # Run tests
make lint         # Lint
make format       # Format
make manifest     # Regenerate tools_manifest.json
make console      # Start interactive dev console
make pre-commit   # All of the above
```

See the root [CONTRIBUTING.md](https://github.com/sirkirby/unifi-mcp/blob/main/CONTRIBUTING.md) for the full monorepo workflow.

## License

[MIT](https://github.com/sirkirby/unifi-mcp/blob/main/LICENSE)
