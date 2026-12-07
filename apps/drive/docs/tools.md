# UniFi Drive MCP tools

The Drive server has 24 domain tools: eighteen reads and six writes that preview first. The six shared meta-tools (`drive_tool_index`, `drive_execute`, `drive_batch`, `drive_batch_status`, `drive_batch_cancel`, `drive_load_tools`) are described in [MCP discovery and meta-tools](../../../docs/tool-index.md); permissions and policy gates are in [permissions.md](permissions.md).

Every tool returns `{"success": true, "data": ...}` or `{"success": false, "error": "..."}`. Write tools return a preview (`"requires_confirmation": true`) unless called with `confirm=true`, or the server runs in bypass mode.

Errors never contain the NAS address or credentials. A request that fails names its method, path and HTTP status, plus Drive's own error message when it sends one.

## System

### `drive_get_system_info`

No parameters. Reads `GET /api/system` and keeps only: `name`, `hostname`, `model`, `shortname`, `mac`, `firmware_version`, `firmware_update_available`, `device_state`, `is_setup`, `uptime_seconds`, `timezone`, `cpu_load`, `cpu_temperature_c`, `memory_total_kb`, `memory_available_kb`. The console's location, public IP and owner account are dropped.

## Storage

`drive_list_storage_pools` and `drive_list_disks` read `GET /proxy/drive/api/v2/storage`; `drive_get_storage_usage` reads `GET /proxy/drive/api/v2/storage/usage`.

### `drive_list_storage_pools`

No parameters. Each pool has `id`, `number`, `status` (for example `noDataProtectionYet` while a RAID 5 pool has a single disk), `prefer_level`, `capacity_bytes`, `used_bytes`, `used_percent`, `initializing_status` and `raid_groups`. Each RAID group has `current_level` and `config_level` (they differ until the pool has enough disks or while it migrates), `current_protection` and `expected_protection` (disk failures survived), `recommended_disk_size`, and Drive's `progress` and `estimate` for a rebuild or expansion.

### `drive_get_storage_usage`

No parameters. Each pool has `pool_id` (the `id` from `drive_list_storage_pools`), `capacity_bytes`, `used_bytes`, `available_bytes`, `used_percent`, and the used space split into `personal_drives_bytes`, `shared_drives_bytes` and `m365_bytes` (Microsoft 365 backups), plus `snapshots_bytes` when Drive reports it. `system_bytes` is the rest (system and other data), worked out the way the Drive web app does; it is left out for a pool with iSCSI or deduplicated data, which the web app counts differently.

### `drive_list_disks`

| Parameter | Default | Description |
|-----------|---------|-------------|
| `include_empty` | `false` | Also list empty bays and slots |
| `include_cache` | `true` | Include SSD cache slots |

Each entry has `slot_id`, `bay_type` (`disk` or `cache`), `state`, `pool_id`, `raid_group_id`, hot-spare flags, `type`, `model`, `serial`, `firmware`, `size_bytes`, `rpm`, `interface`, `sector_format`, `temperature_c`, and the SMART counters `power_on_hours`, `bad_sector_count`, `uncorrectable_sector_count`, `read_error_rate`, `smart_read_error_count`, plus `risk_reasons` and `incompatible_reasons`. An empty bay carries only its slot, type and state.

### `drive_create_storage_pool`

Builds a new storage pool from one unassigned disk. **Drive erases the disk.** It sends what the Drive web app's pool editor sends: `POST /proxy/drive/api/v2/storage/pools` with `{"preferLevel": <raid_level>, "raidGroups": [{"isSSDCache": false, "slotIds": [<slot_id>]}], "isForce": true}`.

| Parameter | Default | Description |
|-----------|---------|-------------|
| `slot_id` | | Bay number as printed on the NAS, from `drive_list_disks` |
| `serial` | | Serial number of the disk expected in that bay, from `drive_list_disks` |
| `raid_level` | `raid5` | RAID level the pool is configured for: one the NAS offers for new pools (`modelSpecs.storage.preferRaidLevels`; `raid5`, `raid6` and `raid10` on a UNAS Pro 8) |
| `confirm` | `false` | `true` erases the disk and creates the pool |

The call is refused, with nothing sent, when the bay is empty or holds a disk with another serial, when the disk belongs to a pool or RAID group (only empty `poolId` and `raidGroupId` count as unassigned), is a hot spare, is not `optimal` or is flagged at risk, while any pool is `creating`, `formatting`, `mounting`, `removing` or `updating`, when the NAS does not offer the RAID level for a new pool, and for `raid10`, which needs disks in pairs.

