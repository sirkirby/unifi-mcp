# UniFi MCP Relay

The relay connects locally hosted MCP servers to the [Cloudflare Worker gateway](https://github.com/sirkirby/unifi-mcp/tree/main/apps/worker) without opening local ports. [ChatGPT and Claude connectors](https://github.com/sirkirby/unifi-mcp/tree/main/apps/worker#connecting-chatgpt-and-claude) use the Worker’s optional OAuth endpoint at `/oauth/mcp`. Clients that supply an agent token use `/mcp`. OAuth is between the client and the Worker: the relay itself always connects with its relay token, and nothing about it changes when OAuth is turned on.

## How It Works

```
Cloud Agent (Claude, n8n, ...)
    |
    v  MCP over HTTPS
    |
Cloudflare Worker (relay gateway)
    |
    v  WebSocket (persistent, authenticated)
    |
unifi-mcp-relay (this sidecar, runs on your LAN)
    |
    v  MCP over HTTP (Streamable HTTP transport)
    |
Local MCP Servers (network, protect, access, and any others you list)
```

The relay sidecar:

1. **Discovers** tools and MCP resources from your local MCP servers via the MCP protocol
2. **Connects** to the Cloudflare Worker via WebSocket with token authentication
3. **Registers** your location name, its tool catalog (including annotations and each tool's declared `permission_action` and `risk`), and each local server with the consoles and resources it serves. `*_get_support_bundle` tools stay direct-to-server and are not registered, and a lazy server's `*_load_tools` is not listed: the relay calls it itself to load tools on demand
4. **Forwards** tool calls and resource reads from cloud agents to the correct local server, or to the one server the worker names. For the older `*_batch` tools, `*_batch_status` and `*_batch_cancel` are refused unless every job ID is one this relay started through that server's `*_batch`
5. **Refreshes** the catalog periodically with change detection

## Quick Start

### Environment Variables

```bash
# Required
UNIFI_RELAY_URL=https://your-worker.workers.dev     # Cloudflare Worker URL
UNIFI_RELAY_TOKEN=your-relay-token                   # Generated via worker admin API
UNIFI_RELAY_LOCATION_NAME=Home Lab                   # Friendly name for this location

# Optional
UNIFI_RELAY_SERVERS=http://localhost:3000,http://localhost:3001  # MCP server URLs (default: http://localhost:3000)
UNIFI_RELAY_SERVER_TOKENS='{"http://localhost:3000":"token"}'  # Bearer token for each server that sets UNIFI_MCP_HTTP_AUTH_TOKEN; stays on this machine
UNIFI_RELAY_REFRESH_INTERVAL=300                     # Catalog refresh interval in seconds (default: 300)
UNIFI_RELAY_RECONNECT_MAX_DELAY=60                   # Max reconnect backoff in seconds (default: 60)
UNIFI_RELAY_STATUS_FILE=/run/relay.json              # Record the connection's state here for a supervisor (default: unset)
```

The status file holds `{"state": "connected", "pid": 42}`. The state is `connecting`, `connected`, `offline` (the worker cannot be reached; the relay keeps trying) or `refused` (the worker does not accept this location's token). Check that the pid is the relay running now: a relay that was killed leaves its last state behind.

### Run with pip

```bash
pip install unifi-mcp-relay
unifi-mcp-relay
```

### Run with Docker

```bash
docker run --rm \
  -e UNIFI_RELAY_URL=https://your-worker.workers.dev \
  -e UNIFI_RELAY_TOKEN=your-token \
  -e UNIFI_RELAY_LOCATION_NAME="Home Lab" \
  -e UNIFI_RELAY_SERVERS=http://host.docker.internal:3000 \
  ghcr.io/sirkirby/unifi-mcp-relay:latest
```

### Run with Docker Compose

The relay is included in the project's `docker/docker-compose.yml` behind a profile. It reads the repository's `.env` file and reaches the Network, Protect and Access services by name:

```bash
docker compose -f docker/docker-compose.yml --profile relay up
```

## Prerequisites

Before running the relay, you need:

1. **Deploy the Cloudflare Worker** using the CLI:
   ```bash
   npm install -g unifi-mcp-worker
   unifi-mcp-worker install
   ```
   This deploys the relay gateway and generates your authentication tokens.

2. **Local MCP servers** running with HTTP transport enabled (`UNIFI_MCP_HTTP_ENABLED=true`, plus `UNIFI_MCP_HTTP_FORCE=true` when the server is not a container's main process; see [HTTP deployment](https://github.com/sirkirby/unifi-mcp/blob/main/apps/network/docs/transports.md#http-deployment-security)). When a server sets `UNIFI_MCP_HTTP_AUTH_TOKEN`, give the relay the same token in `UNIFI_RELAY_SERVER_TOKENS`, a JSON object of server URL to token. Every URL must also be in `UNIFI_RELAY_SERVERS`, and a server that has a token may not redirect. With Docker Compose, set it in the shell that runs `docker compose`, not in the shared `.env`, which every container reads. Keep the backend on loopback or a trusted container network. Docker Compose publishes backend ports on host loopback while the relay uses service names on the container network. Only the authenticated Worker gateway should be reachable by remote clients; see the [transport security model](https://github.com/sirkirby/unifi-mcp/blob/main/SECURITY.md#mcp-transport-trust-boundary).

## Multi-Location Support

The relay + worker architecture supports multiple locations. Each location runs its own relay sidecar with a unique token and location name. The worker routes every call to a console, by the [console targeting rules](https://github.com/sirkirby/unifi-mcp/blob/main/apps/worker/README.md#console-targeting): with one console in view nothing changes; with more, every call names its console, reads fan out only on request, and a change runs on exactly one console. Tool discovery is deduplicated across locations in the worker's tool index.

### Consoles

At registration and on every catalog refresh the relay reads each local
server's tool index and registers, per server, the consoles it publishes: name,
recorded identity token and default site, never a host, port or credential.

- A server that publishes no consoles is a single console; the worker names it
  after the location. Name it with that server's setup
  (`set-env.sh --target <target> UNIFI_<PRODUCT>_CONSOLE_NAME=<name>`, which
  records its identity) before another console joins the same agent token:
  with more than one console in view, the worker refuses a console without a
  recorded identity. Where another product at the location already names the
  same physical console, use the same name to join them into one console.
- A multi-console server's published names must match the `console` its tools
  take. If they do not, the relay registers the server with an error instead
  of guessing, and the worker refuses calls to it with that error.
- A server whose tools take `console` but whose index lists no consoles (one
  older than console publishing) is registered with `legacy_console: true`.
  The worker passes its calls through unchanged while it is the only console
  in view, and asks for it to be upgraded otherwise.
- Each tool carries the `permission_action` and `risk` its server declares, so
  the worker can tell a read from a change. A tool that declares neither is
  refused once more than one console is in view.

Two local servers with the same name are registered as `<name>`, `<name>#2`,
and so on, and the worker names the one that must run each call.

### Wire protocol

Protocol version 1. The relay announces the capabilities `fan_out_v1`,
`console_targeting_v1` and `resources_v1`.

- `console_targeting_v1`: `register` and `catalog_update` add `servers`
  (`[{"server", "consoles": [{"console", "identity", "default_site"}] | null,
  "error"?, "legacy_console"?}]`) and per-tool `permission_action` and `risk`;
  `tool_call` may carry `server`. A worker without the capability ignores the
  new fields, and a relay without it is routed as one unnamed console per
  location.
- `resources_v1`: each `servers` entry adds `resources`, the MCP resources that
  server serves by their own URI (`uri`, `name`, `template`, and `title`,
  `description`, `mimeType` when set). The worker sends `resource_read`
  (`call_id`, `uri`, `server`, `timeout_ms`) to one server, and the relay
  answers `resource_result` with the server's `resources/read` result or an
  `error`. Fixed resources and templates are listed separately, so a server
  that fails one list keeps the other. The worker serves resources from 1.10.0
  ([MCP Resources](https://github.com/sirkirby/unifi-mcp/blob/main/apps/worker/README.md#mcp-resources)).

Requires `unifi-mcp-shared` 0.6.56 or later on the local servers, which
publish their consoles and classification in the tool index. A server with
more than one console serves its resources from `unifi-mcp-shared` 0.6.59.

## Incident evidence

The cloud worker provides `unifi_location_timeline` when a relay is connected;
the relay does not register or handle it. The relay forwards the product
evidence tools, `unifi_get_incident_evidence` and
`protect_get_incident_evidence`, like any other read-only tool, and the worker
validates and combines what each location returns. Local product servers
serve the evidence tools directly. See the
[contract and combine rules](https://github.com/sirkirby/unifi-mcp/blob/main/docs/incident-evidence.md#relay-and-worker-consumers).

## Architecture

The relay is a standalone Python package with no dependency on the MCP server packages; it uses `unifi-mcp-shared` and `unifi-core` for the meta-tool and console targeting rules. It communicates with local servers purely via the MCP HTTP transport protocol.

| Module | Purpose |
|--------|---------|
| `config.py` | Environment variable loading and validation |
| `protocol.py` | WebSocket message types (register, tool_call, heartbeat, etc.) |
| `discovery.py` | MCP protocol tool discovery from local servers |
| `forwarder.py` | Tool call and resource read routing to the correct local server |
| `policy.py` | Tools the relay keeps out of the catalog or refuses to wrap (support bundles, `*_load_tools`, nested meta-tools) |
| `client.py` | WebSocket client with reconnection and auth |
| `main.py` | Orchestrator wiring discovery, forwarding, and the client |

## Development

```bash
# Run tests
make relay-test

# Run the relay locally
python -m unifi_mcp_relay
```
