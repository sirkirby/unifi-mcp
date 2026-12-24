# Tool Catalog

The UniFi Protect MCP server exposes 71 tools (including 6 meta-tools), all prefixed with `protect_`. Read-only tools are always available. Mutating tools are controlled by the [permission system](permissions.md).

Standard MCP clients should use `tools/list` for currently registered tools. For compact manifest-backed metadata in lazy workflows, call the `protect_tool_index` compatibility meta-tool at runtime, or inspect `src/unifi_protect_mcp/tools_manifest.json`. In `meta_only` mode, the index initially contains only meta-tools; running a known domain tool lazily registers its module, so later index results can include those loaded tools.

## Meta-Tools

By default, all registration modes include these tools.

- `protect_tool_index` -- Discover tools (names+descriptions by default; use `category`/`search`/`include_schemas` to filter)
- `protect_read` -- Run read-only tools by name, one `tool` or up to 25 in `calls`, together (marked read-only)
- `protect_change` -- Run one ordinary create or edit tool by name
- `protect_disrupt` -- Run one delete, or a tool that interrupts service or changes who gets in or what is protected (marked destructive)
- `protect_get_support_bundle` -- Generate a sanitized [support bundle](../../../docs/support-bundles.md) for review. The default summary uses only local and cached data.

In lazy mode, an additional meta-tool is available:

- `protect_load_tools` -- Load named tools into `tools/list` for direct calls

## Cameras (14 tools)

- `protect_list_cameras` -- List all cameras with name, model, state, recording mode
- `protect_get_camera` -- Detailed camera info: firmware, IP, MAC, IR/HDR, smart detection, PTZ. Listed directly in lazy mode so read-only clients can read a camera's MAC.
- `protect_get_snapshot` -- Fetch a live JPEG snapshot (the picture itself with `include_image=true`, or a resource reference), or with `timestamp` (ISO 8601, `include_image=true`, media-read permission) the recorded frame nearest that time, echoed back as `requested_timestamp`. Recorded frames are full size (often 1-2 MB); the NVR ignores `width`/`height` for them. `high_quality` (true/false, needs a Protect API key) fetches the live frame from the public API instead; true asks for the camera's full-HD frame. It does not fall back: a rejected key or a camera without full-HD support returns an error. Unset, the live snapshot is unchanged.
- `protect_get_camera_streams` -- RTSP/RTSPS stream URLs by channel (High/Medium/Low)
- `protect_get_camera_analytics` -- Motion and smart detection analytics with timestamps
- `protect_list_camera_detection_areas` -- List a camera's crossing lines, smart-detect zones and loiter zones with id, name, kind, object types and line direction, read fresh from the NVR
- `protect_update_camera_settings` -- Update IR, HDR, mic, speaker, status light, motion detection (confirm required)
- `protect_toggle_recording` -- Enable/disable recording on a camera (confirm required)
- `protect_toggle_rtsp` -- Enable/disable the RTSP/RTSPS stream on a camera channel (high/medium/low; confirm required)
- `protect_rename_camera_detection_area` -- Rename one crossing line, smart-detect zone or loiter zone by kind and id; only the name changes, the new name is trimmed and must not match another area of that kind ignoring case, and the result is read back and checked; an edit made in the Protect app between the read and the write is lost without a report (confirm required)
- `protect_ptz_move` -- Move PTZ camera pan/tilt with normalized speeds (confirm required)
- `protect_ptz_zoom` -- Zoom PTZ camera with normalized speed (confirm required)
- `protect_ptz_preset` -- Move PTZ camera to a saved preset position (confirm required)
- `protect_reboot_camera` -- Reboot a camera; interrupts active recordings (confirm required)

## Events (9 tools)

