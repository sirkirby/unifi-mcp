# AGENTS.md — UniFi MCP Relay Worker

> Worker app rules. These rules apply inside `apps/worker/` in addition to the
> repository root `AGENTS.md`.

---

## 1. Project Identity

**UniFi MCP Relay Worker** is a CLI + Cloudflare Worker that relays MCP (Model Context Protocol) tool calls between cloud AI agents and locally-hosted UniFi MCP servers through a secure WebSocket relay.

Two workspaces live in one repo:

| Workspace | Language | Path | Purpose |
|-----------|----------|------|---------|
| **CLI** | Plain ESM (`.mjs`) | `bin/`, `src/`, `test/` | Deploys/manages the Worker via Wrangler |
| **Worker** | TypeScript (strict) | `worker/` | Cloudflare Worker + Durable Object relay |

---

## 2. Non-Goals

- This is NOT a general-purpose MCP framework. Do not add plugin systems, extensibility hooks, or abstract base classes.
- This is NOT a UniFi controller. The relay forwards tool calls — it MUST NOT implement UniFi business logic.
- Do not add a build/transpile step to the CLI. It ships as plain `.mjs` — no TypeScript, no bundler.
- Do not merge the CLI and Worker `node_modules`. They are intentionally separate (`npm ci` at root and `cd worker && npm ci`).

---

## 3. Architecture Invariants

### 3.1 Workspace Boundary

- CLI code MUST be plain ESM in `.mjs` files under `src/` and `bin/`.
- Worker code MUST be TypeScript in `.ts` files under `worker/src/`.
- The CLI MUST NOT import from `worker/`. The Worker MUST NOT import from `src/`.

### 3.2 Worker Structure

- `worker/src/index.ts` — HTTP fetch handler and routing. All inbound requests enter here.
- `worker/src/relay-object.ts` — Durable Object (`RelayObject`). Owns SQLite state and WebSocket management.
- `worker/src/oauth.ts` — OAuth routing, provider configuration, browser consent and exchange checks. The outer Worker owns exact paths, methods, Origin and CORS.
- `worker/src/oauth-state.ts` — SQLite pairing, grant, redemption, rate limit and reconciliation logic owned by the singleton RelayObject.
- `worker/src/home-codes.ts` — One-time codes that link a home to a location: issue, void, rate limits and redemption, in SQLite owned by the singleton RelayObject.
- `worker/src/home-page.ts` — A home's control page for its owner who is away: the page's files, and a Durable Object (`HomePage`) per location that passes questions to that home. It decides nothing about who gets in and MUST NOT answer with CORS headers or accept an agent, admin or OAuth credential. All it stores is the random turn of the last connection, so it can tell a home that comes back whether anyone else was connected as it in between. Every connection it accepts MUST get a new turn before anything is sent on it, and only that connection is told. It asks the singleton for every question whether the connected token still belongs to that home. `worker/src/page-files.json` is a copy of the page in `apps/home`, made by `make worker-page`; never edit it. A release with a newer page MUST still work with every home that has the page's `API` number.
- `worker/src/mcp-handler.ts` — MCP JSON-RPC dispatch. Pure function, no side effects beyond calling the `RelayStub` interface.
- `worker/src/auth.ts` — Token generation, hashing, and validation. All auth primitives live here.
- `worker/src/access.ts` — What a connection may do: `look`, `change` or `disrupt`. It owns the order, the numbers stored in the `read_only` columns, `level` and `read_only` in admin requests and answers, and `mayRun`. Every listing and every call path MUST ask `mayRun`; never compare levels or annotations elsewhere. An unknown stored number only looks, and a number an earlier Worker would misread must narrow, never widen.
- `worker/src/cors.ts` — The API allowlist is `CORS_ALLOWED_ORIGINS`. API responses MUST take CORS headers from `corsHeaders`. An unset or empty allowlist echoes any Origin. A configured list allows only its entries.
- `worker/src/types.ts` — All TypeScript interfaces and protocol constants. Shared types MUST be defined here, not inline.

New Worker source files SHOULD be added to `worker/src/` only when they represent a clearly distinct concern. Do not fragment into deep directory trees.

### 3.3 CLI Structure

