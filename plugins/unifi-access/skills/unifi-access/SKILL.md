---
name: unifi-access
description: How to manage UniFi Access door control — locks, credentials, visitors, access policies, and events. Use this skill when the user mentions UniFi Access, door locks, door access, building access, NFC cards, PIN codes, visitor passes, access policies, access schedules, door readers, or any UniFi Access task.
---

# UniFi Access MCP Server

## Dependencies

Requires: access
Optional: network

Verify required tools through MCP discovery before collecting data; discovery alone
does not prove controller connectivity or authorization. If a required server/tool
is missing or a required read fails, stop and report it unavailable. Optional sources
may be skipped only when the report visibly names the missing source and resulting
coverage limits. Use the product setup skill for connection help; never request secrets.

## Coverage and Limitations

Every report must include a **Coverage and Limitations** section: name each requested
source and its status (available, unavailable, partial, or capped), requested time
window/timezone or current-state collection time, actual filters, returned counts,
limits, pagination, and any failed calls or unknown fields. Counts describe retrieved
records, not totals unless completeness is established. A successful empty query is
an observation; a failed or missing source is unavailable, never an empty result.
If a limit is reached, label the source capped unless further bounded reads establish
coverage. If completeness cannot be established, label it partial. Do not claim
complete coverage, all-clear, or overall health from unavailable, partial, or capped
data; say “No concerning activity found in the retrieved records” when appropriate.

Separate **Observations** (cite source/tool, record ID and timestamp when available),
**Hypotheses** (correlations and alternative explanations), and **Identity** (only
explicit source-backed credential/account attribution, with its limits). Timing,
similar names, proximity, or absence of a matching event alone proves neither
identity nor cause. A credential event identifies the recorded account, not who
physically used it. Missing mappings or clock uncertainty limit correlations.

You have access to a UniFi Access MCP server that lets you query and manage a UniFi Access controller. It provides 37 tools covering doors, locks, credentials, visitors, access policies, events, devices, and system health.

## Tool Discovery

The server uses **lazy loading** by default — only meta-tools are registered initially:

| Meta-Tool | Purpose |
|-----------|---------|
| `access_tool_index` | Discover tools by name/description; use `category`, `search`, or `include_schemas` to filter |
| `access_read` | Look something up: one `tool`, or several together in `calls` (up to 25) |
| `access_change` | Create or edit one thing |
| `access_disrupt` | Delete something, interrupt service, or change who gets in or what is protected |
| `access_load_tools` | Register selected tools directly, for clients that handle tool-list changes |
| `access_get_support_bundle` | Privacy-bounded troubleshooting evidence; use the `unifi-access-support` skill |

**Workflow:** Call `access_tool_index` to find the right tool; its `run_with` field names the tool that runs it. Look things up with `access_read`, and pass several lookups together in `calls`: they run at the same time and come back in order. Make changes one at a time with `access_change` or `access_disrupt`. If you pick the wrong one, nothing is sent and the answer names the right one.

**More than one console:** when setup added other consoles, `access_tool_index` lists them under `consoles`, and every tool takes a required `console` argument naming one. A read also accepts a list of names or `"*"` for every console, and returns one entry per console under `data.results`. A write names exactly one console, always previews first, and its confirm needs the `preview_token` from that preview. With one console, leave `console` out.

## Safety Model

**All mutations are disabled by default** because Access controls physical door locks and building entry.

**Read operations** — always available. Listing doors, events, users, credentials — all work without permissions.

**Mutations** require explicit opt-in via env vars. Setup writes `UNIFI_POLICY_ACCESS_CREATE`, `UNIFI_POLICY_ACCESS_UPDATE` and `UNIFI_POLICY_ACCESS_DELETE` (all `false` unless the user allows writes). A per-category variable wins over them:
- `UNIFI_POLICY_ACCESS_DOORS_UPDATE=true` — lock/unlock doors
- `UNIFI_POLICY_ACCESS_CREDENTIALS_CREATE=true` — create NFC/PIN/mobile credentials
- `UNIFI_POLICY_ACCESS_CREDENTIALS_DELETE=true` — revoke credentials
- `UNIFI_POLICY_ACCESS_VISITORS_CREATE=true` — create visitor passes
- `UNIFI_POLICY_ACCESS_VISITORS_DELETE=true` — delete visitor passes
- `UNIFI_POLICY_ACCESS_POLICIES_UPDATE=true` — update access policies
- `UNIFI_POLICY_ACCESS_DEVICES_UPDATE=true` — reboot devices, change device config