- `protect_list_events` -- Query events from NVR with filters (time range, type, camera, limit)
- `protect_get_event` -- Get single event details by ID
- `protect_get_event_thumbnail` -- Get an event's thumbnail picture
- `protect_list_smart_detections` -- List smart detections (person, vehicle, animal, package) with confidence filter
- `protect_detection_search_labels` -- List Find Anything filter labels accepted by this controller
- `protect_search_detections` -- Search detections across cameras with Find Anything labels such as `vehicleType:truck` or `color:white`
- `protect_recent_events` -- Get events from the in-memory websocket buffer (fast, no API call)
- `protect_subscribe_events` -- Get instructions for real-time event subscription via MCP resources
- `protect_acknowledge_event` -- Mark event as favorite/acknowledged (confirm required)

## Incident Evidence (1 tool)

- `protect_get_incident_evidence` -- Bounded, read-only event evidence for one incident window as a bounded `unifi-incident-evidence-view` by default, or the whole `unifi-incident-evidence` document with `detail="full"`; each camera ID (at most 5) is its own source (see [incident evidence](../../../docs/incident-evidence.md)). Listed directly in lazy mode so read-only clients can call it.

## Recordings (4 tools)

- `protect_get_recording_status` -- Recording state for one or all cameras (mode, active, time range)
- `protect_list_recordings` -- Recording availability for a camera within a time range
- `protect_export_clip` -- Export video clip with metadata (max 2 hours, timelapse support)
- `protect_delete_recording` -- Recording deletion info (not supported by uiprotect API)

## Devices (7 tools)

### Lights

- `protect_list_lights` -- List floodlights with brightness, PIR sensitivity, paired camera
- `protect_update_light` -- Update on/off, brightness (1-6), sensitivity (0-100), duration (confirm required)

### Sensors

- `protect_list_sensors` -- List sensors with battery status, readings (temp, humidity, motion, leak)
- `protect_update_sensor_settings` -- Change a sensor's name or detection settings (Protect API key and confirmation required)

### Chimes

- `protect_list_chimes` -- List chimes with volume, ring settings, available ringtones
- `protect_update_chime` -- Update volume (0-100), repeat times (1-6), name (confirm required)
- `protect_trigger_chime` -- Play chime tone with optional volume/repeat override

## Liveviews (3 tools)

- `protect_list_liveviews` -- List multi-camera layouts with slots, cameras, cycle settings
- `protect_create_liveview` -- Validate liveview creation (not supported by uiprotect API)
- `protect_delete_liveview` -- Validate liveview deletion (not supported by uiprotect API)

## Alarm Manager (11 tools)

Controls the UniFi Protect Alarm Manager (Protect 6.1+). Requires arm profiles to be configured in the Protect web UI first.

The alarm-rule tools are version-agnostic. `protect_alarm_list_rules` / `protect_alarm_get_rule` surface **AI-powered alarms** (e.g. AI Natural Language) from the modern Alarm Manager when the account is **SuperAdmin**, and fall back to the legacy automations view otherwise. `protect_alarm_create_rule` prefers the modern Alarm Manager when it is available; `protect_alarm_update_rule` / `protect_alarm_delete_rule` route by rule id family, so v2 UUIDs stay on the modern path and legacy ObjectIDs stay on the legacy path. When the limited view is served, the response carries a standard MCP `_meta` notice that AI alarms require SuperAdmin. See the SuperAdmin note in the README.