The preview's `will_create` has the `pool_number` the pool will get, the `raid_level`, the disk it `erases` (`slot_id`, `serial`, `model`, `type`, `size_bytes`, `sector_format`), `protection_disks` and `approx_capacity_bytes` (data disks times the smallest disk, before filesystem overhead), and the exact `request`. A pool of one disk has no redundancy until disks are added; Drive shows it as `noDataProtectionYet`. The Drive web app offers pool changes to the console Owner only, so the preview warns when the account is not the Owner.

A confirmed call plans again from fresh state, sends the request once and reads the storage list back for a few seconds. Drive creates the pool in the background, so the pool it returns is usually `creating` or `formatting`. `data` has `verified` (the disk shows up in a new pool), `pool` and `disk`; when the disk is not in a pool yet, `verified` is `false` and `note` says to check again.

### `drive_add_disk_to_storage_pool`

Adds one unassigned disk to a pool's RAID group. **Drive erases the disk.** It sends what the Drive web app's pool editor sends: `PATCH /proxy/drive/api/v2/storage/pools/{pool_id}` with `{"assignDisks": [{"raidGroupId": <raid_group_id>, "slotIds": [<slot_id>]}]}`.

| Parameter | Default | Description |
|-----------|---------|-------------|
| `pool_id` | | Storage pool id from `drive_list_storage_pools` |
| `slot_id` | | Bay number as printed on the NAS, from `drive_list_disks` |
| `serial` | | Serial number of the disk expected in that bay, from `drive_list_disks` |
| `raid_group_id` | | RAID group to add the disk to; only needed when the pool has more than one |
| `confirm` | `false` | `true` erases the disk and adds it to the pool |

It refuses everything `drive_create_storage_pool` refuses about the disk and about a busy NAS, and also a pool that is not idle (`fullyOperational` or `noDataProtectionYet`), a legacy pool, a pool being scrubbed, a disk smaller than the RAID group's smallest disk (Drive's "smaller drive" refusal), of another type or sector format (`512N` and `512E` count as one), a disk Drive lists `incompatible_reasons` for, and a `raid10` group that would be left with an odd number of disks.

The preview's `current` and `proposed` give the disk count, `protection_disks` and `approx_capacity_bytes` before and after, next to the `pool_status`, `raid_level`, `raid_group_id`, the disk it `erases` and the exact `request`. Adding a second disk to a one-disk pool gives it protection against one disk failure; a disk larger than the group's smallest disk is used only up to that size. Drive rebuilds the pool in the background, which can take many hours, and the pool shows as `expanding` or `syncing` meanwhile. The confirmed answer has the same shape as `drive_create_storage_pool`'s.

## Shared drives

### `drive_list_shared_drives`

No parameters. Each drive has `id`, `name`, `status`, `storage_pool_id`, `quota_bytes` (absent when unlimited), `used_bytes`, `role`, `member_count`, `encryption_status`, `snapshot_enabled` and `remote_backup_enabled`. The `id` is what the NFS tools take.

### `drive_get_shared_drive`

| Parameter | Description |
|-----------|-------------|
| `drive_id` | Shared drive ID from `drive_list_shared_drives` |

Drive's single-drive endpoint does not return the protection flags or member count.

## Snapshots

Both tools only read. No tool takes, locks, restores or deletes a snapshot.

### `drive_get_snapshot_overview`

No parameters. Reads `GET /proxy/drive/api/v1/systems/snapshot` and returns `shared_drives` and `personal_drives`. Each entry has `drive_type`, `shared_drive_id`, `shared_drive_name` and `shared_drive_status` for a shared drive or `user_id` for a personal drive's owner, then `configured` (whether snapshot settings were ever saved), `snapshot_limit`, `snapshot_count`, `locked_count`, `pending_deletion_count`, `coverage_bytes`, `last_snapshot_time`, `next_snapshot_time`, `paused`, `pause_reason` (such as `ErrSnapshotStorageLow`), `restoring`, `encryption_status` and `schedule`. The schedule has `enabled`, `frequency` (`daily`, `weekly` or `monthly`), `weekdays` (0 is Sunday) for a weekly schedule, `monthdays` (1 to 28, or `L` for the last day) for a monthly one, `interval_minutes`, `start_time` and `end_time` (`H:MM`, the NAS's local time). A drive whose snapshots were never set up is listed with `configured: false` and a limit of 0. Owner names are left out.

### `drive_list_snapshots`

| Parameter | Description |
|-----------|-------------|
| `shared_drive_name` | The shared drive's name, not its id, from `drive_list_shared_drives` or `drive_get_snapshot_overview` |

