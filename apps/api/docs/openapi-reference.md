# unifi-api-server REST Reference

> Auto-generated from `openapi.json` by `unifi_api.graphql.docgen`.
> Regenerate with `python -m unifi_api.graphql.docgen`.


## Site Manager connection

### `DELETE /v1/sitemanager/connection` — Delete

### `GET /v1/sitemanager/connection` — Get


**Returns:** `SiteManagerConnectionOut`

### `PATCH /v1/sitemanager/connection` — Patch


**Returns:** `SiteManagerConnectionOut`

### `POST /v1/sitemanager/connection` — Create

### `POST /v1/sitemanager/connection/probe` — Probe


**Returns:** `SiteManagerProbeOut`


## access/credentials

### `GET /v1/sites/{site_id}/credentials` — List Credentials


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_CredentialModel_`

### `GET /v1/sites/{site_id}/credentials/{credential_id}` — Get Credential


**Parameters:**

- `site_id` (path) (required)
- `credential_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_CredentialModel_`


## access/devices

### `GET /v1/sites/{site_id}/access-devices` — List Access Devices


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/access-devices/{device_id}` — Get Access Device


**Parameters:**

- `site_id` (path) (required)
- `device_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/access-devices/{device_id}/configs` — Get Device Configs


**Parameters:**

- `site_id` (path) (required)
- `device_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## access/doors

### `GET /v1/sites/{site_id}/door-groups` — List Door Groups


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/doors` — List Doors


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_DoorModel_`

### `GET /v1/sites/{site_id}/doors/{door_id}` — Get Door


**Parameters:**

- `site_id` (path) (required)
- `door_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_DoorModel_`

### `GET /v1/sites/{site_id}/doors/{door_id}/status` — Get Door Status


Per-door status (nested under /doors/{door_id}/status).

Mirrors the protect /cameras/{id}/analytics nested-detail pattern.
DoorManager.get_door_status raises UniFiNotFoundError on miss → 404.


**Parameters:**

- `site_id` (path) (required)
- `door_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## access/events

### `GET /v1/sites/{site_id}/access/activity-summary` — Get Access Activity Summary


**Parameters:**

- `site_id` (path) (required)
- `door_id` (query)
- `days` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/access/events` — List Access Events


List one topic of the Access log, newest first, as far back as the controller keeps it.


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `topic` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/access/events/{event_id}` — Get Access Event


**Parameters:**

- `site_id` (path) (required)
- `event_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/access/recent-events` — Recent Access Events


Return a snapshot of the websocket ring buffer.

Differs from the SSE stream at ``/v1/streams/access/events``: this is
a buffer-snapshot REST surface, not a tailing stream. Mirrors PR3's
protect ``/recent-events`` shape: ``{events, count, source, buffer_size}``.
``EventManager.get_recent_from_buffer`` is synchronous (in-memory ring
buffer read).

Only the Access API key feeds the buffer. Without that connection, and with
nothing unexpired buffered, the answer is 501 ``api_key_required`` rather
than an empty list that reads as no activity.


**Parameters:**

- `site_id` (path) (required)
- `event_type` (query)
- `door_id` (query)
- `limit` (query)
- `controller` (query)


**Returns:** `object`


## access/policies

### `GET /v1/sites/{site_id}/policies` — List Policies


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/policies/{policy_id}` — Get Policy


**Parameters:**

- `site_id` (path) (required)
- `policy_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## access/schedules

### `GET /v1/sites/{site_id}/schedules` — List Schedules


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`


## access/system

### `GET /v1/sites/{site_id}/access/health` — Get Access Health


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/access/system-info` — Get Access System Info


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## access/users

### `GET /v1/sites/{site_id}/users` — List Users


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_UserModel_`

### `GET /v1/sites/{site_id}/users/{user_id}` — Get User


Fetch a user by listing then filtering — no native get_user method.


**Parameters:**

- `site_id` (path) (required)
- `user_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_UserModel_`


## access/visitors

### `GET /v1/sites/{site_id}/visitors` — List Visitors


List UniFi Access Developer API visitors. Returned UUIDs are scoped to the Access Developer API visitor family and must not be passed to other Access user or credential operations.


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/visitors/{visitor_id}` — Get Visitor


Get a UniFi Access Developer API visitor by a UUID returned from the visitor family. Do not pass IDs from other Access user or credential operations.


**Parameters:**

- `site_id` (path) (required)
- `visitor_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## drive/file-services

### `GET /v1/sites/{site_id}/drive/file-services` — Get Drive file services


Whether SMB, NFS and Time Machine are enabled on the NAS, and the network interfaces clients connect to. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/drive/nfs-connections` — List Drive NFS connections


NFS clients allowed to mount shared drives, with the shared drives each may mount and the export path to mount. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/drive/rsync-settings` — Get Drive rsync settings


Whether the rsync service is on, whether a dedicated rsync account is set and its username (never its password), and whether SSH, which rsync needs, is on. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/drive/smb-advanced-settings` — Get Drive SMB advanced settings


Whether SMB Trash for personal drives is on (files removed over SMB go to Trash instead of being deleted) and whether every personal drive could move to it. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## drive/logs

### `GET /v1/sites/{site_id}/drive/logs` — List Drive system log entries


The NAS's system log, newest first, as the Drive UI's System Log shows it: time, severity, category, type, event and message. Messages name the users, client addresses, drives and pools involved. One page per call; pass next_cursor back as cursor, with the same filters, for the next. An unknown category or type is a 422. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `severities` (query)
- `category` (query)
- `types` (query)
- `keyword` (query)
- `scope` (query)
- `after` (query)
- `before` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`


## drive/performance

### `GET /v1/sites/{site_id}/drive/disk-stats` — Get Drive disk stats


Each disk's temperature, read and write throughput (KB/s) and bad sector count over the last hours, summarized per disk. Buckets are 15 minutes under 7 days, 1 hour under 30 days, 6 hours beyond. Per-bucket samples only with include_samples; they are large over long windows. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `hours` (query)
- `include_samples` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/drive/fan-profile` — Get Drive fan profile


