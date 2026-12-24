# Quick Start

This page is for running a server yourself, from any MCP client. There are two easier ways:

- **An always-on bot** such as Grok Bot, Claude or ChatGPT: [Connect Your Bot](docs/connect-your-bot.md).
- **Claude or Codex on your computer**: [install a plugin](README.md#use-it-on-your-computer).

UniFi MCP ships independent MCP servers for Network, Protect, and Access, a
read-only Site Manager server for a whole UniFi cloud account, an InnerSpace
server for a console's floor plans that makes confirmed layout writes, a Drive
server for the storage on a UniFi NAS, an HTTP API for custom
applications, and optional Cloud Relay components for remote MCP clients.

If you are building software that integrates over HTTP, including an automation
service or MCP adapter, start with the
[`unifi-api-server` quickstart](apps/api/README.md#quickstart). If an MCP client
needs remote access to servers you run yourself, use the Cloud Relay section below.

For agent-guided setup, native plugin marketplaces, product-scoped
`npx skills add` commands, OpenCode, Antigravity, Cursor, and Devin Desktop, see
[Install UniFi MCP with an agent](docs/agent-install.md).

## Install A Server

For the Network server:

```bash
uvx unifi-network-mcp@latest
```

For Protect or Access:

```bash
uvx unifi-protect-mcp@latest
uvx unifi-access-mcp@latest
```

Configure the server with environment variables:

```bash
export UNIFI_HOST=192.168.1.1
export UNIFI_USERNAME=admin
export UNIFI_PASSWORD=password
```

Use a local UniFi account, not a Ubiquiti cloud login; see
[UniFi accounts](docs/configuration.md#unifi-accounts). To keep the password in a
file, set `UNIFI_PASSWORD_FILE` instead. The [configuration page](docs/configuration.md)
has the rest.

Lazy tool registration is the default. You normally do not need to set `UNIFI_TOOL_REGISTRATION_MODE`.

## Site Manager (cloud account)

The Site Manager server is separate from the three console servers. It needs
no console host or login: it reads every host, site and device on a UI account
through Ubiquiti's cloud API at `https://api.ui.com`, using one Site Manager API
key. Every request goes to that fixed cloud address, even when your client runs
the server locally over stdio.

Create an API key at [unifi.ui.com](https://unifi.ui.com) under Settings > API
Keys with **Site Manager** ticked and **UniFi Applications** unticked. The
default also grants Network and Protect access to consoles you own through
Ubiquiti's cloud, which this server never uses. Save the key in a file only you
can read, and run the server:

```bash
export UNIFI_SITEMANAGER_API_KEY_FILE="$HOME/.config/unifi-mcp/sitemanager-api-key"
uvx unifi-sitemanager-mcp@latest
```

In Claude Code, `/plugin install unifi-sitemanager@unifi-plugins` installs it
with a setup skill. The container image is
`ghcr.io/sirkirby/unifi-sitemanager-mcp:latest`.

Set exactly one of `UNIFI_SITEMANAGER_API_KEY`, `UNIFI_SITEMANAGER_API_KEY_FILE`
or `UNIFI_SITEMANAGER_API_KEY_COMMAND`. The server never uses `UNIFI_API_KEY`
or the other `UNIFI_*` variables above. Stdio is the default; HTTP is opt-in
and listens on port 3003. See the [Site Manager README](apps/sitemanager/README.md).

## InnerSpace (floor plans)

The InnerSpace server reads the floor plans, walls and device placements of the
InnerSpace application on a UniFi OS console. It logs in to the console with a
username and password and never uses `UNIFI_API_KEY`. Save the password in a
file only you can read, and run the server:

```bash
export UNIFI_INNERSPACE_HOST=192.168.1.1
export UNIFI_INNERSPACE_USERNAME=innerspace-reader
export UNIFI_INNERSPACE_PASSWORD_FILE="$HOME/.config/unifi-mcp/innerspace-password"
uvx unifi-innerspace-mcp@latest
```

In Claude Code, `/plugin install unifi-innerspace@unifi-plugins` installs it
with a setup skill. The container image is
`ghcr.io/sirkirby/unifi-innerspace-mcp:latest`.

It has nine read tools and 15 write tools for walls, attenuation objects and plan
settings, which preview first and apply on `confirm=true`. Stdio is the default; HTTP is opt-in and
listens on port 3005. See the [InnerSpace README](apps/innerspace/README.md).

## Drive (UniFi NAS)

The Drive server reads and manages UniFi Drive on a UniFi NAS (UNAS). The NAS is
its own UniFi OS console, so point the server at the NAS, not the gateway, and
log in with a local account on the NAS. It never uses `UNIFI_HOST`,
`UNIFI_USERNAME` or `UNIFI_PASSWORD`. Save the password in a file only you can
read, and run the server:

```bash
export UNIFI_DRIVE_HOST=192.168.1.20
export UNIFI_DRIVE_USERNAME=mcp
export UNIFI_DRIVE_PASSWORD_FILE="$HOME/.config/unifi-mcp/drive-password"
uvx unifi-drive-mcp@latest
```

In Claude Code, `/plugin install unifi-drive@unifi-plugins` installs it with
guided setup. The container image is `ghcr.io/sirkirby/unifi-drive-mcp:latest`.

It has 23 domain tools: eighteen reads, and five writes that preview before they
change anything: SMB, NFS and Time Machine on or off, NFS client access to
shared drives, and new shared drives. Turning SMB off also turns Time Machine off, because Time Machine
runs over SMB. Stdio is the default; HTTP is opt-in and listens on port 3004.
See the [Drive README](apps/drive/README.md).

## Claude Desktop

Example Network server configuration:

```json
{
  "mcpServers": {
    "unifi-network": {
      "command": "uvx",
      "args": ["unifi-network-mcp@latest"],
      "env": {
        "UNIFI_HOST": "192.168.1.1",
        "UNIFI_USERNAME": "admin",
        "UNIFI_PASSWORD": "password"
      }
    }
  }
}
```

For another server, change the name and the package, for example `unifi-protect`
and `unifi-protect-mcp@latest`. The [Site Manager](apps/sitemanager/README.md),
[InnerSpace](apps/innerspace/README.md) and [Drive](apps/drive/README.md) pages
show their own settings.

Then restart Claude Desktop and ask for your available UniFi tools or devices.

## Source Checkout

For local development:

```bash
git clone https://github.com/sirkirby/unifi-mcp.git
cd unifi-mcp
make sync
make check
```

`make sync` installs the Python workspace plus the self-contained worker npm dependencies. `make check` runs formatting checks, linting, generated artifact drift checks, Python tests, worker tests, and the worker TypeScript typecheck.

Run the Network server from the checkout:

```bash
uv run --package unifi-network-mcp unifi-network-mcp
```

The other servers run the same way with their own package names, for example
`uv run --package unifi-sitemanager-mcp unifi-sitemanager-mcp`. With the
InnerSpace variables above set:

```bash
uv run --package unifi-innerspace-mcp unifi-innerspace-mcp
```

## Optional Cloud Relay

`npx unifi-mcp-worker connect` sets up the relay and a ready-made home device for you; see
[Connect Your Bot](docs/connect-your-bot.md). This section is for running the relay beside servers you already have.

Use the relay when a cloud-hosted agent needs to reach MCP servers running on your local network without opening inbound ports. The relay does not include the Site Manager server unless you add it to `UNIFI_RELAY_SERVERS` yourself; a relay token for that location would then read the whole cloud account. It does not include the InnerSpace or Drive server by default either.

Deploy the Cloudflare Worker gateway:

```bash
npm install -g unifi-mcp-worker
unifi-mcp-worker install
```

Then run the local relay sidecar:

```bash
pip install unifi-mcp-relay
export UNIFI_RELAY_URL=https://your-worker.workers.dev
export UNIFI_RELAY_TOKEN=your-relay-token
export UNIFI_RELAY_LOCATION_NAME="Home Lab"
unifi-mcp-relay
```

The relay reaches the local servers over HTTP. `UNIFI_RELAY_SERVERS` lists their
URLs and defaults to `http://localhost:3000`, the Network server, and each
server needs `UNIFI_MCP_HTTP_ENABLED=true`, plus `UNIFI_MCP_HTTP_FORCE=true`
when it is not a container's main process; see
[HTTP deployment](apps/network/docs/transports.md#http-deployment-security).

Remote clients send MCP requests to the Worker's `/mcp` endpoint with an agent
token. For ChatGPT and Claude connectors, `unifi-mcp-worker oauth enable` turns
on OAuth sign-in at `/oauth/mcp`, and `unifi-mcp-worker oauth pair` prints the
one-time code a client signs in with; see
[Connecting ChatGPT and Claude](apps/worker/README.md#connecting-chatgpt-and-claude).

See [apps/worker](apps/worker/) and [packages/unifi-mcp-relay](packages/unifi-mcp-relay/) for relay details.

## More Documentation

- [README.md](README.md)
- [CONTRIBUTING.md](CONTRIBUTING.md)
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [docs/cross-product.md](docs/cross-product.md)

## Support

- [Issues](https://github.com/sirkirby/unifi-mcp/issues)
- [Discussions](https://github.com/sirkirby/unifi-mcp/discussions)