`access_update_device_config` refuses keys that could strand a hub or reader (network settings, the pairing identity `cert_fingerprint` / `nacl_public_key`) and read-only telemetry (`power_*`, `wiring_state*`), in the preview and on confirm. Its preview lists the keys it will write.

**Confirmation flow** — every mutation uses preview-then-confirm:
1. Default call → returns preview of what would change
2. Call with `confirm=true` → executes the mutation

When preview tokens are on (`UNIFI_ACCESS_REQUIRE_PREVIEW_TOKEN=true` or `UNIFI_REQUIRE_PREVIEW_TOKEN=true`), the preview carries a `preview_token`; send it back with `confirm=true` and the same arguments. A missing or refused token returns `refused: "preview_required"` and nothing runs.

Door lock/unlock operations are **physical real-world actions** — always preview first.

## Response Format

All tools return: `{"success": true, "data": ...}`, `{"success": false, "error": "..."}`, or `{"success": true, "requires_confirmation": true, "preview": ...}`. Always check `success` first.

**Redacted secrets:** Credential `token` and `pin_code` values come back as `***REDACTED***` by default in reads, lists, and create previews. Raw values are controlled by process policy (`UNIFI_ACCESS_REDACT_SENSITIVE_FIELDS=false` or global `UNIFI_REDACT_SENSITIVE_FIELDS=false`), not by tool arguments. Never echo `***REDACTED***` back into a create/update — it is rejected so the placeholder can't be stored as a real credential.

## Key Capabilities

- **Door control:** `access_lock_door` / `access_unlock_door` — unlock relocks automatically after duration (default 2 seconds)
- **Real-time events:** `access_recent_events` reads from websocket buffer instantly. `event_type` matches the controller's dotted websocket names exactly, such as `access.door.unlock`, `access.logs.add` or `access.hw.door_bell`
- **Historical events:** `access_list_events` with time/door/user filters. `topic` mirrors the Access UI's syslog categories: `unlocks`, `access_denial`, `ring`, `updates`, `critical`, `admin` (the default) or `admin_activity`; door unlocks and denials need their own topic
- **Activity summary:** `access_get_activity_summary` aggregates events over a time period — useful for security audits
- **Credentials:** Create NFC (`{user_id, token}`), PIN (`{user_id, pin_code}`), or mobile (`{user_id}`) credentials
- **Visitor passes:** Developer API family with scoped UUIDs, ISO 8601 `valid_from`/`valid_until`, and optional contact/company metadata

## Dual Authentication

Access has two independent auth paths:

- **API key (port 12445)** — official Developer API operations, including visitor list/get/create/delete
- **Username + password (port 443)** — proxy-backed operations such as credentials and policies

Door and device reads, lock/unlock and health work with either. Real-time events need the API key: without it the server does not open the event websocket, so `access_recent_events` returns nothing, which does not mean there was no activity. Use `access_list_events` for history then. Either can work independently for its supported tools. For full functionality, configure both. Visitor auth failures require checking `UNIFI_ACCESS_API_KEY`; proxy-backed mutation failures require checking the local username/password.

To configure, run `/unifi-access:unifi-access-setup` or set env vars manually:
```
UNIFI_ACCESS_HOST=192.168.1.1
UNIFI_ACCESS_API_KEY=your-api-key
UNIFI_ACCESS_USERNAME=admin
UNIFI_ACCESS_PASSWORD=your-password
```

## Other UniFi Servers

If the user also has networking or cameras, other UniFi MCP plugins are available:
- `unifi-network` — network devices, clients, firewall, VPN, routing
- `unifi-protect` — security cameras, NVR, recordings, smart detections

Access readers are network clients — if a reader appears offline, the Network server can help check connectivity via `unifi_lookup_by_ip`.

## Tool Reference

For the complete list of all 37 tools organized by category with descriptions, tips, and common scenarios, read `references/access-tools.md`.
