---
name: unifi-protect
description: How to manage UniFi Protect cameras and NVR — view cameras, smart detections, Find Anything detection search, recordings, snapshots, lights, sensors, Known Faces, license plates, and the Alarm Manager. Use this skill when the user mentions UniFi cameras, security cameras, NVR, recordings, motion detection, person detection, vehicle search, face recognition, Known Faces, license plates, snapshots, RTSP streams, floodlights, sensors, chimes, arming/disarming the alarm, or any UniFi Protect task.
---

# UniFi Protect MCP Server

## Dependencies

Requires: protect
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

You have access to a UniFi Protect MCP server that lets you query and manage a UniFi Protect NVR. It provides 72 tools covering cameras, smart detections, Find Anything detection search, recordings, snapshots, lights, sensors, chimes, Known Faces, license plates, and the Alarm Manager (arm/disarm).

## Tool Discovery

The server uses **lazy loading** by default — only meta-tools are registered initially:

| Meta-Tool | Purpose |
|-----------|---------|
| `protect_tool_index` | Discover tools by name/description; use `category`, `search`, or `include_schemas` to filter |
| `protect_execute` | Call any tool by name (essential in lazy mode) |
| `protect_batch` | Run several tools as jobs: writes one at a time in submission order, reads concurrently up to a cap |
| `protect_batch_status` | Check job status: `queued` (with its `position` among the writes ahead), `running`, `done`, `error` or `cancelled` |
| `protect_batch_cancel` | Cancel jobs that are still `queued`; a running or finished job is reported, not cancelled |
| `protect_load_tools` | Register selected tools directly, for clients that handle tool-list changes |
| `protect_get_support_bundle` | Privacy-bounded troubleshooting evidence; use the `unifi-protect-support` skill |

`protect_get_camera` and `protect_get_incident_evidence` are read-only and listed directly in lazy mode, so a client that allows only read-only tools can call them without `protect_execute`.

**Workflow:** Call `protect_tool_index` to find the right tool, then `protect_execute` to call it. Use `protect_batch` for multiple independent queries.

**More than one console:** when setup added other consoles, `protect_tool_index` lists them under `consoles`, and every tool takes a required `console` argument naming one. A read also accepts a list of names or `"*"` for every console, and returns one entry per console under `data.results`. A write names exactly one console, always previews first, and its confirm needs the `preview_token` from that preview, so a batch cannot run it. With one console, leave `console` out.

## Safety Model

**All mutations are disabled by default** because Protect controls physical security hardware.

**Read operations** — always available. Listing cameras, events, snapshots, sensor readings — all work without permissions.

**Mutations** require explicit opt-in via env vars. Setup writes `UNIFI_POLICY_PROTECT_CREATE`, `UNIFI_POLICY_PROTECT_UPDATE` and `UNIFI_POLICY_PROTECT_DELETE` (all `false` unless the user allows writes). A per-category variable wins over them:
- `UNIFI_POLICY_PROTECT_CAMERAS_UPDATE=true` — camera settings, recording and RTSP toggles, detection area names, PTZ, reboot
- `UNIFI_POLICY_PROTECT_LIGHTS_UPDATE=true` — light brightness, PIR sensitivity
- `UNIFI_POLICY_PROTECT_CHIMES_UPDATE=true` — chime volume, trigger
- `UNIFI_POLICY_PROTECT_SENSORS_UPDATE=true` — sensor settings
- `UNIFI_POLICY_PROTECT_EVENTS_UPDATE=true` — acknowledge an event
- `UNIFI_POLICY_PROTECT_SYSTEM_UPDATE=true` — assign a viewer's liveview
- `UNIFI_POLICY_PROTECT_ALARM_UPDATE=true` — arm/disarm the Alarm Manager (Protect 6.1+), update rules, fire a webhook; `_CREATE` / `_DELETE` for rules
- `UNIFI_POLICY_PROTECT_RECOGNITION_UPDATE=true` — Known Face rename/merge, known license plate updates
- `UNIFI_POLICY_PROTECT_RECOGNITION_DELETE=true` — Known Face and known license plate deletion
- `UNIFI_POLICY_PROTECT_AI_UPDATE=true` — AI policy changes

The category segment is the server's config key (`CAMERAS`, `LIGHTS`, `CHIMES`, `SENSORS`), not the singular `permission_category` shorthand in `tools_manifest.json` (`camera`, `light`, `chime`). `UNIFI_POLICY_PROTECT_CAMERA_UPDATE` is never read. A denied tool's error names the exact variable to set.

**Confirmation flow** — every mutation uses preview-then-confirm:
1. Default call → returns preview of what would change
2. Call with `confirm=true` → executes the mutation

When preview tokens are on (`UNIFI_PROTECT_REQUIRE_PREVIEW_TOKEN=true` or `UNIFI_REQUIRE_PREVIEW_TOKEN=true`), the preview carries a `preview_token`; send it back with `confirm=true` and the same arguments. A missing or refused token returns `refused: "preview_required"` and nothing runs.

Always preview first and show the user before confirming.