The NAS's fan mode and the modes it offers, with the names the Drive web app shows (Cooling, Balanced, Quiet). The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/drive/network-throughput` — Get Drive network throughput


The NAS's network throughput right now: data received and sent, in KB/s. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## drive/shared-drives

### `GET /v1/sites/{site_id}/drive/shared-drives` — List Drive shared drives


Shared drives with their storage pool, usage, quota, status, encryption, snapshot and remote-backup flags. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/drive/shared-drives/{drive_id}` — Get a Drive shared drive


One shared drive by id. Drive omits the protection flags and member count that the list includes. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `drive_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## drive/snapshots

### `GET /v1/sites/{site_id}/drive/snapshot-overview` — Get Drive snapshot overview


Every shared and personal drive's snapshot settings and state: snapshot limit and count, locked and pending-deletion counts, space held, last and next snapshot time, whether snapshots are paused and why, and the schedule. A drive whose snapshots were never set up is listed with configured false and a zero limit. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/drive/snapshots/shared/{shared_drive_name}` — List a Drive shared drive's snapshots


One shared drive's snapshots, newest first (id, name, Drive's label, creation time, locked), by the shared drive's name, not its id: the name the shared drive list or the snapshot overview reports. A name no shared drive has is a 404. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `shared_drive_name` (path) (required)
- `controller` (query)


**Returns:** `object`


## drive/storage

### `GET /v1/sites/{site_id}/drive/disks` — List Drive disks


Drive bays and SSD cache slots with the disk in each, its pool membership and SMART health. Empty bays are left out unless include_empty is true. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `include_empty` (query)
- `include_cache` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/drive/storage-pools` — List Drive storage pools


Storage pools with capacity, usage and status, and each pool's RAID groups: the RAID level in effect versus the configured one, disk-failure protection, and rebuild or expansion progress. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/drive/storage-usage` — Get Drive storage usage


Each storage pool's capacity, used and free space, and what the used space is used by: personal drives, shared drives, Microsoft 365 backups, snapshots and the rest (system and other data). pool_id is the id the storage pool list reports. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## drive/system

### `GET /v1/sites/{site_id}/drive/system` — Get Drive system info


The NAS console's name, model, MAC, UniFi OS firmware and any available update, device state, uptime, CPU load and temperature, and memory. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## drive/users

### `GET /v1/sites/{site_id}/drive/groups` — List Drive user groups


The UniFi OS user groups that shared drive access can be granted to, with id and name. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/drive/users` — List Drive users


The NAS's users with username, full name, email, status, access level (owner, admin or user), console roles, personal drive and Active Directory flags, and last login. The path site_id is ignored. Read-only, through the NAS console session. These IDs are scoped to the UniFi Drive tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## innerspace/devices

### `GET /v1/sites/{site_id}/innerspace/access-points` — List InnerSpace access points


Access points with position, height, azimuth and mount. The path site_id is ignored; filter by InnerSpace site with innerspace_site_id. Read-only, through the console session. These IDs are scoped to the InnerSpace tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `innerspace_site_id` (query)
- `unit` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/innerspace/floor-plans/{plan_id}/devices` — List the devices placed on an InnerSpace floor plan


Devices placed on one floor plan with position and height. The result reports limit, total and whether the list was cut. The path site_id is ignored; filter by InnerSpace site with innerspace_site_id. Read-only, through the console session. These IDs are scoped to the InnerSpace tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `plan_id` (path) (required)
- `limit` (query)
- `unit` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/innerspace/inventory` — List unplaced InnerSpace inventory


Devices the console has adopted that are not yet placed on a floor plan. The path site_id is ignored; filter by InnerSpace site with innerspace_site_id. Read-only, through the console session. These IDs are scoped to the InnerSpace tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `innerspace_site_id` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/innerspace/switches` — List InnerSpace switches


Switches with position. The path site_id is ignored; filter by InnerSpace site with innerspace_site_id. Read-only, through the console session. These IDs are scoped to the InnerSpace tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `innerspace_site_id` (query)
- `unit` (query)
- `controller` (query)


**Returns:** `object`


## innerspace/floor-plans

### `GET /v1/sites/{site_id}/innerspace/floor-plans` — List InnerSpace floor plans


Floor plans with scale, image size, image file name and image scale and offset. The path site_id is ignored; filter by InnerSpace site with innerspace_site_id. Read-only, through the console session. These IDs are scoped to the InnerSpace tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `innerspace_site_id` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/innerspace/floor-plans/{plan_id}/asset` — Get InnerSpace plan image metadata


Image metadata of one floor plan: file name, type, pixel size and scale. The API never returns the image; read it through the InnerSpace MCP server's plan image resources. The path site_id is ignored; filter by InnerSpace site with innerspace_site_id. Read-only, through the console session. These IDs are scoped to the InnerSpace tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `plan_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## innerspace/project

### `GET /v1/sites/{site_id}/innerspace/floor-plans/{plan_id}/walls` — List the walls of an InnerSpace floor plan