Reads `GET /proxy/drive/api/v1/snapshots/shared/<name>`. Snapshots come newest first. Each has `id`, `name` (left out when Drive has none), `description` (Drive's label, such as `Scheduled Snapshot` for one the schedule took), `created_at` and `locked`. A drive with no snapshots returns an empty list.

- Drive allows letters, digits, `_` and single dots in a shared drive name, and that is all this tool accepts. Any other name is refused before a request is sent.
- Drive answers a name no shared drive has with 403. The tool then checks the shared drive list and reports the drive as not found; a 403 for a listed drive stays a permission error.


## Users and groups

Both tools only read. No tool invites, changes or removes a user or group. User IDs and group IDs are separate families, and neither is a shared drive ID.

### `drive_list_users`

No parameters. Reads `GET /proxy/drive/api/v1/users?type=detail`, which adds the status, roles and owner flag that the plain user list lacks. Each user has `id`, `username`, `full_name`, `email` (left out when unset), `status` (`active`, `deactivated` or `pending`), `access_level`, `roles`, `personal_drive_enabled`, `must_change_password`, `linked_to_ad`, `has_ui_account`, `created_at` and `last_login` (left out when the user never logged in). `access_level` is worked out as Drive's web app does it: `owner` for the console owner, `admin` for any account with a console role, `user` for everyone else. `roles` lists the role keys, such as `super_administrator`; a role without a key, such as a custom one, still makes the user an admin but is not listed. Avatar URLs, SSO identifiers and employee numbers are left out.

### `drive_list_groups`

No parameters. Reads `GET /proxy/drive/api/v2/groups`, the UniFi OS user groups that shared drive access can be granted to. Each group has `id` and `name`. A NAS with no user groups returns an empty list.

## File services

### `drive_get_file_services`

No parameters. Returns `smb_enabled`, `nfs_enabled`, `time_machine_enabled`, `custom_domain` and `network_interfaces` (name, port type, link state and speed, address, MAC).

### `drive_get_smb_advanced_settings`

No parameters. Reads `GET /proxy/drive/api/v1/services/smb/advanced-settings` and returns `personal_drive_recycle_enabled`, the web app's SMB Trash for Personal Drives switch (files removed over SMB from a personal drive go to its Trash instead of being deleted), and `personal_drive_recycle_status`: `optimal`, or `migrateFirstFailed` / `migrateFailed` when one or more drives cannot move removed files to Trash yet. Shared drives set SMB Trash per drive, which this tool does not read.

### `drive_get_rsync_settings`

No parameters. Reads `GET /proxy/drive/api/v2/services/rsync/settings` and `GET /proxy/drive/api/v1/systems/info`, and returns `enabled`, `account_configured`, `account_username` and `ssh_enabled`. Rsync runs over SSH, so it does not work while `ssh_enabled` is false; the web app hides its rsync settings then. The account's password is never returned.

### `drive_set_file_service` (write)

| Parameter | Description |
|-----------|-------------|
| `service` | `smb`, `nfs` or `time_machine` |
| `enabled` | `true` to turn it on, `false` to turn it off |
| `confirm` | `false` (default) previews; `true` applies |

- Sends `PUT /proxy/drive/api/v1/services/<service>/settings` with `{"enable": ...}` and reads the setting back.
- Time Machine runs over SMB: turning it on while SMB is off is refused.
- Turning SMB off while Time Machine is on, or NFS off while clients are configured, adds a warning to the preview.
- Turning NFS on lists the clients that can mount again, with their shared drives and permissions.
- Turning NFS off keeps the NFS client list. The Drive web app clears it at that point; remove clients with `drive_remove_nfs_connection` if you want the same.
- Asking for the state the service is already in changes nothing and returns `changed: false`.

## NFS connections

`GET`/`PATCH /proxy/drive/api/v1/services/nfs/advanced-settings` hold every client in one list, and a `PATCH` of `connections` replaces the whole list while Drive keeps its other NFS settings (Drive refuses a `PUT` here). Each write tool reads the list, changes one client, sends every other client back exactly as it was read (including any setting this server does not know about), and reads the list again to check the result. If another client is missing afterwards, the tool reports it.

NFS writes from one server run one at a time. Just before the `PATCH`, a write reads the list once more and stops without writing if it changed since the change was planned, for example by an edit in the Drive web app. Run the tool again in that case.

### `drive_list_nfs_connections`

No parameters. Each connection has `client`, `async_writes`, `error_codes` and `shared_drives`; each shared drive has `id`, `name`, `status`, `encryption_status`, `permission` (`rw` or `ro`) and `export_path` (`/var/nfs/shared/<name>`).

### `drive_add_nfs_connection` (write)

| Parameter | Default | Description |
|-----------|---------|-------------|
| `client` | required | Client IP address, hostname, CIDR range or `*` pattern |
| `shared_drives` | required | `[{"id": "<shared drive id>", "permission": "rw"}]`; `permission` is `rw` (default) or `ro` |
| `async_writes` | `false` | Async writes: faster, but writes acknowledged before a NAS power loss can be lost |
| `confirm` | `false` | `true` saves |

- `client` may contain only letters, digits and `. : / * - _`, or be an IP address or range (IPv6 such as `::1` included). Spaces, commas and parentheses are refused so the value cannot carry export options.
- A client that matches every host (`*`, `0.0.0.0/0`, `::/0`) is allowed but gets a warning in the preview.
- Unknown shared drive IDs and a client that already has a connection are refused.
- Only shared drives can be exported over NFS; a personal drive is refused before anything is sent.
- A `shared_drives` entry copied from `drive_list_nfs_connections` can be passed as is; its read-only fields are ignored.
- On confirm, the client name goes through Drive's `POST .../nfs/test-hostnames` check first, as in the web app. A client Drive flags is not saved.

### `drive_update_nfs_connection` (write)

| Parameter | Description |
|-----------|-------------|
| `client` | The client as listed |
| `shared_drives` | Replaces the client's whole shared drive list |
| `async_writes` | New async setting |
| `confirm` | `true` saves |

Pass only the fields you want to change — current values are automatically preserved. In `shared_drives`, a drive the client already has keeps its current permission when `permission` is left out; only a newly granted drive defaults to `rw`. To change the client address itself, remove the connection and add a new one.

### `drive_remove_nfs_connection` (write, destructive)

| Parameter | Description |
|-----------|-------------|
| `client` | The client as listed |
| `confirm` | `true` removes |

The client can no longer mount anything. No data on the shared drives is touched, and the other clients are kept.

## Logs

### `drive_list_logs`

Reads the system log the Drive web app shows under System Log, newest first, from `GET /proxy/drive/api/v2/systems/logs`. A log entry holds an event name and the values to fill in, so the tool also reads `GET /proxy/drive/api/v2/systems/log-definitions` for each event's title and text.

| Parameter | Default | Description |
|-----------|---------|-------------|
| `limit` | `50` | Most entries per page, 1 to 500 |
| `severities` | all | Any of `low`, `medium`, `high`, `very_high` |
| `category` | all | A category such as `activity`, `storage` or `settings` |
| `types` | all | Types such as `storagePool`, `drive`, `hotSpare`, `userAccess`, `fanMode` |
| `keyword` | none | Only entries whose text matches it |
| `scope` | `all` | `audit` for user and admin actions, `flow` for file activity |
| `after`, `before` | none | ISO 8601 times with an offset, such as `2026-11-20T00:00:00Z` |
| `cursor` | none | `next_cursor` from the previous page |

Each entry has `time` (ISO 8601 with the NAS's UTC offset), `severity`, `category`, `type`, `event` (such as `DriveInserted`), `title` and `message`. `message` is the sentence the web app shows, so it names the users, client addresses, drives and pools involved. Entry ids and the ids behind the web app's detail panels are left out.

`next_cursor` is set when there are more entries. Pass it back as `cursor` with the same filters: Drive ties a cursor to the filters it was returned with.

A category is sent to Drive as its list of types, because Drive ignores a category filter. Drive answers an unknown category or type with an empty list, so the tool checks both against the firmware's own definitions first and returns an error listing the valid values instead.


## Performance

All three are reads. Drive reports throughput in KB/s.

### `drive_get_network_throughput`

No parameters. Reads `GET /proxy/drive/api/v2/systems/network-io` and returns `receive_kbps`, `transmit_kbps` and the `timestamp` Drive took the sample at. It is the live figure the dashboard's Network Throughput graph shows, not an average.

### `drive_get_fan_profile`

No parameters. Reads `GET /proxy/drive/api/v2/systems/fan-control` and returns `current_profile`, `current_label` and `available_profiles` (each a `profile` and a `label`). Drive's profile names map to the web app's labels: `cooling` is Cooling, `default` is Balanced and `quiet` is Quiet. Fan control aims at a disk temperature range; the profile sets how hard it works for it. There is no tool that changes the profile.

### `drive_get_disk_stats`

| Parameter | Default | Description |
|-----------|---------|-------------|
| `hours` | `24` | How far back to read, 1 to 2160 (90 days) |
| `include_samples` | `false` | Also return every bucket's values |

Reads `GET /proxy/drive/api/v2/systems/disk-stats` with a window ending now. Buckets follow the dashboard's steps: 15 minutes under 7 days, 1 hour under 30 days, 6 hours beyond. Returns `window_start`, `window_end`, `interval_seconds`, `sample_count` and `disks`. Each disk has `slot_id` and `bay_type` (as `drive_list_disks` reports them), `type`, `samples_with_data`, `read_kbps_avg`/`_max`, `write_kbps_avg`/`_max`, `temperature_c_latest`/`_max`, `bad_sector_count_latest` and `bad_sector_count_increase`. With `include_samples`, `samples` holds one entry per bucket, oldest first; a bucket Drive has no data for carries only its `time`. `samples_with_data` counts the buckets Drive has data for, which can be far fewer than `sample_count` over a long window.
