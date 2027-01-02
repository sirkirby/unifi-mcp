# Privacy Policy

**Last updated:** 2026-12-26

## Summary

UniFi MCP does not collect, store, or transmit your personal data to us. The Network, Protect and Access servers talk only to your local UniFi controller. The Site Manager server is the exception: it sends its requests, and its API key, to Ubiquiti's cloud API at `https://api.ui.com` (see [Site Manager cloud requests](#site-manager-cloud-requests)). The InnerSpace server also talks only to your console, with a console login (see [InnerSpace floor plan data](#innerspace-floor-plan-data)), and the Drive server only to the UniFi NAS you name (see [UniFi Drive storage data](#unifi-drive-storage-data)). We have no servers, no analytics, no telemetry, and no tracking.

## How UniFi MCP Works

UniFi MCP is a set of [Model Context Protocol](https://modelcontextprotocol.io/) servers that run **locally on your machine**. The Network, Protect, Access, InnerSpace and Drive servers connect directly to your UniFi controller or NAS on your local network; the Site Manager server connects to Ubiquiti's cloud instead. Your AI agent (Claude Code, Claude Cowork, or other MCP clients) communicates with the MCP server over a local stdio or HTTP connection.

```
Your AI Agent <--local--> MCP Server (on your machine) <--your network--> UniFi Controller
```

## What We Don't Collect

- **No telemetry.** We do not collect usage data, error reports, or analytics of any kind.
- **No network traffic.** We do not monitor, log, or transmit your network traffic or device data.
- **No credentials collected by the maintainers.** See [Home](#home-and-its-control-page), [the API](#self-hosted-api-server-optional) and [Site Manager](#site-manager-cloud-requests) for where your credentials go.
- **No personal data.** We do not collect names, email addresses, IP addresses, or any identifying information.
- **No cookies or tracking.** The MCP servers have no web interface, no cookies and no tracking pixels. The optional [self-hosted API server](#self-hosted-api-server-optional) has an administration UI for its operator.

## Data Flow

### Local Mode (default)

The local controller connection for Network, Protect and Access works as follows.

1. Your AI agent sends a tool call to the MCP server (running locally)
2. The MCP server queries your UniFi controller over your local network (HTTPS)
3. The controller responds with the requested data
4. The MCP server formats and returns the result to your AI agent

**Your agent receives the results.** If it uses a cloud model, it can send those results to the model provider. Check its privacy and retention settings.

### Site Manager cloud requests

The Site Manager server is not local-first. Even when your MCP client runs it on your machine over local stdio, every tool call becomes a request to Ubiquiti's cloud:

```
Your AI Agent <--local--> Site Manager server (on your machine) <--internet--> Ubiquiti api.ui.com
```

1. Your AI agent sends a tool call to the Site Manager server
2. The server sends a request with your Site Manager API key to `https://api.ui.com`. That destination is fixed in the code and cannot be configured
3. Ubiquiti returns data about your UI account: hosts, sites, devices, WAN metrics and SD-WAN configurations, which the server passes back to your AI agent

**In Site Manager mode:**
- Ubiquiti sees the API key and each request, under Ubiquiti's own privacy terms
- The key is account-wide: it reads every console on the UI account, not one console
- The key is never taken from, or shared with, the console credentials the other servers use, and Site Manager requests never carry console credentials
- The server is read-only and stores nothing; the account holder's name, email and role are never returned to the agent
- The Cloud Relay does not include this server by default. If you add it to the relay, a relay token for that location can read the whole account

### InnerSpace floor plan data

The InnerSpace server is local-first: it logs in to the console you name with a username and password and reads InnerSpace, and on a confirmed write changes it, through that session. It sends nothing to Ubiquiti's cloud and has no API key path.

- The data it returns describes a building: floor plans, wall positions, device placements, MAC addresses and serial numbers. Response redaction hides secret-looking fields by name; it does not mask MAC addresses, serial numbers or plan geometry, so review results before you share them.
- A floor plan image is returned to your AI agent only by the MCP server, on request, and never by `unifi-api-server`.
- The server stores nothing. The Cloud Relay does not include it by default; if you add it, a relay token for that location can read the project.

### UniFi Drive storage data

The Drive server is local-first: it logs in to the UniFi NAS you name with a local account and reads and changes UniFi Drive through that session. It sends nothing to Ubiquiti's cloud and has no API key path.

- It reads storage metadata, never file contents: pools, disks with model and serial number, shared drive names and usage, file service settings, NFS client addresses, and the NAS's name, model and MAC address. Response redaction hides secret-looking fields by name; it does not mask serial numbers, MAC addresses, client addresses or drive names, so review results before you share them.
- The server stores nothing. The Cloud Relay does not include it by default; if you add it, a relay token for that location can read the NAS's storage layout and use its write tools.

### Self-hosted API server (optional)

`unifi-api-server` is an independent HTTP service you run for your own applications. Unlike the MCP servers, it keeps state in an operator-controlled SQLite database:

- Controller registrations and their credentials, stored as encrypted controller credentials (application-layer AES-256-GCM). The SQLite file itself is not encrypted.
- API-key hashes and scopes, sessions, audit records and application settings.
- If an administrator adds one, the Site Manager cloud connection, whose key is stored encrypted and never returned. The API sends that key to `https://api.ui.com` for Site Manager reads, and any API key with the `read` scope can read the whole account through it.

Responses redact known secret fields by default. You choose its bind address, state volume, encryption-key handling and audit retention; see the [API server README](apps/api/README.md).

### Home and its control page

The Home container publishes its control page on port 8443 by default. Keep it on a trusted network. The private Docker volume holds console logins, API keys, the relay token and page settings. Protect backups like the volume itself. Turning off an app keeps its login. Removing a console deletes its saved credentials from Home but leaves existing backups intact.

Away from home is off by default. Enabling it gives registered devices full control of Home through your Cloudflare Worker. Home stores the public part of each passkey and checks it locally. The browser keeps the session in session storage. Signing out ends the session. The page requires sign-in again after 30 minutes of inactivity or 12 hours total. Home can resume the same remote session after a brief relay interruption without extending those limits. If the connection is down for two minutes or more, you need your passkey again.

The Worker forwards management requests and responses while the page is connected. It processes what you enter there, including console credentials, in transit. It does not store controller credentials. Anyone who controls the Worker deployment can change how it handles this traffic. You can remove a registered device or disable remote access under Sign-in. Bot credentials cannot open the page.

For pairing codes and grants issued through Home, the Worker records a hash of the issuing relay token to bind access to that home.

See [Home setup and device management](apps/home/README.md).

### Relay Mode (optional)

If you choose to enable the [cloud relay](packages/unifi-mcp-relay/), your tool calls are proxied through a Cloudflare Worker:

1. Your local relay sidecar connects **outbound** to the Cloudflare Worker via WebSocket
2. Tool calls from remote agents are forwarded through the Worker to your local sidecar
3. The sidecar forwards the request to the selected MCP server and returns its result

**In relay mode:**
- The Cloudflare Worker processes tool calls in transit but does not store them
- Communication is encrypted (WSS/TLS)
- Access is scoped by an agent token or an OAuth grant you control
- The relay needs no router port forwarding. The Home setup page is a separate local listener.
- Rotate or delete a token to stop access through that token. OAuth connections have separate grants.

#### Optional OAuth connections

When you [enable OAuth](apps/worker/README.md#connecting-chatgpt-and-claude),
your Cloudflare account stores the following data:

- The Worker’s Durable Object stores a hash of each single-use pairing code,
  its label and permissions. Codes expire after 10 minutes. The Worker also
  stores short-lived browser consent records and hashes client IP addresses
  for rate limiting.
- A grant records the client ID, optional label, allowed locations, write
  permission, state, and creation, last-use and end times. The Worker tracks
  refresh token hashes to detect reuse, for as long as the grant exists. A
  grant lasts while its client uses it and ends after 30 days without use, or
  when you revoke it. The Worker keeps ended, expired and revoked grant records
  for 90 days.
- The OAuth provider uses Workers KV for client registrations, consent and
  grant data, and hashed token identifiers. Access tokens last one hour.
  The local CLI saves the public origin, enablement state and namespace ID
  alongside your existing deployment credentials. It does not save pairing codes.

Run `unifi-mcp-worker oauth grants` to find a grant key, then
`unifi-mcp-worker oauth revoke <key>` to stop that connection on the next
request. `unifi-mcp-worker oauth disable` revokes all grants and voids open
pairings. It retains the namespace. `unifi-mcp-worker destroy` removes the
Worker and its namespace.

### Trace Export (optional)

If you set an OTLP endpoint (`OTEL_EXPORTER_OTLP_ENDPOINT`), the MCP servers send trace spans to the collector you configured. Without an endpoint, no spans leave the server process. Retention follows your collector's settings.

- A span records the MCP method, the tool name, the JSON-RPC request ID and the timing, not tool arguments or results.
- A call through the meta tools (`unifi_read`, `unifi_change`, `unifi_disrupt` and their Protect and Access counterparts), which the `lazy` and `meta_only` registration modes rely on, carries the meta tool's name, not the name of the tool it runs.
- A failed request records its error message in the span status. For `resources/read`, the SDK's message contains the requested resource URI, so a failed Protect camera snapshot read records the camera ID (`Error creating resource from template protect://cameras/<camera_id>/snapshot`).
- Tools return their errors as results. If an exception escapes a request handler anyway, the SDK also records its type, message and stack trace on the span.

## Third-Party Services

| Service | When Used | What It Sees |
|---------|-----------|-------------|
| **Your UniFi Controller** | Network, Protect, Access, InnerSpace and Drive servers | Tool requests (queries, mutations) over your local network; for InnerSpace, the console login, read requests and confirmed layout writes; for Drive, the NAS login and its requests |
| **Ubiquiti Site Manager API (`api.ui.com`)** | If you use the Site Manager server or the API’s Site Manager connection | Your Site Manager API key and every read request it makes, over HTTPS |
| **Cloudflare Workers** | Only if you enable relay mode | Tool calls and optional remote page requests in transit, plus relay access records, including [OAuth data](#optional-oauth-connections) when enabled |
| **Your OTLP collector** | Only if you set an OTLP endpoint | Trace spans: MCP method, tool name, request ID, timing, error messages of failed requests |
| **PyPI** | Only during installation | Standard package download (pip/uv install) |
| **GitHub** | Only during plugin installation | Plugin source code download |

We do not integrate with any analytics, advertising, or data broker services.

## Your Controller Credentials

- Standalone MCP credentials are stored in your local environment variables, an env file your launcher loads, the plugin's Claude Code options, or a per-user settings file such as `~/.config/unifi-mcp/<product>.env` and its `<product>.d/` console files
- They are read at startup and used to authenticate with your controller
- The MCP servers never log them, send them anywhere but the console they belong to, or store them in a database. The optional API server stores the credentials of the controllers you register, encrypted, in its own database
- API keys (if used) follow the same local-only pattern
- The Site Manager MCP server and the optional API account connection send their separate Site Manager key to Ubiquiti’s `api.ui.com`. The API keeps its copy encrypted in its database. Remote Home setup passes console credentials through your Worker as described above.

MCP and API responses redact known controller secret fields by default, including Wi-Fi passphrases, VPN private or preshared keys, whole VPN configuration blobs (imported WireGuard/OpenVPN config files, which embed private keys and certificates), API tokens, device-SSH credentials and the site management key (the stored SSH password hash, management key and API token are reported only as present or absent), Protect stream URLs/aliases, and credential token/PIN values. Redaction is controlled by policy, not per request: keep `UNIFI_REDACT_SENSITIVE_FIELDS=true` for normal AI-agent use, and set the global flag or a server-specific override such as `UNIFI_NETWORK_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_PROTECT_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_ACCESS_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_SITEMANAGER_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_INNERSPACE_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_DRIVE_REDACT_SENSITIVE_FIELDS=false`, or `UNIFI_API_REDACT_SENSITIVE_FIELDS=false` only for trusted local administration workflows that require raw secret values.

Redaction targets secret/credential material, not hardware inventory. Some read-only tools — for example switch port statistics (`unifi_get_port_stats`) — return physical device identifiers such as SFP/transceiver module serial numbers by default, because they are needed for legitimate inventory and audit workflows. These identifiers are not treated as secrets and are not redacted.

## Data Retention

The MCP servers store **nothing** on disk. They have no database and write no log files: logs go to standard error, and your MCP client or service manager decides what is kept. Login sessions, preview tokens and firewall snapshots stay in process memory, and when the MCP server process stops, none of it persists. All data lives on your UniFi controller, or for Site Manager on your UI account at Ubiquiti. Home keeps its settings in [a Docker volume](#home-and-its-control-page). The optional API server and Cloud Relay keep the state described in [Self-hosted API server](#self-hosted-api-server-optional) and [Relay Mode](#relay-mode-optional).

## Children's Privacy

UniFi MCP is infrastructure management software intended for network administrators. It is not directed at children under 13 and does not knowingly collect information from children.

## Changes to This Policy

If we change this privacy policy, we will update the "Last updated" date at the top and commit the change to the repository. Since UniFi MCP has no data collection, changes would only reflect new features (like the relay) or clarifications.

## Contact

For privacy questions, reach the maintainer via the [GitHub repository](https://github.com/sirkirby/unifi-mcp) or the email listed on the [maintainer's profile](https://github.com/sirkirby).