Walls of one floor plan with end points in the plan's own frame. The result reports limit, total and whether the list was cut. The path site_id is ignored; filter by InnerSpace site with innerspace_site_id. Read-only, through the console session. These IDs are scoped to the InnerSpace tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `plan_id` (path) (required)
- `limit` (query)
- `unit` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/innerspace/project` — Get the InnerSpace project


The project's title, its floor plans with their scale, and its wall types; every shape with include_shapes (large). The path site_id is ignored; filter by InnerSpace site with innerspace_site_id. Read-only, through the console session. These IDs are scoped to the InnerSpace tool family — do not pass them to other products' tools.


**Parameters:**

- `site_id` (path) (required)
- `include_shapes` (query)
- `unit` (query)
- `controller` (query)


**Returns:** `object`


## innerspace/status

### `GET /v1/sites/{site_id}/innerspace/status` — Get InnerSpace status


Whether the InnerSpace application is installed and running on the UniFi OS console, with its version. The path site_id is ignored. Read-only, through the console session.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## network/clients

### `GET /v1/sites/{site_id}/blocked-clients` — List Blocked Clients


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_BlockedClientModel_`

### `GET /v1/sites/{site_id}/client-sessions` — Get Client Sessions


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/client-wifi-details/{mac}` — Get Client Wifi Details


**Parameters:**

- `site_id` (path) (required)
- `mac` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/clients` — List Clients


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_ClientModel_`

### `GET /v1/sites/{site_id}/clients/{mac}` — Get Client


**Parameters:**

- `site_id` (path) (required)
- `mac` (path) (required)
- `controller` (query)


**Returns:** `Detail_ClientModel_`


## network/devices

### `GET /v1/sites/{site_id}/devices` — List Devices


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_DeviceModel_`

### `GET /v1/sites/{site_id}/devices/{mac}` — Get Device


**Parameters:**

- `site_id` (path) (required)
- `mac` (path) (required)
- `controller` (query)


**Returns:** `Detail_DeviceModel_`

### `GET /v1/sites/{site_id}/devices/{mac}/outlets` — Get Pdu Outlets


**Parameters:**

- `site_id` (path) (required)
- `mac` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/devices/{mac}/radio` — Get Device Radio


**Parameters:**

- `site_id` (path) (required)
- `mac` (path) (required)
- `controller` (query)


**Returns:** `object`


## network/dns

### `GET /v1/sites/{site_id}/dns-records` — List Dns Records


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_DnsRecordModel_`

### `GET /v1/sites/{site_id}/dns-records/{record_id}` — Get Dns Record Details


**Parameters:**

- `site_id` (path) (required)
- `record_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_DnsRecordModel_`


## network/dynamic_dns

### `GET /v1/sites/{site_id}/dynamic-dns` — List Dynamic Dns


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_DynamicDnsModel_`

### `GET /v1/sites/{site_id}/dynamic-dns/{entry_id}` — Get Dynamic Dns Entry Details


**Parameters:**

- `site_id` (path) (required)
- `entry_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_DynamicDnsModel_`


## network/firewall

### `GET /v1/sites/{site_id}/acl-rules` — List Acl Rules


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_AclRuleModel_`

### `GET /v1/sites/{site_id}/acl-rules/{rule_id}` — Get Acl Rule Details


**Parameters:**

- `site_id` (path) (required)
- `rule_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_AclRuleModel_`

### `GET /v1/sites/{site_id}/firewall/groups` — List Firewall Groups


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_FirewallGroupModel_`

### `GET /v1/sites/{site_id}/firewall/groups/{group_id}` — Get Firewall Group Details


**Parameters:**

- `site_id` (path) (required)
- `group_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_FirewallGroupModel_`

### `GET /v1/sites/{site_id}/firewall/legacy-rules` — List Legacy Firewall Rules


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_LegacyFirewallRuleModel_`

### `GET /v1/sites/{site_id}/firewall/policy-order` — Get the V2 firewall policy order for a zone pair


Returns the order of the user-defined firewall policies for a source/destination zone pair, read through the V2 API with Network session credentials. These IDs are scoped to the V2 firewall policy tool family — do not pass them to the Integration API ordering queries or actions.


**Parameters:**

- `site_id` (path) (required)
- `source_zone_id` (query) (required)
- `destination_zone_id` (query) (required)
- `controller` (query)


**Returns:** `Detail_FirewallPolicyOrderModel_`

### `GET /v1/sites/{site_id}/firewall/policy-ordering` — Get firewall policy ordering for a zone pair (integration API)


Returns the user-defined firewall policy ordering for a source/destination zone pair, sourced from the UniFi public integration API. Policy IDs in the response are integration-API UUIDs scoped to the ordering tool family — use them only with the matching reorder action; they do NOT correspond to the policy IDs returned by /firewall/rules or other controller-API endpoints. Requires a UniFi API key (UNIFI_API_KEY).


**Parameters:**

- `site_id` (path) (required)
- `source_firewall_zone_id` (query) (required)
- `destination_firewall_zone_id` (query) (required)
- `controller` (query)


**Returns:** `Detail_FirewallPolicyOrderingModel_`

### `GET /v1/sites/{site_id}/firewall/rules` — List Firewall Rules


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_FirewallRuleModel_`

### `GET /v1/sites/{site_id}/firewall/rules/{rule_id}` — Get Firewall Rule


**Parameters:**

- `site_id` (path) (required)
- `rule_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_FirewallRuleModel_`

### `POST /v1/sites/{site_id}/firewall/snapshots` — Save Firewall Snapshot


Read the whole firewall fresh (policies, zones, firewall groups, legacy rules) and keep it in this server's memory as a snapshot. Returns its snapshot_id and counts, not the records. Snapshots last 24 hours, up to 20 per controller, and none survive a restart.


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)

### `GET /v1/sites/{site_id}/firewall/snapshots/{snapshot_id}` — Get Firewall Snapshot


A saved firewall snapshot's ID, counts and lifetime. The records stay on the server.


**Parameters:**

- `site_id` (path) (required)
- `snapshot_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_dict_`

### `GET /v1/sites/{site_id}/firewall/snapshots/{snapshot_id}/changes` — Compare Firewall Snapshots


What changed from the `since` snapshot to this one: records added and removed (whole), and for changed records just the fields that differ. Both snapshots must come from the same console and site.


**Parameters:**

- `site_id` (path) (required)
- `snapshot_id` (path) (required)
- `since` (query) (required)
- `controller` (query)


**Returns:** `Detail_dict_`

### `GET /v1/sites/{site_id}/firewall/zones` — List Firewall Zones


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_FirewallZoneModel_`