- `bin/cli.mjs` — Entry point. Parses args and dispatches to command modules. MUST NOT contain business logic.
- `src/commands/*.mjs` — One file per CLI command. Each MUST export a `run(options)` function.
- `src/lib/*.mjs` — Shared utilities (config, API helpers, Wrangler wrappers, display, tokens, prerequisites).
- `src/commands/connect.mjs` — The guided path for new users, one module per step in `src/connect/`: `relay.mjs` (the relay is there, current and allows sign-in), `home.mjs` (a home code and the device that used it), `bots.mjs` (add a bot, or change what one may do). Keep a question in the step it belongs to. It reuses `install` and `oauth enable`, asks before every deploy or replacement, can be stopped and rerun at any point, and never prints an agent, admin or relay token. It deploys only to the account the person confirmed (`account_id` in the config), and never decides by itself that a new home is the person's: it asks, and the relay keeps the home from bots until then. `pending_home` in the config only remembers an unused code. `src/lib/bots.mjs` holds the steps per bot; add only steps that have been followed to a working connection.
- `src/commands/oauth.mjs` — `oauth enable|disable|status|pair|grants|access <key> look|change|disrupt|revoke <key>`. `src/lib/access.mjs` holds the levels and their wording. Pass positional arguments through the entry point. Print a pairing code once to the operator and never save it.
- Config version 2 adds `oauth.enabled`, `oauth.public_origin` and `oauth.kv_namespace_id`. Load version 1 as OAuth off and migrate on save. Keep the namespace ID through interrupts and disable. Only destroy deletes the namespace.
- Ask `isCurrent` whether the deployed relay can do what the CLI needs, never by trying a route to see if it is there (`deleteLocation` is older than this and keeps its own check). Every deployment goes through `checkRemoteOAuth`, which refuses to replace a relay that reports a later version. `admin_api` is only for what the relay can do. When the CLI starts to rely on something new in the admin API, raise `ADMIN_API` in `worker/src/types.ts` and `NEEDS_ADMIN_API` in `src/lib/api.mjs` together.
- After a deployment, wait with `untilDeployed` for the relay to answer as the new version before relying on it, and wrap repeatable admin requests in `patiently`. Cloudflare restarts the relay object on every deployment and can keep an old one for minutes.
- Every deployment MUST use `deploymentOptions` in `src/lib/wrangler.mjs`. Deploy the binding before enabling. Revoke through the disable route before removing the binding. Confirm a fresh Worker name is unused. Check deployed OAuth state before upgrades, forced installs, observability changes and OAuth enablement. Only a saved deployment may treat a missing status route (404) as pre-OAuth.

### 3.4 Authentication

- Public endpoints are `/health` and, only when configured and enabled, OAuth discovery, `/authorize`, `/token` and `/register`. The provider validates OAuth clients and browser consent. OPTIONS preflight needs no credentials. `/enroll` authenticates with a home code in its body. All other public routes require Bearer authentication.
- `/enroll` is for devices, not browsers: refuse any request with an Origin, and never send CORS headers. Read at most 1,024 bytes. Count every attempt per address and overall before looking at the code, and answer an unknown, used or expired code identically. Pass the Durable Object only the body and a hash of the caller's address.
- Follow a home code by its `id` and a pairing by its `pairing_id`, never by a name or by what is connected: a device chooses its own name, and an old device can reconnect at any time.
- Store only the SHA-256 hash of a home code. Use the code and save the relay token in one transaction. Void a home's unused code whenever that location is made, renamed, removed or given a new token. A code never replaces a linked home unless the administrator asked for that when making it.
- A home that used a code stays held (`locations.pending_link`) until an administrator confirms that link. Until then no call reaches the device and `storeCatalog` keeps nothing it says. Its home still counts in routing and preview rules, as an offline home does: never leave it out of those, or a call meant for it can land on another home.
- `/authorize` is a browser navigation surface. Never send CORS headers on it. GET allows cross-origin navigation. POST requires an Origin exactly matching `OAUTH_PUBLIC_ORIGIN`, independent of the API allowlist.
- `/api/*` requires `ADMIN_TOKEN`, including OAuth administration. `/ws` requires a relay token.
- `/oauth/mcp` accepts only a provider-verified access token for the canonical resource with scope `mcp`. Pass only the verified grant key from provider props to the private Durable Object route. Never forward external requests to private routes.
- The Durable Object MUST check enabled state and grant admission on exchange, refresh and every OAuth MCP call. Resolve the active record to an explicit `AgentScope` with principal `oauth:<grant key>` for every listing, tool, batch, resource, timeline and preview. Never default an OAuth request to full scope. Agent token changes are independent of grants.
- Store only SHA-256 hashes of pairing codes and refresh tokens. Track issuance and redemption separately. Track each replacement against its parent. A retry is valid only within 60 seconds of first redemption and before any replacement is redeemed. A provider rejection with `invalid_grant` revokes the local grant only for a refresh token we issued.
- A pairing defaults to `look`. Consume it and create the pending grant in one transaction before completing authorization.
- `/mcp` accepts the static `AGENT_TOKEN` (full scope) or a scoped agent token from the `agent_tokens` table. The Durable Object resolves the bearer to an `AgentScope` before parsing the body, and every tool listing and routing path MUST take that scope. A new route to a relay client that skips it is a scope bypass.
- Token comparison MUST use the constant-time `timingSafeEqual` function from `worker/src/auth.ts`.
- Relay tokens and scoped agent tokens MUST be stored as SHA-256 hashes (via `hashToken`), never plaintext.
- The CLI config file (`~/.unifi-mcp-worker/config.json`) MUST be written with mode `0o600` and its directory with `0o700`.

