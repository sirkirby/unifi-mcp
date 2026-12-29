# UniFi MCP

<p align="center">
  <img src="docs/assets/hero-readme.jpg" alt="UniFi MCP — AI agents for your UniFi infrastructure" width="720">
</p>

Automate your UniFi network, cameras, doors and storage. Use six [MCP servers](#servers) with a local assistant, build a service with the [REST and GraphQL API](#rest--graphql-api), or [connect a cloud bot](#connect-a-bot) through a relay you host.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-blue.svg)](https://www.python.org/downloads/)

## Connect a bot

Give Grok Bot, Muse, Claude, Claude Duet or ChatGPT read access to your UniFi home. On your computer, with [Node.js](https://nodejs.org/) 22 or newer, run:

```bash
npx unifi-mcp-worker connect
```

The command creates a relay in your Cloudflare account. Run the **one Docker command** it prints on a Raspberry Pi, NAS or other always-on device at home. Docker publishes the setup page on port 8443. Use a trusted network and set the page password immediately. Finish setup in your browser, then return to your computer to add the bot. It starts with read access. The relay connects outbound, so you don't need router port forwarding.

**[Connect Your Bot](docs/connect-your-bot.md)** has every step. The [Home container guide](https://github.com/sirkirby/unifi-mcp/tree/main/apps/home) covers local setup, passkeys and managing connected bots.

<a id="quick-start"></a>

## Use it on your computer

Working in Claude or Codex on a computer that can reach your UniFi console? Install a plugin. It brings the server, the skills that go with it and a guided setup, and it needs no relay. You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which runs the server.

<a id="claude-code-recommended"></a>

### Claude

In a terminal:

```bash
claude plugin marketplace add sirkirby/unifi-mcp
claude plugin install unifi-network@unifi-plugins
```

Then start a new Claude Code session and run `/unifi-network:unifi-network-setup`. The plugin works in the terminal and in local sessions in the Claude desktop app.

### Codex

```bash
codex plugin marketplace add sirkirby/unifi-mcp
```

Open `codex`, run `/plugins` and install `unifi-network`. Then ask Codex to use the `unifi-network-setup` skill.

<a id="plugins"></a>

### Pick your plugins

| Plugin | For |
|--------|-----|
| `unifi-network` | Devices, clients, Wi-Fi, routing and firewall |
| `unifi-protect` | Cameras, recordings and detections |
| `unifi-access` | Doors, visitors and credentials |
| `unifi-drive` | A UniFi NAS: storage, disks and shared drives |
| `unifi-innerspace` | Floor plans, walls and device placements |
| `unifi-sitemanager` | Every console on your UI account, read-only, from Ubiquiti's cloud |
| `unifi-intelligence` | Investigations that use Network and Protect together. Needs both of those plugins |

Pick the plugin for your application in the client marketplace. To update a plugin you already have, see the [upgrade guide](docs/plugin-upgrade.md).

### Install with your agent

Or paste this into your coding agent and let it do the setup:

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

<a id="usage-examples"></a>

## What you can ask

- "Is anything on my network offline?"
- "Show me the clients on the Guest VLAN and how much data each one used."
- "Audit my firewall policies. Are any redundant or in conflict?"
- "Did the front door camera see any people or vehicles today?"
- "Who badged into the office this morning?"
- "How full is the NAS, and is the storage pool protected?"
- "Block the IoT devices from the internet between midnight and 6 AM."

## You stay in control

- **Preview a change before applying it.** In the default mode, a write without confirmation returns a preview. An agent can confirm an ordinary single-console write on its first call unless you require preview tokens. Set your client's approval prompts separately if you want to be asked. Multi-console writes and tools that can erase data or break reachability require a preview token.
- **You decide what it may do.** Make a server look-only, or turn off creating, updating or deleting for any part of it. Tools that erase data stay off until you turn them on. See [permissions](docs/permissions.md).
- **Secrets stay out of the chat.** Wi-Fi passphrases, VPN keys, tokens and door PINs come back as `***REDACTED***` [unless you turn that off](docs/configuration.md#secret-redaction).
- **The servers run on your side.** They talk straight to your console. Site Manager is the exception: it reads your account from Ubiquiti's cloud at `https://api.ui.com`. Bots elsewhere reach your servers only through a relay you set up.
- **What your agent reads goes to the AI service behind it.** See the [privacy policy](PRIVACY.md).

<a id="what-is-this"></a>

## Servers

UniFi MCP is a set of [Model Context Protocol](https://modelcontextprotocol.io/) servers, one per UniFi application. Bots and plugins use the same servers. The counts below cover product operations and exclude discovery and execution helpers. [Meta-tools](docs/tool-index.md) keep the initial list small. For example, an agent can find `unifi_list_devices` with `unifi_tool_index` and run it through `unifi_read` without loading the full catalog. [Search all tools](https://unifimcp.com/#tools).

| Server | Status | Operations | Package | What it covers |
|--------|--------|-------|---------|----------------|
| [Network](apps/network/) | Stable | 218 | [`unifi-network-mcp`](https://pypi.org/project/unifi-network-mcp/) | Devices, clients, Wi-Fi, routing, firewall, VPN and traffic |
| [Protect](apps/protect/) | Stable | 65 | [`unifi-protect-mcp`](https://pypi.org/project/unifi-protect-mcp/) | Cameras, events, detections and recordings |
| [Access](apps/access/) | Stable | 31 | [`unifi-access-mcp`](https://pypi.org/project/unifi-access-mcp/) | Doors, credentials, visitors and policies |
| [Site Manager](apps/sitemanager/) | Beta | 9 | [`unifi-sitemanager-mcp`](https://pypi.org/project/unifi-sitemanager-mcp/) | Every console and site on a UI account, read-only |
| [InnerSpace](apps/innerspace/) | Beta | 24 | [`unifi-innerspace-mcp`](https://pypi.org/project/unifi-innerspace-mcp/) | Floor plans, walls and device placements |
| [Drive](apps/drive/) | Beta | 23 | [`unifi-drive-mcp`](https://pypi.org/project/unifi-drive-mcp/) | Storage, disks, shared drives and file services on a UniFi NAS |

One server can look after [several consoles](docs/configuration.md#multi-controller-setups).

[![PyPI - Network](https://img.shields.io/pypi/v/unifi-network-mcp)](https://pypi.org/project/unifi-network-mcp/)
[![PyPI - Protect](https://img.shields.io/pypi/v/unifi-protect-mcp)](https://pypi.org/project/unifi-protect-mcp/)
[![PyPI - Access](https://img.shields.io/pypi/v/unifi-access-mcp)](https://pypi.org/project/unifi-access-mcp/)
[![PyPI - Site Manager](https://img.shields.io/pypi/v/unifi-sitemanager-mcp)](https://pypi.org/project/unifi-sitemanager-mcp/)
[![PyPI - InnerSpace](https://img.shields.io/pypi/v/unifi-innerspace-mcp)](https://pypi.org/project/unifi-innerspace-mcp/)
[![PyPI - Drive](https://img.shields.io/pypi/v/unifi-drive-mcp)](https://pypi.org/project/unifi-drive-mcp/)
[![PyPI - Relay](https://img.shields.io/pypi/v/unifi-mcp-relay)](https://pypi.org/project/unifi-mcp-relay/)
[![PyPI - API Server](https://img.shields.io/pypi/v/unifi-api-server)](https://pypi.org/project/unifi-api-server/)
[![npm - Worker](https://img.shields.io/npm/v/unifi-mcp-worker)](https://www.npmjs.com/package/unifi-mcp-worker)

<a id="choose-an-integration"></a>
<a id="other-mcp-clients"></a>
<a id="openclaw"></a>
<a id="mcp-http-access"></a>
<a id="mcp-discovery"></a>
<a id="mcp-response-size"></a>

## More ways to set up

| To | Start here |
|----|------------|
| Run a server yourself, from any MCP client, with `uvx` or Docker | [Quick Start](QUICKSTART.md) |
| Use Claude Desktop chat, OpenClaw, OpenCode, Cursor, Antigravity or Devin | [Quick Start](QUICKSTART.md#claude-desktop) and the [install guide](docs/agent-install.md) |
| Serve MCP over HTTP on your network | [HTTP access](docs/configuration.md#mcp-http-access) |
| Run the relay and the servers separately, or for several homes | [Cloud Relay](#cloud-relay) |
| Build a custom application, automation or MCP adapter | [`unifi-api-server`](#rest--graphql-api) |
| Choose how tools are listed and loaded | [Tool discovery](docs/tool-index.md) |

<a id="multi-controller-setups"></a>
<a id="secret-redaction"></a>
<a id="unifi-account-requirements"></a>
<a id="site-manager"></a>
<a id="innerspace"></a>
<a id="drive"></a>

### Configuration

Setup asks for what it needs, so most people never edit a setting. When you want more, the [configuration page](docs/configuration.md) has the shared settings: UniFi accounts, several controllers or consoles, HTTP access and secret redaction. Each server also has its own page: [Network](apps/network/docs/configuration.md), [Protect](apps/protect/docs/configuration.md), [Access](apps/access/docs/configuration.md), [Site Manager](apps/sitemanager/docs/configuration.md), [InnerSpace](apps/innerspace/docs/configuration.md) and [Drive](apps/drive/docs/configuration.md).

### Cloud Relay

`npx unifi-mcp-worker connect` sets the relay up for you. To run its parts yourself, there are two: the [Worker gateway](https://github.com/sirkirby/unifi-mcp/tree/main/apps/worker) in your Cloudflare account, and the [relay sidecar](https://github.com/sirkirby/unifi-mcp/tree/main/packages/unifi-mcp-relay) on your network, which calls out to it and forwards requests to your local servers. Both are in beta.

With more than one console in view, every call names its target in `console`. Reads can span several consoles on request. A change names one console and runs only after its own preview. See [Console Targeting](apps/worker/README.md#console-targeting).

The relay does not include Site Manager unless you add it to `UNIFI_RELAY_SERVERS`. Think before you do: a relay token for that home could then read the whole UI account. The standalone relay also omits InnerSpace and Drive by default. Home lets you enable each of the five local apps and set its access limit.

### REST + GraphQL API

[`unifi-api-server`](https://github.com/sirkirby/unifi-mcp/tree/main/apps/api) is an independent HTTP service for a custom application, an automation or an MCP adapter. It offers typed REST resources, read-only GraphQL, event streams and scoped API keys. An MCP adapter can expose a few tools of its own and use the API as its backend. It shares its controller code with the MCP servers but does not proxy or require them. It is in beta.

## Agent Skills

The plugins ship skills that teach your agent how to do whole jobs well:

| Skill | Plugin | What it does |
|-------|--------|-------------|
| **Network Health Check** | `unifi-network` | Checks devices, health and alarms, and explains what it finds |
| **Firewall Manager** | `unifi-network` | Makes firewall changes from plain language, with a snapshot before and a comparison after |
| **Firewall Auditor** | `unifi-network` | Scores your firewall against 16 security benchmarks |
| **Security Digest** | `unifi-protect` | Sums up camera events, with door and network activity if you have those plugins |
| **UniFi Access** | `unifi-access` | Doors, credentials, visitors and access policies |
| **Incident Investigation** | `unifi-intelligence` | Works out what happened to one network device, with camera context |
| **Security Patrol** | `unifi-intelligence` | Reviews activity in one area. Needs a relay |
| **Visitor Audit** | `unifi-intelligence` | Sets door access events beside network evidence. Needs a relay |

Reports say what they covered and what they couldn't see. More in [Cross-Product Capabilities](docs/cross-product.md).

## Help

- [Documentation index](docs/README.md)
- [Issues](https://github.com/sirkirby/unifi-mcp/issues) and [Discussions](https://github.com/sirkirby/unifi-mcp/discussions)
- [Changelog](CHANGELOG.md)

For a Network, Protect, or Access problem, if the server can start and register tools, you can attach a [sanitized support bundle](docs/support-bundles.md) to your bug report. Review it first: it is sanitized, not anonymous. If the server can't start, use the bug report's manual form fields instead. Site Manager, InnerSpace and Drive have no support bundle; see their [Site Manager](apps/sitemanager/docs/troubleshooting.md), [InnerSpace](apps/innerspace/docs/troubleshooting.md) and [Drive](apps/drive/docs/troubleshooting.md) troubleshooting pages.

<a id="architecture"></a>
<a id="development"></a>

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) covers the development workflow, and [ARCHITECTURE.md](docs/ARCHITECTURE.md) explains how the code is laid out. To get going from a checkout:

```bash
make sync   # Install the Python workspace and the worker's npm dependencies
make check  # Format check, lint, drift checks, tests and the worker typecheck
```

## Support the Project

UniFi MCP is an independent open-source project. Sponsorship pays for the AI costs of building and maintaining it, and for testing against real controllers.

- [Sponsor on GitHub](https://github.com/sponsors/sirkirby)
- [See what sponsorship funds](https://unifimcp.com/sponsor/)

## License

[MIT](LICENSE)

### Interactive Network password providers

Set `UNIFI_DEFER_CONTROLLER_INIT=true` when an interactive password provider
(such as `UNIFI_NETWORK_PASSWORD_COMMAND` with the 1Password CLI) should only run
when a Network tool first needs the controller. Starting the server and discovering
tools do not fetch the controller password in this mode. Real-time events begin
after the first connection. API keys are still resolved at startup. Failed password
providers return a connection error and may be retried; successful resolution is
cached in memory for the lifetime of that connection manager. The default remains
eager initialization.