## network/gateway_settings

### `GET /v1/sites/{site_id}/gateway-settings` — Get Gateway Settings


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_GatewaySettingsModel_`


## network/groups

### `GET /v1/sites/{site_id}/ap-groups` — List Ap Groups


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_ApGroupModel_`

### `GET /v1/sites/{site_id}/ap-groups/{group_id}` — Get Ap Group Details


**Parameters:**

- `site_id` (path) (required)
- `group_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_ApGroupModel_`

### `GET /v1/sites/{site_id}/client-groups` — List Client Groups


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_ClientGroupModel_`

### `GET /v1/sites/{site_id}/client-groups/{group_id}` — Get Client Group Details


**Parameters:**

- `site_id` (path) (required)
- `group_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_ClientGroupModel_`

### `GET /v1/sites/{site_id}/user-groups` — List User Groups


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_UserGroupModel_`

### `GET /v1/sites/{site_id}/user-groups/{group_id}` — Get User Group Details


**Parameters:**

- `site_id` (path) (required)
- `group_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_UserGroupModel_`


## network/incident_evidence

### `GET /v1/sites/{site_id}/incident-evidence/network` — Get Network Incident Evidence


Collect bounded, read-only Network event evidence for one incident window. Returns a unifi-incident-evidence-view by default: every source's coverage, failures and budget usage plus bounded record citations, with omitted records counted; detail=full returns the whole unifi-incident-evidence document. The read stops at the first spent budget and says so; check coverage_complete before treating an empty result as an all-clear.


**Parameters:**

- `site_id` (path) (required)
- `start` (query) (required)
- `end` (query) (required)
- `device_macs` (query)
- `location_id` (query)
- `max_window_seconds` (query)
- `max_events` (query)
- `max_calls` (query)
- `max_elapsed_ms` (query)
- `mappings` (query)
- `detail` (query)
- `max_records_returned` (query)
- `resume_after` (query)
- `controller` (query)


**Returns:** `Detail_dict_`


## network/ips_suppression

### `GET /v1/sites/{site_id}/ips-suppressions` — List Ips Suppressions


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_IpsSuppressionsModel_`


## network/lldp

### `GET /v1/sites/{site_id}/lldp-neighbors` — List Lldp Neighbors


**Parameters:**

- `site_id` (path) (required)
- `device_mac` (query) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`


## network/lookup

### `GET /v1/sites/{site_id}/lookup-by-ip` — Lookup Client By Ip


**Parameters:**

- `site_id` (path) (required)
- `ip` (query) (required)
- `controller` (query)


**Returns:** `object`


## network/matter

### `GET /v1/sites/{site_id}/matter/nodes` — List Matter Nodes


List Matter nodes commissioned through the Network 11+ console (session auth required; setup/pairing codes are never returned). thread_client_id links to the matching client record retrieved via unifi_list_clients(filter_type='thread').


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_MatterNodeModel_`

### `GET /v1/sites/{site_id}/thread-networks` — List Thread Networks


List Thread networks detected by the Network 11+ console (session auth required). Commissioned Matter nodes link to Thread client records via thread_client_id (unifi_list_clients(filter_type='thread')).


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_ThreadNetworkModel_`


## network/mdns

### `GET /v1/sites/{site_id}/mdns-settings` — Get Mdns Settings


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_MdnsSettingsModel_`


## network/mgmt

### `GET /v1/sites/{site_id}/mgmt-settings` — Get Mgmt Settings


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## network/nat

### `GET /v1/sites/{site_id}/nat-rules` — List Nat Rules


List V2 NAT rules in descending controller ID order. These IDs are scoped to the V2 NAT tool family — do not pass them to port-forward or Integration API tools.


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_NatRuleModel_`

### `GET /v1/sites/{site_id}/nat-rules/{rule_id}` — Get Nat Rule


Get a NAT rule by its V2 NAT-family ID; port-forward and Integration API IDs are not portable.


**Parameters:**

- `site_id` (path) (required)
- `rule_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_NatRuleModel_`


## network/networks

### `GET /v1/sites/{site_id}/networks` — List Networks


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_NetworkModel_`

### `GET /v1/sites/{site_id}/networks/{network_id}` — Get Network


**Parameters:**

- `site_id` (path) (required)
- `network_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_NetworkModel_`


## network/observability

### `GET /v1/sites/{site_id}/alerts` — Get Alerts


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/anomalies` — Get Anomalies


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/ips-events` — Get Ips Events


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/speedtest-results` — Get Speedtest Results


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/speedtest-status` — Get Speedtest Status


**Parameters:**

- `site_id` (path) (required)
- `gateway_mac` (query) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/stats/clients/{mac}` — Get Client Stats


TIMESERIES; calls stats_manager.get_client_stats (PR4).


**Parameters:**

- `site_id` (path) (required)
- `mac` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/stats/dashboard` — Get Dashboard Stats


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/stats/devices/{mac}` — Get Device Stats


TIMESERIES; calls stats_manager.get_device_stats (PR4).


**Parameters:**

- `site_id` (path) (required)
- `mac` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/stats/dpi` — Get Dpi Stats


DPI restriction rules and groups (configuration, not traffic); stats_manager.get_dpi_stats.


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/stats/dpi/clients/{mac}` — Get Client Dpi Traffic


