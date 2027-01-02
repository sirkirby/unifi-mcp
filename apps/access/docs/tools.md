# Tool Catalog

The UniFi Access MCP server exposes 37 tools, all prefixed with `access_`. Read-only tools are always available. Mutating tools are controlled by the [permission system](permissions.md).

Standard MCP clients should use `tools/list` for currently registered tools. For compact manifest-backed metadata in lazy workflows, call the `access_tool_index` compatibility meta-tool at runtime, or inspect `src/unifi_access_mcp/tools_manifest.json`. In `meta_only` mode, the index initially contains only meta-tools; running a known domain tool lazily registers its module, so later index results can include those loaded tools.

## Meta-Tools

By default, all registration modes include these tools.

- `access_tool_index` -- Discover tools (names+descriptions by default; use `category`/`search`/`include_schemas` to filter)
- `access_read` -- Run read-only tools by name, one `tool` or up to 25 in `calls`, together (marked read-only)
- `access_change` -- Run one ordinary create or edit tool by name
- `access_disrupt` -- Run one delete, or a tool that interrupts service or changes who gets in or what is protected (marked destructive)
- `access_get_support_bundle` -- Generate a sanitized [support bundle](../../../docs/support-bundles.md) for review. The default summary uses only local and cached data.

In lazy mode, an additional meta-tool is available:

- `access_load_tools` -- Load named tools into `tools/list` for direct calls

## Doors (6 tools)

- `access_list_doors` -- List all doors with name, lock state, and connection status
- `access_get_door` -- Detailed door info: lock state, configuration, connected devices
- `access_get_door_status` -- Lightweight lock and position status for a single door
- `access_list_door_groups` -- List all door groups (used for policy assignment). Proxy session only.
- `access_unlock_door` -- Unlock a door for a specified duration (default 2s). Confirm required. Uses the API key when one is configured, otherwise the proxy session.
- `access_lock_door` -- Lock a door immediately. Confirm required. Uses the API key when one is configured, otherwise the proxy session.

## Events (5 tools)

- `access_list_events` -- Query events with filters (time range, door, user, limit). For historical data.
- `access_get_event` -- Single event details by ID (type, door, user, timestamp, result)
- `access_recent_events` -- Get events from the in-memory websocket buffer (fast, no API call)
- `access_subscribe_events` -- Get instructions for real-time event subscription via MCP resources
- `access_get_activity_summary` -- Aggregated activity summary over a time period with breakdowns by type. Proxy session only.

## Policies (4 tools)

- `access_list_policies` -- List all access policies with what they open, for whom, and on which schedule.
- `access_get_policy` -- Detailed policy info: doors, schedule, user groups, configuration
- `access_list_schedules` -- List all access schedules
- `access_update_policy` -- Update policy name, doors, schedule, user groups, or whether it is active. Confirm required. Proxy session only.

## Credentials (4 tools)

- `access_list_credentials` -- List all NFC cards and mobile wallet passes with type, status, last use and user. PINs, faces and license plates are not included
- `access_get_credential` -- One NFC card or wallet pass: type, status, last use, expiry and user
- `access_create_credential` -- Deprecated: never worked and will be removed. Always answers with an error. Add credentials in UniFi Access.
- `access_revoke_credential` -- Deprecated: never worked and will be removed. Always answers with an error and changes nothing. Take it away in UniFi Access.

## Visitors (4 tools)

- `access_list_visitors` -- List Access Developer API visitor passes with family-scoped UUIDs, names, status, and time range
- `access_get_visitor` -- Get Developer API visitor details by a UUID returned from the visitor family
- `access_create_visitor` -- Create a time-bounded visitor with optional contact/company metadata. Confirm and Access API token required.
- `access_delete_visitor` -- Revoke a Developer API visitor pass; Access retains a cancelled historical record. Confirm and Access API token required.

## Devices (5 tools)

- `access_list_devices` -- List all hardware (hubs, readers, relays, intercoms) with type, state, firmware
- `access_get_device` -- Detailed device info: name, type, connection state, firmware, MAC, IP
- `access_get_device_configs` -- List device settings by key and tag with sensitive values redacted. Proxy session only.
- `access_update_device_config` -- Update settings the device exposes, such as the reader greeting. Credential and secret keys are refused. Confirm required. Proxy session only.
- `access_reboot_device` -- Reboot an access device (temporarily offline during reboot). Confirm required. Proxy session only.

## System (3 tools)

- `access_get_system_info` -- Controller model, firmware, uptime, connected device counts
- `access_get_health` -- API client and proxy session status for connectivity diagnostics
- `access_list_users` -- List all registered users with access credentials and groups

## MCP Resources

In addition to tools, the server registers MCP resources for data that benefits from polling:

| Resource URI | Type | Description |
|-------------|------|-------------|
| `access://events/stream` | JSON | Recent events from the websocket buffer |
| `access://events/stream/summary` | JSON | Event count summary by type and door |

See [events.md](events.md) for details on the event streaming resources.
