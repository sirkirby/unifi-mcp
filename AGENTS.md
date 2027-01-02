# Project Rules

## Documentation scope

Commit user-facing documentation and maintained contributor/agent instructions only.
Keep internal plans, research notes, review/audit reports, execution records, and
release checklists in Myco or private storage outside the checkout. These working
documents MUST NOT be committed to Git. Before committing documentation, check its
audience and remove references to any working documents moved out of the repository.

## Non-Goals

This project is **not**:

- a general-purpose network management framework
- a UniFi controller replacement or admin dashboard
- a real-time monitoring or alerting service
- a CI/CD pipeline runner or deployment tool
- a web application with a frontend UI (dev consoles are debugging REPLs only). One exception: the home container's control page (`apps/home`), which changes that container's own settings and never shows or manages UniFi
- a database or persistent storage layer (all state lives on UniFi controllers)

## Architecture Rules

### Layering

- Tool functions MUST NOT contain business logic beyond argument validation and response formatting
- Tool functions MUST delegate to manager methods for all controller interactions
- Manager methods MUST NOT import from `<app>.tools` (no circular dependencies)
- All controller communication MUST flow through `ConnectionManager`
- Tool modules MUST import singletons from `<app>.runtime`, never instantiate directly
- Shared packages MUST NOT import from app packages (dependency flows downward only)
- App packages MUST NOT import from each other (no cross-app dependencies)

### Singletons

- All shared objects (server, config, managers) MUST be created via `@lru_cache` factories in `<app>/runtime.py`
- Tests MUST monkey-patch the factory or alias before importing tool modules
- There MUST be exactly one `ConnectionManager` instance per server process

### Tool Response Contract

All tools MUST return `Dict[str, Any]`:

```python
{"success": True, "data": <result>}                                    # Success
{"success": False, "error": "<specific, actionable message>"}          # Error
{"success": True, "requires_confirmation": True, "preview": <payload>} # Mutation preview
```

- Exceptions MUST NOT escape tool functions. Catch, log with `exc_info=True`, return error dict.
- Error messages MUST include the operation that failed (e.g., `"Failed to list devices: ..."` not just `str(e)`).
- Raw tracebacks MUST NOT be exposed to MCP clients.

### Confirmation System

All state-changing tools MUST implement preview-then-confirm:
- `confirm=False` (default): validate input, return preview payload
- `confirm=True`: execute the mutation on the controller
- Bypass mode injects `confirm=True` automatically
- **Anchor:** `packages/unifi-core/src/unifi_core/confirmation.py`

### MCP Tool Annotations