**Parameters:**

- `site_id` (path) (required)
- `mac` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/stats/dpi/site` — Get Site Dpi Traffic


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/stats/gateway` — Get Gateway Stats


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/stats/network` — Get Network Stats


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`


## network/policy

### `GET /v1/sites/{site_id}/content-filters` — List Content Filters


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_ContentFilterModel_`

### `GET /v1/sites/{site_id}/content-filters/{filter_id}` — Get Content Filter Details


**Parameters:**

- `site_id` (path) (required)
- `filter_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_ContentFilterModel_`

### `GET /v1/sites/{site_id}/dpi-applications` — List Dpi Applications


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_DpiApplicationModel_`

### `GET /v1/sites/{site_id}/dpi-categories` — List Dpi Categories


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_DpiCategoryModel_`

### `GET /v1/sites/{site_id}/oon-policies` — List Oon Policies


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_OonPolicyModel_`

### `GET /v1/sites/{site_id}/oon-policies/{policy_id}` — Get Oon Policy Details


**Parameters:**

- `site_id` (path) (required)
- `policy_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_OonPolicyModel_`

### `GET /v1/sites/{site_id}/port-forwards` — List Port Forwards


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_PortForwardModel_`

### `GET /v1/sites/{site_id}/port-forwards/{port_forward_id}` — Get Port Forward


**Parameters:**

- `site_id` (path) (required)
- `port_forward_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_PortForwardModel_`

### `GET /v1/sites/{site_id}/qos-rules` — List Qos Rules


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_QosRuleModel_`

### `GET /v1/sites/{site_id}/qos-rules/{rule_id}` — Get Qos Rule Details


**Parameters:**

- `site_id` (path) (required)
- `rule_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_QosRuleModel_`


## network/routes

### `GET /v1/sites/{site_id}/active-routes` — List Active Routes


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_ActiveRouteModel_`

### `GET /v1/sites/{site_id}/static-routes` — List Routes


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_RouteModel_`

### `GET /v1/sites/{site_id}/static-routes/{route_id}` — Get Route Details


**Parameters:**

- `site_id` (path) (required)
- `route_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_RouteModel_`

### `GET /v1/sites/{site_id}/traffic-routes` — List Traffic Routes


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_TrafficRouteModel_`

### `GET /v1/sites/{site_id}/traffic-routes/{route_id}` — Get Traffic Route Details


**Parameters:**

- `site_id` (path) (required)
- `route_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_TrafficRouteModel_`


## network/snmp

### `GET /v1/sites/{site_id}/snmp-settings` — Get Snmp Settings


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## network/switch

### `GET /v1/sites/{site_id}/port-profiles` — List Port Profiles


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_PortProfileModel_`

### `GET /v1/sites/{site_id}/port-profiles/{profile_id}` — Get Port Profile Details


**Parameters:**

- `site_id` (path) (required)
- `profile_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_PortProfileModel_`

### `GET /v1/sites/{site_id}/port-stats` — List Port Stats


**Parameters:**

- `site_id` (path) (required)
- `device_mac` (query) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/switch-capabilities` — Get Switch Capabilities


**Parameters:**

- `site_id` (path) (required)
- `device_mac` (query) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/switch-ports` — List Switch Ports


**Parameters:**

- `site_id` (path) (required)
- `device_mac` (query) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`


## network/system

### `GET /v1/sites/{site_id}/alarms` — List Alarms


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/autobackup-settings` — Get Autobackup Settings


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/backups` — List Backups


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/event-types` — Get Event Types


DETAIL — event_manager.get_event_types (async method, returns list).


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/network-health` — Get Network Health


LIST kind per Phase 4A — manager returns multi-element list of subsystems.


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/site-settings` — Get Site Settings


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/system-info` — Get System Info


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/top-clients` — Get Top Clients


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`


## network/threat_management

### `GET /v1/sites/{site_id}/threat-management-settings` — Get Threat Management Settings


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_ThreatManagementSettingsModel_`


## network/threat_posture

### `GET /v1/sites/{site_id}/threat-posture` — Get Threat Posture


Read CyberSecure posture. Gateway device IDs belong to the legacy Network device family.


**Parameters:**

- `site_id` (path) (required)
- `period` (query)
- `controller` (query)


**Returns:** `Detail_ThreatPostureModel_`


## network/traffic-flows

### `GET /v1/sites/{site_id}/traffic-flow-statistics` — Get Traffic Flow Statistics


**Parameters:**

- `site_id` (path) (required)
- `period` (query)
- `top` (query)
- `controller` (query)


**Returns:** `Detail_TrafficFlowStatisticsModel_`

### `GET /v1/sites/{site_id}/traffic-flows` — Get Traffic Flows


Some controller versions serve at most 5,000 flows per query (see truncated) and leave rarer records out of a broad one: a query with no risk or action filter, or several risk values, can omit medium/high-risk and blocked flows that a single-value query returns. On those versions, query risky and blocked flows on their own.


**Parameters:**

- `site_id` (path) (required)
- `within_hours` (query)
- `time_from` (query)
- `time_to` (query)
- `search_text` (query)
- `risk` (query)
- `action` (query)
- `direction` (query)
- `protocol` (query)
- `service` (query)
- `source_mac` (query)
- `source_ip` (query)
- `source_name` (query)
- `source_network_id` (query)
- `source_port` (query)
- `destination_domain` (query)
- `destination_ip` (query)
- `destination_port` (query)
- `destination_region` (query)
- `page_size` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `TrafficFlowPage`


## network/vouchers

### `GET /v1/sites/{site_id}/voucher-details/{voucher_id}` — Get Voucher Details


**Parameters:**

- `site_id` (path) (required)
- `voucher_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_VoucherModel_`

