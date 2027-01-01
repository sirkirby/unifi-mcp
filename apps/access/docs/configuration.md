# Configuration

The UniFi Access MCP server merges settings from three sources (highest priority first):

1. **Process environment variables** supplied by the launcher
2. **YAML config file** (`src/unifi_access_mcp/config/config.yaml`)
3. **Hardcoded defaults**

## Essential Variables

The Access server supports server-specific environment variables with the `UNIFI_ACCESS_` prefix. These take priority over the shared `UNIFI_*` variables, which serve as a fallback. For single-controller setups, the shared variables are all you need.

| Server-specific variable | Shared fallback | Required | Default | Description |
|--------------------------|-----------------|----------|---------|-------------|
| `UNIFI_ACCESS_HOST` | `UNIFI_HOST` | Yes | -- | Controller IP or hostname |
| `UNIFI_ACCESS_USERNAME` | `UNIFI_USERNAME` † | Yes* | -- | Local admin username (*required for proxy path) |
| `UNIFI_ACCESS_PASSWORD` | `UNIFI_PASSWORD` † | Yes* | -- | Admin password (*required for proxy path) |
| `UNIFI_ACCESS_PORT` | `UNIFI_PORT` | No | `443` | Controller HTTPS port (UniFi OS Console) |
| `UNIFI_ACCESS_VERIFY_SSL` | `UNIFI_VERIFY_SSL` | No | `false` | TLS certificate verification; see [Checking the controller's identity](../../../docs/tls-verification.md) |
| `UNIFI_ACCESS_SSL_FINGERPRINT` | `UNIFI_SSL_FINGERPRINT` | No | none | SHA-256 fingerprint pinning the controller certificate; overrides verify_ssl |
| `UNIFI_ACCESS_API_SSL_FINGERPRINT` | none | No | none | The same for the API key port, which can present a different certificate |
| `UNIFI_ACCESS_API_KEY` | `UNIFI_API_KEY` † | No | `""` | Official UniFi API key (for API-key auth path) |

**Resolution order:** `UNIFI_ACCESS_*` > `UNIFI_*` > YAML config > hardcoded default.

† **Credentials follow the host.** The shared `UNIFI_USERNAME`, `UNIFI_PASSWORD` and `UNIFI_API_KEY` (and their `_FILE`, `_COMMAND` and `_REF` spellings) are used only when `UNIFI_ACCESS_HOST` is unset or names the same console as `UNIFI_HOST`: the same host as written apart from letter case, on the same port (`UNIFI_ACCESS_PORT`, else `UNIFI_PORT`, else 443). No scheme, slash or space is stripped, and an IP address and a hostname for the same console count as different, so write both hosts the same way. When `UNIFI_ACCESS_HOST` names another console, set `UNIFI_ACCESS_USERNAME` and `UNIFI_ACCESS_PASSWORD` (and `UNIFI_ACCESS_API_KEY` if you use one): the server ignores the shared ones, says so at startup with a line such as `UNIFI_PASSWORD is set but not used: the host comes from UNIFI_ACCESS_HOST, which differs from UNIFI_HOST; set UNIFI_ACCESS_PASSWORD (or its _FILE/_COMMAND form).`, and its first login fails until they are set. Newer server releases do this; older releases sent the shared credentials to the other host instead, so the same setting is right for both. The other rows always fall back. See [credential providers](../../../docs/credential-providers.md#credentials-follow-the-host).

### Keeping the password out of the client environment

`UNIFI_ACCESS_PASSWORD` and `UNIFI_ACCESS_API_KEY` (and their `UNIFI_*` fallbacks, where those apply) each accept two indirect spellings, so the secret only ever exists inside the server process:

| Variable | Value |
|----------|-------|
| `UNIFI_ACCESS_PASSWORD_FILE` | Path to a file whose contents are the password (Docker and systemd secrets convention). Trailing newlines dropped. |
| `UNIFI_ACCESS_PASSWORD_COMMAND` | An absolute argv whose stdout is the password, for example `/usr/bin/pass show unifi/admin`. Run without a shell, in a neutral working directory, with stdin closed and stderr discarded. |
| `UNIFI_ACCESS_PASSWORD_REF` | The password's address in 1Password, for example `op://UniFi/Console/password`. Needs a service account's token in `UNIFI_ONEPASSWORD_TOKEN` and, outside the Docker image, the `onepassword` extra. See [1Password](../../../docs/credential-providers.md#1password). |

`UNIFI_ACCESS_API_KEY` takes the same three endings. Set exactly one spelling per level; every failure at startup refuses it with exit code 6, naming the variable and logging nothing the file or helper produced.

The indirections are honoured only for variables present in the environment the server was started with. [docs/credential-providers.md](../../../docs/credential-providers.md) is the contract: the supported platforms, the executable-resolution rule, the timeout and the process lifecycle.

The server does not discover or load `.env` files, including in its working directory or beside the installed package. Supply settings through exported variables, the MCP client's `env` block, or Docker `environment:` / `env_file:`. Use absolute paths for credential files. The launcher and any configuration files it explicitly loads must be controlled by the operator.

If you previously relied on automatic `.env` loading, configure your launcher to load a trusted file explicitly. For example:

```bash
uv run --env-file /absolute/path/to/trusted.env --with unifi-access-mcp unifi-access-mcp
```

Only select files you trust; explicitly loading a project's malicious env file in the launcher puts those values in the trusted process environment. Docker Compose deployments that already use `env_file:` continue to work.

## Dual-Path Authentication

The Access server has two independent auth paths. At least one must be configured.

### Path 1: API Key (port 12445)

Uses the `py-unifi-access` library to connect to the dedicated Access API port. Visitor passes and the real-time event websocket need it. Door, device and system reads and door lock/unlock use it when it is configured and fall back to the proxy session otherwise.

| Variable | Default | Description |
|----------|---------|-------------|
| `UNIFI_ACCESS_API_KEY` | `""` | API key obtained from the UniFi OS Console |
| `UNIFI_ACCESS_API_PORT` | `12445` | Dedicated Access API port (used by `py-unifi-access`) |

### Path 2: Local Proxy Session (port 443)

Logs in via `/api/auth/login` on the UniFi OS Console and proxies requests through `/proxy/access/api/v2/...` with cookie + CSRF token. Required for most mutating operations.

| Variable | Required | Description |
|----------|----------|-------------|
| `UNIFI_ACCESS_USERNAME` | Yes | Local admin username |
| `UNIFI_ACCESS_PASSWORD` | Yes | Admin password |
| `UNIFI_ACCESS_PORT` | No (443) | UniFi OS Console HTTPS port |

When both paths are available, each tool selects the appropriate one. Visitor list/get/create/delete operations require the Access Developer API token on port 12445; credential management, policies, and other proxy-backed capabilities require the local session. See the `auth` metadata on each tool for its exact requirement.

## More Than One Console

One server can reach several consoles. The console configured above stays as it is and gets a name; each further console is one file, `<name>.env`, in `~/.config/unifi-mcp/access.d/` (or the absolute path in `UNIFI_ACCESS_CONSOLES_DIR`).

| Variable | Description |
|----------|-------------|
| `UNIFI_ACCESS_CONSOLE_NAME` | Name of the console configured above, required once a console file exists |
| `UNIFI_ACCESS_CONSOLE_IDENTITY` | Identity recorded for that console |

A console file holds only `UNIFI_HOST`, `UNIFI_PORT`, `UNIFI_USERNAME`, `UNIFI_PASSWORD` and `UNIFI_API_KEY` (or their `_FILE`, `_COMMAND` or `_REF` provider), `UNIFI_SITE`, `UNIFI_VERIFY_SSL`, `UNIFI_SSL_FINGERPRINT`, `UNIFI_API_SSL_FINGERPRINT` (the pin for that console's API key port) and `UNIFI_CONSOLE_IDENTITY`. The API key port, policy, permission and event settings apply to every console and stay in the server's own settings, so a file that sets anything else stops the server. The directory must be owned by you and not writable by others.

Read a console's identity with `python -m unifi_core.targeting.read_identity --host <host>` (it sends no credentials). Before every connection, reconnection and proxy re-login the server checks that the console still reports the identity recorded for it, and sends no credentials if it does not.

With more than one console, every tool call names its `console`. A read also takes a list of consoles or `"*"` for every console, and labels each result with its console; a change names exactly one console and runs only with the preview token from its own preview. Each console has its own connection, operation gate and event listener, and `access_recent_events` reads the buffer of the console it names. `access_get_support_bundle` takes `console` the same way. Each resource URI names its console after the scheme (`access://consoles/<console>/events/stream`); a resource is read from one console, so `"*"` and lists are refused.

Logs name a console by its handle, never by its address; the server also rewrites the address out of the Access SDK's own log lines (such as its certificate warning), with one console or several.

## Server Settings

| Variable | Default | Description |
|----------|---------|-------------|
| `UNIFI_MCP_LOG_LEVEL` | `INFO` | Logging level |
| `UNIFI_AUTO_CONFIRM` | unset | Deprecated. `true` acts as `UNIFI_TOOL_PERMISSION_MODE=bypass` when no permission mode is set, and logs a warning at startup; use the permission mode instead |
| `UNIFI_TOOL_REGISTRATION_MODE` | `lazy` | Tool loading: `lazy`, `eager`, or `meta_only` |
| `UNIFI_ENABLED_CATEGORIES` | -- | Comma-separated tool categories to load (eager mode only) |
| `UNIFI_ENABLED_TOOLS` | -- | Comma-separated tool names to register (eager mode only) |
| `CONFIG_PATH` | -- | Path to a custom config YAML file |
| `UNIFI_DEFER_CONTROLLER_INIT` | `false` | By default the server connects in the background as soon as it starts. Set `true` to connect with the first tool call instead, and to run a `_COMMAND` program only then ([details](../../../docs/credential-providers.md#when-a-program-runs)). |
| `UNIFI_SETTINGS_FILE` | -- | Absolute path to a per-user file of `UNIFI_*` settings, read at startup; the process environment wins ([details](../../../README.md#configuration)) |
| `UNIFI_ACCESS_REDACT_SENSITIVE_FIELDS` / `UNIFI_REDACT_SENSITIVE_FIELDS` | `true` | Redact credential `token` and `pin_code` values and other secret-bearing fields in responses; set `false` only for a trusted local process ([details](../README.md#secret-redaction)) |

## MCP Response Content

`UNIFI_ACCESS_MCP_CONTENT_MODE` overrides the global `UNIFI_MCP_CONTENT_MODE`; if neither is set, the YAML value and then the `adaptive` default apply.

The `adaptive` and `compact` modes affect response compaction only for tool results that already provide structured output. The lazy-loading meta-tools (`*_tool_index`, `*_read`, `*_change`, `*_disrupt`, and lazy-only `*_load_tools`) remain content-only and are independent of protocol-version response compatibility. For structured inner results, `*_read`, `*_change` and `*_disrupt` expose one normalized JSON payload in `content` rather than a nested transport pair; content-only results remain unchanged. Response modes do not convert these meta-tools to `structuredContent`.

| Mode | Behavior |
|------|----------|
| `adaptive` (default) | Classifies the request by the canonical date-based `protocolVersion` advertised during MCP initialization, not by client product or application version. For structured tool results, MCP `2025-06-18` or later receives concise `content` plus the full result once in `structuredContent`; earlier, missing, or malformed revisions retain full compatibility JSON in `content`. |
| `compat` | Forces full compatibility JSON in `content` as well as the structured result. Use this for clients that consume the full result only from `content`, regardless of advertised revision. |
| `compact` | For structured tool results, forces concise `content` plus the full `structuredContent` result even when no capable protocol revision was negotiated. |

When Network runs alongside Access, its high-volume source defaults remain independently bounded: `unifi_get_dashboard` uses `summary=true`, and `unifi_list_rogue_aps` returns a summarized page of at most 100 records; `summary=false` restores full data within the selected response.

## Access-Specific Settings

| Variable | Default | Description |
|----------|---------|-------------|
| `UNIFI_ACCESS_API_PORT` | `12445` | Port for the py-unifi-access API (API key auth path) |
| `ACCESS_EVENT_BUFFER_SIZE` | `100` | Max events held in the websocket ring buffer |
| `ACCESS_EVENT_BUFFER_TTL` | `300` | Seconds before buffered events expire (lazy eviction) |
| `ACCESS_WEBSOCKET_ENABLED` | `true` | Enable real-time event websocket listener |

## HTTP Transport

HTTP is disabled by default. The stdio transport is recommended for most MCP clients.

| Variable | Default | Description |
|----------|---------|-------------|
| `UNIFI_MCP_HTTP_ENABLED` | `false` | Enable HTTP transport |
| `UNIFI_MCP_HTTP_TRANSPORT` | `streamable-http` | `streamable-http` (recommended) or `sse` (legacy) |
| `UNIFI_MCP_HOST` | `127.0.0.1` | HTTP bind address; remote access requires an authenticated proxy or relay |
| `UNIFI_MCP_PORT` | `3002` | HTTP bind port |
| `UNIFI_MCP_HTTP_FORCE` | `false` | Force HTTP in non-container environments |
| `UNIFI_MCP_STDIO_ENABLED` | `true` | Set `false` to serve HTTP alone from a process that is not PID 1 (an init-managed container or a service manager); needs `UNIFI_MCP_HTTP_ENABLED=true` and `UNIFI_MCP_HTTP_FORCE=true` |
| `UNIFI_MCP_HTTP_AUTH_TOKEN` | unset | Require `Authorization: Bearer <token>` on every HTTP request; at least 32 printable ASCII characters. `UNIFI_ACCESS_MCP_HTTP_AUTH_TOKEN` overrides it for this server, and both accept the `_FILE` and `_COMMAND` spellings. See [HTTP bearer token](../../network/docs/transports.md#http-bearer-token) |
| `UNIFI_MCP_HTTP_AUTH_TRUSTED_NETWORKS` | unset | IP addresses or CIDR networks whose requests skip the bearer token: the pinned address of an authenticating proxy in front of the server, never a whole container network. `UNIFI_ACCESS_MCP_HTTP_AUTH_TRUSTED_NETWORKS` replaces it for this server, and empty there turns the exemption off. Docker Compose passes it from `.env`. See [Trusted networks](../../network/docs/transports.md#trusted-networks) |

**Note:** The Access server defaults to port 3002 (vs. 3000 for Network, 3001 for Protect) to allow running all servers simultaneously.

## Security

| Variable | Default | Description |
|----------|---------|-------------|
| `UNIFI_MCP_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Allowed hostnames (for reverse proxy setups) |
| `UNIFI_MCP_ENABLE_DNS_REBINDING_PROTECTION` | `true` | DNS rebinding protection |

## Diagnostics

| Variable | Default | Description |
|----------|---------|-------------|
| `UNIFI_MCP_DIAGNOSTICS` | `false` | Enable structured logging for tool calls and API requests |
| `UNIFI_MCP_DIAG_LOG_TOOL_ARGS` | `true` | Deprecated compatibility setting; arguments are never logged |
| `UNIFI_MCP_DIAG_LOG_TOOL_RESULT` | `true` | Deprecated compatibility setting; result payloads are never logged |
| `UNIFI_MCP_DIAG_MAX_PAYLOAD` | `2000` | Max characters for diagnostic payloads |

Diagnostics log operation metadata only. Controller payloads, paths, and exception messages are omitted regardless of the legacy payload flags.

## Tracing

The MCP SDK records a span for every MCP message (`tools/call <tool>` carries `gen_ai.tool.name`) and continues a W3C trace context passed in the request's `_meta`, so a gateway or client that sends one sees the server's spans in its own trace. Setting an OTLP endpoint exports these spans. The Docker image includes the exporter; pip and uvx installs need the `otel` extra (`unifi-access-mcp[otel]`).

| Variable | Default | Description |
|----------|---------|-------------|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | OTLP collector endpoint; spans are exported only when this or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is set |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `http/protobuf` | `http/protobuf`, or `grpc` once `opentelemetry-exporter-otlp-proto-grpc` is installed |
| `OTEL_SERVICE_NAME` | `unifi-access-mcp` | Service name on exported spans |

The other standard `OTEL_*` variables apply as usual, for example `OTEL_TRACES_SAMPLER`, `OTEL_RESOURCE_ATTRIBUTES` and `OTEL_EXPORTER_OTLP_HEADERS`. A span records the MCP method, the tool name, the JSON-RPC request ID and the timing, not tool arguments or results. A call through `access_read`, `access_change` or `access_disrupt`, which the `lazy` and `meta_only` registration modes rely on, carries the meta tool's name, not the name of the tool it runs.

A failed request records its error message in the span status. For `resources/read`, the SDK's message contains the requested resource URI. Tools return their errors as results; if an exception escapes a request handler anyway, the SDK also records its type, message and stack trace on the span.

## Controller Operation Gate

Every tool call takes its turn at this server's operation gate for the controller before it reaches the controller. Confirmed writes (create, update and delete tools called with `confirm=true`) run one at a time, in the order they arrive, whether they come from direct tool calls, `access_change` or `access_disrupt`. Reads and previews run side by side, up to a cap, and never wait behind writes. The guarantee is per server process: two servers, or two copies of one, pointed at the same controller do not coordinate.

| Variable | Default | Description |
|----------|---------|-------------|
| `UNIFI_ACCESS_WRITE_HOLD_SECONDS` / `UNIFI_WRITE_HOLD_SECONDS` | `120` | How long one write may hold its turn (10 to 3600). Once it has held longer, calls queued behind it are refused as busy, with nothing sent; a write's own controller requests stop at this budget. |
| `UNIFI_ACCESS_CALL_WAIT_SECONDS` / `UNIFI_CALL_WAIT_SECONDS` | `25` | How long a direct tool call waits for its turn before it is refused as busy (1 to 3600). |
| `UNIFI_ACCESS_READ_CONCURRENCY` / `UNIFI_READ_CONCURRENCY` | `8` | Reads that may run at once (1 to 64). |

A value that is not a number in range stops the server at startup, naming the variable. Unlike the preview-token lifetime, which is clamped, these are not guessed at: a wrong lock budget is a configuration error to fix. A call refused as busy returns `success: false` with the reason, plus `mutation_applied: false` for a confirmed write. The support bundle reports the gate's state as flags and bucketed counts. This server has one gate per console, and a call takes only the gate of the console it names, so it never waits for one gate while holding another. MCP resources (the event buffers) are not tool calls and are read outside the gate.

## Permissions

Authorization is enforced at call time. All tools remain visible regardless of permission configuration. See [permissions.md](permissions.md) for full details.

| Variable | Default | Description |
|----------|---------|-------------|
| `UNIFI_ACCESS_TOOL_PERMISSION_MODE` / `UNIFI_TOOL_PERMISSION_MODE` | `confirm` | `confirm` (preview-then-confirm flow) or `bypass` (skip confirmations) |
| `UNIFI_ACCESS_READ_ONLY` / `UNIFI_READ_ONLY` | `false` | Deny every create, update and delete, whatever the policy gates say; an unrecognized value turns it on |
| `UNIFI_ACCESS_REQUIRE_PREVIEW_TOKEN` / `UNIFI_REQUIRE_PREVIEW_TOKEN` | `false` | `confirm=true` also needs the `preview_token` from that request's preview; an unrecognized value turns it on |
| `UNIFI_PREVIEW_TOKEN_TTL_SECONDS` | `300` | Preview token lifetime, clamped to 10 to 3600 |

Policy gates follow the pattern `UNIFI_POLICY_ACCESS_<CATEGORY>_<ACTION>` (most specific) down to `UNIFI_POLICY_<ACTION>` (global). Most specific wins.

Examples:
```bash
UNIFI_POLICY_ACCESS_DOORS_UPDATE=true
UNIFI_POLICY_ACCESS_CREDENTIALS_CREATE=true
UNIFI_POLICY_ACCESS_VISITORS_DELETE=true
# Or server-wide:
UNIFI_POLICY_ACCESS_UPDATE=true
```

## Tool Categories

Valid values for `UNIFI_ENABLED_CATEGORIES` (eager mode):

| Category | Description |
|----------|-------------|
| `doors` | Door listing, lock/unlock, status, groups |
| `policies` | Access policies and schedules |
| `credentials` | NFC cards, PINs, mobile credentials |
| `visitors` | Visitor pass management |
| `events` | Access events, activity summaries, real-time buffer |
| `devices` | Access hubs, readers, relays, intercoms |
| `system` | Controller info, health, user listing |

## Tool Registration Modes

Standard MCP clients discover currently registered tools with `tools/list`.
The meta-tools support lazy loading through filtered discovery, indirect
execution split into reads, changes and disruptive actions, and optional direct registration. See [MCP Discovery and Lazy-Loading Meta-Tools](../../../docs/tool-index.md).

| Mode | Initial `tools/list` behavior | Best fit |
|------|-------------------------------|----------|
| `lazy` (default) | Meta-tools plus `access_load_tools`; domain tools load on demand | Production LLM clients with limited context |
| `eager` | Meta-tools plus all selected Access tools registered directly | Standard MCP clients and dev consoles |
| `meta_only` | Core meta-tools only; use `access_read`, `access_change` and `access_disrupt` for operations | Maximum context control |

## YAML Config Reference

The full config file lives at `src/unifi_access_mcp/config/config.yaml`. All values use OmegaConf interpolation so environment variables take precedence. Permissions are not in the YAML file; they come only from the environment variables in [Permissions](#permissions).

```yaml
unifi:
  host: ${oc.env:UNIFI_ACCESS_HOST,""}
  username: ${oc.env:UNIFI_ACCESS_USERNAME,""}
  password: ${oc.env:UNIFI_ACCESS_PASSWORD,""}
  port: ${oc.env:UNIFI_ACCESS_PORT,443}
  site: ${oc.env:UNIFI_ACCESS_SITE,default}
  verify_ssl: ${oc.env:UNIFI_ACCESS_VERIFY_SSL,false}
  ssl_fingerprint: ""
  api_ssl_fingerprint: ""
  api_key: ${oc.env:UNIFI_ACCESS_API_KEY,""}

server:
  host: ${oc.env:UNIFI_MCP_HOST,127.0.0.1}
  port: ${oc.env:UNIFI_MCP_PORT,3002}
  log_level: INFO
  tool_registration_mode: ${oc.env:UNIFI_TOOL_REGISTRATION_MODE,lazy}
  enabled_categories: ${oc.env:UNIFI_ENABLED_CATEGORIES,null}
  enabled_tools: ${oc.env:UNIFI_ENABLED_TOOLS,null}
  http:
    enabled: ${oc.env:UNIFI_MCP_HTTP_ENABLED,false}
    force: ${oc.env:UNIFI_MCP_HTTP_FORCE,false}
    transport: ${oc.env:UNIFI_MCP_HTTP_TRANSPORT,streamable-http}
    auth_token: ${oc.env:UNIFI_MCP_HTTP_AUTH_TOKEN,""}
  diagnostics:
    enabled: ${oc.env:UNIFI_MCP_DIAGNOSTICS,false}
    log_tool_args: ${oc.env:UNIFI_MCP_DIAG_LOG_TOOL_ARGS,true}
    log_tool_result: ${oc.env:UNIFI_MCP_DIAG_LOG_TOOL_RESULT,true}
    max_payload_chars: ${oc.env:UNIFI_MCP_DIAG_MAX_PAYLOAD,2000}

policy:
  response:
    redact_sensitive_fields: ${oc.env:UNIFI_ACCESS_REDACT_SENSITIVE_FIELDS,true}
    mcp_content_mode: ${oc.env:UNIFI_ACCESS_MCP_CONTENT_MODE,adaptive}

access:
  api_port: ${oc.env:UNIFI_ACCESS_API_PORT,12445}
  events:
    buffer_size: ${oc.env:ACCESS_EVENT_BUFFER_SIZE,100}
    buffer_ttl_seconds: ${oc.env:ACCESS_EVENT_BUFFER_TTL,300}
    websocket_enabled: ${oc.env:ACCESS_WEBSOCKET_ENABLED,true}
```

You can override the config file location with `CONFIG_PATH=/absolute/path/to/config.yaml` in the process environment. Relative paths are rejected. The server never automatically loads `config/config.yaml` from the working directory; existing custom YAML deployments must select their trusted file explicitly.