### 3.5 Protocol

- The relay uses JSON-RPC 2.0 for the MCP interface (POST `/mcp` and `/oauth/mcp`).
- `MCP_SUPPORTED_PROTOCOL_VERSIONS` in `worker/src/types.ts` defines the supported MCP revisions. Initialize returns the requested revision if supported and the newest supported revision otherwise.
- On both MCP routes, GET and other unsupported methods return 405 with `Allow: POST, OPTIONS`. The CORS preflight continues to handle OPTIONS.
- On either MCP route, other than OPTIONS, a present Origin outside a configured allowlist returns 403 before authentication or body handling.
- After bearer authentication, an unsupported `MCP-Protocol-Version` returns 400 with a JSON-RPC error. An absent header defaults to `2025-03-26`.
- WebSocket messages between relay clients and the Durable Object use the typed message format defined in `worker/src/types.ts` (`InboundMessage`, `OutboundMessage`).
- Protocol constants (`PROTOCOL_VERSION`, `TOOL_CALL_TIMEOUT_MS`, etc.) MUST be defined in `worker/src/types.ts`, not hardcoded elsewhere.

### 3.6 Durable Object

- The relay uses a singleton Durable Object (`env.RELAY.idFromName("singleton")`).
- The Durable Object uses SQLite for persistent location/token storage (configured in `wrangler.toml` via `new_sqlite_classes`).
- The only external store is the optional `OAUTH_KV` binding. Only the OAuth provider uses it. The Durable Object owns enablement, generation, scope and immediate revocation. Reconcile through provider helpers on grant listing and alarms. Preserve pending and active grants, including during the redirect before code exchange. Revoke only grants whose local record is terminal or absent.
- Meta-tools (`unifi_tool_index`, `unifi_execute`, `unifi_batch`, `unifi_location_timeline`) are defined in `relay-object.ts` (`unifi_location_timeline` in `location-timeline-tool.json`, which repository checks read) and handled by the relay itself — they MUST NOT be forwarded to relay clients.

### 3.7 Dependencies

- The CLI has minimal runtime dependencies (`prompts`, `chalk`). Do not add heavy dependencies without justification.
- The Worker has zero runtime dependencies — only `devDependencies` for types, TypeScript, tests, Wrangler and the bundled OAuth provider.
- Worker MUST NOT add runtime `dependencies`. Cloudflare Workers bundle everything at deploy time; only `devDependencies` are appropriate.

---

## 4. Golden Paths

### 4.1 Add a New CLI Command

1. Create `src/commands/<name>.mjs` exporting `async function run(options) { ... }`.
2. Register the command in the `COMMANDS` map in `bin/cli.mjs`.
3. Add `--help` text for the command in the help string in `bin/cli.mjs`.
4. Add any new flags to the `parseArgs` options in `bin/cli.mjs`.
5. Add tests at `test/cli/<name>.test.mjs` using `node:test` and `node:assert/strict`.
6. Run `make check` to verify.