**AI policies** — `protect_update_ai_policy` refuses to turn **off** face recognition, plate recognition or object indexing, because the library or index they built may be discarded. That needs the destructive gate: `UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE=true` (or `UNIFI_POLICY_PROTECT_DESTRUCTIVE=true`; in Claude Code, the plugin option **Allow data-erasing changes**). Turning a policy on, and the other policies, stay routine.

`protect_delete_recording` deletes nothing: the Protect API has no recording delete, so it explains the NVR retention policy instead. Likewise `protect_create_liveview` and `protect_delete_liveview` only validate and preview; create or delete liveviews in the Protect web UI.

## Response Format

All tools return: `{"success": true, "data": ...}`, `{"success": false, "error": "..."}`, or `{"success": true, "requires_confirmation": true, "preview": ...}`. Always check `success` first.

**Redacted secrets:** RTSP/RTSPS stream aliases and URLs come back as `***REDACTED***` by default from `protect_get_camera_streams`. Raw values are controlled by process policy (`UNIFI_PROTECT_REDACT_SENSITIVE_FIELDS=false` or global `UNIFI_REDACT_SENSITIVE_FIELDS=false`), not by tool arguments.

## Key Capabilities

- **Snapshots:** `protect_get_snapshot` with `include_image=true` returns base64 JPEG inline. Add `timestamp` (ISO 8601, in the past) for the recorded frame nearest that time. It needs `include_image=true` and the media-read permission and comes back at full resolution (`width`/`height` are ignored). An empty historical result means nothing was recorded then or the account lacks media permission. `high_quality` (live only, needs `include_image=true` and a Protect API key) reads the live frame from the public API: `true` for full HD, `false` for the standard frame; it errors rather than falling back.
- **RTSP streams:** `protect_get_camera_streams` gives stream URL metadata for video player integration; raw URLs require redaction policy to be disabled for a trusted local process
- **Smart detections:** `protect_list_smart_detections` filters by type (person, vehicle, animal, package, face, licensePlate). These are the highest-signal events — prioritize over raw motion.
- **Find Anything search:** use `protect_detection_search_labels` to discover controller-supported label values, then pass those values to `protect_search_detections` for richer searches by vehicle type, color, device, or other Protect labels.
- **Event camera identity:** Canonical historical event rows use `camera`; use `protect_list_cameras` to resolve missing names rather than assuming every event contains `camera_name`.
- **Real-time events:** `protect_recent_events` reads from websocket buffer instantly (no API call). Buffer holds ~100 events with 5-minute TTL. Use `protect_list_events` for historical queries.
- **Video export:** `protect_export_clip` returns metadata (not video data — too large for MCP). Max 2 hours, supports timelapse (fps: 4=60x, 8=120x, 20=300x, 40=600x)
- **PTZ:** `protect_ptz_move` pans and tilts by speed for a bounded `duration_ms`, `protect_ptz_zoom` zooms, and `protect_ptz_preset` moves to a saved position
- **Known Faces:** Use `protect_list_known_faces` to inspect face groups before rename, merge, or delete mutations

## Efficiency Tips

- **Use `protect_batch` for independent reads** — biggest performance win: reads in a batch run concurrently, up to a cap. Batch smart detections + events in one call. Writes in a batch run one at a time, in submission order.
- **Prefer `protect_list_smart_detections` over `protect_list_events`** for security analysis — smart detections are pre-classified (person, vehicle, etc.) and higher signal than raw motion.
- **Use `protect_search_detections` for Find Anything questions** — if the user asks for "white vans", "animals in the driveway", or other attribute searches, discover labels first and reuse the returned `value` strings.
- **`protect_recent_events` is fast but small** — only a few minutes of buffered data. For anything beyond real-time monitoring, use `protect_list_events` with time range filters.
- **Limit results** — event queries default to 30 but can return large payloads. Use `limit` parameter to keep responses focused.
- **Security digest** — for coverage-aware event summaries, use the `security-digest` skill which handles batch calls, severity classification, and cross-product correlation.

## Authentication

Username and password are **required** (local admin credentials, not Ubiquiti SSO). A UniFi Protect API key is optional and enables selected capabilities implemented through the Protect Integration API, including sensor settings, per-camera chime ring settings, viewer liveview assignment, alarm webhooks and full-HD live snapshots (`high_quality`).

To configure, run `/unifi-protect:unifi-protect-setup` or set env vars manually:
```
UNIFI_PROTECT_HOST=192.168.1.1
UNIFI_PROTECT_USERNAME=admin
UNIFI_PROTECT_PASSWORD=your-password
```

## Other UniFi Servers

If the user also has networking or door access control, other UniFi MCP plugins are available:
- `unifi-network` — network devices, clients, firewall, VPN, routing
- `unifi-access` — door locks, credentials, visitors, access policies

Cameras are network clients — if a camera appears offline, the Network server can help check connectivity via `unifi_lookup_by_ip`.

## Tool Reference

For the complete list of all 72 tools organized by category with descriptions, tips, and common scenarios, read `references/protect-tools.md`.
