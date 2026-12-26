# Documentation

Choose how you want to work with UniFi.

| Goal | Start here | Next |
|---|---|---|
| Automate from your network | [Install a plugin for Claude Code, Codex or OpenClaw](agent-install.md) or [run a local server](../QUICKSTART.md) | [Discover tools without loading the whole catalog](tool-index.md) |
| Connect a cloud assistant | [Connect your bot](connect-your-bot.md) using Docker and a Cloudflare account | [Manage connections](../apps/home/README.md#your-bots) or [set up remote management](../apps/home/README.md#from-away) |
| Build an application | [Start the standalone API](../apps/api/README.md#quickstart) | [REST reference](../apps/api/docs/openapi-reference.md) and [GraphQL reference](../apps/api/docs/graphql-reference.md) |

For a first check, ask which devices are offline. Review [permissions](permissions.md) and [what leaves your network](../PRIVACY.md) before allowing changes.

---

## 📚 Quick Links

- **[Main README](../README.md)** - Project overview and installation
- **[Connect Your Bot](connect-your-bot.md)** - Give Grok Bot, Muse, Claude, Claude Duet, ChatGPT or another compatible bot access to your UniFi home
- **[Quick Start](../QUICKSTART.md)** - Run a server yourself, from any MCP client
- **[Configuration](configuration.md)** - Settings the servers share: accounts, several controllers, HTTP access and secret redaction
- **[Agent Install Guide](agent-install.md)** - Plugins and every other client, step by step
- **[Plugin Support Matrix](plugin-support.md)** - Plugin prerequisites, versions and client verification status
- **[Plugin Upgrade Guide](plugin-upgrade.md)** - Updating existing plugin installs, including the 1.0.0 Claude Code settings migration
- **[Plugin Acceptance Procedure](plugin-acceptance.md)** - How real-client evidence for the support matrix is produced
- **[Architecture](ARCHITECTURE.md)** - Monorepo layout and package responsibilities
- **[Site Manager Server](../apps/sitemanager/)** - Read-only, account-wide view from Ubiquiti's cloud API; its own [configuration](../apps/sitemanager/docs/configuration.md), [tools](../apps/sitemanager/docs/tools.md) and [troubleshooting](../apps/sitemanager/docs/troubleshooting.md)
- **[InnerSpace Server](../apps/innerspace/)** - Floor plans, walls and device placements from a console's InnerSpace application, and confirmed edits to walls, attenuation objects and plan settings, through a console login; its own [configuration](../apps/innerspace/docs/configuration.md), [tools](../apps/innerspace/docs/tools.md) and [troubleshooting](../apps/innerspace/docs/troubleshooting.md)
- **[Drive Server](../apps/drive/)** - UniFi Drive on a UniFi NAS: storage, disk health and shared drives, plus preview-first file service and NFS client changes, through a local login on the NAS; its own [configuration](../apps/drive/docs/configuration.md), [permissions](../apps/drive/docs/permissions.md), [tools](../apps/drive/docs/tools.md) and [troubleshooting](../apps/drive/docs/troubleshooting.md)
- **[API Server](../apps/api/)** - REST, GraphQL, actions, and SSE for custom applications and MCP adapters
- **[Worker Gateway](../apps/worker/)** - Cloudflare Worker gateway and npm CLI
- **[Relay Sidecar](../packages/unifi-mcp-relay/)** - Local sidecar for cloud relay mode
- **[Sponsor UniFi MCP](sponsor/)** - Support maintenance, AI costs, compatibility testing, and releases

---

## MCP Discovery and Lazy Tool Loading

The Python servers run on MCP SDK 2.x and negotiate per connection. Current
clients use the Discover-era protocol (`2026-07-28`), while clients that still
use the Initialize handshake continue to negotiate the legacy protocol
(`2025-11-25`) against the same server process. No process-level protocol
switch is required.

Standard MCP discovery is still `tools/list` followed by `tools/call`. The
UniFi `*_tool_index`, `*_read`, `*_change`, `*_disrupt` and `*_load_tools` surfaces are
optional lazy-loading extensions for filtered discovery and indirect execution, not replacements
for the protocol path.

Every server supports the same three tool registration modes:

| Mode | Description | Network tokens in the [historical comparison](context-optimization-comparison.md) | Use Case |
|------|-------------|--------|----------|
| **lazy** (default) | Meta-tools and selected direct tools. Use `*_load_tools` to register more | ~2,000 | Production LLMs |
| **meta_only** | Meta-tools only; run tools through `*_read`, `*_change` and `*_disrupt` | ~1,000 | Maximum control |
| **eager** | All selected tools registered directly in `tools/list` | ~48,000 | Standard MCP clients and dev consoles |

**Quick config:**
```bash
export UNIFI_TOOL_REGISTRATION_MODE=lazy  # default, recommended
```

---

## 📖 Documentation Overview

### Core Guides

#### [Sanitized Support Bundles](support-bundles.md)
Generate, review, and share privacy-bounded Network, Protect, or Access troubleshooting evidence without treating ordinary diagnostic logs as public-safe. The Site Manager, InnerSpace and Drive servers have no support bundle; see their [Site Manager](../apps/sitemanager/docs/troubleshooting.md), [InnerSpace](../apps/innerspace/docs/troubleshooting.md) and [Drive](../apps/drive/docs/troubleshooting.md) troubleshooting guides.

#### [Checking the Controller's Identity](tls-verification.md)

Pin the controller's certificate by fingerprint, or turn on verification, so the servers check who they're sending credentials to. This applies to the Network, Protect, Access, InnerSpace and Drive servers; Site Manager always verifies Ubiquiti's public certificate.

#### [Credential Providers](credential-providers.md)
Keep the controller password and API key out of the MCP client's environment with the `_FILE` and `_COMMAND` spellings, and the contract the command provider runs under: supported platforms, executable resolution, and process lifecycle.

#### [Context Optimization Comparison](context-optimization-comparison.md)
Measured `tools/list` sizes for eager, lazy and meta-only modes, and when to use each.

The figures are a historical benchmark. With the default lazy mode an agent can search the index and run an operation through the appropriate meta-tool without registering it directly.

#### [MCP Discovery and Lazy-Loading Meta-Tools](tool-index.md)
Documentation for standard MCP discovery and the UniFi meta-tool extension path:
- How `tools/list` maps to lazy, eager, and meta-only modes
- How to query the compatibility tool index
- When to use `*_read`, `*_change`, `*_disrupt` or `*_load_tools`

**TLDR:** Use `tools/list` when your client can handle the direct tool catalog. Use
`*_tool_index` and `*_read` when lazy loading or context limits make a compact
manifest-backed catalog more practical.

#### [Permissions](permissions.md) 🔐 **SECURITY**
Complete guide to the permission system:
- Confirmation mode, bypass mode and opt-in preview tokens
- Policy gates for create, update and delete, globally, per server or per category
- Read-only mode
- Risk classes: tools that erase data, and tools that can cut a device off the network

In the default mode, an unconfirmed change returns a preview. An agent can confirm some operations directly. Require preview tokens to enforce the preview step and configure approval prompts in your client. Policy gates can block actions entirely.

---

## 🎯 Common Tasks

### I want to...

**...connect a bot that's always on**
→ See [Connect Your Bot](connect-your-bot.md)

**...use it in Claude or Codex on my computer**
→ See [Use it on your computer](../README.md#use-it-on-your-computer)

**...run a server myself**
→ See [Quick Start](../QUICKSTART.md)

**...configure the server**
→ See [Configuration](configuration.md)

**...build automation scripts**
→ For a custom application or service, use [`unifi-api-server`](../apps/api/).
For scripts driven by an existing MCP client, see
[examples/python/](../examples/python/).

**...use with Claude Desktop**
→ See [examples/CLAUDE_DESKTOP.md](../examples/CLAUDE_DESKTOP.md)

---

## 🔧 Configuration Reference

### Environment Variables

```bash
# Tool registration mode
UNIFI_TOOL_REGISTRATION_MODE=lazy  # lazy (default), eager, meta_only

# UniFi controller connection
UNIFI_HOST=192.168.1.1
UNIFI_USERNAME=admin
UNIFI_PASSWORD=your-password   # or UNIFI_PASSWORD_FILE=<path> / UNIFI_PASSWORD_COMMAND=<absolute argv>
UNIFI_PORT=443
UNIFI_SITE=default

# Controller type detection
UNIFI_CONTROLLER_TYPE=auto  # auto (default), proxy, direct

# Server options
UNIFI_MCP_HTTP_ENABLED=false
UNIFI_MCP_DIAGNOSTICS=false
```

The `_FILE` and `_COMMAND` spellings keep the secret out of the MCP client's environment; their trust boundary, and the command provider's platform, executable-resolution and process-lifecycle contract, are in [credential-providers.md](credential-providers.md).

Full Network server defaults are in [config.yaml](../apps/network/src/unifi_network_mcp/config/config.yaml). Protect and Access keep their own defaults under `apps/protect/` and `apps/access/`.

The Site Manager server uses none of the controller variables above. It reads only its own cloud key, with no shared fallback:

```bash
UNIFI_SITEMANAGER_API_KEY_FILE=/absolute/path/to/sitemanager-api-key  # or UNIFI_SITEMANAGER_API_KEY / _COMMAND; set exactly one
```

See [Site Manager configuration](../apps/sitemanager/docs/configuration.md).

The InnerSpace server reads InnerSpace with a console login, so it takes the host, username and password but no API key, and never reads `UNIFI_API_KEY`:

```bash
UNIFI_INNERSPACE_HOST=192.168.1.1
UNIFI_INNERSPACE_USERNAME=innerspace-mcp
UNIFI_INNERSPACE_PASSWORD_FILE=/absolute/path/to/innerspace-password  # or UNIFI_INNERSPACE_PASSWORD / _COMMAND
```

See [InnerSpace configuration](../apps/innerspace/docs/configuration.md).

The Drive server logs in to a UniFi NAS, which is its own console, so it reads its host, port and login from `UNIFI_DRIVE_*` only, never from the shared `UNIFI_HOST`, `UNIFI_USERNAME` or `UNIFI_PASSWORD`:

```bash
UNIFI_DRIVE_HOST=192.168.1.20
UNIFI_DRIVE_USERNAME=mcp
UNIFI_DRIVE_PASSWORD_FILE=/absolute/path/to/drive-password  # or UNIFI_DRIVE_PASSWORD / _COMMAND
```

See [Drive configuration](../apps/drive/docs/configuration.md).

### Worker and Relay

[Home](../apps/home/) runs the five local servers and relay sidecar in one container. Use its control page to choose apps and limit what each bot may do. Only enable access from away if you want to manage Home through your Worker.

To run the relay components separately:

- `apps/worker/`: the TypeScript Cloudflare Worker gateway and published `unifi-mcp-worker` npm CLI
- `packages/unifi-mcp-relay/`: the Python sidecar that connects local MCP servers to the Worker over WebSocket

Use `make sync` in a source checkout to install both the Python workspace and worker npm dependencies.

---

## 📊 Performance & Metrics

The [context comparison](context-optimization-comparison.md) records one Network benchmark. Tool counts and token costs vary by release and configuration. Compare [the current Network registration modes](https://unifimcp.com/#discovery) or inspect `tools/list` on your configured server.

---

## 🤝 Contributing

See [CONTRIBUTING.md](../CONTRIBUTING.md) for the development workflow and [AGENTS.md](../AGENTS.md) for the project rules.

---

## 📝 Document Index

### Root Documentation
- [README.md](../README.md) - Main project documentation
- [QUICKSTART.md](../QUICKSTART.md) - Quick start guide
- [CONTRIBUTING.md](../CONTRIBUTING.md) - Development workflow
- [AGENTS.md](../AGENTS.md) - Project rules for contributors and agents
- [SECURITY.md](../SECURITY.md) - Security model and vulnerability reporting
- [PRIVACY.md](../PRIVACY.md) - Privacy policy and data flows
- [CHANGELOG.md](../CHANGELOG.md) - Plugin release notes

### Core Documentation (docs/)
- [connect-your-bot.md](connect-your-bot.md) - Connecting an always-on bot
- [configuration.md](configuration.md) - Settings the servers share
- [context-optimization-comparison.md](context-optimization-comparison.md) - Mode comparison
- [credential-providers.md](credential-providers.md) - Credential indirection contract
- [permissions.md](permissions.md) - Permission modes, policy gates, read-only mode and risk classes
- [cross-product.md](cross-product.md) - Cross-product investigations
- [incident-evidence.md](incident-evidence.md) - Incident evidence contract
- [tls-verification.md](tls-verification.md) - Pinning or verifying the controller's certificate
- [agent-install.md](agent-install.md) - Installing UniFi MCP with an agent, per client
- [plugin-support.md](plugin-support.md) - Plugin support matrix
- [plugin-upgrade.md](plugin-upgrade.md) - Plugin upgrade guide
- [plugin-acceptance.md](plugin-acceptance.md) - Real-client plugin acceptance procedure
- [support-bundles.md](support-bundles.md) - Sanitized support-bundle workflow and privacy contract
- [tool-index.md](tool-index.md) - Tool index documentation
- [sponsor/](sponsor/) - Sponsorship landing page

---

## 🔗 External Resources

- **MCP Specification:** https://spec.modelcontextprotocol.io/
- **FastMCP Documentation:** https://gofastmcp.com/
- **UniFi Controller API:** https://ubntwiki.com/products/software/unifi-controller/api
- **GitHub Repository:** https://github.com/sirkirby/unifi-mcp