### `GET /v1/sites/{site_id}/vouchers` — List Vouchers


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_VoucherModel_`


## network/vpn

### `GET /v1/sites/{site_id}/teleport-settings` — Get Teleport Settings


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_TeleportSettingsModel_`

### `GET /v1/sites/{site_id}/vpn-clients` — List Vpn Clients


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_VpnClientModel_`

### `GET /v1/sites/{site_id}/vpn-clients/{client_id}` — Get Vpn Client Details


**Parameters:**

- `site_id` (path) (required)
- `client_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_VpnClientModel_`

### `GET /v1/sites/{site_id}/vpn-servers` — List Vpn Servers


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_VpnServerModel_`

### `GET /v1/sites/{site_id}/vpn-servers/{server_id}` — Get Vpn Server Details


**Parameters:**

- `site_id` (path) (required)
- `server_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_VpnServerModel_`


## network/wireless

### `GET /v1/sites/{site_id}/available-channels` — List Available Channels


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_AvailableChannelModel_`

### `GET /v1/sites/{site_id}/rf-scan-results` — List Rf Scan Results


**Parameters:**

- `site_id` (path) (required)
- `ap_mac` (query) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_RfScanResultModel_`

### `GET /v1/sites/{site_id}/rogue-aps` — List Rogue Aps


**Parameters:**

- `site_id` (path) (required)
- `within_hours` (query)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`


## network/wlans

### `GET /v1/sites/{site_id}/wlans` — List Wlans


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_WlanModel_`

### `GET /v1/sites/{site_id}/wlans/{wlan_id}` — Get Wlan


**Parameters:**

- `site_id` (path) (required)
- `wlan_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_WlanModel_`


## protect/cameras

### `GET /v1/sites/{site_id}/cameras` — List Cameras


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_CameraModel_`

### `GET /v1/sites/{site_id}/cameras/{camera_id}` — Get Camera


**Parameters:**

- `site_id` (path) (required)
- `camera_id` (path) (required)
- `controller` (query)


**Returns:** `Detail_CameraModel_`

### `GET /v1/sites/{site_id}/cameras/{camera_id}/analytics` — Get Camera Analytics


**Parameters:**

- `site_id` (path) (required)
- `camera_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/cameras/{camera_id}/detection-areas` — List Camera Detection Areas


**Parameters:**

- `site_id` (path) (required)
- `camera_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/cameras/{camera_id}/snapshot` — Get Camera Snapshot


Return snapshot metadata (size_bytes / content_type / captured_at).

The manager returns raw JPEG bytes; the SnapshotSerializer surfaces
metadata only. A future ``/snapshot/raw`` endpoint that returns the
binary body is deferred to Phase 5B if a UI consumer needs it.


**Parameters:**

- `site_id` (path) (required)
- `camera_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/cameras/{camera_id}/streams` — Get Camera Streams


**Parameters:**

- `site_id` (path) (required)
- `camera_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/chimes` — List Chimes


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`


## protect/events

### `GET /v1/sites/{site_id}/event-thumbnails/{event_id}` — Get Event Thumbnail


**Parameters:**

- `site_id` (path) (required)
- `event_id` (path) (required)
- `width` (query)
- `height` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/events` — List Events


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_EventModel_`

### `GET /v1/sites/{site_id}/events/{event_id}` — Get Event


**Parameters:**

- `site_id` (path) (required)
- `event_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/recent-events` — Recent Events


Return a snapshot of the websocket ring buffer.

Differs from the SSE stream at ``/v1/streams/protect/events``: this is
a buffer-snapshot REST surface, not a tailing stream. ``DETAIL`` render
kind — the manager's wrapper dict (events / count / source / buffer_size)
is itself the payload.


**Parameters:**

- `site_id` (path) (required)
- `event_type` (query)
- `camera_id` (query)
- `min_confidence` (query)
- `limit` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/recording-status` — Get Recording Status


Return current recording state for one or all cameras.

The ``camera_id`` query is optional: omitting it returns the
aggregate (all cameras), supplying it scopes to one camera and
raises 404 via UniFiNotFoundError if the camera is unknown.


**Parameters:**

- `site_id` (path) (required)
- `camera_id` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/recordings` — List Recordings


**Parameters:**

- `site_id` (path) (required)
- `camera_id` (query) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/recordings/{recording_id}` — Get Recording


**Parameters:**

- `site_id` (path) (required)
- `recording_id` (path) (required)
- `camera_id` (query) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/smart-detections` — List Smart Detections


List smart detections, most recent first.

A page can hold fewer items than the limit, or none, while ``next_cursor``
is set: detections below ``min_confidence`` are left out after the console
answers. The list ends when ``next_cursor`` is null.


**Parameters:**

- `site_id` (path) (required)
- `camera_id` (query)
- `detection_type` (query)
- `min_confidence` (query)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`


## protect/incident_evidence

### `GET /v1/sites/{site_id}/incident-evidence/protect` — Get Protect Incident Evidence


Collect bounded, read-only Protect event evidence for one incident window. Returns a unifi-incident-evidence-view by default: every source's coverage, failures and budget usage plus bounded record citations, with omitted records counted; detail=full returns the whole unifi-incident-evidence document. Each camera ID is its own source. The read stops at the first spent budget and says so; check coverage_complete before treating an empty result as an all-clear.


**Parameters:**

- `site_id` (path) (required)
- `start` (query) (required)
- `end` (query) (required)
- `camera_ids` (query)
- `location_id` (query)
- `max_window_seconds` (query)
- `max_events` (query)
- `max_calls` (query)
- `max_elapsed_ms` (query)
- `mappings` (query)
- `detail` (query)
- `max_records_returned` (query)
- `resume_after` (query)
- `controller` (query)


**Returns:** `Detail_dict_`


## protect/lights

### `GET /v1/sites/{site_id}/lights` — List Lights


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/lights/{light_id}` — Get Light Details