- `protect_alarm_list_profiles` -- List all configured arm profiles with id, name, armed state, default flag
- `protect_alarm_get_status` -- Current armed/disarmed state across all profiles
- `protect_alarm_arm` -- Arm a profile (confirm required). Global-mode consoles accept the profile id or name, arm via `POST /api/v2/alarms/profiles/{id}/actions/arm` and verify the result against the controller state; legacy (Local-mode) consoles need the legacy profile id and use `PATCH arm` + `POST arm/enable`. A blank `profile_id` is rejected
- `protect_alarm_disarm` -- Disarm every active profile, or one `profile_id` (confirm required; a blank value is rejected). Global-mode consoles accept the id or name and use `POST /api/v2/alarms/profiles/{id}/actions/disarm`; legacy consoles disarm system-wide with `POST arm/disable`
- `protect_alarm_list_rules` -- List alarm rules (normalized: id, title, enabled, triggers, actions, scope, stats), including AI alarms
- `protect_alarm_get_rule` -- Fetch a single alarm rule by id (normalized)
- `protect_alarm_get_catalog` -- List the triggers and actions a Global-mode console accepts in rules (trigger_id/action_id, title, category), read from the Alarm Manager manifest. `search` filters by id, title or category; `include_schemas` adds each entry's options_schema and the scope schema
- `protect_alarm_create_rule` -- Create an alarm rule using the canonical shape returned by list/get (confirm required). Take trigger and action ids from `protect_alarm_get_catalog`; on Global-mode consoles `scope` must be `{mode, data}`
- `protect_alarm_update_rule` -- Update an alarm rule; pass only changed canonical fields (confirm required)
- `protect_alarm_delete_rule` -- Delete an alarm rule by v2 UUID or legacy ObjectID (confirm required)
- `protect_alarm_fire_webhook` -- Fire every alarm whose Webhook trigger has the given id (the rule's own `data.webhook` value, not a catalog `trigger_id`), through the Integration API (confirm required; needs a Protect API key)

## Known Faces & License Plates (7 tools)

- `protect_list_known_faces` -- List assigned and optionally unlabeled face recognition groups
- `protect_update_known_face` -- Update Known Face metadata such as name, description, and notifications (confirm required)
- `protect_merge_known_faces` -- Merge one face group into another (confirm required)
- `protect_delete_known_face` -- Delete or remove a face recognition group (confirm required)
- `protect_list_known_license_plates` -- List license-plate recognition groups (vehicle identities)
- `protect_update_known_license_plate` -- Update Known License Plate metadata such as name, description, and notifications (confirm required)
- `protect_delete_known_license_plate` -- Delete or remove a license-plate recognition group (confirm required)

## System (9 tools)

- `protect_get_system_info` -- NVR model, firmware, uptime, storage, device counts
- `protect_get_health` -- CPU load/temp, memory usage, storage utilization
- `protect_list_viewers` -- Connected Protect viewers (Viewport) with firmware and liveview
- `protect_update_viewer` -- Rename a viewer or assign a liveview (Protect API key and confirmation required)
- `protect_get_firmware_status` -- Firmware update availability for all devices, plus the Protect app and console firmware updates UniFi OS offers (`update_available` is null when UniFi OS cannot confirm it; `update_check_error` says why)
- `protect_list_ai_devices` -- AI Keys and AI Ports (including virtual ones) with state, firmware, and AI Port camera pairing; read from the NVR's private bootstrap
- `protect_list_ai_policies` -- NVR AI policies (object indexing, AI summary, speech to text, legacy license plate and face recognition, deep understanding) with enabled state and camera scope (empty list: NVR-wide; null: not reported)
- `protect_update_ai_policy` -- Switch one NVR-wide AI policy on or off (preview/confirm, read back); refuses camera-scoped or unreported scope, and reports an unknown outcome if the read-back fails; private NVR endpoint
- `protect_get_ai_settings` -- NVR AI feature switches (face recognition, face enhance, license plates, search, speech to text, summaries) with camera scope

## MCP Resources

In addition to tools, the server registers MCP resources for data that benefits from polling:

| Resource URI | Type | Description |
|-------------|------|-------------|
| `protect://events/stream` | JSON | Recent events from the websocket buffer |
| `protect://events/stream/summary` | JSON | Event count summary by type and camera |
| `protect://cameras/{camera_id}/snapshot` | JPEG | Live snapshot from a camera (template) |
| `protect://cameras/snapshots` | JSON | Index of all cameras with snapshot URIs |

See [events.md](events.md) for details on the event streaming resources.