All tools MUST include `annotations=ToolAnnotations(...)` in `@server.tool()`:
- Read-only: `readOnlyHint=True, idempotentHint=True, openWorldHint=False`
- Mutating: `readOnlyHint=False, destructiveHint=<bool>, idempotentHint=<bool>, openWorldHint=False`
- `destructiveHint=True` for every tool that deletes something, for every tool that declares a risk class (see Risk classes), and for any write that lets someone in, lowers protection or cuts people off. Clients use it to decide when to ask, and the relay runs these tools only through `unifi_disrupt`
- `destructiveHint=False` only for a write reviewed as an ordinary change: a person who always allows ordinary changes would not be upset to find it made without being asked. Judge it by the worst any accepted input can do and beside the tools for the same thing, never by its usual use. Add it with that worst case to `ORDINARY_CHANGES` in `tests/test_manifest_annotation_coverage.py`, and review it again when it accepts a new input. The relay keeps its own copy of the names in `apps/worker/worker/src/ordinary-changes.json`, since installed servers keep old labels; the same test holds the two together, and a changed list needs a Worker release
- That label is a permission, not only a hint: `UNIFI_MAX_EFFECT`, the home container's choices and a relay connection's level all run tools by it. Relabelling a tool changes what existing bots may do; say so in the release notes
- `idempotentHint=True` for update/rename (same args = same result)
- All tools: `openWorldHint=False` (closed UniFi domain: the configured controllers, or Ubiquiti's Site Manager API for the Site Manager server)

### Async

- All I/O-bound operations MUST use `async`/`await`
- No synchronous blocking calls in tool implementations or managers
- `asyncio.run()` MUST NOT be called from within an async context

### Controller Concurrency

- Controller concurrency is owned by the operation gate: confirmed writes run one at a time per controller application, reads are capped. Do not add ad-hoc write locks in managers, tools or meta-tools.
- Every tool except the meta-tools MUST declare `permission_action` (`"read"` for a tool that only reads), and every create/update/delete tool MUST declare `confirm`: the gate and console targeting classify each call from them (`tests/test_manifest_targeting.py`).
- Every MCP app MUST pass `gate_provider` (`None` only for a server with no controller) and hand its connection wait over as `connection_decorator`, never pre-wrapped.
- Every core transport that can carry a write MUST send through `write_request_bound()`, so a sent request marks the write ticket. Logins, connect probes and support probes stay outside it.
- **Anchor:** `packages/unifi-core/src/unifi_core/operation_gate.py`, `packages/unifi-mcp-shared/src/unifi_mcp_shared/tool_gate.py`

### Logging

- Network client/device managers and tools log operation context and exception class only; never log MAC/IP addresses, names, update payloads, exception messages, or tracebacks. This is a narrow privacy exception to the ordinary tool `exc_info=True` rule because controller exceptions can embed those values.
- Network connection authentication/refresh failure logs and system settings update failure logs follow the same operation-and-exception-class pattern. Do not log sanitized exception text or controller response bodies at these boundaries: configured/submitted-secret scrubbing cannot cover controller-only secrets or opaque exception renderers.
- Carry this privacy rule through the auto-backup settings read/preview/update and DPI refresh caller chains, including manager logs and MCP error responses. Catching a safely logged but re-raised exception must not reintroduce its message or traceback.
- Cached Network authentication failures contain exception class and fixed guidance only, since later tool calls may log them. ConnectionManager settings request failure logs omit controller text and tracebacks before the exception reaches a domain manager.
- ConnectionManager translates failed `/get/setting/` and `/set/setting/` requests into a new `RequestError` with fixed operation context and the original exception class, suppressing original traceback context. This protects all settings callers, including those that log the received exception.
- StatsManager DPI refresh failures use the same safe-error translation before leaving the core manager; REST and GraphQL bypass the MCP tool wrapper.
- ConnectionManager handler refresh failures are translated to safe RequestError instances after reauthentication/circuit handling. All collection callers, including clients and devices, must receive safe text and suppressed original traceback context.

- All log output MUST go to stderr (stdout is reserved for JSON-RPC in stdio mode)
- Use `%s` format strings in logger calls, not f-strings, for lazy evaluation
- Configuration errors SHOULD fail fast at startup with clear guidance
- Privacy-boundary support-bundle code is the narrow exception to the ordinary tool `exc_info=True` rule: it MUST NOT log the original exception, traceback, arguments, raw collected payload, or returned bundle. It may log only fixed allowlisted fields such as probe enum, normalized error category, duration bucket, and an independently generated correlation ID.

### Hard Bans

- Hardcoding host, port, credentials, or feature flags in Python source is **banned** — use `config.yaml` with `${oc.env:VAR,default}` or `UNIFI_`-prefixed env vars
  - Exception: the Site Manager API origin is a constant in `unifi_core/sitemanager/managers/connection_manager.py` and MUST NOT be configurable (see Site Manager credential isolation)
- Permission category strings MUST be defined in `<app>/categories.py` (`NETWORK_CATEGORY_MAP`, etc.)
- Tool-to-module mappings MUST be in `TOOL_MODULE_MAP` in `<app>/categories.py`
- Product-specific validation models MUST be pydantic BaseModel classes in `packages/unifi-core/src/unifi_core/<server>/models/<domain>.py` — never inline JSON schema dicts in tool functions or app-local schemas modules
- Cross-product privacy contracts that use one discriminated schema for Network, Protect, and Access MUST remain a single closed model in a dedicated root `unifi-core` domain module (currently `unifi_core/support_bundle.py`); do not duplicate that contract under each server
- No monkey-patches in production code
- Interpolating a caller-supplied id into a Network controller path without `unifi_core.request_paths.object_id` is **banned**. `ConnectionManager.request` also refuses dot-segment, percent-encoded and fragment paths, but that is the backstop, not the check: an id must be exactly one path segment.
- One-shot support probes MUST use the request-scoped middleware in `unifi_core/support_transport.py` to prevent aiohttp's internal GET retry. Never toggle shared-session retry settings; keep transport behavior out of the pure support-bundle privacy kernel.
- **Anchor:** `apps/network/src/unifi_network_mcp/config/config.yaml`

### API Surface Boundaries

UniFi exposes three API surfaces with disjoint ID/auth models: the V2 controller API (session cookie auth, Mongo ObjectIDs, `snake_case` fields), the public Integration API (`X-API-Key` auth, UUIDs, `camelCase` fields), and the UniFi-OS **Alarm Manager v2** service (`/api/v2/alarms/`, session + **SuperAdmin** auth, UUIDs, `snake_case` fields). They are **not interchangeable**.

InnerSpace's `/proxy/innerspace/integration/v1` is session-only; see InnerSpace session isolation.

Authentication credentials and API surfaces are separate concepts. Network 10.6.106
and 11.1 also accept API keys on verified legacy and V2 GET read endpoints, preserving
legacy IDs and fields. Add a path to the key-read allowlist only after a live GET with
the key alone returns it. Detect that capability at runtime; do not assume it on every
controller or infer write/websocket support from successful reads.

### Site Manager credential isolation

Site Manager is a fourth, cloud-only API surface: Ubiquiti's `api.ui.com`, authenticated by a Site Manager API key, with its own ID family. Its key and a console's local key are different credentials for different destinations.

- The MCP runtime MUST read the Site Manager key only through `resolve_env` or `secret_or_later` with `env_prefix="SITEMANAGER"` and `shared_fallback=False`. Reading it from `config.yaml`, `CONFIG_PATH`, `UNIFI_API_KEY`, or any shared `UNIFI_*` variable is **banned**.
- The API server stores its Site Manager key encrypted in its own database and passes it directly to the core constructor. API environment/config fallback and importing the MCP runtime are banned. Its separate account factory owns generation leases; cloud connections never enter the console factory or Controller records.
- The destination MUST stay the fixed constant. Making it configurable from env or config is **banned**; tests pass `base_url` to the constructor.
- The HTTP session MUST NOT follow redirects or honor proxy environment variables.
- Transport exceptions MUST NOT be re-raised, wrapped, chained, or logged: they carry request headers. Raise typed errors built from fixed text, the HTTP status, and the upstream trace id.
- Caller-supplied IDs placed in a Site Manager path MUST pass through `path_segment`.
- Site Manager host, site, and device IDs are scoped to the Site Manager tool family. Do not pass them to Network, Protect, or Access tools, and do not translate between them.
- Setup tooling MUST NOT offer to reuse or migrate `UNIFI_API_KEY` as a Site Manager key.
- **Anchor:** `packages/unifi-core/src/unifi_core/sitemanager/managers/connection_manager.py`

### InnerSpace session isolation

InnerSpace is a separate UniFi OS application under `/proxy/innerspace/` with its own routes and ID family; the Network surface rules above do not apply to it.

- InnerSpace uses the console session only (login on `/api/auth/login`, the `TOKEN` cookie plus its CSRF token). A console's local API key MUST NOT be used for InnerSpace. Do not add the Site Manager cloud-connector key path without its own credential isolation rules.
- The session client sends only the routes in its route allowlist (`_LOG_ROUTES`), each with the methods listed for it and only from the call that owns it; anything else is refused before sending, including another method on a listed route. The full list:
  - session code only: `POST /api/auth/login`, `POST /api/auth/logout`;
  - `GET /api/system` (whether InnerSpace is installed and running);
  - the documented integration API (`/proxy/innerspace/integration/v1`), `GET` only: `/project`, `/floor_plans`, `/access_points`, `/switches`, `/inventory`, and `/assets/{folder}/{file}` (the plan image, through `request_bytes` only);
  - the internal routes (`/proxy/innerspace/api`): `GET /project` (the display unit, and the state a write builds on and reads back); `PATCH /project` (unit); `POST /shape/change` in 2D mode (walls, attenuation objects, the plan's scale shape); `POST /project/wall-type` and `POST /project/attenuation-object-type` (create and update); `PATCH /project/plan/{plan_id}` (title or attenuation); `PATCH /project/plan/order`.
  Any other route or method is **banned** until it is added to the allowlist and to this rule; that includes plan create and delete, map replacement, image upload and `site-migration`.
- InnerSpace IDs are scoped to the InnerSpace tool family: never pass them to other products' tools or translate between them. Caller-supplied IDs placed in a path MUST pass through `object_id`; a plan image is fetched only from that plan's own `image_url`, never from a caller-supplied filename.
- Whether InnerSpace is installed and running comes only from the `/api/system` application list, never from a 403 or a 404.
- The HTTP session MUST NOT follow redirects or honor proxy environment variables.
- Errors are built from fixed text, the HTTP status and a pattern-checked `errors.*` code, never the response body, console address, request path or exception text. Logs carry the operation, a route template and the exception class.
- **Anchor:** `packages/unifi-core/src/unifi_core/innerspace/managers/connection_manager.py`

### InnerSpace writes

Layout writes go through the shared write layer in `unifi_core/innerspace/managers/_writes.py`: a `preview_*` method that only reads, and an `apply_*` method that re-reads, writes and verifies by reading back. MCP tools and API actions both run `apply_*`; the MCP preview runs `preview_*`, and the API preview is request-only.

- `preview_*` and `apply_*` refuse unless `/api/system` (read uncached) reports InnerSpace installed and running.
- Confirmed `apply_*` calls run one at a time through the operation gate (see Controller Concurrency); the write layer adds no lock of its own. The gate is per process and does not coordinate other processes or the browser editor: re-read before writing, refuse a shape that changed type or plan or is gone, and state the remaining race in the tool's docstring.
- Every session-client request except login and logout goes through `write_request_bound()`. A write the hold budget stopped before sending is `mutation_applied: false`; one cut off after sending is a lost answer.
- No replay: writes call `request(..., replay=False)`. A refused session is renewed without resending; a lost answer is `mutation_applied: None`, never a resend. Applied needs a read-back showing every change; not applied needs a console refusal (a 4xx, or UniFi OS refusing it again) and an unchanged read-back; anything else is unknown.
- Send whole stored objects from a fresh read, never partial objects or bare ids; a request equal to the stored state sends nothing.
- New ids are deterministic (`uuid5` of the tool, its canonical arguments and the batch index) and made in `apply_*` only, so a retry finds its own create and sends nothing.
- No request body carries a `map` shape; only the plan scale write carries a `scale` shape.
- Never log or return a write's reply body; read back instead.
- **Anchor:** `packages/unifi-core/src/unifi_core/innerspace/managers/_writes.py`

### Authentication routing golden path

- ConnectionManagers own credential availability and transport selection. Reuse
  the shared authentication status contract in `unifi_core.auth`; retain each
  product's SDK/lifecycle implementation.
- Network preserves working session behavior when both credentials are configured;
  Access retains its existing per-operation preference. A failed session must not
  block an independently usable API-key path. Protect public setters still require
  session bootstrap, so they are not an independent key-only startup path.
- Choose a route before an operation. Never replay an uncertain mutation using
  another credential or API surface. Require a session for unvalidated key-backed
  legacy writes, including direct SDK callers.
- Keep tool auth metadata accurate (`local_only`, `api_key_only`, `either`, or
  `both`); describe field-dependent requirements. Metadata is discovery, not
  enforcement. Core manager checks apply equally to MCP and REST/GraphQL/actions.
- Public-only inventory must label its source and incomplete field/collection
  coverage. Do not fabricate legacy IDs or default unknown values to false/zero.
  Preserve MAC-based identity where verified; public UUIDs are separate fields.
- Anchors: Access `ConnectionManager.initialize` and `DoorManager.list_doors`;
  Protect `require_public_api_key` and `validate_public_id_portability`.

### API tool families

- **Tool families share an ID space.** Tools whose returned IDs and accepted IDs are mutually portable form a *family*. Cross-family ID use is prohibited.
- **Tool descriptions MUST scope IDs** when they could be confused with another family's IDs. Standard formula: *"These IDs are scoped to the <family> tool family — do not pass them to other <resource> tools."* This applies to MCP tool descriptions, GraphQL type/query descriptions, and REST route descriptions alike.
- **Integration API tools MUST require an API key** and fail with a clear remediation message when it is missing. The auth check belongs in the manager so every tool in the family inherits it.
- **Alarm Manager v2 (`/api/v2/alarms/`) requires a SuperAdmin credential.** Reach it via `uiprotect`'s `api_request(..., api_path="/api/v2/alarms/")` (no bespoke client). A Protect-scoped account returns 403 — managers MUST map this to an actionable "requires SuperAdmin" error so callers/agents self-diagnose. Blast radius is topology-dependent: broad on a combined UDM console, contained to Protect on a standalone UNVR.
- **Silent cross-API ID translation is banned** unless the mapping is 1:1, stable, and verified against live data. Zones are grandfathered (1:1 by name, stable, unique). Policies are not (membership diverges, no bridge field, V2 has duplicate names).
- **Bridging tools must be explicit.** If you need to cross ID namespaces, write a named bridging tool (`unifi_resolve_<resource>_id_for_<family>`) with documented failure modes. Never bury the bridge inside another tool.

**Enforcement:** family scoping is currently *guidance* — descriptions + this rule. There is no runtime or type-level check. Cross-family ID misuse fails at the controller (e.g., 400 from the integration API) and surfaces as a tool error. Stronger enforcement (typed IDs, runtime regex checks, manifest family field) is on the table if and when the integration-API surface grows beyond the current single family.

**Reference family (Integration API):** `unifi_get_firewall_policy_ordering` + `unifi_reorder_firewall_policies` in `apps/network/src/unifi_network_mcp/tools/firewall.py`.

**Skill:** `add-integration-api-tool` (full procedure for contributors).

### Plugin Bundles

- Plugin MCP configs launch the server over stdio only. Never set `UNIFI_MCP_HTTP_ENABLED`, `UNIFI_MCP_HTTP_FORCE` or `UNIFI_MCP_STDIO_ENABLED` in a plugin, and keep `http.force` defaulting to `false` in every app `config.yaml`: forcing HTTP binds a listener from client-launched (non-PID-1) processes.
- Shell scripts under `plugins/` MUST run on macOS `/bin/bash` 3.2 (no `declare -A`, `mapfile` or `readarray`). Setup scripts ship a PowerShell equivalent for Windows.
- Declare Claude Code's MCP server inline in `.claude-plugin/plugin.json`; Codex and OpenClaw run `.mcp.codex.json`. Never ship a root `.mcp.json`: OpenClaw merges it into the server it runs, and its `${user_config.*}` templates arrive as literal values.
- Plugin skill directory names MUST be unique across all bundles and distinct from `.agents/skills/` names: standalone skill installers place skills in one flat directory.

## Permission System

Two concepts:

**Permission Mode** — controls mutation handling:
- `confirm` (default): mutations require preview-then-confirm
- `bypass`: mutations execute without confirmation
- Read-only tools are always allowed

Env var precedence (most specific wins): `UNIFI_<SERVER>_TOOL_PERMISSION_MODE` > `UNIFI_TOOL_PERMISSION_MODE`

**Policy Gates** — hard boundaries that disable actions:

Three-level hierarchy (most specific wins): `UNIFI_POLICY_<SERVER>_<CATEGORY>_<ACTION>` > `UNIFI_POLICY_<SERVER>_<ACTION>` > `UNIFI_POLICY_<ACTION>`

Actions: `CREATE`, `UPDATE`, `DELETE`. Unset = allowed.

All tools MUST remain visible and discoverable regardless of policy gates. Authorization is checked at call time by the `permissioned_tool` decorator.

- **Anchor:** `packages/unifi-core/src/unifi_core/policy_gate.py`

**Risk classes** — every create, update or delete tool declares one at registration with `risk=`:
- `erases_data`: any confirmed call destroys data (formatting, wiping or replacing a disk's contents). Also needs the destructive gate, which is off unless `UNIFI_POLICY_<SERVER>_DESTRUCTIVE` or `UNIFI_POLICY_<SERVER>_<CATEGORY>_DESTRUCTIVE` is true. No global level, no `UNIFI_PERMISSIONS_` fallback; action gates never enable it.
- `reachability`: a wrong call can cut a device off from the controller. Core MUST refuse every unsafe target it can detect, and the preview MUST carry a `reachability` block (current and new management address, checks passed, warning, recovery path).
- `none`: everything else. Declare it explicitly.
- A `none` tool whose core refuses some inputs until the category's destructive gate is open (an input that may discard stored data) also declares `destructive_inputs=True`, so the gate's variables are valid at startup and listed on its index entry. The tool itself stays ungated.
- Any declared class, `none` included, needs a `create`, `update` or `delete` action; registration refuses anything else. Both risk classes also require `destructiveHint=True` and a `confirm` parameter. Bypass mode never confirms them, a `preview_token` is always required, and they run only through `*_disrupt`, one at a time.
- Each server's `RISK_CLASSES` map in `categories.py` MUST list every create, update or delete tool with its class, and the manifest MUST agree with it. Add or change a class only as a reviewed edit to that map.
- Never ship a write tool before it is classified. Never defer classification to a follow-up.
- A description that says the tool erases or wipes data, or can leave a device unreachable, MUST declare the matching class.
- **Anchor:** `packages/unifi-mcp-shared/src/unifi_mcp_shared/risk_classes.py`

## Console Targeting

- Every surface (MCP servers, API server, cloud worker; the relay is a gateway, not a second model) MUST route to a console only through `unifi_core.targeting`: a `ConsoleRegistry` of `ConsoleProfile`s, and `resolve_targets` before any I/O. Never add a surface-local default console, "only one visible" shortcut, or free-text location lookup.
- One console configured: no console parameter is exposed and behaviour is unchanged.
- More than one: every request, read or write, names its console; a missing or unknown one is refused. Fan-out (`"*"` or a list of handles) is an explicit read-only form, each result row labelled with its target. A write names exactly one console.
- Read vs write comes from the declared `permission_action` and risk class (`operation_for`), never `readOnlyHint`. A tool without a declared action cannot be targeted.
- A console whose identity setup recorded is confirmed before login on every connection (`confirm_console_identity`), a lone named console included: gateways route by that identity. With more than one console every profile must carry one, and every write goes through a preview whose token is bound to its target (`targeting.preview.request_digest`).
- MCP servers: tool modules reach a console only through the runtime's console-routed managers, resolved inside the call. Never capture a per-console object at import or in a background task outside a targeted call, and never key a cache by anything but the console.
- A console's settings file holds only its connection, credentials and recorded identity. Policy, permission mode and every other server setting stay server-wide; only setup records an identity.
- A refusal carries `refused` with the contract's code (`refusal_codes`, or `preview_refusal_code` for a confirm without an accepted preview token) and, for a write, `mutation_applied: false`. Text a caller sees names a console by its handle, never by its host or identity value.
- The rules and `contract_v1.json` change together. A change to an existing case's outcome is a new contract version, which the worker implements against the same cases.
- MCP resources name their console in the URI after the scheme (`scheme://consoles/<console>/...`), resolved by `targeting.resources`. Servers register resources only through `console_resource` and hand out URIs through `resource_uri_for_call`; a resource is read from one console, never fanned out, and no resource's own URI starts with `consoles`. A consumer routing for several consoles labels results from a one-console server with `resource_uris_from_console`, never by rewriting text itself.
- Results merged across consoles are labelled with Core's rule first (incident evidence: `evidence_from_console`). The label is the only change a consumer makes; it never otherwise rewrites what a source reported.
- **Anchor:** `packages/unifi-core/src/unifi_core/targeting/rules.py`

## Golden Paths

All changes MUST follow a golden path. If no path applies, ask before inventing a new pattern.

### Add a new tool to an existing category

1. Add manager method in `packages/unifi-core/src/unifi_core/<server>/managers/<domain>_manager.py`
   - **Anchor (read-only):** `packages/unifi-core/src/unifi_core/network/managers/client_manager.py`
   - **Anchor (mutating):** `packages/unifi-core/src/unifi_core/network/managers/firewall_manager.py`
2. Add tool function in `apps/<server>/src/<pkg>/tools/<category>.py`
   - **Anchor (read-only):** `apps/network/src/unifi_network_mcp/tools/clients.py:lookup_by_ip`
   - **Anchor (mutating):** `apps/network/src/unifi_network_mcp/tools/firewall.py:create_firewall_policy`
3. Add tool name to `TOOL_MODULE_MAP` in `<pkg>/categories.py`
4. Run `make manifest`
5. Add tests in `apps/<server>/tests/unit/test_<category>.py`
6. Add `ToolAnnotations` to the `@server.tool()` decorator
7. Commit code + manifest + tests together. Plugin skill counts and generated plugin references follow the server release the plugin pins, so they stay unchanged here and change in the plugin release that moves the pin (a new category needs its reference marker section then).

### Add a new tool category

1. Create manager: `packages/unifi-core/src/unifi_core/<server>/managers/<domain>_manager.py`
   - **Anchor:** `packages/unifi-core/src/unifi_core/network/managers/routing_manager.py`
2. Add `@lru_cache` factory + alias in `<pkg>/runtime.py`
3. Create tool module: `apps/<server>/src/<pkg>/tools/<category>.py`
   - **Anchor:** `apps/network/src/unifi_network_mcp/tools/clients.py`
4. Add tool names to `TOOL_MODULE_MAP` in `<pkg>/categories.py`
5. Add category to the server's `CATEGORY_MAP` in `<pkg>/categories.py`
6. Run `make manifest`
7. Add tests, update docs and README as needed
8. Commit everything together

### Replace or deprecate a tool

Never keep a tool only because it exists. When a better design covers it, build that tool and deprecate the old one; a narrow old tool is never a reason to add a second narrow one.

1. The replacement covers everything the old tool does, and follows the pattern of its newer neighbours (`unifi_update_<thing>` with optional fields rather than one tool per field).
2. The old tool keeps working through a function both tools call. It never calls the other tool: each takes the write turn itself, so the inner one is refused. Its description becomes `Deprecated: use <tool>`, and every answer carries `deprecated` naming the replacement. Point other descriptions and docs to the new tool.
   - **Anchor:** `apps/network/src/unifi_network_mcp/tools/clients.py:rename_client`
   - A tool that never worked may have no replacement: its description becomes `Deprecated: no replacement. <what to do instead>`, and `deprecated` in its answers says the same.
3. Say it in the release notes, and open an issue labelled `deprecation` and `keeper` with the replacement, the release that added it and the earliest removal date, also in the title: 90 days after that release. Settings and API fields get one too. Keeper, our triage agent, flags it when the date has passed.
4. Remove it in the first minor release after that date, when the plugin also pins a server that has the replacement. A removed tool is a breaking change for scripts, so say so in the release notes, then close the issue. Keep core methods and models that older supported server releases import.

### Add a configuration value

1. Add default to `apps/<server>/src/<pkg>/config/config.yaml` with `${oc.env:VAR,default}` syntax
   - **Anchor:** `apps/network/src/unifi_network_mcp/config/config.yaml`
2. Add env var to `.env.example` with a comment
3. Document in README.md configuration section

### Add or modify an update tool

Update tools MUST use the fetch-merge-put pattern. The manager fetches current state, merges the caller's partial updates, and PUTs the full object. The tool layer accepts a partial dict, validates via the domain's pydantic model (`<Model>.to_controller_update`), and shows a before/after preview.

1. Manager method: fetch existing → copy → merge updates → PUT full object
   - **Anchor:** `packages/unifi-core/src/unifi_core/network/managers/network_manager.py:update_network`
2. Define or extend the pydantic model in `packages/unifi-core/src/unifi_core/<server>/models/<domain>.py`. Mark mutable fields as such (default mutability); read-only fields use `json_schema_extra={"mutable": False}`.
3. Tool function: validate the caller's partial dict via `<Model>.to_controller_update(fields)`, fetch current state for preview, use `update_preview`.
   - **Anchor (model):** `packages/unifi-core/src/unifi_core/network/models/wlans.py`
   - **Anchor (tool):** `apps/network/src/unifi_network_mcp/tools/network.py:update_wlan`
4. Tool description MUST include: "Pass only the fields you want to change — current values are automatically preserved."
5. Run `make manifest`
6. Add tests covering: partial merge preserves unmentioned fields, not-found returns False, empty update is a no-op

### Add or migrate a domain to shared field models

When a tool domain has list/create/update tools, define a shared pydantic model as the single source of truth for field names, types, and mutability. This ensures list output field names are always accepted by create/update tools — preventing silent data loss when callers round-trip fields from list output into create/update calls.

1. Create model in `packages/unifi-core/src/unifi_core/<server>/models/<domain>.py`
   - One `BaseModel` class with all fields (mutable + read-only)
   - Read-only fields marked with `json_schema_extra={"mutable": False}`
   - Export `MUTABLE_FIELDS` and `READ_ONLY_FIELDS` frozensets
   - Co-locate translation helpers: `from_controller(raw)`, `to_controller_create(model)`, `to_controller_update(fields)`
   - Models live in `unifi-core` so both the MCP tool layer and the API server can import them
   - **Anchor:** `packages/unifi-core/src/unifi_core/network/models/acl.py`
2. Refactor tool functions to derive I/O from the model
   - List/get tools: `from_controller(raw).model_dump()`
   - Create tool: build model from params → `to_controller_create()` → manager
   - Update tool: validate keys against `MUTABLE_FIELDS`, translate via `to_controller_update()` → manager
   - **Anchor:** `apps/network/src/unifi_network_mcp/tools/acl.py`
3. Manager layer is unchanged — continues to speak the controller API dialect
4. Add a field symmetry test asserting every mutable field is a create param
   - **Anchor:** `apps/network/tests/unit/test_acl_tools.py:TestListAclRules.test_list_and_create_field_symmetry`
5. Register the `(server, domain)` pair in the cross-layer symmetry test
   - The matching Strawberry type at `unifi_api.graphql.types.<server>.<domain>` must expose every pydantic `MUTABLE_FIELDS` name with a compatible type annotation
   - This catches MCP↔API drift at PR time
   - **Anchor:** `apps/api/tests/unit/test_cross_layer_symmetry.py`
6. **If the change touches the API surface** (a Strawberry type, resolver field, REST route, or serializer), regenerate the API artifacts. These are **NOT** produced by `make manifest` — there is no make target for them, so it is easy to miss and the drift gates then fail at PR time:
   - `apps/api/src/unifi_api/graphql/schema.graphql` (GraphQL SDL), `apps/api/openapi.json`, and **both** docgen reference docs `apps/api/docs/graphql-reference.md` AND `apps/api/docs/openapi-reference.md` (the REST-endpoint reference)
   - Regen: SDL via `print(str(schema))`; openapi via `app.openapi()`; **both reference docs at once** via `python -m unifi_api.graphql.docgen` (it writes graphql-reference.md AND openapi-reference.md — calling only `render_reference()` misses the REST one). Exact commands are in the drift gates' docstrings (`apps/api/tests/graphql/test_sdl_drift.py`, `test_openapi_drift.py`, `test_docs_drift.py`)
7. Run `make manifest`
8. Commit model + refactored tools + tests together

### Modify the permission system

1. Shared logic: `packages/unifi-core/src/unifi_core/policy_gate.py`
2. Server-specific categories: `CATEGORY_MAP` in the app's `categories.py`
3. Enforcement: `permissioned_tool` decorator in the app's `main.py`
4. Policy gates configured via `UNIFI_POLICY_*` env vars (no config.yaml section)
5. Tests in `packages/unifi-mcp-shared/tests/` and `apps/<server>/tests/unit/`

### Add shared functionality

1. Choose package: `unifi-core` (controller abstractions, no MCP dependency) or `unifi-mcp-shared` (MCP utilities)
2. Add module to `packages/<pkg>/src/<pkg_name>/`
3. Add tests in `packages/<pkg>/tests/`
4. Run `make core-test` or `make shared-test`

## Quality Gates

A change is not done unless ALL pass:

```bash
make pre-commit   # format + lint + sync-skills + test
```

### Tool Changes Checklist

- [ ] Follows anchor pattern (thin wrapper, delegates to manager)
- [ ] Returns standardized `{"success": bool, ...}` response
- [ ] Added to `TOOL_MODULE_MAP` in `categories.py`
- [ ] `make manifest` run and manifest committed
- [ ] If the change touches the API surface (Strawberry type / resolver / route / serializer): `apps/api/src/unifi_api/graphql/schema.graphql`, `apps/api/openapi.json`, and BOTH docgen docs `apps/api/docs/graphql-reference.md` + `apps/api/docs/openapi-reference.md` (run `python -m unifi_api.graphql.docgen` to regenerate both) regenerated and committed — NOT covered by `make manifest`; the `test_sdl_drift` / `test_openapi_drift` / `test_docs_drift` gates enforce them
- [ ] Mutating tools implement preview-then-confirm
- [ ] Tools returning raw controller secrets redact at the boundary according to response policy (see Response redaction pattern)
- [ ] Permission category and action set via decorator kwargs
- [ ] `ToolAnnotations` added
- [ ] Tests cover success, error, and permission denial paths
- [ ] Works in all three registration modes (lazy, eager, meta_only)

### Configuration Changes Checklist

- [ ] Default in `config.yaml` with `${oc.env:VAR,default}`
- [ ] `.env.example` updated
- [ ] README.md configuration table updated

### Test Isolation

- Tests MUST NOT reach a real controller. Use loopback stubs or mocks.
- Every pytest suite's `conftest.py` MUST load `testsupport/unifi_test_guard.py` before importing code under test; unittest suites run through `testsupport/run_unittest.py`.
- Fixture controller hosts MUST use TEST-NET (`192.0.2.0/24`), never private-range or real gateway addresses.
- Tests that need a real login or reconnect path MUST opt in with `@pytest.mark.real_reconnect` and mock the transport.

### Test Behavior, Not Code

A test states what a caller gets, so it still holds after the code underneath is rewritten.

- Tests MUST call the public entry point (a tool, a route, a manager's public method) and assert the answer, the error, or the request the console received. A mock's call count alone is not an assertion of behavior.
- Tests MUST NOT replace or assert private attributes and helpers when a loopback console (`testsupport/`) can produce the same situation.
- Fake console replies MUST have the shape of a real, sanitized reply, never one derived from our own models or code.
- A bug fix MUST include a test that fails without the fix and describes the symptom, and its PR MUST say how the bug got in and why no check caught it.
- Before merging a bug fix, look for the other causes of the same symptom and for the same pattern in the other products. Fix them, or file them with a link.

### Test Assertions

Branch coverage cannot see a weakened assertion; these rules guard what it misses.

- A test that loops over a returned collection MUST first assert its length (or compare the whole collection), so an empty result fails.
- An expected value MUST NOT be the same mutable object passed into the code under test; use an independent literal or `copy.deepcopy` taken before the call.
- A test MAY be deleted only when a kept test asserts the same thing on the same input. A broader end-to-end test, a different input, or empty data does not count.
- Folding tests into `@pytest.mark.parametrize` MUST keep every original's inputs and every assertion; where one shared body cannot, leave the test unfolded.
- A pass that deletes or folds tests at scale follows the `test-pruning` skill (`.agents/skills/test-pruning/`).

### Version and Manifest Rules

- Version is derived from git tags via `hatch-vcs`. MUST NOT manually edit version in `pyproject.toml`.
- Before release tags, update downstream `pyproject.toml` dependency ranges when a downstream package requires newly tagged `unifi-core` or `unifi-mcp-shared` code; pip only installs versions allowed by the published wheel metadata.
- Plugins carry independent semantic versions in their Claude/Codex manifests, never in marketplace entries. Every shipped-file change under `plugins/<name>/` MUST bump that plugin in the same PR; a plugin release is that bump merging to `main`. `make check-plugin-versions` and `make check-plugin-tool-refs` enforce versions, pins and tool references against the pinned release. Bump sizes, writebacks, client updates and release rules live in `monorepo-release-pipeline` (Procedure E).
- Each app's `tools_manifest.json` MUST be regenerated (`make manifest`) and committed before release.
- Logic the worker needs from Core (targeting rules, evidence validation, combination and console labelling) is defined in Core and mirrored in the worker, never invented there. The mirror is held to Core-generated cases or fixtures byte for byte; change Core first and regenerate them.
- The Cloudflare worker lives in `apps/worker/` as a self-contained Node/TypeScript app. It is intentionally excluded from the uv workspace and released from `worker/v*` tags via npm; run `make worker-check` for focused worker changes and root `make check` before merging worker or relay protocol changes.

## Patterns

### Silent-drop mitigation (#138)

All three app servers run on `StrictKwargFastMCP` (a `FastMCP` subclass in `packages/unifi-mcp-shared/src/unifi_mcp_shared/strict_dispatch.py`) that intercepts incoming `tools/call` requests and rejects unknown top-level kwargs against `tools_manifest.json` BEFORE pydantic's `extra="ignore"` can silently drop them. Schema-dict drops (free-form `*_data` dicts) are independently caught by `additionalProperties: false` from #206. Do not bypass this wrapper; do not patch FastMCP internals to achieve the same effect. The wrapper retires when upstream lands `extra="forbid"` on FastMCP's tool arg models — at that point `StrictKwargFastMCP` becomes a no-op guard and can be removed cleanly.

- **Anchor:** `packages/unifi-mcp-shared/src/unifi_mcp_shared/strict_dispatch.py`

### Response redaction (#348)

Secret-bearing response fields are redacted at egress boundaries, NOT in domain models — `from_controller` and friends carry real values. Sensitivity is decided by key name in `packages/unifi-core/src/unifi_core/redaction.py` (`is_sensitive_key` / `redact_sensitive_fields` / `redact_value`); policy is resolved centrally by `packages/unifi-core/src/unifi_core/policy.py` (`should_redact_sensitive_fields`) and exposed to MCP apps through `packages/unifi-mcp-shared/src/unifi_mcp_shared/response_policy.py`. Redact once per surface — MCP tool returns, the REST serializer, GraphQL types, SSE frames, and diagnostics — using `redact_sensitive=True` by default. Raw secret values are enabled only by response policy (`UNIFI_REDACT_SENSITIVE_FIELDS=false` or a server-specific override such as `UNIFI_NETWORK_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_PROTECT_REDACT_SENSITIVE_FIELDS=false`, `UNIFI_ACCESS_REDACT_SENSITIVE_FIELDS=false`, or `UNIFI_API_REDACT_SENSITIVE_FIELDS=false`); do not add per-tool/request opt-out arguments. Redacted values surface as the marker `***REDACTED***`; write-back of the marker is rejected centrally in `StrictKwargFastMCP.call_tool` (MCP) and `dispatch_action` (API) — do NOT add per-tool marker checks.

- **Anchor:** `packages/unifi-core/src/unifi_core/redaction.py`

### Extension Over Patching

- Prefer adding new tool modules and managers over modifying existing ones
- New tool categories get their own manager + tool module (vertical slice)
- Fix root causes, not symptoms

### Conflict Resolution

- Consult the anchor files in Golden Paths when unsure which pattern to follow
- If no anchor applies, ask before inventing a new pattern
- If adopting a genuinely new pattern, update this rules file first

### Plan First

Before non-trivial changes, produce a short plan covering: approach, impacted files, which anchors apply, new tests needed, verification steps.

**Skip the plan only when all are true:** single-file edit, no new behavior or tools, no config/permission/schema changes, no new tests.

<!-- myco:managed:start -->
## Myco Managed Guidance

- When `capture.ignore_plan_dirs_in_git` is enabled, custom directories in `capture.plan_dirs` may be intentionally gitignored after capture into Myco.
- Do not force-add files from intentionally gitignored custom plan directories unless the user explicitly asks.
- When orienting in this codebase — finding a feature, locating files relevant to a change, or understanding an unfamiliar subsystem — use Myco first: call `myco tool call myco_cortex --json --input '{"op":"canopy_map"}'` as the CLI path, or `myco_cortex({"op":"canopy_map"})` via MCP when the host exposes Myco tools cleanly, before falling back to Glob/Grep.
<!-- myco:managed:end -->
