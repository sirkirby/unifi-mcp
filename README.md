# UniFi MCP

<p align="center">
  <img src="docs/assets/hero-readme.jpg" alt="UniFi MCP — AI agents for your UniFi infrastructure" width="720">
</p>

Leverage agents and agentic AI workflows to manage your UniFi deployment.

[![PyPI - Network](https://img.shields.io/pypi/v/unifi-network-mcp)](https://pypi.org/project/unifi-network-mcp/)
[![PyPI - Protect](https://img.shields.io/pypi/v/unifi-protect-mcp)](https://pypi.org/project/unifi-protect-mcp/)
[![PyPI - Access](https://img.shields.io/pypi/v/unifi-access-mcp)](https://pypi.org/project/unifi-access-mcp/)
[![PyPI - Site Manager](https://img.shields.io/pypi/v/unifi-sitemanager-mcp)](https://pypi.org/project/unifi-sitemanager-mcp/)
[![PyPI - InnerSpace](https://img.shields.io/pypi/v/unifi-innerspace-mcp)](https://pypi.org/project/unifi-innerspace-mcp/)
[![PyPI - Drive](https://img.shields.io/pypi/v/unifi-drive-mcp)](https://pypi.org/project/unifi-drive-mcp/)
[![PyPI - Relay](https://img.shields.io/pypi/v/unifi-mcp-relay)](https://pypi.org/project/unifi-mcp-relay/)
[![PyPI - API Server](https://img.shields.io/pypi/v/unifi-api-server)](https://pypi.org/project/unifi-api-server/)
[![npm - Worker](https://img.shields.io/npm/v/unifi-mcp-worker)](https://www.npmjs.com/package/unifi-mcp-worker)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-blue.svg)](https://www.python.org/downloads/)

## Servers

| Server | Status | Tools | Package |
|--------|--------|-------|---------|
| [Network](apps/network/) | Stable | 225 | [`unifi-network-mcp`](https://pypi.org/project/unifi-network-mcp/) |
| [Protect](apps/protect/) | Stable | 72 | [`unifi-protect-mcp`](https://pypi.org/project/unifi-protect-mcp/) |
| [Access](apps/access/) | Stable | 38 | [`unifi-access-mcp`](https://pypi.org/project/unifi-access-mcp/) |
| [Site Manager](apps/sitemanager/) | Beta | 9 | [`unifi-sitemanager-mcp`](https://pypi.org/project/unifi-sitemanager-mcp/) |
| [InnerSpace](apps/innerspace/) | Beta | 24 | [`unifi-innerspace-mcp`](https://pypi.org/project/unifi-innerspace-mcp/) |
| [Drive](apps/drive/) | Beta | 23 | [`unifi-drive-mcp`](https://pypi.org/project/unifi-drive-mcp/) |

Network, Protect, Access, InnerSpace and Drive each connect to a console you name on your network, and each can serve more than one console (see [One server, several consoles](#multi-controller-setups)). Site Manager is different: it reads Ubiquiti's cloud [Site Manager API](https://developer.ui.com/site-manager-api/) at `https://api.ui.com` with one account-wide key, and has nine read-only tools. It counts its domain tools only, without the meta-tools every server registers.

InnerSpace reads the floor plans, walls and device placements of the UniFi InnerSpace application on a console, with a console login rather than an API key, and edits walls, attenuation objects and plan settings with confirmation. It has 24 domain tools (nine reads, 15 writes), counted the same way. Install it with `/plugin install unifi-innerspace@unifi-plugins`, or add it to your MCP client with `uvx` or Docker, as [InnerSpace](#innerspace) shows.

Drive reads and manages UniFi Drive, the storage application on a UniFi NAS (UNAS). The NAS is its own console, so Drive logs in to the NAS itself with a local account and never uses the gateway's `UNIFI_HOST` or login. It has 23 domain tools, counted the same way: eighteen reads (system, storage pools, pool usage, disks, shared drives, file services, NFS clients, system log, SMB Trash for personal drives, rsync, network throughput, fan mode, per-disk activity, snapshot settings, snapshots, users, user groups) and five preview-first writes that turn SMB, NFS or Time Machine on or off, add, change or remove NFS clients, and create an empty shared drive. None of them can erase a disk or delete a pool or shared drive. See [Drive](#drive).

## Plugins

Install these from the Claude Code, Codex or OpenClaw marketplace; [Quick Start](#quick-start) shows how.

| Plugin | What you get |
|--------|--------------|
| `unifi-network` | The Network MCP server, its agent skills and guided setup |
| `unifi-protect` | The Protect MCP server, its agent skills and guided setup |
| `unifi-access` | The Access MCP server, its agent skills and guided setup |
| `unifi-sitemanager` | The Site Manager MCP server for a whole UI account, its agent skills and guided key setup |
| `unifi-drive` | The Drive MCP server for a UniFi NAS, its agent skills and guided setup |
| `unifi-innerspace` | The InnerSpace MCP server for a console's floor plans and walls, its agent skills and guided setup |
| `unifi-intelligence` | Cross-product investigations that use Network and Protect together, with every claim cited. Incident Investigation runs locally; Security Patrol and Visitor Audit need the [cloud worker](#cloud-relay). It requires the Network and Protect plugins |

The [Agent Skills](#agent-skills) table lists the workflow skills; each product plugin also ships a product skill and a setup skill.

## Choose an integration

| What you are building | Use | Why |
|-----------------------|-----|-----|
| An AI assistant or another existing MCP client | [Network](apps/network/), [Protect](apps/protect/), or [Access](apps/access/) MCP server | Standard MCP discovery, tool calls, permissions, and confirmation flows |
| Floor plans, walls and placed devices from a console's InnerSpace application | [InnerSpace](apps/innerspace/) MCP server | Reads, and confirmed layout writes, through a console login session; no API key path |
| Storage pools, disk health, shared drives and file services on a UniFi NAS | [Drive](apps/drive/) MCP server | Reads plus preview-first file service and NFS client changes, through a local login on the NAS |
| An account-wide view of every console, site and device on a UI account | [Site Manager](apps/sitemanager/) MCP server | Read-only inventory, WAN health and SD-WAN status from Ubiquiti's cloud with one Site Manager API key |
| A custom application, automation service, code-execution runtime, or MCP adapter | [`unifi-api-server`](apps/api/) | Your code controls call sequencing, data joins, resource limits, and approval flow |
| Remote access for an MCP client | [Cloud Relay](packages/unifi-mcp-relay/) | Authenticated remote MCP routing without exposing the local servers directly |

An MCP adapter can expose a small set of tools while using `unifi-api-server`
as its backend. This keeps application-specific joins, branching, loops, and
code isolation out of the general-purpose MCP servers.

## Cloud Relay

| Component | Status | Package |
|-----------|--------|---------|
| [Relay Sidecar](https://github.com/sirkirby/unifi-mcp/tree/main/packages/unifi-mcp-relay) | Beta | [`unifi-mcp-relay`](https://pypi.org/project/unifi-mcp-relay/) |
| [Worker Gateway](https://github.com/sirkirby/unifi-mcp/tree/main/apps/worker) | Beta | [`unifi-mcp-worker`](https://www.npmjs.com/package/unifi-mcp-worker) (CLI) |

Cloud Relay pairs the Cloudflare-hosted Worker gateway with the Relay sidecar on your LAN. The Worker provides the authenticated edge MCP endpoint, Durable Object broker, multi-location routing, token boundary, and deployment/management CLI. The Relay sidecar is a local MCP HTTP client and forwarder: it discovers configured local MCP servers over HTTP and maintains an outbound WebSocket to the Worker. Remote requests follow `MCP client → Worker gateway → outbound WebSocket → Relay sidecar → local MCP servers over HTTP`; the API server is not in this path. When a client can see more than one console, every call names its `console`: a read can take a list or `"*"` and fans out, and a change names one console and runs only after its own preview. Clients authenticate with an agent token on `/mcp`; for ChatGPT and Claude connectors, `unifi-mcp-worker oauth enable` turns on OAuth sign-in with a one-time pairing code on `/oauth/mcp` ([details](apps/worker/README.md#connecting-chatgpt-and-claude)). Deploy the Worker with `npm install -g unifi-mcp-worker && unifi-mcp-worker install`, then see the [Relay sidecar README](packages/unifi-mcp-relay/) to connect local servers.

## REST + GraphQL API

| Component | Status | Package |
|-----------|--------|---------|
| [API Server](https://github.com/sirkirby/unifi-mcp/tree/main/apps/api) | Beta | [`unifi-api-server`](https://pypi.org/project/unifi-api-server/) · [GHCR image](https://github.com/sirkirby/unifi-mcp/pkgs/container/unifi-api-server) |

`unifi-api-server` is an independent HTTP service for custom applications,
automation, and adapters. It provides typed REST resources, read-only GraphQL
queries, SSE streams, scoped API keys and administration, plus a REST action
endpoint for supported controller operations. It shares `unifi-core` managers
with the MCP servers but does not proxy or require them.

The API server also serves the nine Site Manager reads once an administrator
adds one account-level cloud connection. Every API key with the `read` scope
can then read the whole cloud account; see
[Site Manager cloud connection](apps/api/README.md#site-manager-cloud-connection).
It serves the nine InnerSpace reads and the 15 InnerSpace write actions for a controller that declares the `innerspace` product with a username and password, and never returns plan image bytes; see [InnerSpace console product](apps/api/README.md#innerspace-console-product).
It serves the eighteen Drive reads and the five preview-first Drive writes for a NAS controller that declares the `drive` product with a username and password; see [UniFi Drive console product](apps/api/README.md#unifi-drive-console-product).

See [`apps/api/README.md`](apps/api/README.md) for quick-start and deployment patterns.

## What is this?

UniFi MCP is a collection of [Model Context Protocol](https://modelcontextprotocol.io/) servers that let AI assistants and automation tools interact with Ubiquiti UniFi controllers. Each server targets a specific UniFi application (Network, Protect, Access) and exposes its functionality as MCP tools — queryable, composable, and safe by default.

Those three servers are local-first: they talk directly to your console, and nothing leaves your network unless you add the optional Cloud Relay. The Site Manager server is the exception. Every request it makes goes to Ubiquiti's cloud at `https://api.ui.com`, even when your MCP client runs it locally over stdio. The destination is fixed, and its key reads every console on the account. The Cloud Relay does not include it unless you add it to `UNIFI_RELAY_SERVERS`; a relay token for that location could then read the whole account. See [Site Manager](apps/sitemanager/) and the [privacy policy](PRIVACY.md#site-manager-cloud-requests).

The InnerSpace server is local-first like the console servers: it talks only to the console you name, with a console login. The Cloud Relay does not include it unless you add it to `UNIFI_RELAY_SERVERS`, and floor plans describe a building, so weigh that before you do.

The Drive server is local-first too: it talks only to the NAS you name in `UNIFI_DRIVE_HOST`. The Cloud Relay does not include it unless you add it to `UNIFI_RELAY_SERVERS`; its writes decide which hosts can mount the NAS's shared drives, so weigh that before you do.

## MCP HTTP Access

MCP HTTP is unauthenticated by default and intended for trusted local clients. Set `UNIFI_MCP_HTTP_AUTH_TOKEN` to require a static bearer token on every HTTP request ([details](apps/network/docs/transports.md#http-bearer-token)). HTTP is disabled by default; when enabled, packages bind to loopback. Docker Compose enables it on the container network and publishes ports 3000–3002 on host `127.0.0.1`; the Site Manager service uses port 3003, the Drive service port 3004 and the InnerSpace service port 3005, and each starts only with its own opt-in profile (`sitemanager`, `drive`, `innerspace`). Use an authenticated TLS proxy or Cloud Relay for remote access, and prevent direct access to the backend. See the [transport security model](SECURITY.md#mcp-transport-trust-boundary) and [HTTP setup and migration](apps/network/docs/transports.md#http-deployment-security).

| Setting | Default | Purpose |
|---------|---------|---------|
| `UNIFI_MCP_HTTP_ENABLED` | `false` | Opt into HTTP transport |
| `UNIFI_MCP_HOST` | `127.0.0.1` | Bind address; Compose explicitly uses `0.0.0.0` inside containers |
| `UNIFI_MCP_HTTP_FORCE` | `false` | Allow HTTP outside container PID 1 |
| `UNIFI_MCP_STDIO_ENABLED` | `true` | Set `false` to serve HTTP alone from a process that is not PID 1 (an init-managed container or a service manager); needs `UNIFI_MCP_HTTP_ENABLED=true` and `UNIFI_MCP_HTTP_FORCE=true` |
| `UNIFI_MCP_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Complete accepted Host-header list; Compose separately adds required internal hosts. List each host: the MCP SDK has no wildcard beyond a `:*` port suffix, so an entry with any other `*` (`*`, `*.example.com`) stops the server at startup instead of accepting every host |
| `UNIFI_MCP_ENABLE_DNS_REBINDING_PROTECTION` | `true` | Validate Host headers to prevent DNS-rebinding requests |
| `UNIFI_MCP_HTTP_AUTH_TOKEN` | unset | Require `Authorization: Bearer <token>` on every HTTP request; at least 32 printable ASCII characters. `UNIFI_<NETWORK\|PROTECT\|ACCESS\|SITEMANAGER\|INNERSPACE\|DRIVE>_MCP_HTTP_AUTH_TOKEN` overrides it per server, and `_FILE`/`_COMMAND` spellings work. Set but empty refuses startup |
| `UNIFI_MCP_HTTP_AUTH_TRUSTED_NETWORKS` | unset | Comma-separated IP addresses or CIDR networks whose requests skip the bearer token: the pinned address of an authenticating reverse proxy, tunnel or relay in front of the server, never a whole container network. Matched against the TCP peer address (`X-Forwarded-For` is ignored); no effect without a token; an invalid entry, or entries that together trust every address, refuse startup. `UNIFI_<NETWORK\|PROTECT\|ACCESS\|SITEMANAGER\|INNERSPACE\|DRIVE>_MCP_HTTP_AUTH_TRUSTED_NETWORKS` replaces it per server; empty there turns the exemption off for that server ([details](apps/network/docs/transports.md#trusted-networks)) |

## MCP Discovery

UniFi MCP keeps the standard MCP path primary: capable clients discover currently registered tools with `tools/list` and invoke them with `tools/call`. The default `lazy` mode keeps initial context small by exposing meta-tools first, while `eager` mode registers all selected domain tools directly for clients that prefer a full standard tool list.

The lazy-loading meta-tools — `*_tool_index`, `*_execute`, `*_batch`, `*_batch_status`, `*_batch_cancel`, and lazy-only `*_load_tools` — support filtered discovery, indirect execution, batch orchestration, and optional direct registration. They are independent of the protocol-version response compatibility policy below. See [MCP Discovery and Lazy-Loading Meta-Tools](docs/tool-index.md) for mode-by-mode behavior.

## MCP response size

For tool results that already provide structured output, `adaptive` response mode is the default. It classifies each request by the canonical date-based `protocolVersion` advertised during MCP initialization, not by the client's product name or application version. Requests advertising MCP `2025-06-18` or later receive concise text in `content` and the full result once in `structuredContent`; requests advertising an earlier revision (such as `2024-11-05` or `2025-03-26`), or whose revision metadata is missing or malformed, retain the full compatibility JSON in `content`. Set `UNIFI_MCP_CONTENT_MODE=compat` to force that duplicated compatibility form, or `UNIFI_MCP_CONTENT_MODE=compact` to force concise text plus the full structured result even outside a negotiated request. Use `compat` for any client that consumes the full result only from `content`, regardless of its advertised revision.

The lazy-loading meta-tools remain content-only; they are not the pre-`2025-06-18` protocol category described above. For structured inner results, `*_execute` and `*_batch_status` expose one normalized JSON payload in `content` rather than a nested transport pair; content-only execute results remain unchanged. Response modes do not convert these meta-tools to `structuredContent`.

`UNIFI_NETWORK_MCP_CONTENT_MODE`, `UNIFI_PROTECT_MCP_CONTENT_MODE`, `UNIFI_ACCESS_MCP_CONTENT_MODE`, `UNIFI_SITEMANAGER_MCP_CONTENT_MODE`, `UNIFI_INNERSPACE_MCP_CONTENT_MODE`, and `UNIFI_DRIVE_MCP_CONTENT_MODE` override the global setting for their respective servers. Independently of transport compaction, Network's `unifi_get_dashboard` defaults to `summary=true`, while `unifi_list_rogue_aps` defaults to a summarized page of at most 100 records; pass `summary=false` when the full selected data is required.

## Quick Start

### Install with your agent

Paste the block below into your coding agent. It points the agent at the
canonical, versioned setup guide and limits what it may change:

```text
Install UniFi MCP for me using the official instructions at:
https://github.com/sirkirby/unifi-mcp/blob/main/docs/agent-install.md

Before changing anything, identify my agent client and operating system, ask
whether I need Network, Protect, Access, or more than one, and show me the exact
commands and configuration files you plan to change. Wait for my confirmation.
Do not ask me to paste a password or API key into chat. Prefer an indirect
credential provider or the client's secure secret prompt. Keep mutation
permissions in confirm mode and explicitly deny create, update, and delete
unless I opt in. After setup, reload the client, verify the MCP connection and
tool list, and run one harmless read-only check.
```

The guide covers native plugins, product-scoped `npx skills add` installs,
OpenCode's built-in MCP support, and the current manual paths for Antigravity,
Cursor, and Devin Desktop. A skills install adds agent guidance; it does not by
itself register the MCP server.

See the [changelog](CHANGELOG.md) for what each plugin release changed, and the
[plugin upgrade guide](docs/plugin-upgrade.md) before updating an existing install.

### Claude Code (recommended)

Install via the plugin marketplace — includes the MCP server, an agent skill, and guided setup:

```
/plugin marketplace add sirkirby/unifi-mcp
/plugin install unifi-network@unifi-plugins
/unifi-network:unifi-network-setup
```

Repeat for Protect or Access if needed:
```
/plugin install unifi-protect@unifi-plugins
/plugin install unifi-access@unifi-plugins
```

For an account-wide view from Ubiquiti's cloud, `/plugin install unifi-sitemanager@unifi-plugins`, then run its setup skill to give it a Site Manager API key as a file or command provider. It asks for no console host or login.

For a UniFi NAS, `/plugin install unifi-drive@unifi-plugins`, then run its setup skill to give it the NAS address and a local account on the NAS. It never reuses the gateway's host or login.

For floor plans, walls and device placements, `/plugin install unifi-innerspace@unifi-plugins`, then run its setup skill to give it a console host, a local username and a password file or command. It takes no API key.

For the cross-product skills, `/plugin install unifi-intelligence@unifi-plugins`
also installs the Network and Protect plugins it needs. Claude Code opens no
options dialog for plugins it installs as dependencies, so run each product's
setup command (`/unifi-network:unifi-network-setup`,
`/unifi-protect:unifi-protect-setup`) for any not yet configured.

`/plugin install` of a product plugin opens its options dialog straight away; fill it in there, or close it and run the setup command. Each plugin's setup command walks you through connecting to your controller and configuring permissions, and saves the result as the plugin's Claude Code options. Auto-update is off by default for this marketplace; see the [plugin upgrade guide](docs/plugin-upgrade.md) for update steps.

Prerequisites, version boundaries and verification status for each client are in the [plugin support matrix](docs/plugin-support.md).

### Codex

Register the UniFi MCP marketplace, then install the plugins from Codex's `/plugins` UI:

```bash
codex plugin marketplace add sirkirby/unifi-mcp
```

Launch `codex`, run `/plugins`, open the UniFi MCP marketplace, and install `unifi-network`, `unifi-protect`, `unifi-access`, `unifi-sitemanager`, `unifi-drive`, or `unifi-innerspace`. `unifi-intelligence` adds the cross-product skills; Codex does not install plugin dependencies, so install and set up `unifi-network` and `unifi-protect` before it. After installing, ask Codex to run the plugin's setup skill, for example:

> Use the `unifi-network-setup` skill to configure this for Codex.

The setup skill saves your controller settings and credential provider references in a private file, `~/.config/unifi-mcp/<product>.env`, which the plugin's own server reads, and keeps the same preview-before-confirm safety model as Claude Code. Codex installs plugin upgrades itself at the start of a session, and the server comes with them, so nothing needs rerunning. If you ran Codex setup before plugin 1.0.0, run its one-time `--refresh`; see the [plugin upgrade guide](docs/plugin-upgrade.md#one-time-step-if-you-ran-codex-setup-before-100).

### UniFi account requirements

The Network, Protect and Access servers authenticate to the local UniFi controller APIs with a local admin/service account. Do not use a Ubiquiti SSO cloud account for their setup. For Network MCP today, accounts that require SSO MFA or local 2FA are not supported through configuration; use a dedicated local admin account without MFA for the service account, scoped to the permissions you are comfortable giving the MCP server.

The Site Manager server needs no console account. It uses a Site Manager API key created at [unifi.ui.com](https://unifi.ui.com) under Settings > API Keys, which reads every console the UI account can see. When you create it, keep **Site Manager** ticked and untick **UniFi Applications**. By default the key also gets Network and Protect on all sites, which Ubiquiti describes as retrieving data and managing settings, and it can use them on consoles you own through Ubiquiti's cloud. This server never uses that access, so leave it off: a leaked key then can't use Network or Protect on your consoles.

The Drive server logs in to the NAS, not the gateway, with a local UniFi OS account on the NAS. A UI.com account with MFA cannot log in there.

### OpenClaw

OpenClaw can install the same UniFi plugin bundles from the marketplace and map their skills plus MCP server definitions into embedded Pi sessions:

```bash
openclaw plugins install unifi-network --marketplace https://github.com/sirkirby/unifi-mcp
openclaw gateway restart
```

In a terminal OpenClaw asks you to confirm the source and the plugin's capabilities. Without a terminal, for example in a script, add `--force --accept-capabilities`; otherwise it refuses.

Then run the matching setup skill from OpenClaw (`unifi-network-setup`, `unifi-protect-setup`, or `unifi-access-setup`), or run the plugin's setup script yourself. Point the password at a [credential provider](docs/credential-providers.md) so the secret never appears in the command line:

```bash
bash ~/.openclaw/extensions/unifi-network/scripts/set-env.sh --target openclaw \
  UNIFI_NETWORK_HOST=192.168.1.1 \
  UNIFI_NETWORK_USERNAME=admin \
  'UNIFI_NETWORK_PASSWORD_FILE=/absolute/path/to/password-file'
```

Setup saves these settings in `~/.config/unifi-mcp/network.env`, readable by you only, and the plugin's own server reads that file. It adds no entry to `openclaw.json`, so `openclaw plugins update` brings each new server version with nothing to rerun. An `mcp.servers.unifi-network` entry in `openclaw.json` replaces the plugin's server and pins its version; setup before plugin 1.0.0 wrote one, and `set-env.sh --target openclaw --refresh` converts it once (see the [upgrade guide](docs/plugin-upgrade.md#openclaw)). Repeat with `unifi-protect` or `unifi-access` as needed. Install `unifi-intelligence` for the cross-product skills only after setting up `unifi-network` and `unifi-protect`; OpenClaw does not install plugin dependencies.

### Other MCP clients

Run the servers directly:

```bash
uvx unifi-network-mcp@latest
uvx unifi-protect-mcp@latest
uvx unifi-access-mcp@latest
uvx unifi-sitemanager-mcp@latest
uvx unifi-innerspace-mcp@latest
uvx unifi-drive-mcp@latest
```

For Claude Desktop, add to your `claude_desktop_config.json`:

```jsonc
{
  "mcpServers": {
    "unifi-network": {
      "command": "uvx",
      "args": ["unifi-network-mcp@latest"],
      "env": {
        // Server-specific vars take priority; credentials follow the host (see Multi-controller setups)
        "UNIFI_NETWORK_HOST": "192.168.1.1",
        "UNIFI_NETWORK_USERNAME": "admin",
        "UNIFI_NETWORK_PASSWORD": "your-password"
      }
    },
    "unifi-protect": {
      "command": "uvx",
      "args": ["unifi-protect-mcp@latest"],
      "env": {
        "UNIFI_PROTECT_HOST": "192.168.1.1",
        "UNIFI_PROTECT_USERNAME": "admin",
        "UNIFI_PROTECT_PASSWORD": "your-password"
      }
    },
    "unifi-access": {
      "command": "uvx",
      "args": ["unifi-access-mcp@latest"],
      "env": {
        "UNIFI_ACCESS_HOST": "192.168.1.1",
        "UNIFI_ACCESS_USERNAME": "admin",
        "UNIFI_ACCESS_PASSWORD": "your-password"
      }
    }
  }
}
```

> **Tip:** If all servers connect to the same controller, you can use the shared `UNIFI_HOST` / `UNIFI_USERNAME` / `UNIFI_PASSWORD` variables instead of repeating them per server. A server given its own host that is not `UNIFI_HOST` needs its own username and password too; see [Multi-controller setups](#multi-controller-setups).

### Site Manager

Give the Site Manager server only its own key, in a file only you can read. It takes none of the console variables above:

```jsonc
{
  "mcpServers": {
    "unifi-sitemanager": {
      "command": "uvx",
      "args": ["unifi-sitemanager-mcp@latest"],
      "env": {
        "UNIFI_SITEMANAGER_API_KEY_FILE": "/Users/you/.config/unifi-mcp/sitemanager-api-key"
      }
    }
  }
}
```

It uses stdio by default; HTTP is opt-in on port 3003. See the [Site Manager README](apps/sitemanager/README.md).

### InnerSpace

In Claude Code, `/plugin install unifi-innerspace@unifi-plugins` installs it with a setup skill. To add it to another MCP client directly: it reads InnerSpace through a console login, takes no API key, and never reads `UNIFI_API_KEY`. Keep the password in a file only you can read:

```jsonc
{
  "mcpServers": {
    "unifi-innerspace": {
      "command": "uvx",
      "args": ["unifi-innerspace-mcp@latest"],
      "env": {
        "UNIFI_INNERSPACE_HOST": "192.168.1.1",
        "UNIFI_INNERSPACE_USERNAME": "innerspace-reader",
        "UNIFI_INNERSPACE_PASSWORD_FILE": "/Users/you/.config/unifi-mcp/innerspace-password"
      }
    }
  }
}
```

It uses stdio by default; HTTP is opt-in on port 3005. The image is `ghcr.io/sirkirby/unifi-innerspace-mcp`. See the [InnerSpace README](apps/innerspace/README.md).

### Drive

Point the Drive server at the NAS, not the gateway. It reads only `UNIFI_DRIVE_*` for the host, port and login, never `UNIFI_HOST`, `UNIFI_USERNAME` or `UNIFI_PASSWORD`. Keep the password in a file only you can read:

```jsonc
{
  "mcpServers": {
    "unifi-drive": {
      "command": "uvx",
      "args": ["unifi-drive-mcp@latest"],
      "env": {
        "UNIFI_DRIVE_HOST": "192.168.1.20",
        "UNIFI_DRIVE_USERNAME": "mcp",
        "UNIFI_DRIVE_PASSWORD_FILE": "/Users/you/.config/unifi-mcp/drive-password"
      }
    }
  }
}
```

It uses stdio by default; HTTP is opt-in on port 3004. The image is `ghcr.io/sirkirby/unifi-drive-mcp`. The Claude Code and Codex plugin is `unifi-drive`. See the [Drive README](apps/drive/README.md).

## Usage Examples

Once connected, just ask your AI agent in natural language:

**Network**
> "Show me all clients on the Guest VLAN with their signal strength and data usage"
> "Create a firewall rule that blocks IoT devices from reaching the internet between midnight and 6 AM"
> "Audit my firewall policies — are there any redundant or conflicting rules?"
> "Show me the top traffic flows from the last hour and group them by destination"

**Protect**
> "List all cameras that detected motion in the last hour"
> "Show me smart detection events from the front door camera today — people and vehicles only"
> "Find driveway detections for white vans this week"

**Access**
> "Who badged into the office today? Show me a timeline of all door access events"
> "Create a visitor pass for John Smith with access to the main entrance tomorrow 9-5"

**Site Manager**
> "List every console on my UniFi account with its OS version and whether it is connected"
> "Which sites had WAN downtime or high latency in the last 24 hours?"

**InnerSpace**
> "Which floor plans does my InnerSpace project have, and how many access points are placed on each?"
> "List the devices I have adopted but not yet placed on a floor plan"

**Drive**
> "How full is the NAS, and is the storage pool protected yet?"
> "Let 192.168.1.50 mount the Media shared drive read-only over NFS"

**UniFi Intelligence** (the `unifi-intelligence` plugin)
> "Switch `aa:bb:cc:00:10:02` dropped off at 8:45 this morning, New York time. What happened between 8:00 and 9:00?" — cites Network events and mapped Protect camera events with their coverage
> "Show me everything that happened at the front entrance in the last hour" — needs the [cloud worker](apps/worker/) and [relay](packages/unifi-mcp-relay/)

All mutations use a **preview-then-confirm** flow (Site Manager has none: every one of its domain tools reads) — you see exactly what will change before anything is applied. Every write tool also declares a risk class: tools that erase data stay off until you open their destructive gate, and tools that can cut a device off the network need their own preview even in bypass mode. See [permissions](docs/permissions.md) and the [Network risk classes](apps/network/docs/permissions.md#risk-classes).

## Configuration

Set these variables in the server's process environment (shell exports, the MCP client's `env` block, or Docker `environment:` / `env_file:`):

| Variable | Required | Description |
|----------|----------|-------------|
| `UNIFI_HOST` | Yes | Controller IP or hostname |
| `UNIFI_USERNAME` | Yes | Local admin/service account username; do not use a Ubiquiti SSO account |
| `UNIFI_PASSWORD` | Yes | Password for the local account |
| `UNIFI_API_KEY` | No | UniFi API key for selected capabilities, including firewall policy ordering and some Protect settings updates |
| `CONFIG_PATH` | No | Absolute path to an operator-controlled custom YAML file; otherwise uses bundled configuration |
| `UNIFI_SETTINGS_FILE` | No | Absolute path (`~` allowed) to a per-user settings file of `UNIFI_*` variables; see below |
| `UNIFI_DEFER_CONTROLLER_INIT` | No | Network only: make no controller connection at startup and connect on the first tool call instead. By default every server answers the MCP client at once and connects in the background |
| `UNIFI_META_TOOLS_ENABLED` | No | Network eager mode only: set `false` to omit indirect meta-tools; requires `UNIFI_ENABLED_CATEGORIES` or `UNIFI_ENABLED_TOOLS` |

**Startup configuration:** The servers do not automatically load `.env` files or `config/config.yaml` from the working directory. MCP clients may launch servers inside untrusted projects, so project files must not control where credentials are sent or weaken permissions and redaction. If you previously relied on automatic loading, select a trusted env file in your launcher (for example, `uv run --env-file /absolute/path/to/trusted.env --with unifi-network-mcp unifi-network-mcp`) or set an absolute `CONFIG_PATH` for custom YAML. Docker Compose `env_file:` remains supported.

**Per-user settings file:** `UNIFI_SETTINGS_FILE` names a file the server reads at startup, before anything else reads configuration. The Codex plugin's setup writes `~/.config/unifi-mcp/<product>.env` and points its bundled server at it. The file holds `KEY=VALUE` lines (`#` comments, optional matching quotes; no `export`, interpolation or multi-line values). Only `UNIFI_*` keys are accepted, and each behaves exactly as if exported, including `_FILE` / `_COMMAND` providers and policy gates. Variables already in the process environment win. A missing file is not an error. On POSIX the file must be owned by you and not group- or world-writable (keep it `chmod 600`); Windows has no mode check, so keep it in your user profile.

To keep the secret out of the MCP client's environment (and out of every process the client spawns), set `UNIFI_PASSWORD_FILE` to a path whose contents are the password, or `UNIFI_PASSWORD_COMMAND` to an absolute argv whose stdout is the password ([contract](docs/credential-providers.md)). The same `_FILE` / `_COMMAND` suffixes work on `UNIFI_API_KEY` and on the per-server variables below. Details are in each server's `docs/configuration.md`.

### Multi-controller setups

Each server supports its own prefixed environment variables that take priority over the shared `UNIFI_*` variables. This lets you point the Network and Protect servers at different controllers (or different credentials) while keeping a single trusted env file explicitly loaded by the launcher.

Credentials follow the host. The shared username, password and API key (rows marked †) are used only when the server has no host of its own, or its host and port name the same console as `UNIFI_HOST` (compared as written apart from letter case: no scheme, slash or space is stripped, and an IP address and a hostname for the same console count as different). A server pointed at another host takes its credentials from its own variables, and logs at startup which shared variable it ignored. Older releases sent the shared credentials to any host, so give a server on another host its own credentials. The other rows always fall back. Details: [credential providers](docs/credential-providers.md#credentials-follow-the-host).

| Shared (fallback) | Network server | Protect server | Access server |
|--------------------|----------------|----------------|---------------|
| `UNIFI_HOST` | `UNIFI_NETWORK_HOST` | `UNIFI_PROTECT_HOST` | `UNIFI_ACCESS_HOST` |
| `UNIFI_USERNAME` † | `UNIFI_NETWORK_USERNAME` | `UNIFI_PROTECT_USERNAME` | `UNIFI_ACCESS_USERNAME` |
| `UNIFI_PASSWORD` † | `UNIFI_NETWORK_PASSWORD` | `UNIFI_PROTECT_PASSWORD` | `UNIFI_ACCESS_PASSWORD` |
| `UNIFI_PORT` | `UNIFI_NETWORK_PORT` | `UNIFI_PROTECT_PORT` | `UNIFI_ACCESS_PORT` |
| `UNIFI_VERIFY_SSL` | `UNIFI_NETWORK_VERIFY_SSL` | `UNIFI_PROTECT_VERIFY_SSL` | `UNIFI_ACCESS_VERIFY_SSL` |
| `UNIFI_SSL_FINGERPRINT` | `UNIFI_NETWORK_SSL_FINGERPRINT` | `UNIFI_PROTECT_SSL_FINGERPRINT` | `UNIFI_ACCESS_SSL_FINGERPRINT` |
| `UNIFI_API_KEY` † | `UNIFI_NETWORK_API_KEY` | `UNIFI_PROTECT_API_KEY` | `UNIFI_ACCESS_API_KEY` |

**Single controller?** Just set the shared `UNIFI_*` variables -- all servers will use them. Server-specific variables are only needed when the servers talk to different controllers or use different credentials; a server whose host differs from `UNIFI_HOST` needs its own credentials as well.

**Site Manager has no shared fallback.** Its only credential is `UNIFI_SITEMANAGER_API_KEY`, or its `_FILE` / `_COMMAND` form (set exactly one). It never reads `UNIFI_API_KEY`, any other shared `UNIFI_*` variable, `config.yaml` or `CONFIG_PATH`, and it takes no host, username or password. A console key and a Site Manager key reach different places, so neither is ever sent to the other's destination. See [Site Manager configuration](apps/sitemanager/docs/configuration.md).

**InnerSpace uses a console login.** It takes a host, username and password like the other console servers, but has no API key setting and never reads `UNIFI_API_KEY`. See [InnerSpace configuration](apps/innerspace/docs/configuration.md).

**Drive has no shared fallback for its console.** A UNAS is its own console, so the Drive server takes its host, port, username and password from `UNIFI_DRIVE_*` only (the password also as `_FILE` or `_COMMAND`), and pins a certificate only from `UNIFI_DRIVE_SSL_FINGERPRINT`. It has no API key setting. See [Drive configuration](apps/drive/docs/configuration.md).

**One server, several consoles:** Network, Protect, Access, InnerSpace and Drive can each serve more than one console from one process. Each further console is a settings file, `<name>.env`, in `~/.config/unifi-mcp/<product>.d/`; the plugin setup's `--console-add` writes it and records the console's identity. With more than one console every tool call names its `console`: a read can take a list or `"*"`, and a change names one console and runs only after its own preview. Before every login the server checks that the console still reports the identity recorded for it. See More Than One Console in the [Network](apps/network/docs/configuration.md#more-than-one-console), [Protect](apps/protect/docs/configuration.md#more-than-one-console), [Access](apps/access/docs/configuration.md#more-than-one-console), [InnerSpace](apps/innerspace/docs/configuration.md#more-than-one-console) and [Drive](apps/drive/docs/configuration.md#more-than-one-nas) configuration pages.

**Controller operation gate:** The Network, Protect, Access and InnerSpace servers run confirmed writes to their controller one at a time, in the order they arrive (direct calls, `*_execute` and `*_batch` alike), and cap concurrent reads. The Drive server does the same for its NAS. `UNIFI_WRITE_HOLD_SECONDS` (default 120), `UNIFI_CALL_WAIT_SECONDS` (25) and `UNIFI_READ_CONCURRENCY` (8) tune it, with per-server overrides such as `UNIFI_NETWORK_READ_CONCURRENCY`. A call refused as busy sends nothing to the controller and says so. The guarantee is per server process. See each server's configuration page.

**Tracing:** Set `OTEL_EXPORTER_OTLP_ENDPOINT` to export the MCP SDK's spans over OTLP, one per MCP message, continuing a trace context passed in the request's `_meta`. The Docker images include the exporter; pip and uvx installs need the `otel` extra (for example `unifi-network-mcp[otel]`). Off by default.

For the full configuration reference including permissions, transports, and advanced options, see the [Network server docs](apps/network/docs/configuration.md), [Protect server docs](apps/protect/docs/configuration.md), [Access server docs](apps/access/docs/configuration.md), [Site Manager server docs](apps/sitemanager/docs/configuration.md), [InnerSpace server docs](apps/innerspace/docs/configuration.md), or [Drive server docs](apps/drive/docs/configuration.md).

## Secret redaction

Tool and API responses redact known controller secret fields by default — Wi-Fi passphrases, VPN private/preshared keys, whole VPN config blobs (imported WireGuard/OpenVPN `.conf`/`.ovpn` files), API tokens, SNMP community strings, SNMPv3 passwords, device-SSH credentials and the management key, and Access credential token/PIN values come back as `***REDACTED***`. This keeps secrets out of agent context and logs.

When a trusted local administration workflow genuinely needs raw values, disable redaction for that process with `UNIFI_REDACT_SENSITIVE_FIELDS=false` or a server-specific override such as `UNIFI_NETWORK_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_PROTECT_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_ACCESS_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_SITEMANAGER_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_INNERSPACE_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_DRIVE_REDACT_SENSITIVE_FIELDS=false`, or `UNIFI_API_REDACT_SENSITIVE_FIELDS=false`. To keep an existing secret during an update, simply omit the field — do **not** pass the `***REDACTED***` marker back; doing so is rejected so the placeholder can never be written as a real secret. See [`PRIVACY.md`](PRIVACY.md) for the full list of redacted fields.

## Agent Skills

Each plugin ships with agent skills that go beyond raw tool access — they teach agents how to perform common tasks effectively:

| Skill | Plugin | What it does |
|-------|--------|-------------|
| **Network Health Check** | unifi-network | Batch diagnostics across devices, health subsystems, and alarms with reference docs for interpreting results |
| **Firewall Manager** | unifi-network | Natural language firewall management with policy templates, and a server-side snapshot before each change compared after it |
| **Firewall Auditor** | unifi-network | Security audit with 16 benchmarks, 100-point scoring, topology analysis, and trend tracking |
| **Security Digest** | unifi-protect | Protect event summary with explicit coverage limits; optional Access and Network reads add correlation hypotheses |
| **UniFi Access** | unifi-access | Door control, credentials, visitors, access policies — with real-time event streaming and activity summaries |
| **Incident Investigation** | unifi-intelligence | One Network device incident with Protect camera context, from the read-only incident evidence tools, with cited coverage |
| **Security Patrol** | unifi-intelligence | Area activity from the cloud worker's merged location timeline |
| **Visitor Audit** | unifi-intelligence | Access events beside Network evidence from the cloud worker's timeline, with identity limits |

Each product plugin also ships a product skill with its tool guidance (`unifi-network`, `unifi-protect`, `unifi-access`, `unifi-sitemanager`, `unifi-drive`, `unifi-innerspace`) and a setup skill (`<plugin>-setup`). Network, Protect and Access add a support skill (`<plugin>-support`) that prepares a sanitized support bundle.

Skills include reference documentation for device states, alarm types, firewall schemas, and event fields. The agent gathers and interprets evidence; the firewall score CLI computes scores from supported findings. Firewall Manager saves a firewall snapshot on the Network server before a change and compares it afterwards (`unifi_save_firewall_snapshot`, `unifi_compare_firewall_snapshots`); snapshots stay in the server's memory, up to 20 for 24 hours.

Each non-setup skill declares required and optional servers and requires a Coverage and Limitations section in reports. Missing required dependencies stop the workflow; optional missing sources, failed reads, and result caps are disclosed. Security Patrol and Visitor Audit need the cloud worker's merged timeline through a connected relay; see [Cross-Product Capabilities](docs/cross-product.md).

## Architecture

This is a monorepo with shared packages:

```
apps/
  network/          # UniFi Network MCP server (stable, 225 tools)
  protect/          # UniFi Protect MCP server (stable, 72 tools)
  access/           # UniFi Access MCP server (stable, 38 tools)
  sitemanager/      # UniFi Site Manager MCP server (beta, cloud, read-only, 9 tools)
  innerspace/       # UniFi InnerSpace MCP server (beta, console login, 24 tools: 9 reads, 15 writes)
  drive/            # UniFi Drive MCP server (beta, NAS login, 23 tools)
  api/              # Independent REST + GraphQL API server (beta)
  worker/           # Cloudflare Worker gateway + npm CLI
packages/
  unifi-core/       # Shared UniFi connectivity (auth, detection, retry)
  unifi-mcp-shared/ # Shared MCP patterns (permissions, tools, diagnostics, config)
  unifi-mcp-relay/  # Cloud relay sidecar (bridges local servers to Cloudflare Worker)
plugins/
  unifi-network/    # Claude Code/Codex/OpenClaw plugin: MCP server + agent skills + setup
  unifi-protect/    # Claude Code/Codex/OpenClaw plugin: MCP server + agent skills + setup
  unifi-access/     # Claude Code/Codex/OpenClaw plugin: MCP server + agent skills + setup
  unifi-sitemanager/ # Claude Code/Codex/OpenClaw plugin: MCP server + agent skills + setup
  unifi-innerspace/ # Claude Code/Codex/OpenClaw plugin: MCP server + agent skills + setup
  unifi-drive/      # Claude Code/Codex/OpenClaw plugin: MCP server + agent skills + setup
  unifi-intelligence/ # Skills-only plugin; needs unifi-network and unifi-protect
docker/             # Docker Compose for the servers, relay and API
docs/               # Ecosystem-level documentation and the unifimcp.com site
```

Each Python server in `apps/` is an independent package that depends on the shared packages. `apps/worker/` is intentionally separate: it is a self-contained TypeScript/Node app for the Cloudflare Worker gateway and npm CLI. Keeping it in this repo lets relay protocol changes and worker contract tests move together.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for details.

## Development

```bash
make sync   # Install Python workspace + worker npm dependencies
make check  # Format check + lint + generated drift checks + tests + worker typecheck
make build  # Build deployable artifacts, including worker typecheck
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow, including how to work with the monorepo, run tests, and submit PRs.

## Support the Project

UniFi MCP is maintained as an independent open-source project. Sponsorship helps cover the ongoing AI costs behind building, testing, and maintaining the project, plus live controller compatibility testing, release maintenance, documentation, and issue triage across the Network, Protect, Access, Site Manager, InnerSpace, Drive, API, relay, worker, and plugin packages.

For a reproducible Network, Protect, or Access MCP problem, if the server can start and register tools, generate and review an optional [sanitized support bundle](docs/support-bundles.md) before opening a public bug report. If it cannot, use the bug report's manual form fields instead. The Site Manager, InnerSpace and Drive servers have no support-bundle tool; follow their [Site Manager](apps/sitemanager/docs/troubleshooting.md), [InnerSpace](apps/innerspace/docs/troubleshooting.md) or [Drive](apps/drive/docs/troubleshooting.md) troubleshooting guide and use the manual fields. Support bundles are safer than ordinary diagnostic logs but remain sanitized, not anonymous.

- [Sponsor on GitHub](https://github.com/sponsors/sirkirby)
- [See what sponsorship funds](https://unifimcp.com/sponsor/)

## License

[MIT](LICENSE)