No native ``protect_get_light`` tool exists — filter from LIST.

LightManager._get_light raises UniFiNotFoundError, but list_lights
does not invoke that helper. We wrap the manager call defensively
so any future refactor that surfaces UniFiNotFoundError keeps mapping
cleanly to a 404.


**Parameters:**

- `site_id` (path) (required)
- `light_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## protect/liveviews

### `GET /v1/sites/{site_id}/liveviews` — List Liveviews


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/liveviews/{liveview_id}` — Get Liveview


No native ``protect_get_liveview`` tool — filter from LIST.


**Parameters:**

- `site_id` (path) (required)
- `liveview_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## protect/recognition

### `GET /v1/sites/{site_id}/detection-search` — Search Detections


**Parameters:**

- `site_id` (path) (required)
- `labels` (query) (required)
- `search_limit` (query)
- `order` (query)
- `exclude_motion` (query)
- `min_confidence` (query)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `Page_SmartDetectionModel_`

### `GET /v1/sites/{site_id}/detection-search-labels` — Detection Search Labels


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `DetectionSearchLabelsModel`

### `GET /v1/sites/{site_id}/known-faces` — List Known Faces


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `min_confidence` (query)
- `include_interest` (query)
- `group_types` (query)
- `order_by` (query)
- `order_direction` (query)
- `controller` (query)


**Returns:** `Page_KnownFaceModel_`

### `GET /v1/sites/{site_id}/known-license-plates` — List Known License Plates


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `min_confidence` (query)
- `include_interest` (query)
- `group_types` (query)
- `order_by` (query)
- `order_direction` (query)
- `controller` (query)


**Returns:** `Page_KnownLicensePlateModel_`


## protect/sensors

### `GET /v1/sites/{site_id}/sensors` — List Sensors


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/sensors/{sensor_id}` — Get Sensor Details


No native ``protect_get_sensor`` tool exists — filter from LIST.


**Parameters:**

- `site_id` (path) (required)
- `sensor_id` (path) (required)
- `controller` (query)


**Returns:** `object`


## protect/system