### 4.2 Add a New Worker Endpoint

1. Add the route handler in `worker/src/index.ts` following the existing `if (url.pathname === ...)` pattern.
2. All authenticated routes MUST call `validateBearerToken` before proceeding, except `/mcp` and `/ws`, validated by the Durable Object, `/oauth/mcp`, validated by the provider and the Durable Object, and `/enroll`, which takes a home code.
3. Add tests at `worker/test/<module>.test.ts` using Vitest.
4. Run `make check` to verify.

### 4.3 Add a New Meta-Tool

1. Define the `ToolInfo` constant in `worker/src/relay-object.ts` alongside the existing `META_TOOL_*` constants.
2. Add it to the `META_TOOLS` array.
3. Add the handler case in the Durable Object's tool dispatch logic.
4. Add tests at `worker/test/relay-object.test.ts`.
5. Run `make check` to verify.

### 4.4 Add a New Type or Interface

1. All shared types MUST go in `worker/src/types.ts`.
2. Import types with `import type { ... }` (not value imports) when used only for type checking.
3. Run `cd worker && npm run typecheck` to verify.

### 4.5 Modify Authentication Logic

1. All auth functions live in `worker/src/auth.ts`.
2. Token comparison MUST remain constant-time. Do not introduce early-return comparisons.
3. Tests at `worker/test/auth.test.ts` MUST cover both positive and negative cases.

---

## 5. Quality Gates

Before considering work complete, the following MUST pass:

```bash
make check
```

This runs:

| Step | Command | What it verifies |
|------|---------|-----------------|
| Typecheck | `cd worker && npm run typecheck` | Worker TypeScript compiles with `--strict --noEmit` |
| CLI tests | `npm test` | `node --test test/cli/*.test.mjs` |
| Worker tests | `npm run test:worker` | `cd worker && vitest run` |

### Test Conventions

- **CLI tests** MUST use `node:test` (`describe`, `it`) and `node:assert/strict`. No third-party test runners.
- **Worker tests** MUST use Vitest (`describe`, `it`, `expect`).
- Test files MUST mirror source files: `src/lib/foo.mjs` -> `test/cli/foo.test.mjs`, `worker/src/bar.ts` -> `worker/test/bar.test.ts`.
- Tests MUST NOT depend on network access, deployed workers, or real Cloudflare infrastructure. Run `test/*.integration.ts` in the local Workers pool with synthetic bindings and intercepted outbound requests.

### CI

CI runs on Node 22, ubuntu-latest. The pipeline is:

1. `npm ci` + `cd worker && npm ci`
2. `cd worker && npm run typecheck`
3. `npm test`
4. `npm run test:worker`

If CI fails, the PR MUST NOT be merged.

---

## 6. Release Process

Releases are tag-triggered. Do NOT manually edit `package.json` version on `main`.

1. Create and push a namespaced semver tag from the monorepo root: `git tag worker/v1.2.3 && git push origin worker/v1.2.3`
2. CI validates, tests, packs, creates a GitHub Release, and publishes to npm with provenance.
3. A post-publish job syncs the version back to `main` (`chore: sync version to X.Y.Z [skip ci]`).

---

## 7. Security Considerations

- Secrets (`AGENT_TOKEN`, `ADMIN_TOKEN`, relay tokens, scoped agent tokens) MUST NEVER appear in logs, error messages, or test output. CLI commands that rotate a secret MUST NOT print it; save it to the config file and show `maskToken`.
- The `.dev.vars` and `.env` files are gitignored and MUST remain so.
- Config files written to disk MUST use restrictive permissions (`0o600` for files, `0o700` for directories).
- Token generation MUST use `crypto.getRandomValues` (32 bytes, URL-safe base64). Short-lived pairing codes use 80 random bits encoded as grouped base32.

---

## Code Review Rules

- Flag any listing or call path that does not enforce connection access through `mayRun`.
- Flag any new endpoint that bypasses the existing authentication or enrollment checks.
- Flag changes that break compatibility between the relay and older home containers.
- Flag hand edits to `worker/src/page-files.json`, the generated copy of the home page. Change `apps/home` and run `make worker-page` instead.
