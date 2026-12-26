# UniFi MCP Relay Worker

A Cloudflare Worker that enables cloud agents to access locally-hosted UniFi MCP servers via a secure relay gateway.

---

## How It Works

Cloud agents communicate with your local UniFi MCP server through a two-leg relay:

```
Cloud Agent (Claude, n8n, etc.)
        |  HTTPS POST /mcp (agent token) or /oauth/mcp (OAuth access token)
        v
Cloudflare Worker  ──────────────────────────────────  Durable Object (RelayObject)
                                                                |
                                              WebSocket (WSS) /ws  (relay_token)
                                                                |
                                                   Relay sidecar (local network)
                                                                |
                                                MCP over HTTP to local servers
```

The Relay sidecar connects to each configured local MCP server using MCP over HTTP only.

The Durable Object persists location registrations in SQLite and maintains live WebSocket connections to one or more relay clients. When a tool call arrives from a cloud agent, the worker routes it to the appropriate relay client and streams the result back.

**Multi-location support:** Multiple relay clients can connect simultaneously, each representing a different physical location (home lab, branch office, customer site). Every call runs on a console. With one console in view a call runs there as before; with more, every call names its console in `console`, reads may fan out on request, and a change runs on exactly one console. See [Console Targeting](#console-targeting).

---

## Connect a Bot to Your Home

```bash
npx unifi-mcp-worker connect
```

This is the easiest way to start, on any computer with a browser and Node.js 22 or newer. It walks you through three things:

1. **Your relay.** It signs you in to Cloudflare and sets up this Worker in your own account. The free plan is enough. If you already have a relay, it uses that one.
2. **Your home.** Run the one Docker command on an always-on device. It publishes the setup page on port 8443. On a trusted network, open the page immediately, set its password and enter the one-time [home code](#home-codes) from your computer. The connection is outbound, so no router port forwarding is needed.
3. **Your bot.** Choose your bot and follow the sign-in steps. Grok Bot, Claude and ChatGPT use a connector form. For Muse, copy the setup message into a new chat. A bot can only look unless you choose otherwise.

You can stop at any point and run it again to carry on, add another bot or replace your home device. [Connect Your Bot](../../docs/connect-your-bot.md) shows every step.

## Quick Start

### Install

Node.js 22 or newer is required.

```bash
curl -fsSL https://raw.githubusercontent.com/sirkirby/unifi-mcp/main/apps/worker/install.sh | bash
```

Or install the CLI directly:

```bash
npm install -g unifi-mcp-worker
unifi-mcp-worker install
```

The CLI will:
1. Check prerequisites (Node.js, Wrangler)
2. Deploy the worker to your Cloudflare account
3. Generate and set authentication tokens
4. Display your tokens and next steps

A fresh install checks the Worker name in your Cloudflare account. If the
name is already in use or Wrangler cannot confirm it is available, restore
the existing config or choose a new name.

### Upgrade

```bash
unifi-mcp-worker upgrade
```

`upgrade` first checks npm for a newer CLI. If there is one, it offers to run
`npm install -g unifi-mcp-worker@latest` and then reruns the upgrade with the
new CLI. It then redeploys the Worker; tokens and configuration are unchanged.

Before an upgrade, observability change or `oauth enable`, the CLI checks
the deployed OAuth state. If OAuth is active and the saved config cannot
preserve its namespace, restore the config from the enabled installation.
An older Worker without the status route can still be upgraded with its
saved config.
Keep a private backup of `~/.unifi-mcp-worker/config.json`. It holds credentials
and the ID of the OAuth KV namespace. The CLI reads older configs with OAuth
off and writes version 2 on the next save.

If the file is missing, restore it before upgrading. A config-free `upgrade`
or `install --force` needs `--worker-name`, `--worker-url` and `--admin-token`
to check the existing Worker. It stops if OAuth is enabled or the check fails.
With a saved config, `install --force` reinstalls the same Worker, replacing its
credentials after checking OAuth. Read the new tokens from the saved config
and update the affected clients and relay. If interrupted, run `unifi-mcp-worker install`
again to resume. Use a separate `UNIFI_MCP_WORKER_CONFIG_DIR` for another Worker.

### Add a Location

```bash
unifi-mcp-worker add-location
```

### Remove a Location

```bash
unifi-mcp-worker remove-location
```

This disconnects the location's relay and its token stops working. Bots and agent
tokens limited to that location see nothing until you grant them another one.

### Manage Tokens

```bash
unifi-mcp-worker rotate-tokens
unifi-mcp-worker status
```

`rotate-tokens` asks which token to rotate: agent, admin, a location's relay
token, or all (agent and admin). Pass `--token agent|admin|relay|all` to skip
the question. In `--non-interactive` mode the default is `agent`, and a relay
rotation with more than one location needs `--location-name`.

Replacing a relay token cuts off whoever holds the old one at once, even while
connected. Do it if a relay token may have leaked, then give your relay the new one.
Look at your connections too: a relay token can [add bots to its home](#what-a-home-may-do-about-its-bots),
and those stay.

`rotate-tokens` does not print the new secret. It saves it to `~/.unifi-mcp-worker/config.json` (mode `0600`) and shows a masked value and the config key to read it from.

### Observability

```bash
unifi-mcp-worker observability            # show the saved setting
unifi-mcp-worker observability --enable   # redeploy with Workers Logs on
unifi-mcp-worker observability --disable  # redeploy with Workers Logs off
```

`install` asks whether to turn it on (`--observability` turns it on without
asking). Logs appear in the Cloudflare dashboard and are kept for 7 days.

### Remove

```bash
unifi-mcp-worker destroy
```

This deletes the Worker and its OAuth KV namespace, including a namespace retained after disabling OAuth.

---

## Configuration Reference

### Secrets

| Secret | Purpose |
|--------|---------|
| `AGENT_TOKEN` | Bearer token for cloud agents calling the `/mcp` endpoint. Grants every tool at every location; use [scoped agent tokens](#scoped-agent-tokens) for anything narrower |
| `ADMIN_TOKEN` | Bearer token required for admin API calls (`/api/*`) |

Secrets are set automatically by the CLI and can be rotated with `unifi-mcp-worker rotate-tokens`.

### Environment Variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `TOOL_REGISTRATION_MODE` | `lazy` | What the Worker's own `tools/list` returns. `lazy` (or `meta_only`) lists only the [built-in meta-tools](#built-in-meta-tools); `eager` adds every tool the caller's token can reach. A token that sees more than one location always gets `lazy` |
| `OAUTH_PUBLIC_ORIGIN` | unset | Canonical HTTPS origin. The CLI deploys this with the `OAUTH_KV` namespace when you enable OAuth. |
| `CORS_ALLOWED_ORIGINS` | unset | Comma-separated browser origins (for example `https://app.example.com,http://localhost:5173`) allowed to read Worker responses cross-origin. Unset or empty echoes any request Origin; set it to restrict browser access to the listed origins |

Variables are set in `wrangler.toml` under `[vars]` or overridden via the Cloudflare dashboard. `wrangler deploy` (and so `unifi-mcp-worker upgrade`) replaces dashboard variables with `wrangler.toml`, so set `CORS_ALLOWED_ORIGINS` as a secret, which survives deploys:

```bash
echo "https://app.example.com" | wrangler secret put CORS_ALLOWED_ORIGINS --name <worker-name>
```

Once the list is set, only an origin on it gets `Access-Control-Allow-Origin`; any other origin, a missing Origin, and the opaque `null` origin, including on a preflight, get no CORS headers and the browser refuses the response. Allowed origins may send the Streamable HTTP `Mcp-Session-Id` and `MCP-Protocol-Version` headers and read `Mcp-Session-Id` back.

The consent page uses browser navigation. It sends no CORS headers. A form
submission must come from the Worker’s own public origin, independently of
the API allowlist.

---

## API Reference

| Route | Method | Auth | Purpose |
|-------|--------|------|---------|
| `/health` | GET | None | Health check — returns `{"status":"ok"}` |
| `/mcp` | POST | `AGENT_TOKEN` or a scoped agent token | MCP JSON-RPC endpoint for cloud agents |
| `/oauth/mcp` | POST | OAuth access token for this resource with scope `mcp` | MCP JSON-RPC for connectors |
| `/.well-known/oauth-protected-resource/oauth/mcp` | GET, HEAD | Public | Discover the protected resource and authorization server |
| `/.well-known/oauth-authorization-server` | GET, HEAD | Public | Discover OAuth endpoints |
| `/authorize` | GET, POST | Browser and pairing code | Review and approve or deny a connection |
| `/token` | POST | OAuth client and grant | Exchange a code, refresh or revoke a token |
| `/register` | POST | Public | Register an OAuth client dynamically |
| `/ws` | GET | `relay_token` | WebSocket upgrade for relay client connections |
| `/api/locations` | GET | `ADMIN_TOKEN` | List registered locations and connection status |
| `/api/locations/token` | POST | `ADMIN_TOKEN` | Generate a relay token for a new location, or replace an existing one's by `location_id` or name |
| `/api/locations/:id` | DELETE | `ADMIN_TOKEN` | Remove a location, its catalog, token and connection |
| `/api/home-codes` | POST | `ADMIN_TOKEN` | Issue a one-time home code for a location |
| `/api/home-codes/:id` | GET | `ADMIN_TOKEN` | What became of a home code: `open`, `used`, `void` or `expired`, and which location used it |
| `/api/home-codes/:id/confirm` | POST | `ADMIN_TOKEN` | Let bots reach the home that used this code |
| `/api/home-codes/:id/reject` | POST | `ADMIN_TOKEN` | End an unused code, or cut off the home that used it |
| `/api/oauth/pairings/:id` | GET | `ADMIN_TOKEN` | Whether a pairing code was used, and the connection it made |
| `/api/oauth/pairings/:id/end` | POST | `ADMIN_TOKEN` | End a pairing nobody finished; a bot that has signed in stays connected |
| `/enroll` | POST | Home code in the body | Trade a home code for that location's relay token |
| `/manage/<location id>` | GET | none | The control page of a home that has turned this on. The home itself checks the passkey |
| `/manage/<location id>/...` | POST | The page's own session | What that page asks its home. Only from the page itself, about 120 a minute per address |
| `/manage/link` | GET (WebSocket) | The home's relay token | How a home connects for its control page |
| `/manage/connections` | POST | The home's relay token | What a home asks and changes about [the bots that reach it](#what-a-home-may-do-about-its-bots) |
| `/api/agent-tokens` | GET | `ADMIN_TOKEN` | List scoped agent tokens (never the secrets) |
| `/api/agent-tokens` | POST | `ADMIN_TOKEN` | Mint or rotate a scoped agent token |
| `/api/agent-tokens/<token_id or name>` | DELETE | `ADMIN_TOKEN` | Revoke a scoped agent token |
| `/api/oauth/status` | GET | `ADMIN_TOKEN` | Read enablement, binding status, generation and counts |
| `/api/oauth/enable` | POST | `ADMIN_TOKEN` | Enable OAuth after deploying the bindings |
| `/api/oauth/disable` | POST | `ADMIN_TOKEN` | Disable OAuth, void pairings and revoke grants |
| `/api/oauth/pairings` | POST | `ADMIN_TOKEN` | Issue a one-time pairing code, with an optional [`level`](#access-levels) |
| `/api/oauth/grants` | GET | `ADMIN_TOKEN` | List grants, with optional `cursor` and `limit` |
| `/api/oauth/grants/<key>` | PATCH | `ADMIN_TOKEN` | Change what an active grant may do: `{"level": "look"}`, `"change"` or `"disrupt"` ([access levels](#access-levels)) |
| `/api/oauth/grants/<key>` | DELETE | `ADMIN_TOKEN` | Revoke a single grant |

OAuth is off by default. Its public routes and `/oauth/mcp` return 404 until enabled.
Both MCP routes use the same transport and version negotiation. Their credentials are separate.

### MCP Endpoint

The `/mcp` endpoint accepts MCP JSON-RPC requests over POST. GET and other unsupported methods return 405 with `Allow: POST, OPTIONS`. OPTIONS handles CORS preflight. When `CORS_ALLOWED_ORIGINS` is configured, a present Origin outside the list gets 403 on requests other than preflight.

The endpoint negotiates MCP versions `2025-03-26`, `2025-06-18`, and `2025-11-25`. It returns the requested version on `initialize` if supported and the newest supported version otherwise. Send the negotiated version in the `MCP-Protocol-Version` header on later requests. A missing header defaults to `2025-03-26`. An unsupported header gets 400 after bearer authentication.

```bash
curl -X POST https://your-worker.workers.dev/mcp \
  -H "Authorization: Bearer <agent-token>" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

### Built-in Meta-Tools

The relay always exposes these meta-tools regardless of registration mode:

| Tool | Purpose |
|------|---------|
| `unifi_tool_index` | Find UniFi tools by category or search. Each result's `run_with` names the tool below that runs it |
| `unifi_read` | Look something up. Takes one `tool`, or up to 25 in `calls` |
| `unifi_change` | Create or edit one thing |
| `unifi_disrupt` | Delete something or interrupt service or access: a reboot, a power cut, a blocked client, an unlocked door |
| `unifi_location_timeline` | Collect bounded Network and Protect incident evidence with explicit per-source failures |

When a token reaches more than one console, name the console in `arguments.console`.

#### Access levels

You decide how far each connection may go. The relay checks this on every call,
before anything reaches your home, whatever the bot's own settings say.

| Level | What the connection may do | Tools it sees |
|-------|----------------------------|---------------|
| `look` | Only look. This is the default | The index, `unifi_read` and the timeline |
| `change` | Look and make ordinary changes, such as renaming a client | Those and `unifi_change` |
| `disrupt` | Everything your home device allows, including what can disrupt or delete | All of them |

Each level includes the ones above it. A new level holds from the connection's
next call, also for a change it had already previewed. Your home device's own
settings still apply on top.

A tool beyond the level is refused, and the answer says which level it needs.
Two things need `disrupt` even when they look like ordinary changes:

- A change that isn't on the relay's own list of ordinary changes, even if the
  server calls it ordinary. Older servers labelled some risky changes that way.
  If a new server has a change your relay doesn't know, upgrade the relay.
- A server's own execute or batch tool, because it can run anything.

Set the level with [`connect`](#connect-a-bot-to-your-home),
[`oauth pair` and `oauth access`](#connecting-chatgpt-and-claude), or the admin
API. Admin requests take `level`, or the older `read_only`, but not both.
`"read_only": true` means `look`. `"read_only": false` means `disrupt`, except
for a connection already at `change`, which it leaves there: an older CLI sends
the value again without meaning to raise it. Answers carry both fields.

#### Choosing what a bot may do

The three run tools carry MCP's read-only and destructive labels, so your
client's own controls work on them. In Claude, for example, you can always allow
`unifi_read`, be asked before `unifi_change`, and block `unifi_disrupt`. Each one
refuses tools that belong to another, and says which to use
(`refused: "wrong_tool"`).

The relay sorts a tool by what its server declares and by its own list of
ordinary changes. Reads go to `unifi_read`. A change on the list that its server
also calls ordinary goes to `unifi_change`. Everything else goes to
`unifi_disrupt`: every delete, every tool marked destructive or with a declared
risk, one that declares nothing, and a change the list leaves out, even if an
older server calls it ordinary. If two locations disagree about a tool, the more careful answer
wins. A connection lists only the tools its [access level](#access-levels) runs.

`unifi_execute` and `unifi_batch`, which ran any tool under one name, are no
longer listed. They still answer clients that use a bearer token, so existing
setups keep working, and sign-ins that only look. They are deprecated: each answer
carries a note naming the replacement, and the next major version removes them.
With [observability](#observability) on, the Worker's logs name the token that
still uses them. A signed-in client that may make changes gets
`refused: "retired_tool"`; refresh its connector to load the new tools.

All of these names belong to the relay. A server's own index, execute and batch
tools, such as `protect_execute`, are not listed and none of the three runs
them, because they would hide which tool is really being called.

The timeline tool accepts `start`/`end` with UTC offsets, exact `device_macs`
and `camera_ids`, explicit `mappings`, and `max_window_seconds`, `max_events`,
`max_calls`, `max_elapsed_ms`. `products` defaults to Network and Protect;
requested Access collection is unsupported. `location_id` selects one location by
its UUID (from the location list, not its name) and an unknown one is refused before any read;
a call reads at most 7 sources (locations × products, one Protect source per
camera ID) and refuses a larger selection before any read.

When the token reaches more than one console, the timeline names consoles like
any other read: `console` takes one console, a list, or `"*"`, and is required
(`refused: "target_required"` without it, `unknown_console` for a name it cannot
reach). `location_id` is refused (`invalid_target`) with the console names to use
instead. Each named console's Network and Protect evidence is read from the
server that serves that console for that product, so a server that serves more
than one console is collected from too; a product a console does not serve is
reported as an `unsupported` source, never left out. Only the requested
products' servers have to route, so an unnamed Protect server never blocks a
Network-only timeline. The 7-source limit counts consoles × products. Every source then carries its console in
`scope.controller_id`, and its source ID ends with `.<console>`
(`network.events.home`): each server names its sources the same way, so
evidence from different consoles combines only once it is labelled. Core
defines the labelling (`evidence_from_console`); the worker applies it to each
console's evidence and changes nothing else a server reported. One console in
view: nothing is labelled, and a `console` the caller names is still resolved
as for any read, so a name that is not that console reads nothing.
It returns `data` as the [client view](../../docs/incident-evidence.md#client-view) of one combined
[incident evidence document](../../docs/incident-evidence.md#relay-and-worker-consumers), or the whole
document with `detail: "full"`; `max_records_returned` (1 to 50, default 25) sets the citations in the view,
which fits one tool result, and `resume_after` (the view's `record_selection.next_cursor`) reads the records after it.
Check `overall`, `coverage_complete`, source outcomes and exhausted budgets;
missing or failed sources are retained. With one console in view, conflicting
source IDs fail combination. Legacy area/name filters and `start_time`/`end_time`
are no longer supported.

---

## Token Management

The CLI manages tokens automatically during `install` and `rotate-tokens`. You can also manage tokens manually via the admin API:

```bash
curl -X POST https://your-worker.workers.dev/api/locations/token \
  -H "Authorization: Bearer <admin-token>" \
  -H "Content-Type: application/json" \
  -d '{"location_name": "Home Lab"}'
```

Response:

```json
{
  "location_id": "a1b2c3d4-...",
  "location_name": "Home Lab",
  "token": "<relay-token>"
}
```

Store the `token` value securely — it is only returned once. Provide it to the Relay sidecar as `UNIFI_RELAY_TOKEN` (see the [Relay sidecar setup](https://github.com/sirkirby/unifi-mcp/tree/main/packages/unifi-mcp-relay)).

### Home Codes

A home code links a device to a location without anyone copying a relay token. Make one, type it on the device, and the device trades it for the token:

```bash
curl -X POST https://your-worker.workers.dev/api/home-codes \
  -H "Authorization: Bearer YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"location_name": "Home"}'
```

The answer holds the `code` (`HOME-XXXX-XXXX-XXXX-XXXX`), when it expires and an `id`. The `id` is not secret: `GET /api/home-codes/<id>` says whether the code was used and by which location, for a day after it ends. A code works once, for one hour, and only for that location. A new code for the same location voids the one before. The Worker stores only its hash.

If the location exists, the answer is `409`: linking a new device replaces the token and disconnects the old device. Send `"replace": true` to go ahead. Nothing changes until the code is used. A code also stops working when its location is added, renamed, removed or given a new token some other way.

**A home that used a code is held back until you confirm it.** Its device connects, and the location list shows `awaiting_confirmation`, but no call reaches it and the relay keeps nothing it says. A home you are replacing looks offline until then. Check that your own device says "Connected", then confirm:

```bash
curl -X POST https://your-worker.workers.dev/api/home-codes/<id>/confirm -H "Authorization: Bearer YOUR_ADMIN_TOKEN"
```

If it was someone else's device, send `reject` in place of `confirm`. The device is cut off, and a location the code added is removed. `unifi-mcp-worker connect` does all of this for you.

The device sends `{"code": "..."}` to `/enroll` and gets `location_id`, `location_name` and `token` once. A device can bring its own `token`, 32 random bytes in URL-safe base64: asking again with the same code and token gets the same answer until you confirm the home, so a lost answer costs nothing. A code that is wrong, used or expired gets the same `403`. Each address may try 10 times a minute, and all addresses together 100. Browsers are refused.

### The Home's Page From Away

A [home container](../home/README.md#from-away) can let its owner open its control page through this relay, with a passkey. The owner turns that on at home. The Worker serves the page and passes on what it asks; the home decides who gets in, and nothing that signs in to the relay works there: no agent token, connected app or admin token.

This uses a second Durable Object class, `HomePage`, with one object for each home. The upgrade adds it, and Cloudflare does not roll a Worker back past that: to use an earlier release again, you would have to remove the relay and set it up anew.

### What a Home May Do About Its Bots

A home can ask the relay, with its own relay token, which bots and access keys reach it. It can change what a bot may do, rename it, shut a bot or key out, and make a pairing code for a new bot. This is for its owner, on the home's control page.

- **One home on the relay:** it has a say in every connection. A level it sets for one that reaches all homes also counts for a home you add later. Each home still has its own limit, and starts with only looking.
- **Several homes:** each has a say only in the connections that reach it alone. It sees the ones it shares with other homes, and only the admin API changes those.
- **What a home adds reaches only that home.**
- **Not from there:** other homes, `AGENT_TOKEN`, turning sign-in on or off, and anything else the admin API does.

So keep a home's relay token as safe as a key to that home. Someone who has it can connect a bot of their own to it, within the limits set on the home itself. If one leaks, replace it. That also ends the codes it made and any bot still signing in with one. Then remove the connections you do not know: those stay.

### Homes Without Console Names

One home works without names for its consoles. Once your relay has two homes, every console needs a name and a recorded identity so a call can't reach the wrong one. Until then, bots that see both homes are refused by the servers without them. The [home container](../home/README.md) names its consoles during setup. Servers you run yourself, for example with Docker Compose, have no names unless you set them.

`connect` warns you before it adds a home beside one like that. You can:

- **Replace the older home.** Run `connect` and give the new device the same name. The older one is disconnected.
- **Name its consoles.** Set `UNIFI_<PRODUCT>_CONSOLE_NAME` and `UNIFI_<PRODUCT>_CONSOLE_IDENTITY` on each server, with the same name and identity for servers that share a console, and restart them. This reads an identity, and sends no login:

  ```bash
  docker compose exec <service> python -m unifi_core.targeting.read_identity --host <console address>
  ```
- **Limit each bot to one home** with `unifi-mcp-worker oauth pair --locations <name>`.

### List Registered Locations

```bash
unifi-mcp-worker status
```

Or via the admin API:

```bash
curl https://your-worker.workers.dev/api/locations \
  -H "Authorization: Bearer <admin-token>"
```

Response includes `connected: true/false` indicating whether the relay client WebSocket is currently active, the `consoles` each location serves (name, server, and whether its identity is recorded), and `configuration_problems`: why calls to a location's consoles are refused and the setup command that fixes it. `console_mode` is `single` or `multi` for a token that sees every location.

### Scoped Agent Tokens

`AGENT_TOKEN` grants every tool at every location. To give an agent less, mint a scoped agent token with the admin API. It only looks unless you pass another [`level`](#access-levels), and covers every location unless you list some:

```bash
curl -X POST https://your-worker.workers.dev/api/agent-tokens \
  -H "Authorization: Bearer <admin-token>" \
  -H "Content-Type: application/json" \
  -d '{"name": "dashboards", "level": "look", "locations": ["Home Lab"]}'
```

Response:

```json
{
  "token_id": "e5f6a7b8-...",
  "name": "dashboards",
  "level": "look",
  "read_only": true,
  "locations": ["a1b2c3d4-..."],
  "token": "<agent-token>"
}
```

`locations` takes location names or IDs and stores IDs; an unknown location is refused. The `token` is returned only once and stored as a SHA-256 hash. Use it as the agent's bearer on `/mcp` exactly like `AGENT_TOKEN`. Minting the same `name` again rotates its secret and replaces its scope. Revoke it with `DELETE /api/agent-tokens/<token_id or name>`.

The Worker enforces the scope itself, before a call reaches a relay client:

- **Look:** only tools a location registers with `readOnlyHint: true`, and that no location declares a write (`permission_action` create, update or delete), run. Any other tool returns an error, whichever relay tool it is called through, as does a read fan-out where one target annotates the same tool as a write.
- **Change:** also the tools `unifi_change` runs. See [access levels](#access-levels).
- **Lists:** `unifi_tool_index` and the `eager` tool list show only the tools the token's level runs.
- **Locations:** the token sees and calls only its locations and their consoles. Tools registered elsewhere read as not found, a `__location` outside the scope is refused, a console outside the scope is unknown, `"*"` fans out only within the scope, and `unifi_location_timeline` reads only those locations. A token that reaches one console routes like a single-location deployment, so calls need no `console`.

The levels depend on how each server labels its tools, so keep the LAN servers' own permission settings as the second layer.

---

## Connecting Cloud Agents

Use a client that supports MCP JSON-RPC over HTTP POST and a custom bearer authorization header:

- **Endpoint:** `https://your-worker.workers.dev/mcp`
- **Auth:** `Authorization: Bearer <agent-token>` (`AGENT_TOKEN` or a [scoped agent token](#scoped-agent-tokens))
- **Transport:** HTTP POST (standard MCP JSON-RPC)

Configure the bearer header explicitly in your client. MCP support alone does not establish compatibility with this relay's authentication and transport.

### Connecting ChatGPT and Claude

Start with a deployed Worker and a connected relay. Run these commands where
you installed the Worker. Use a separate code for each connection.

```bash
unifi-mcp-worker oauth enable
unifi-mcp-worker oauth pair --name "Home assistant"
```

The first command creates a KV namespace, deploys the binding and enables
OAuth. Copy the printed connector URL, such as
`https://relay.example.com/oauth/mcp`. Use the exact origin printed by the
CLI, including your custom domain if configured. The second command prints
a one-time code that expires in 10 minutes. Keep it out of chats and logs.

1. Add the server in your client. Your workspace may require an administrator.
   - **[ChatGPT](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)** — Open **Plugins → Add → Add custom MCP server**, name it and enter the connector URL under **Connection**. ChatGPT discovers the OAuth settings and selects OAuth. Accept the warning, select **Create as a plugin**, then **Continue**.
   - **ChatGPT desktop app and Codex** — Under **Plugins → MCPs**, add a custom MCP with type **Streamable HTTP** and the connector URL. Leave the bearer token and headers empty. Save, then select **Authenticate** on the server. From a terminal, `codex mcp login <name>` does the same.
   - **[Claude](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)** — Open **Connectors → + Add → Add custom connector**, paste the connector URL, add it and choose **Connect**. Its tools appear under the name you gave the connector.

   Each client registers itself by publishing its own client metadata (CIMD),
   so you never enter a client ID or secret.
2. The client opens your Worker’s `/authorize` page. Check the address before
   pasting the pairing code. Select **Review access**.
3. Verify the client ID, the publishing domain or self-asserted client name,
   the redirect hostname, the locations and what the client may do. A loopback
   redirect sends access to a local app. Deny unexpected requests.
4. Select **Approve** to return to the client. The client exchanges the
   authorization code with the Worker and discovers tools. Try a read such
   as listing devices. If the pairing code expired, run `oauth pair` again.

A paired client can only look, at all locations. To narrow it, pass
`--locations home,office` with comma-separated location names or IDs. To let it
do more, add `--level change` or `--level disrupt` ([access levels](#access-levels)).
`--allow-writes` still works and means `--level disrupt`.

```bash
unifi-mcp-worker oauth status
unifi-mcp-worker oauth grants
unifi-mcp-worker oauth access <key> look      # or: change, disrupt
unifi-mcp-worker oauth revoke <key>
unifi-mcp-worker oauth disable
```

`oauth access` changes what one connection may do from its next request,
without signing in again. A client may need its connector refreshed before it
shows the tools for making changes. `change` covers ordinary changes only; use
`disrupt` for everything your home device allows. Use the grant key from
`oauth grants` to stop one connection on its next request. Rotating agent tokens leaves OAuth
grants intact. Access tokens last an hour. A grant renews itself while its
client uses it and ends after 30 days without use. Pair again when needed.

`oauth disable` revokes all grants and voids unused codes before redeploying
without the binding. It keeps the namespace for reuse. Enabling again does
not restore old access. If enable or disable is interrupted, check
`oauth status` and rerun the same command to finish.

### Console Targeting

Every call runs on a console. A relay registers each local server with the
consoles it serves, as the server publishes them in its tool index: a
multi-console server lists each console's name and recorded identity, a server
whose own console is named (`UNIFI_<PRODUCT>_CONSOLE_NAME`) lists that one, and
a server that names none is one console named after its location. Network and
Protect (or any two products) that publish the same name and identity at one
location are one console. A product named after its location is never the same
console as a published one, even when the names match, and products that all
publish none at one location are one console between them.

**One console in view** (one location whose products all publish the same
console name and identity, or all publish none; or a token scoped to such a
location): nothing
changes. Calls name no console and run there; a `__location` naming that
location's ID is still accepted. A server or relay from before console
targeting gets every argument, `console` included, exactly as before. Every
result now carries `target` with the `console`, `location_id` and
`location_name` it ran on.

**More than one console in view:** every call names its console in the tool's
arguments, as `unifi_tool_index` and the `eager` tool list show (`console`,
required, listing the consoles that serve the tool):

```json
{ "tool": "block_client", "arguments": { "console": "home", "mac": "aa:bb:cc:dd:ee:ff" } }
```

- A read takes one console, a list (`["home", "lake"]`), or `"*"` for every
  console with the tool; a list or `"*"` returns one entry per console in
  `results`, each with its `location_id`, `location_name`, `console` and
  `success` (false when the console could not be reached or its own call
  failed). `consoles_total` and `consoles_succeeded` count them, as the MCP
  servers do for their own fan-out.
- A change (`permission_action` create, update or delete, from the server's
  tool index) takes exactly one console. A list or `"*"` is refused.
- A change runs only after its own preview: call it with `confirm: false`,
  then repeat the same arguments with `confirm: true` and the `preview_token`
  from that response (the tool's schema lists `preview_token` for every change
  that can be previewed). That token is always the worker's (prefixed `wpt_`):
  single use, valid for 5 minutes, and bound to the tool, the arguments, the
  console it ran on (its recorded identity and default site included, so a
  re-registration that changes either refuses it) and the agent token that
  asked. When the server issues a
  preview token of its own, the worker keeps it sealed with the worker token,
  never returns it, and forwards it to the server with the confirm, so the
  server checks it too. A confirm without a worker token (a server's own token
  included), or with one issued for a different request, is refused
  (`preview_required`) before anything is sent, and a presented worker token is
  spent either way. A change whose tool takes no `confirm` cannot be previewed
  and is refused.
- A tool whose server declares no action is refused (`unclassified_tool`):
  upgrade the server and the relay.
- Each console name must be unique across everything a token sees (a name at
  two locations is a configuration problem even when they serve different
  tools), one identity cannot carry two names, and each console needs a
  recorded identity. A server or relay from before console targeting is refused
  until upgraded. A configuration problem refuses the calls that could reach
  it (`refused: "console_configuration"`) with the fix, and the location list
  reports it. Nothing is guessed.
- `confirm` passes through unchanged, and `preview_token` reaches the server
  only as the server's own token on a confirmed change. A server that serves
  more than one console receives `console`, any other server does not. With
  one console in view, every argument passes through as before.

A refusal is `{ "success": false, "error": "...", "refused": "<code>" }` with
the targeting contract's code (`target_required`, `unknown_console`,
`fan_out_write`, `invalid_target`, `unclassified_tool`), `console_configuration`
or `preview_required`; a refused change also carries `mutation_applied: false`.
Nothing is sent until the whole call resolves.

#### Breaking change for multi-location tokens

Before console targeting, a token that saw several locations fanned reads out
to all of them implicitly and sent a write wherever `__location` pointed. Both
are gone: a call without `console` is refused (`target_required`),
`__location` is refused with the console names to use instead, and a change
needs its own preview first.

From 1.9.0 the same holds for `unifi_location_timeline`. In 1.8 a token that
reached more than one console collected the timeline from one location named in
`location_id`; that is now refused (`invalid_target`). Name the consoles in
`console` instead: one, a list, or `"*"`.

Each console a multi-location token sees also needs a name and a recorded
identity. Upgrade the relay sidecar and every server, then, on each location's
server, run its setup once for each product there:

```bash
set-env.sh --target <target> UNIFI_<PRODUCT>_CONSOLE_NAME=<name>
```

`<PRODUCT>` is that server's product (`NETWORK`, `PROTECT`, `ACCESS`, `DRIVE`,
`INNERSPACE`); the refusal and the location list name the right one. When two
products at a location reach the same physical console, give both the same
name: the same name and identity join them into one console. Setup reads and
records the console's identity; restart the server and the relay registers the
name at its next catalog refresh. A server configured only by environment sets
`UNIFI_<PRODUCT>_CONSOLE_NAME` and `UNIFI_<PRODUCT>_CONSOLE_IDENTITY`, read with
`python -m unifi_core.targeting.read_identity --host <console>`.
`GET /api/locations` lists what is still missing per location.

The same applies to one location where one product names its console and
another does not: that is two consoles until both carry the same name.

### MCP Resources

From 1.10.0 the worker serves the MCP resources its locations' servers offer
(Protect events and camera snapshots, Access events, InnerSpace plan images):
`resources/list`, `resources/templates/list` and `resources/read`. It needs a
relay sidecar that registers resources; an older relay's servers offer none.
Nothing changes for tools.

With one console in view a resource keeps the URI its server gives it, such as
`protect://events/stream`. With more than one, a resource URI names its
console right after the scheme, the same way a local MCP server with several
consoles names them:

```text
protect://consoles/barn/events/stream
protect://consoles/{console}/cameras/{camera_id}/snapshot
```

`resources/list` gives each fixed resource once per console that serves it,
and `resources/templates/list` gives each resource once with `{console}`. A
resource is one document from one console: it never fans out, so `*` is
refused. A read that names no console, an unknown console or a malformed URI
is refused before anything is sent, with a JSON-RPC error whose message ends in
`(refused: <code>)` (`target_required`, `unknown_console`, `invalid_target` or
`console_configuration`); a resource no console in view serves answers
`-32002`. Resources are reads, so a read-only token may read them; a token
scoped to some locations sees only theirs.

A server that serves one console hands out its resources' own URIs, in tool
results and in resources such as the camera snapshot index. With more than one
console in view the worker puts the console into each of them
(`protect://events/stream` becomes `protect://consoles/barn/events/stream`), so
every URI a caller is given reads back as written. Only a value that is exactly
a URI the server registered changes; prose that mentions one is left as sent.

---

## Security

- **Timing-safe token comparison** — all token validation uses constant-time comparison to prevent timing attacks
- **SHA-256 hashed storage** — relay tokens and scoped agent tokens are stored as hashes in SQLite; the plaintext is never persisted
- **Scoped connections** — what each bot and agent token may do, and at which locations, is enforced by the Worker, not only by the LAN servers
- **CORS allowlist** — set `CORS_ALLOWED_ORIGINS` to let browsers read responses only from the listed origins; unset, any origin is echoed
- **Per-location isolation** — each relay client is identified by its own relay token and location ID; locations cannot access each other's data
- **HTTPS/WSS transport** — all traffic is encrypted in transit; Cloudflare terminates TLS at the edge
- **OAuth off by default** — the OAuth routes answer 404 until `oauth enable`. Pairing codes are single-use, stored hashed and expire after 10 minutes, and the authorize, check and register routes are rate-limited
- **Private CLI config** — the CLI saves credentials in a mode `0600` file. Keep this file out of source control.

---

## Related

- [unifi-mcp](https://github.com/sirkirby/unifi-mcp) — source repository for this worker, the UniFi MCP servers, and the `unifi-mcp-relay` client
