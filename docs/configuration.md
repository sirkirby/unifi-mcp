# Configuration

Settings shared by the UniFi MCP servers. If you use the [home container](connect-your-bot.md) or a [plugin](agent-install.md#native-plugin-marketplaces), its setup asks for what it needs and you can skip this page.

For one server's own settings, see [Network](../apps/network/docs/configuration.md), [Protect](../apps/protect/docs/configuration.md), [Access](../apps/access/docs/configuration.md), [Site Manager](../apps/sitemanager/docs/configuration.md), [InnerSpace](../apps/innerspace/docs/configuration.md) or [Drive](../apps/drive/docs/configuration.md).

## Environment variables

Set these variables in the server's process environment (shell exports, the MCP client's `env` block, or Docker `environment:` / `env_file:`):

| Variable | Required | Description |
|----------|----------|-------------|
| `UNIFI_HOST` | Yes | Controller IP or hostname |
| `UNIFI_USERNAME` | Yes | Local admin/service account username; do not use a Ubiquiti SSO account |
| `UNIFI_PASSWORD` | Yes | Password for the local account |
| `UNIFI_API_KEY` | No | UniFi API key for selected capabilities, including firewall policy ordering and some Protect settings updates |
| `CONFIG_PATH` | No | Absolute path to an operator-controlled custom YAML file; otherwise uses bundled configuration |
| `UNIFI_SETTINGS_FILE` | No | Absolute path (`~` allowed) to a per-user settings file of `UNIFI_*` variables; see below |
| `UNIFI_DEFER_CONTROLLER_INIT` | No | Set `true` to connect with the first tool call instead of at startup, and to run a `_COMMAND` program only then ([when a program runs](credential-providers.md#when-a-program-runs)). By default every server answers the MCP client at once and connects in the background |
| `UNIFI_ONEPASSWORD_TOKEN` | No | Token of the 1Password service account that reads the addresses in `_REF` settings; also as `_FILE` or `_COMMAND` ([1Password](credential-providers.md#1password)) |
| `UNIFI_META_TOOLS_ENABLED` | No | Network eager mode only: set `false` to omit indirect meta-tools; requires `UNIFI_ENABLED_CATEGORIES` or `UNIFI_ENABLED_TOOLS` |

**Startup configuration:** The servers do not automatically load `.env` files or `config/config.yaml` from the working directory. MCP clients may launch servers inside untrusted projects, so project files must not control where credentials are sent or weaken permissions and redaction. If you previously relied on automatic loading, select a trusted env file in your launcher (for example, `uv run --env-file /absolute/path/to/trusted.env --with unifi-network-mcp unifi-network-mcp`) or set an absolute `CONFIG_PATH` for custom YAML. Docker Compose `env_file:` remains supported.

**Per-user settings file:** `UNIFI_SETTINGS_FILE` names a file the server reads at startup, before anything else reads configuration. The Codex plugin's setup writes `~/.config/unifi-mcp/<product>.env` and points its bundled server at it. The file holds `KEY=VALUE` lines (`#` comments, optional matching quotes; no `export`, interpolation or multi-line values). Only `UNIFI_*` keys are accepted, and each behaves exactly as if exported, including `_FILE`, `_COMMAND` and `_REF` providers and policy gates. Variables already in the process environment win. A missing file is not an error. On POSIX the file must be owned by you and not group- or world-writable (keep it `chmod 600`); Windows has no mode check, so keep it in your user profile.

To keep the secret out of the MCP client's environment (and out of every process the client spawns), set `UNIFI_PASSWORD_FILE` to a path whose contents are the password, or `UNIFI_PASSWORD_COMMAND` to an absolute argv whose stdout is the password ([contract](credential-providers.md)). If you use 1Password, set `UNIFI_PASSWORD_REF` to the password's address there and copy nothing ([1Password](credential-providers.md#1password)). The same suffixes work on `UNIFI_API_KEY` and on the per-server variables below. Details are in each server's `docs/configuration.md`.

## UniFi accounts

The Network, Protect and Access servers authenticate to the local UniFi controller APIs with a local admin/service account. Do not use a Ubiquiti SSO cloud account for their setup. For Network MCP today, accounts that require SSO MFA or local 2FA are not supported through configuration; use a dedicated local admin account without MFA for the service account, scoped to the permissions you are comfortable giving the MCP server.

The Site Manager server needs no console account. It uses a Site Manager API key created at [unifi.ui.com](https://unifi.ui.com) under Settings > API Keys, which reads every console the UI account can see. When you create it, keep **Site Manager** ticked and untick **UniFi Applications**. By default the key also gets Network and Protect on all sites, which Ubiquiti describes as retrieving data and managing settings, and it can use them on consoles you own through Ubiquiti's cloud. This server never uses that access, so leave it off: a leaked key then can't use Network or Protect on your consoles.

The Drive server logs in to the NAS, not the gateway, with a local UniFi OS account on the NAS. A UI.com account with MFA cannot log in there.

## Multi-controller setups

Each server supports its own prefixed environment variables that take priority over the shared `UNIFI_*` variables. This lets you point the Network and Protect servers at different controllers (or different credentials) while keeping a single trusted env file explicitly loaded by the launcher.

Credentials follow the host. The shared username, password and API key (rows marked †) are used only when the server has no host of its own, or its host and port name the same console as `UNIFI_HOST` (compared as written apart from letter case: no scheme, slash or space is stripped, and an IP address and a hostname for the same console count as different). A server pointed at another host takes its credentials from its own variables, and logs at startup which shared variable it ignored. Older releases sent the shared credentials to any host, so give a server on another host its own credentials. The other rows always fall back. Details: [credential providers](credential-providers.md#credentials-follow-the-host).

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

**Site Manager has no shared fallback.** Its only credential is `UNIFI_SITEMANAGER_API_KEY`, or its `_FILE` / `_COMMAND` form (set exactly one). It never reads `UNIFI_API_KEY`, any other shared `UNIFI_*` variable, `config.yaml` or `CONFIG_PATH`, and it takes no host, username or password. A console key and a Site Manager key reach different places, so neither is ever sent to the other's destination. See [Site Manager configuration](../apps/sitemanager/docs/configuration.md).

**InnerSpace uses a console login.** It takes a host, username and password like the other console servers, but has no API key setting and never reads `UNIFI_API_KEY`. See [InnerSpace configuration](../apps/innerspace/docs/configuration.md).

**Drive has no shared fallback for its console.** A UNAS is its own console, so the Drive server takes its host, port, username and password from `UNIFI_DRIVE_*` only (the password also as `_FILE` or `_COMMAND`), and pins a certificate only from `UNIFI_DRIVE_SSL_FINGERPRINT`. It has no API key setting. See [Drive configuration](../apps/drive/docs/configuration.md).

**One server, several consoles:** Network, Protect, Access, InnerSpace and Drive can each serve more than one console from one process. Each further console is a settings file, `<name>.env`, in `~/.config/unifi-mcp/<product>.d/`; the plugin setup's `--console-add` writes it and records the console's identity. With more than one console every tool call names its `console`: a read can take a list or `"*"`, and a change names one console and runs only after its own preview. Before every login the server checks that the console still reports the identity recorded for it. See More Than One Console in the [Network](../apps/network/docs/configuration.md#more-than-one-console), [Protect](../apps/protect/docs/configuration.md#more-than-one-console), [Access](../apps/access/docs/configuration.md#more-than-one-console), [InnerSpace](../apps/innerspace/docs/configuration.md#more-than-one-console) and [Drive](../apps/drive/docs/configuration.md#more-than-one-nas) configuration pages.

**Controller operation gate:** The Network, Protect, Access and InnerSpace servers run confirmed writes to their controller one at a time, in the order they arrive (direct calls, `*_change` and `*_disrupt` alike), and cap concurrent reads. The Drive server does the same for its NAS. `UNIFI_WRITE_HOLD_SECONDS` (default 120), `UNIFI_CALL_WAIT_SECONDS` (25) and `UNIFI_READ_CONCURRENCY` (8) tune it, with per-server overrides such as `UNIFI_NETWORK_READ_CONCURRENCY`. A call refused as busy sends nothing to the controller and says so. The guarantee is per server process. See each server's configuration page.

**Tracing:** Set `OTEL_EXPORTER_OTLP_ENDPOINT` to export the MCP SDK's spans over OTLP, one per MCP message, continuing a trace context passed in the request's `_meta`. The Docker images include the exporter; pip and uvx installs need the `otel` extra (for example `unifi-network-mcp[otel]`). Off by default.

## MCP HTTP access

MCP HTTP is unauthenticated by default and intended for trusted local clients. Set `UNIFI_MCP_HTTP_AUTH_TOKEN` to require a static bearer token on every HTTP request ([details](../apps/network/docs/transports.md#http-bearer-token)). HTTP is disabled by default; when enabled, packages bind to loopback. Docker Compose enables it on the container network and publishes ports 3000–3002 on host `127.0.0.1`; the Site Manager service uses port 3003, the Drive service port 3004 and the InnerSpace service port 3005, and each starts only with its own opt-in profile (`sitemanager`, `drive`, `innerspace`). Use an authenticated TLS proxy or Cloud Relay for remote access, and prevent direct access to the backend. See the [transport security model](../SECURITY.md#mcp-transport-trust-boundary) and [HTTP setup and migration](../apps/network/docs/transports.md#http-deployment-security).

| Setting | Default | Purpose |
|---------|---------|---------|
| `UNIFI_MCP_HTTP_ENABLED` | `false` | Opt into HTTP transport |
| `UNIFI_MCP_HOST` | `127.0.0.1` | Bind address; Compose explicitly uses `0.0.0.0` inside containers |
| `UNIFI_MCP_HTTP_FORCE` | `false` | Allow HTTP outside container PID 1 |
| `UNIFI_MCP_STDIO_ENABLED` | `true` | Set `false` to serve HTTP alone from a process that is not PID 1 (an init-managed container or a service manager); needs `UNIFI_MCP_HTTP_ENABLED=true` and `UNIFI_MCP_HTTP_FORCE=true` |
| `UNIFI_MCP_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Complete accepted Host-header list; Compose separately adds required internal hosts. List each host: the MCP SDK has no wildcard beyond a `:*` port suffix, so an entry with any other `*` (`*`, `*.example.com`) stops the server at startup instead of accepting every host |
| `UNIFI_MCP_ENABLE_DNS_REBINDING_PROTECTION` | `true` | Validate Host headers to prevent DNS-rebinding requests |
| `UNIFI_MCP_HTTP_AUTH_TOKEN` | unset | Require `Authorization: Bearer <token>` on every HTTP request; at least 32 printable ASCII characters. `UNIFI_<NETWORK\|PROTECT\|ACCESS\|SITEMANAGER\|INNERSPACE\|DRIVE>_MCP_HTTP_AUTH_TOKEN` overrides it per server, and `_FILE`/`_COMMAND` spellings work. Set but empty refuses startup |
| `UNIFI_MCP_HTTP_AUTH_TRUSTED_NETWORKS` | unset | Comma-separated IP addresses or CIDR networks whose requests skip the bearer token: the pinned address of an authenticating reverse proxy, tunnel or relay in front of the server, never a whole container network. Matched against the TCP peer address (`X-Forwarded-For` is ignored); no effect without a token; an invalid entry, or entries that together trust every address, refuse startup. `UNIFI_<NETWORK\|PROTECT\|ACCESS\|SITEMANAGER\|INNERSPACE\|DRIVE>_MCP_HTTP_AUTH_TRUSTED_NETWORKS` replaces it per server; empty there turns the exemption off for that server ([details](../apps/network/docs/transports.md#trusted-networks)) |

## MCP response size

For tool results that already provide structured output, `adaptive` response mode is the default. It classifies each request by the canonical date-based `protocolVersion` advertised during MCP initialization, not by the client's product name or application version. Requests advertising MCP `2025-06-18` or later receive concise text in `content` and the full result once in `structuredContent`; requests advertising an earlier revision (such as `2024-11-05` or `2025-03-26`), or whose revision metadata is missing or malformed, retain the full compatibility JSON in `content`. Set `UNIFI_MCP_CONTENT_MODE=compat` to force that duplicated compatibility form, or `UNIFI_MCP_CONTENT_MODE=compact` to force concise text plus the full structured result even outside a negotiated request. Use `compat` for any client that consumes the full result only from `content`, regardless of its advertised revision.

The lazy-loading meta-tools remain content-only; they are not the pre-`2025-06-18` protocol category described above. For structured inner results, `*_read`, `*_change` and `*_disrupt` expose one normalized JSON payload in `content` rather than a nested transport pair; content-only results remain unchanged. Response modes do not convert these meta-tools to `structuredContent`.

`UNIFI_NETWORK_MCP_CONTENT_MODE`, `UNIFI_PROTECT_MCP_CONTENT_MODE`, `UNIFI_ACCESS_MCP_CONTENT_MODE`, `UNIFI_SITEMANAGER_MCP_CONTENT_MODE`, `UNIFI_INNERSPACE_MCP_CONTENT_MODE`, and `UNIFI_DRIVE_MCP_CONTENT_MODE` override the global setting for their respective servers. Independently of transport compaction, Network's `unifi_get_dashboard` defaults to `summary=true`, while `unifi_list_rogue_aps` defaults to a summarized page of at most 100 records; pass `summary=false` when the full selected data is required.

### Pictures

A camera snapshot or event thumbnail arrives as an MCP image block, so a model can see it, in every response mode and through every meta-tool. The record it belongs to keeps its other fields and names its block in `attached_image`, counting from 1, so an answer with several pictures says which is which. A program that read `image_base64` from the result reads the block's `data` instead. The REST and GraphQL API still returns `image_base64`.

## Secret redaction

Tool and API responses redact known controller secret fields by default — Wi-Fi passphrases, VPN private/preshared keys, whole VPN config blobs (imported WireGuard/OpenVPN `.conf`/`.ovpn` files), API tokens, SNMP community strings, SNMPv3 passwords, device-SSH credentials and the management key, and Access credential token/PIN values come back as `***REDACTED***`. This keeps secrets out of agent context and logs.

When a trusted local administration workflow genuinely needs raw values, disable redaction for that process with `UNIFI_REDACT_SENSITIVE_FIELDS=false` or a server-specific override such as `UNIFI_NETWORK_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_PROTECT_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_ACCESS_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_SITEMANAGER_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_INNERSPACE_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_DRIVE_REDACT_SENSITIVE_FIELDS=false`, or `UNIFI_API_REDACT_SENSITIVE_FIELDS=false`. To keep an existing secret during an update, simply omit the field — do **not** pass the `***REDACTED***` marker back; doing so is rejected so the placeholder can never be written as a real secret. See [`PRIVACY.md`](../PRIVACY.md) for the full list of redacted fields.
