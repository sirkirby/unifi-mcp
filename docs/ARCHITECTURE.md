# Architecture

## Monorepo Structure

```
unifi-mcp/
  apps/
    network/              # UniFi Network MCP server
    protect/              # UniFi Protect MCP server
    access/               # UniFi Access MCP server
    sitemanager/          # UniFi Site Manager MCP server (Ubiquiti cloud, read-only)
    innerspace/           # UniFi InnerSpace MCP server (console login, layout reads and writes)
    drive/                # UniFi Drive MCP server (NAS login, preview-first writes)
    api/                  # REST + GraphQL API server
    home/                 # Home container, local control page and outbound relay
    worker/               # Cloudflare Worker gateway + npm CLI
  packages/
    unifi-core/           # Shared UniFi controller connectivity
    unifi-mcp-shared/     # Shared MCP server patterns
    unifi-mcp-relay/      # Cloud relay sidecar
  docs/                   # Published site and cross-product guides
  docker/                 # Docker compose for servers and relay
```

The Python workspace is managed by [uv](https://docs.astral.sh/uv/) with `pyproject.toml` at the root defining workspace members. Each Python app and package is independent with its own `pyproject.toml`. `apps/worker/` is excluded from the uv workspace and keeps its own Node/npm dependency graph.

## Package Responsibilities

### unifi-core

Low-level UniFi controller connectivity. No MCP dependency.

| Module | Purpose |
|--------|---------|
| `auth.py` | Authentication (local credentials, API key, dual auth) |
| `connection.py` | Connection manager (aiohttp session, auto-reconnect) |
| `detection.py` | Controller type detection (UniFi OS vs standalone) |
| `retry.py` | Retry logic with exponential backoff |
| `operation_gate.py` | Per-controller operation gate: one write at a time in arrival order, a capped number of reads |
| `targeting/` | Console targeting for every surface: which console and site a call runs on, decided before any I/O; the console identity check before each login (`identity.py`, printed for setup by `read_identity.py`), target-bound preview tokens, the console a resource URI names, and the contract other runtimes implement (`contract_v1.json`) |
| `exceptions.py` | Shared exception types |
| `incident_evidence.py` | Versioned cross-product incident evidence contract ([details](incident-evidence.md)); Network and Protect normalizers live in `network/` and `protect/` |
| `source_page.py` | One bounded manager read with its totals, continuation state and submitted bounds |
| `event_timeline.py` | Legacy timeline shape, with a projection from evidence records |
| `sitemanager/` | Site Manager cloud client, managers and models; the fixed `https://api.ui.com` origin lives in `sitemanager/managers/connection_manager.py` |
| `confirmation.py` | Preview-then-confirm helpers for mutations |
| `policy_gate.py` | Policy gates (`UNIFI_POLICY_*`) and permission mode resolution |
| `permission.py` | Input JSON Schema inference for tool functions (validation keywords from type annotations) |
| `formatting.py` | Standard tool response formatting |
| `config.py` | Logging setup and YAML config loading |
| `innerspace/` | InnerSpace client, managers and models; reads and layout writes under `/proxy/innerspace/` with the console session only, lengths in the project unit; the session client is `innerspace/managers/connection_manager.py`, the shared write layer (app check, no replay, read-back) is `innerspace/managers/_writes.py`, and plan-frame conversion for writes is `innerspace/frames.py` |
| `drive/` | UniFi Drive client, managers and models for a UniFi NAS; the session client (local login, no redirects, write budget) is `drive/managers/connection_manager.py`, and file service and NFS client writes are `drive/managers/file_service_manager.py` |

Used by: `apps/network`, `apps/protect`, `apps/access`, `apps/sitemanager`, `apps/innerspace`, `apps/drive`, `apps/api`.

### unifi-mcp-shared

Shared MCP server patterns. Depends on MCP SDK 2.x and `omegaconf`. The shared
server negotiates the current Discover-era and legacy Initialize-era protocols
per connection, so one process can serve clients at either migration state.

| Module | Purpose |
|--------|---------|
| `permissioned_tool.py` | Tool decorator that checks permissions and the confirm flow at call time |
| `call_arguments.py` | The argument names the MCP caller actually sent (so bypass mode can auto-confirm) |
| `preview_token.py` | Opt-in preview tokens that make `confirm=true` follow a preview |
| `lazy_tools.py` | Lazy tool loading (on-demand registration) |
| `tool_loader.py` | Tool module import and registration |
| `meta_tools.py` | Meta-tools (tool_index, read, change, disrupt) |
| `tool_gate.py` | Runs each domain tool call through its controller's operation gate |
| `console_settings.py` | Extra consoles, one `<console>.env` file each in `~/.config/unifi-mcp/<product>.d/` |
| `console_targeting.py` | The `console` argument a server with more than one console adds to every tool, resolved before the gate, connection wait and permission checks run |
| `console_resources.py` | MCP resources on one console or several; with several, the URI names the console |
| `risk_classes.py` | Checks that every create, update or delete tool declares a reviewed risk class (`erases_data`, `reachability` or `none`) matching its server's `RISK_CLASSES` map |
| `strict_dispatch.py` | Rejects unknown tool arguments at the transport layer |
| `settings_file.py` | Per-user settings file named by `UNIFI_SETTINGS_FILE` |
| `setup_required.py` | Setup mode: serve MCP before a controller host is configured |
| `support_bundle.py` | Sanitized support bundle assembly |

Used by: `apps/network`, `apps/protect`, `apps/access`, `apps/sitemanager`, `apps/innerspace`, `apps/drive`.

### apps/network

The UniFi Network MCP server. 224 tools covering firewall, clients, devices, networks, VPNs, routing, stats, Traffic Flows, and more.

- `src/unifi_network_mcp/` -- server code
  - `main.py` -- entry point, tool registration, transport dispatch
  - `runtime.py` -- singleton factories (`@lru_cache`)
  - domain logic lives in `packages/unifi-core/src/unifi_core/network/managers/`
  - `tools/` -- thin tool wrappers (delegate to managers)
  - `resources/` -- MCP resources (event stream)
  - `config/config.yaml` -- default configuration
  - `tools_manifest.json` -- pre-generated tool metadata
- `tests/` -- unit and integration tests
- `Makefile` -- app-level development commands
- `Dockerfile` -- container build

### apps/protect

The UniFi Protect MCP server. 71 tools across 10 tool modules covering cameras (including crossing line and smart-detect zone names, and recorded frames at a timestamp), events, Find Anything detection search, recordings, devices (lights/sensors/chimes), liveviews, system status, recognition (faces + license plates), the Alarm Manager (including AI-powered alarms, which require a SuperAdmin credential), AI devices, settings and policies, and incident evidence. Connects via `uiprotect` (pyunifiprotect) for websocket-based real-time event streaming.

- `src/unifi_protect_mcp/` -- server code
  - `main.py` -- entry point, tool registration, transport dispatch
  - `runtime.py` -- singleton factories (`@lru_cache`)
  - domain logic lives in `packages/unifi-core/src/unifi_core/protect/managers/` (camera, event, recording, light, sensor, chime, liveview, alarm, system)
  - `tools/` -- thin tool wrappers (delegate to managers)
  - `resources/` -- MCP resources (event stream, camera snapshots)
  - `config/config.yaml` -- default configuration with Protect-specific event settings
  - `tools_manifest.json` -- pre-generated tool metadata
- `tests/` -- unit and integration tests
- `Makefile` -- app-level development commands
- `Dockerfile` -- container build

### apps/access

The UniFi Access MCP server. 37 tools across 7 categories covering doors, policies, credentials, visitors, events, devices, and system. A configured Access API key on port 12445 handles door, device and system reads and door lock or unlock operations. These can also use the local proxy session on port 443. Visitor passes and the event websocket need the key. Most other changes need the session.

- `src/unifi_access_mcp/` -- server code
  - `main.py` -- entry point, tool registration, transport dispatch
  - `runtime.py` -- singleton factories (`@lru_cache`)
  - domain logic lives in `packages/unifi-core/src/unifi_core/access/managers/` (door, policy, credential, visitor, event, device, system)
  - `tools/` -- thin tool wrappers (delegate to managers)
  - `resources/` -- MCP resources (event stream)
  - `config/config.yaml` -- default configuration with Access-specific event and auth settings
  - `tools_manifest.json` -- pre-generated tool metadata
- `tests/` -- unit and integration tests
- `Makefile` -- app-level development commands
- `Dockerfile` -- container build

**Dual-path auth** is unique to the Access server. The `AccessConnectionManager` maintains two independent sessions: an API key client for read-heavy queries and a proxy session (cookie + CSRF token) for mutations. Each tool declares which auth path it requires.

### apps/sitemanager

The UniFi Site Manager MCP server. 9 read-only domain tools over Ubiquiti's cloud Site Manager API: hosts, sites, devices, ISP metrics, and SD-WAN configurations, plus shared meta-tools. It has no writes, no policy gates, no events or MCP resources, and no support-bundle tool.

- `src/unifi_sitemanager_mcp/` -- server code
  - `tools/` -- tool wrappers; the managers live in `unifi_core.sitemanager`
  - `config/config.yaml` -- runtime settings only; no credential
- `tests/` -- unit tests; they pass a loopback `base_url` and never reach the cloud
- `Dockerfile` -- container build

Unlike the console servers, it has no controller: every request goes to the fixed origin `https://api.ui.com`, which no setting can change. Its one credential, a Site Manager API key, is read only from `UNIFI_SITEMANAGER_API_KEY` or its `_FILE` / `_COMMAND` form, with no fallback to `UNIFI_API_KEY`, shared `UNIFI_*` variables, `config.yaml` or `CONFIG_PATH`. The key reads every console on the account. Its host, site and device IDs belong to their own tool family. It makes no request at startup, and without a key it registers only `sitemanager_setup_status`. HTTP is opt-in on port 3003, and the Cloud Relay does not reach it unless an operator adds it.

### apps/innerspace

The UniFi InnerSpace MCP server. 24 domain tools over the InnerSpace application on a UniFi OS console, plus shared meta-tools. Nine read: its status, the project, floor plans, walls, placed devices, access points, switches, unplaced inventory and a plan's image metadata. Fifteen write, each previewing first and applying on `confirm=true`: walls, wall types, attenuation objects and their types, a plan's title, floor attenuation and scale, the plan order, and the project unit. The writes carry policy gates (`UNIFI_POLICY_INNERSPACE_<CATEGORY>_<ACTION>`) and honour `UNIFI_INNERSPACE_READ_ONLY`. It has no events and no support-bundle tool. It registers two MCP resources, one per plan image type: `innerspace://plans/{plan_id}/image` (PNG) and `innerspace://plans/{plan_id}/image.jpg` (JPEG).

- `src/unifi_innerspace_mcp/` -- server code
  - `main.py` -- entry point, tool registration, transport dispatch
  - `runtime.py` -- singleton factories for the managers
  - domain logic lives in `packages/unifi-core/src/unifi_core/innerspace/managers/`, released in `unifi-core` before the app
  - `tools/` -- tool wrappers in seven category modules (`status`, `project`, `floor_plans`, `devices`, `walls`, `wall_types`, `attenuation`); the managers live in `unifi_core.innerspace`
  - `arguments.py` -- shared argument types, kept outside `tools/` so importing them registers no tool
  - `resources/` -- the plan image resources (one per image type) and their URI templates
  - `config/config.yaml` -- console connection and runtime settings; no `api_key`
- `tests/` -- unit tests with a fake or loopback console; they never contact a real one
- `Dockerfile` -- container build

It reads through a console login session (`unifi_core.innerspace.managers.connection_manager`), never an API key, and never reads `UNIFI_API_KEY`. The session client does not follow redirects or use proxy environment variables, and builds its error text from fixed strings. Positions come back in the project's unit, in the plan's own frame; each plan carries its scale, image scale and offset so a position can be placed on the image. Its IDs belong to their own tool family. It connects in the background after answering the client, and whether InnerSpace is installed and running is decided at the first read from the console's system endpoint, not probed at startup. Without a host it registers only `innerspace_setup_status`. HTTP is opt-in on port 3005, and the Cloud Relay does not reach it unless an operator adds it. The read-only annotation covers the nine read tools and `innerspace_read`; the other meta-tools are not read-only. Writes go through the shared write layer in `unifi_core.innerspace.managers._writes`: one `apply_*` per operation re-reads, sends one request without replay and reads back, so `success` follows the read-back; they are refused while InnerSpace is not installed or not running, by read-only mode and the policy gates, and when a shape they change moved or is gone, never by version or site layout. Lazy mode lists only the read tools directly; the writes are reached through `innerspace_change` and `innerspace_disrupt`.

### apps/drive

The UniFi Drive MCP server. 23 domain tools over the UniFi Drive application on a UniFi NAS (UNAS): eighteen reads (system information, storage pools and RAID groups, per-pool storage usage, disks with SMART counters, shared drives, file services, NFS clients, the system log, SMB advanced settings, rsync settings, network throughput, fan mode, per-disk activity history, snapshot settings, shared drive snapshots, users, user groups) and five preview-first writes (`drive_set_file_service`, `drive_add_nfs_connection`, `drive_update_nfs_connection`, `drive_remove_nfs_connection`, `drive_create_shared_drive`), plus shared meta-tools. No tool erases a disk or deletes a pool or shared drive. It has no events and no support-bundle tool.

- `src/unifi_drive_mcp/` -- server code
  - `main.py` -- entry point, tool registration, transport dispatch
  - `runtime.py` -- singleton factories for the managers and the NAS operation gate
  - domain logic lives in `packages/unifi-core/src/unifi_core/drive/managers/`, released in `unifi-core` before the app
  - `tools/` -- tool wrappers in nine category modules (`system`, `storage`, `shared_drives`, `file_services`, `nfs`, `logs`, `performance`, `snapshots`, `users`)
  - `config/config.yaml` -- NAS connection and runtime settings; no `api_key`
- `tests/` -- unit tests with fake managers; they never contact a NAS
- `Dockerfile` -- container build

A UNAS is its own UniFi OS console, so the server reads its host, port and login from `UNIFI_DRIVE_*` only, never from the shared `UNIFI_*` variables that name the gateway. The session client (`unifi_core.drive.managers.connection_manager`) logs in with a local account at the first tool call, not at startup, does not follow redirects or use proxy environment variables, and builds its error text from fixed strings. Confirmed writes run one at a time through the operation gate and are bounded by its write budget; NFS writes replace Drive's whole client list, so each re-reads the list and stops if it changed. Without a host it registers only `drive_setup_status`. HTTP is opt-in on port 3004, and the Cloud Relay does not reach it unless an operator adds it.

### apps/api

The independent `unifi-api-server` HTTP service for custom applications,
automation, and adapters. It provides typed REST resources, read-only GraphQL
queries, a REST action endpoint for supported controller operations, SSE
streams, scoped API keys, encrypted controller credentials, audit records, and
an administrative control plane. An MCP adapter can expose tools to its clients
while using the API server as its backend.

The API app and the MCP apps independently consume the manager layer from `unifi-core`; the API does not proxy or require the MCP servers. It is also not part of the Cloud Relay request path.

The API also serves the nine Site Manager reads. The cloud account is one account-level connection, separate from controller records: an administrator adds it, its key is stored encrypted in the API database, and a separate factory builds the Site Manager managers from it. It never reads the MCP server's environment or imports the MCP app. See [Site Manager cloud connection](../apps/api/README.md#site-manager-cloud-connection).

It serves the nine InnerSpace reads and the 15 InnerSpace write actions for a controller that declares the `innerspace` product, through the same `unifi-core` managers: REST routes, a GraphQL `innerspace` namespace and catalog actions share one error mapping with fixed text. Writes are catalog actions only (no REST write route, no GraphQL mutation); a confirmed action calls the manager's `apply_*` method, the same one the MCP tool calls on confirm. A stored controller needs a username and password for InnerSpace, and its API token is never passed to the InnerSpace connection. No API surface returns plan image bytes. See [InnerSpace console product](../apps/api/README.md#innerspace-console-product).

It serves every Drive read (eighteen) and the five Drive writes for a NAS controller that declares the `drive` product, through the same `unifi-core` managers: REST routes, a GraphQL `drive` namespace and catalog actions for the reads, and preview-first catalog actions for the writes. A write's API preview is request-only; a confirmed write plans from fresh NAS state, applies and reads back in one manager call, and reports `mutation_applied` false (not sent) or null (sent, no answer) on failure. The Drive connection logs in on its first request, and its API token, if any, is never used. See [UniFi Drive console product](../apps/api/README.md#unifi-drive-console-product).

### packages/unifi-mcp-relay

A standalone Relay sidecar that acts as a pure MCP HTTP client and forwarder. It discovers configured local MCP servers over HTTP and maintains an outbound authenticated WebSocket to the Worker gateway, enabling remote MCP access without exposing inbound local ports.

- `src/unifi_mcp_relay/` -- sidecar code
  - `config.py` -- environment variable loading and validation
  - `protocol.py` -- WebSocket message types (register, tool_call, resource_read, heartbeat, catalog_update)
  - `discovery.py` -- MCP protocol tool discovery from local servers
  - `forwarder.py` -- tool call routing to the correct local server
  - `client.py` -- WebSocket client with reconnection, auth, and timeout enforcement
  - `main.py` -- orchestrator wiring discovery, forwarding, and the client
  - `policy.py` -- tools the relay does not forward (support bundles) or advertise (`*_load_tools`)
- `tests/` -- unit and integration tests (mock WebSocket worker)
- `Dockerfile` -- container build

The Relay does not import or depend on the individual MCP server app packages (`apps/network`, `apps/protect`, `apps/access`, `apps/sitemanager`, `apps/innerspace`, or `apps/drive`). It uses shared MCP protocol and metadata utilities from `unifi-mcp-shared`, and depends on `unifi-core` for its console targeting rules (`unifi_core.targeting`), which check the consoles and resources its servers publish. It forwards domain tool calls, including the incident evidence tools, and MCP resource reads; support bundle tools are not forwarded and stay direct-to-server. The worker provides `unifi_location_timeline`. The Relay-to-local-server leg is MCP over HTTP. The API server is not involved.

### apps/home

One container for people who connect a bot to their home: the Network, Protect, Access, Drive and InnerSpace servers and the Relay from this workspace. It ships as a Docker image only. The control page manages Home and its bot connections. Optional passkey access forwards the page through the Worker.

- `src/unifi_mcp_home/` -- supervisor code
  - `settings.py` -- the Home settings in `/config`, replaced in one step. The page stores sign-in and registered device data separately in `/config/page.json`; a login may hold connection settings only
  - `supervisor.py` -- gives each chosen server an in-memory copy of its checked login, its own random token and its limit, starts it on loopback, then starts the Relay once every server lists its tools; restarts what stops, and everything when a setting changes
  - `linking.py` -- uses a home code and saves everything with it in one step
  - `answers.py`, `api_keys.py`, `apps.py`, `logins.py` -- what the control page works with: the record of what was chosen and the settings made from it, API keys, what each app can do at each level, and stopping before a console locks someone out
  - `console.py` -- looks at a console, then signs in over the certificate the person confirmed, and lists its apps
  - `relay_link.py` -- trades a home code for this home's relay token
  - `connections.py` -- asks the relay about the bots and keys that reach this home, and has it change them
  - `page/` -- how a home is set up and managed: a web page for the home network, in a process of its own that the supervisor always keeps running: `access.py` (the names it answers to, certificate, password, one-time codes), `door.py` (sign-in), `sessions.py` (who is signed in), `asks.py` (every request and its answer, however it arrives), `operations.py` (what a signed-in person can do, as named operations), `server.py` (HTTP over TLS), `away.py`, `devices.py` and `passkeys.py` (the same page through the relay, once its owner turned that on: a connection of its own, and which passkeys open it), `terminal.py` (the `page` command, for someone who is locked out) and `files/` (what the browser gets)
  - `__main__.py` -- `run`, `page` (also as `setup`, which older instructions name), `status` and `health`
- `tests/` -- run the supervisor against real child processes
- `Dockerfile` -- image build; `scripts/smoke-home-image.sh` starts it and checks it

Each server gets only its own login and token, and the Relay gets no console login. The processes share one user, so this limits mistakes; it does not isolate a compromised server from the others.

### apps/worker

The Cloudflare Worker gateway is the authenticated edge MCP endpoint and broker used by remote MCP clients. The TypeScript Worker receives MCP JSON-RPC over HTTPS on `/mcp` (Streamable HTTP, with an agent token) and, when OAuth is enabled, on `/oauth/mcp` for connectors that sign in with OAuth. It routes tool calls and resource reads through a Durable Object, resolves the console each call names, and forwards them to connected local Relay sidecars over WebSocket. It also serves a home container's control page to its owner who is away, through a second Durable Object class with one object per home; the home decides who gets in. The plain ESM CLI deploys and manages the Worker with Wrangler.

- `bin/cli.mjs` -- npm CLI entry point
- `src/commands/` -- install, upgrade, token rotation, location management, status, observability, OAuth, and destroy commands
- `src/lib/` -- CLI support code for config, Wrangler, API calls, token generation, and display
- `worker/src/` -- Cloudflare Worker and Durable Object TypeScript code
- `worker/test/` -- Vitest tests for Worker protocol/auth behavior
- `test/cli/` -- Node test runner coverage for CLI utilities
- `package.json` and `package-lock.json` -- npm package for the published CLI
- `worker/package.json` and `worker/package-lock.json` -- isolated Worker build/test dependencies

The Worker intentionally remains a self-contained Node/TypeScript app. It lives in the monorepo so relay protocol changes, MCP metadata changes, and worker contract tests land in the same PR.

The complete Cloud Relay request path is:

```text
Remote MCP client → Worker gateway → outbound WebSocket → Relay sidecar → local MCP servers over HTTP
```

`unifi-api-server` is not in this path.

## Layering

```
MCP Client (Claude Desktop, LM Studio, automation)
    |
    v  MCP Protocol (stdio / Streamable HTTP / SSE)
    |
FastMCP Server (main.py)
    |
    v  Tool registration (permissioned_tool decorator)
    |
Tool Functions (tools/*.py)           <- thin wrappers
    |
    v  Manager method calls
    |
Manager Layer (unifi_core/<product>/managers/*.py)  <- domain logic
    |
    v  unifi-core API calls
    |
Connection Manager (unifi-core)
    |
    v  aiohttp + controller detection
    |
UniFi Controller (REST API)
```

Rules:
- Tool functions must not contain business logic
- Managers must not import from tools (no circular deps)
- All controller communication flows through the connection manager
- All shared objects use `@lru_cache` singleton factories in `runtime.py`; with more than one console, tool code reaches managers through console-routed handles that follow the call's target

## Adding a New Server

To add a new UniFi application server, follow the pattern established by `apps/protect/` and `apps/access/` for a console product, `apps/sitemanager/` for a cloud API, `apps/innerspace/` for a console application read through a login session with no API key, or `apps/drive/` for a separate console with its own login and preview-first writes:

1. **Create app directory:** `apps/<appname>/`
2. **Create `pyproject.toml`** depending on `unifi-core` and `unifi-mcp-shared`
3. **Add to workspace** in root `pyproject.toml` (`apps/*` is already a glob)
4. **Follow the established pattern** (see `apps/protect/` or `apps/access/` as references):
   - `src/unifi_<appname>_mcp/main.py` -- entry point
   - `src/unifi_<appname>_mcp/runtime.py` -- singleton factories for the managers
   - domain logic in `packages/unifi-core/src/unifi_core/<appname>/managers/`, released in `unifi-core` before the app that uses it
   - `src/unifi_<appname>_mcp/tools/` -- tool wrappers
   - `src/unifi_<appname>_mcp/resources/` -- MCP resources (if applicable)
   - `src/unifi_<appname>_mcp/config/config.yaml` -- defaults
5. **Reuse shared packages:**
   - `unifi_core` for controller connectivity and auth
   - `unifi_mcp_shared` for permissions, confirmation, lazy loading, config
   - pass `gate_provider` (`None` only for a server with no controller) and the connection wait as `connection_decorator`, so tool calls go through the operation gate
6. **Add Makefile** targets (test, lint, format, manifest)
7. **Add to root Makefile** delegation targets
8. **Add Dockerfile** following the protect/network/access server pattern
9. **Register the app with the repo's release and check tooling.** Each of these enumerates the servers and is enforced by a test or CI:
   - Workflows `test-<appname>.yml`, `release-<appname>.yml`, `docker-<appname>.yml` (pass `CORE_VERSION`/`SHARED_VERSION` when the Dockerfile declares them)
   - `scripts/generate_server_manifest.py` (`APP_CONFIGS`), `scripts/smoke_mcp_metadata.py` (`SERVER_SPECS`, `OFFLINE_SERVER_NAMES`), `scripts/check_pin_alignment.py` (`SECURITY_FLOORS`, `DOWNSTREAM_PACKAGES`, `FLOOR_ONLY_CORE_EXTRAS`), `scripts/generate_release_notes.py` (`APP_CONFIGS`, `PRODUCT_KEYS`, the tag regex)
   - The icon family and tool prefix in `unifi_mcp_shared/metadata.py`: an unknown icon family fails at startup
   - Root tests that list servers: `tests/test_server_manifest.py`, `tests/test_smoke_mcp_metadata.py`, `tests/test_package_versions.py`, `tests/test_manifest_permission_coverage.py`, `tests/test_app_tool_index_lookup.py`, `tests/test_http_deployment_defaults.py`
   - `.github/dependabot.yml` Docker directories, `.myco/myco.yaml` release tags, `uv.lock`
10. **Use one lowercase token for the app name** (as in `sitemanager`). Scripts derive the directory, Python module, env prefix and plugin name from it, and a hyphen or underscore breaks several of them.
11. **Commit a placeholder `tools_manifest.json` before the first `make manifest`:** the wheel force-includes it, so the package cannot be installed to generate it otherwise.

`apps/sitemanager/` is the reference for a server with no controller: an API key as its only credential, no startup connection, and no support bundle. `apps/innerspace/` is the reference for a console application that uses the console login session only: category modules with `Annotated` argument types outside `tools/`, a background connection, setup mode without a host, and write tools that wrap a core `preview_*`/`apply_*` pair.

## Shared Patterns

All servers share these patterns via `unifi-mcp-shared`:

- **Permissions:** Category/action model with env var overrides, safe defaults
- **Confirmation:** Preview-then-confirm for all mutations, auto-confirm for automation
- **Risk classes:** Every write tool declares `risk` at registration (`erases_data`, `reachability` or `none`), checked against the server's `RISK_CLASSES` map; `erases_data` tools need a destructive gate, and `reachability` tools always confirm with their own preview token
- **Console targeting:** A server with more than one console adds a required `console` argument to every tool; reads may fan out to a list or `"*"`, and a change names one console
- **Operation gate:** Confirmed writes to one controller application run one at a time in arrival order, from direct calls and the `*_change` and `*_disrupt` tools alike; reads are capped. The guarantee is per server process
- **Lazy tool loading:** Meta-tools registered first, others loaded on demand (for Network, about 2,000 tokens against 48,000)
- **Config:** OmegaConf YAML with `${oc.env:VAR,default}` interpolation
- **Tool response contract:** `{"success": bool, "data": ...}` or `{"success": false, "error": "..."}`

### MCP Resources (Network, Protect, Access and InnerSpace)

Servers may also register MCP resources via a `resources/` directory alongside `tools/`. Resources are ideal for data that benefits from polling rather than explicit tool calls (e.g., event streams, camera snapshots). Resource modules register through `unifi_mcp_shared.console_resources.console_resource(server, uri, ...)` and are imported during startup in `main.py`, after the console registry is set. With one console a resource is registered exactly as written; with more than one its URI names the console after the scheme (`protect://consoles/<console>/events/stream`), resolved by Core before the read runs. Tools that hand out a resource URI build it with `resource_uri_for_call`. The cloud worker, routing for several consoles, labels the URIs a one-console server hands out with Core's `resource_uris_from_console`, so they read back through it as written. The Network server (event streams), the Protect server (camera snapshots, event streams), the Access server (event streams) and the InnerSpace server (floor plan images, read on demand) use this pattern.