### `GET /v1/sites/{site_id}/ai-devices` — List Ai Devices


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/ai-policies` — List Ai Policies


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/ai-settings` — Get Ai Settings


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/alarm-profiles` — Alarm List Profiles


List configured alarm profiles, including each profile's state and state_set_at timestamp. Use arm_compatible to determine whether a profile id can be passed to the arm and disarm actions.


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/alarm-status` — Alarm Get Status


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/firmware-status` — Get Firmware Status


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/protect/health` — Get Protect Health


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/protect/system-info` — Get Protect System Info


**Parameters:**

- `site_id` (path) (required)
- `controller` (query)


**Returns:** `object`

### `GET /v1/sites/{site_id}/viewers` — List Viewers


**Parameters:**

- `site_id` (path) (required)
- `limit` (query)
- `cursor` (query)
- `controller` (query)


**Returns:** `object`


## sitemanager/inventory

### `GET /v1/sitemanager/devices` — List Sitemanager Devices


A READ key sees every resource the cloud account can see. These IDs are scoped to the Site Manager tool family — do not pass them to other resource tools.


**Parameters:**

- `host_ids` (query)
- `updated_since` (query)
- `page_size` (query)
- `cursor` (query)


**Returns:** `Page_SiteManagerHostDevicesModel_`

### `GET /v1/sitemanager/hosts` — List Sitemanager Hosts


A READ key sees every resource the cloud account can see. These IDs are scoped to the Site Manager tool family — do not pass them to other resource tools.


**Parameters:**

- `page_size` (query)
- `cursor` (query)


**Returns:** `Page_SiteManagerHostModel_`

### `GET /v1/sitemanager/hosts/{host_id}` — Get Sitemanager Host


A READ key sees every resource the cloud account can see. These IDs are scoped to the Site Manager tool family — do not pass them to other resource tools.


**Parameters:**

- `host_id` (path) (required)
- `include_reported_state` (query)


**Returns:** `Detail_SiteManagerHostModel_`

### `GET /v1/sitemanager/sites` — List Sitemanager Sites


A READ key sees every resource the cloud account can see. These IDs are scoped to the Site Manager tool family — do not pass them to other resource tools.


**Parameters:**

- `page_size` (query)
- `cursor` (query)


**Returns:** `Page_SiteManagerSiteModel_`


## sitemanager/isp-metrics

### `GET /v1/sitemanager/isp-metrics` — Get Sitemanager Isp Metrics


A READ key sees every resource the cloud account can see. These IDs are scoped to the Site Manager tool family — do not pass them to other resource tools.


**Parameters:**

- `metric_type` (query)
- `duration` (query)
- `begin_timestamp` (query)
- `end_timestamp` (query)
- `period_limit` (query)


**Returns:** `SiteManagerIspMetricsModel`

### `POST /v1/sitemanager/isp-metrics/query` — Query Sitemanager Isp Metrics


A READ key sees every resource the cloud account can see. These IDs are scoped to the Site Manager tool family — do not pass them to other resource tools.


**Returns:** `SiteManagerIspMetricsQueryResultModel`


## sitemanager/sdwan

### `GET /v1/sitemanager/sd-wan-configs` — List Sitemanager Sdwan Configs


A READ key sees every resource the cloud account can see. These IDs are scoped to the Site Manager tool family — do not pass them to other resource tools.


**Returns:** `Page_SiteManagerSdwanConfigSummaryModel_`

### `GET /v1/sitemanager/sd-wan-configs/{config_id}` — Get Sitemanager Sdwan Config


A READ key sees every resource the cloud account can see. These IDs are scoped to the Site Manager tool family — do not pass them to other resource tools.


**Parameters:**

- `config_id` (path) (required)


**Returns:** `Detail_SiteManagerSdwanConfigModel_`

### `GET /v1/sitemanager/sd-wan-configs/{config_id}/status` — Get Sitemanager Sdwan Config Status


A READ key sees every resource the cloud account can see. These IDs are scoped to the Site Manager tool family — do not pass them to other resource tools.


**Parameters:**

- `config_id` (path) (required)


**Returns:** `Detail_SiteManagerSdwanConfigStatusModel_`


## untagged

### `POST /v1/actions/{tool_name}` — Preview or execute a catalog action


Read actions execute immediately. Mutations with `confirm=false` validate the request and return a non-mutating partial request preview with `requires_confirmation=true`; no mutation manager is invoked. It does not show freshly merged controller state. Send the same request with `confirm=true` to execute it; Manager-level validation runs during execution. Capability and argument checks apply to both paths.

Actions with a catalog `risk` of `erases_data` or `reachability` must be previewed first: the preview returns a single-use `preview_token`, bound to the action, controller, site, args and API key, that the `confirm=true` request must send (428 without a valid one). A `reachability` preview reads the controller and carries core's `reachability` block; actions whose inputs core checks (a `destructive_gate` on a `none` action) run that check in the preview. Core's refusal returns 409 with its reason. An `erases_data` action is refused with 403, preview included, until its destructive gate is open: the first variable set among its catalog `destructive_gate` names (`UNIFI_POLICY_<SERVER>_<CATEGORY>_DESTRUCTIVE`, then `UNIFI_POLICY_<SERVER>_DESTRUCTIVE`) must be true.


**Parameters:**

- `tool_name` (path) (required)


**Returns:** `object`

### `GET /v1/audit` — List Audit


**Parameters:**

- `controller` (query)
- `sitemanager_connection` (query)
- `outcome` (query)
- `since` (query)
- `until` (query)
- `q` (query)
- `limit` (query)
- `cursor` (query)


**Returns:** `object`

### `POST /v1/audit/prune` — Prune Endpoint


**Returns:** `object`

### `GET /v1/catalog/categories` — Get Categories


**Returns:** `object`

### `GET /v1/catalog/render-hints` — Get Render Hints


**Returns:** `object`

### `GET /v1/catalog/resources` — Get Resources


Discoverability endpoint: every registered resource path with render_hint.

Lists every (product, resource_path) pair from the serializer registry.
For paths with placeholders (e.g., 'clients/{mac}'), renders as a path
template under /v1/sites/{site_id}/.


**Returns:** `object`

### `GET /v1/catalog/tools` — Get Tools


**Returns:** `object`

### `GET /v1/controllers` — List Endpoint


**Returns:** `array`

### `POST /v1/controllers` — Post Controller

### `DELETE /v1/controllers/{cid}` — Delete Endpoint


**Parameters:**

- `cid` (path) (required)

### `GET /v1/controllers/{cid}` — Get Endpoint


**Parameters:**

- `cid` (path) (required)


**Returns:** `ControllerOut`

### `PATCH /v1/controllers/{cid}` — Patch Endpoint


**Parameters:**

- `cid` (path) (required)


**Returns:** `ControllerOut`

### `GET /v1/controllers/{cid}/capabilities` — Capabilities Endpoint


**Parameters:**

- `cid` (path) (required)
- `refresh` (query)


**Returns:** `object`

### `POST /v1/controllers/{cid}/probe` — Probe Endpoint


**Parameters:**

- `cid` (path) (required)


**Returns:** `object`

### `GET /v1/diagnostics` — Get Diagnostics


**Returns:** `object`

### `GET /v1/graphql` — Handle Http Get

### `POST /v1/graphql` — Handle Http Post

### `GET /v1/health` — Liveness


**Returns:** `object`

### `GET /v1/health/ready` — Readiness


**Returns:** `object`

### `GET /v1/logs` — Get Logs


**Parameters:**

- `level` (query)
- `logger` (query)
- `q` (query)
- `limit` (query)


**Returns:** `object`

### `GET /v1/settings` — Get Settings


**Returns:** `object`

### `PUT /v1/settings` — Put Settings


**Returns:** `object`

### `POST /v1/sitemanager/actions/{tool_name}` — Post Sitemanager Action


A READ key sees every resource the cloud account can see. These IDs are scoped to the Site Manager tool family — do not pass them to other resource tools.


**Parameters:**

- `tool_name` (path) (required)

### `GET /v1/streams/access/doors/{door_id}/events` — Stream Access Door Events


**Parameters:**

- `door_id` (path) (required)
- `controller` (query)
- `Last-Event-ID` (header)

### `GET /v1/streams/access/events` — Stream Access Events


**Parameters:**

- `controller` (query)
- `Last-Event-ID` (header)

### `GET /v1/streams/audit` — Stream Audit


SSE stream of audit rows. One frame per row inserted via write_audit.

### `GET /v1/streams/network/devices/{mac}/events` — Stream Network Device Events


**Parameters:**

- `mac` (path) (required)
- `controller` (query)
- `Last-Event-ID` (header)

### `GET /v1/streams/network/events` — Stream Network Events


**Parameters:**

- `controller` (query)
- `Last-Event-ID` (header)

### `GET /v1/streams/protect/cameras/{camera_id}/events` — Stream Protect Camera Events


**Parameters:**

- `camera_id` (path) (required)
- `controller` (query)
- `Last-Event-ID` (header)

### `GET /v1/streams/protect/events` — Stream Protect Events


**Parameters:**

- `controller` (query)
- `Last-Event-ID` (header)
