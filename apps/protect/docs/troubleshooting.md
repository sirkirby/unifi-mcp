# Troubleshooting

## Generate a reviewed support bundle first

If the server starts, run `protect_get_support_bundle(probe="summary")` and review the JSON locally before sharing it. Use `probe="connectivity"` only after agreeing to one bounded read-only NVR request. The conditional sensor `resource_shape` probe currently returns `unsupported`. See the canonical [support bundle guide](../../../docs/support-bundles.md) for the privacy boundary, direct and marketplace flows, and pre-start fallback. Ordinary `UNIFI_MCP_DIAGNOSTICS` logs are not automatically safe to post publicly.

## Connection Issues

### Cannot connect to controller

**Symptoms:** Connection timeout, refused, or "cannot reach host" errors.

**Check:**
1. Verify the controller is reachable: `curl -k https://<UNIFI_HOST>:<UNIFI_PORT>`
2. Confirm `UNIFI_HOST` and `UNIFI_PORT` are correct
3. If using Docker, ensure the container can reach the controller (use `--network host` or the correct Docker network)
4. Check firewall rules between the MCP server and the controller
5. Read the reason in the failure log line or the support bundle's `transport_reason`: a fixed name such as `host_unreachable`, `connection_refused`, `name_not_resolved` or `tls_failed`. If `curl` reaches the controller but the server reports `host_unreachable`, something on this machine is blocking the server's process, not the network. On macOS, give the app that launches the server (your terminal, IDE or desktop client) Local Network access under System Settings > Privacy & Security > Local Network. Endpoint-security software can also block Python while leaving `curl` alone.

### Authentication failures

**Symptoms:** 401 Unauthorized, "invalid credentials" or "no UniFi Protect credentials are configured" errors. The last one means no username and password or API key reached the server, so no login was sent.

**Check:**
1. Look for `UNIFI_PASSWORD is set but not used` (or `UNIFI_USERNAME`, `UNIFI_API_KEY`) in the login error a tool call returns or in the startup log. Newer server releases send the shared credentials only to the `UNIFI_HOST` console, so when `UNIFI_PROTECT_HOST` names another console (an IP address and a hostname for one console count as different) or `UNIFI_HOST` is unset, set `UNIFI_PROTECT_USERNAME` and `UNIFI_PROTECT_PASSWORD` (or `UNIFI_PROTECT_API_KEY`). See [credentials follow the host](configuration.md).
2. Verify `UNIFI_USERNAME` and `UNIFI_PASSWORD` are correct
3. Ensure the account is a **local admin** (not a Ubiquiti SSO account)
4. Try logging into the Protect web UI with the same credentials
5. The `uiprotect` library requires local authentication -- cloud-only accounts will not work

### "ProtectApiError" or unexpected API responses

**Symptoms:** Tools return errors mentioning `uiprotect` or `ProtectApiError`.

**Check:**
1. Ensure the controller is running UniFi OS with Protect application installed
2. Verify the Protect application is running (not stopped or updating)
3. Check that the user account has access to the Protect application
4. Ensure the NVR firmware is reasonably current (uiprotect targets recent firmware versions)

### Every connection fails with a `ValueError` about `anonymousDeviceId`

**Cause:** A device on the NVR (seen with a UniFi Intercom Viewer) reports an `anonymousDeviceId` that is not a UUID. `uiprotect` parses the whole bootstrap at once, so older releases failed every connection and every bootstrap refresh.

**Fix:** Upgrade. Protect server 0.20.1 requires unifi-core 0.4.131 or later, which drops a malformed `anonymousDeviceId` before the bootstrap is parsed.

### "The console now answers as a different console"

**Symptoms:** The log shows `Not logging in` with `now answers as a different console than the one recorded when it was added`, or that the console `did not report an identity`, and tools report the server is not connected.

**Cause:** Setup recorded the console's identity (`UNIFI_PROTECT_CONSOLE_IDENTITY`, or `UNIFI_CONSOLE_IDENTITY` in a console file), and before every login the server checks that the address still reports it. When it does not, or the identity cannot be read, the server sends no credentials.

**Fix:** Check that the address still reaches the console you meant: a DHCP change can hand it to another device. If the change is expected (the console was replaced or reset), re-run setup for that console so it records the new identity, or read it with `python -m unifi_core.targeting.read_identity --host <host>` and update the setting. See [More Than One Console](configuration.md#more-than-one-console).

## SSL Issues

### SSL certificate verification errors

**Symptoms:** A `CertificateVerificationError`, `CERTIFICATE_VERIFY_FAILED` or similar error.

**Cause:** `UNIFI_VERIFY_SSL=true` is set and the certificate isn't trusted for that address, or a pinned fingerprint no longer matches.

**Fix:** For a self-signed console certificate, pin it:

```bash
openssl s_client -connect <console>:443 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256
export UNIFI_PROTECT_SSL_FINGERPRINT=AB:CD:...    # the value printed above
```

If a fingerprint is already set, the certificate has changed. Confirm the change is expected before you update it.

To turn the check off instead, clear any fingerprint and set `UNIFI_VERIFY_SSL=false`.

See [Checking the controller's identity](../../../docs/tls-verification.md).

## Missing Tools

### Tool not appearing in client tool list

Policy gates do not hide tools. In `lazy` mode, domain tools are discovered
through `protect_tool_index` and called through `protect_read`, `protect_change` or `protect_disrupt`; they are not
all registered directly with the client at startup. In `meta_only` mode, the
index initially contains only meta-tools, and those three can run a domain
tool when its name is already known. That execution lazily registers the tool's
module, so later client lists and index results can include its domain tools.

**Fix:**
1. Use the default `lazy` mode with `protect_tool_index` for discovery
2. Use `protect_read`, `protect_change` or `protect_disrupt` to call the tool (`protect_tool_index` says which in `run_with`), or set `UNIFI_TOOL_REGISTRATION_MODE=eager` to register all tools directly
3. In `eager` mode, check whether `UNIFI_ENABLED_CATEGORIES` or `UNIFI_ENABLED_TOOLS` is limiting registration

### Tool returns "... is disabled by policy" via protect_change or protect_disrupt

**Cause:** A policy gate is denying the action at call time. Policy checks run
before preview/confirmation, so `confirm=true` does not bypass a denied policy.

**Fix:** Check [permissions.md](permissions.md) for the relevant category, set the
current policy variable named in the error, and restart the server.

**Example:** To allow Protect camera updates:
```bash
export UNIFI_POLICY_PROTECT_CAMERAS_UPDATE=true
```

### Policy variable set but the action is still denied

**Cause:** The variable name does not match a gate this server registers, so it
is never read. Category names in `UNIFI_POLICY_PROTECT_<CATEGORY>_<ACTION>`
are the config keys listed in [permissions.md](permissions.md), which differ from
the `permission_category` shorthand in `tools_manifest.json`.

**Fix:** At startup the server logs every unrecognized `UNIFI_POLICY_*` variable
with the closest valid names:
```
[policy] Unrecognized env var UNIFI_POLICY_PROTECT_CAMERA_UPDATE: no gate in the protect tool manifest matches it. Did you mean UNIFI_POLICY_PROTECT_CAMERAS_UPDATE, ...?
```
Rename the variable to the suggested name and restart the server. The same applies
in the deny direction: a misnamed variable set to `false` blocks nothing.

### No tools visible at all

**Check:**
1. Verify the server started successfully (check stderr logs)
2. Confirm your MCP client is connected
3. Try `UNIFI_TOOL_REGISTRATION_MODE=eager` to load all tools immediately
4. Check if `UNIFI_ENABLED_CATEGORIES` or `UNIFI_ENABLED_TOOLS` is set and limiting the tools

## Event Streaming Issues

### No real-time events in buffer

**Symptoms:** `protect_recent_events` returns empty results; `protect://events/stream` resource is empty.

**Check:**
1. Verify `PROTECT_WEBSOCKET_ENABLED=true` (default)
2. Check server logs for websocket connection errors
3. Ensure the NVR has cameras generating events (try triggering motion manually)
4. Use `protect_list_events` to verify events exist on the NVR (REST API works independently)

### Events disappearing from buffer

**Cause:** Buffer overflow or TTL expiration.

**Fix:**
- Increase `PROTECT_EVENT_BUFFER_SIZE` (default 100) for high-traffic environments
- Increase `PROTECT_EVENT_BUFFER_TTL` (default 300 seconds) if you poll less frequently
- Poll more frequently (every 2-5 seconds) to process events before they expire

### Smart detections missing

**Cause:** Minimum confidence filter is too high.

**Fix:** Lower `PROTECT_SMART_DETECTION_MIN_CONFIDENCE` (default 50):
```bash
export PROTECT_SMART_DETECTION_MIN_CONFIDENCE=25
```

Or pass `min_confidence` parameter directly to `protect_list_smart_detections` or `protect_recent_events`.

## Snapshot Issues

### Snapshot returns error or empty data

**Check:**
1. Verify the camera is connected and online (`protect_list_cameras`)
2. Ensure the camera supports snapshots (most do, but some may be in a degraded state)
3. Try fetching via the tool (`protect_get_snapshot`) with `include_image=true`
4. Check server logs for specific error messages

### Historical snapshot (`timestamp`) fails or comes back empty

A `timestamp` reads the recorded frame nearest that time; it needs `include_image=true` and a past time. The NVR returns no image for one of two reasons:

1. **No recording at that time.** The camera was not recording (recording mode, an outage, or footage past retention). Check with `protect_list_recordings` for that camera and time.
2. **No media permission.** The Protect account needs the media-read (`READ_MEDIA`) permission on that camera, which is separate from live-view access. When the account's role says it lacks it, the tool says so; otherwise the NVR can refuse quietly and the error names both causes. Grant the account access to recordings for that camera in UniFi OS.

Recorded frames come back at full size (often 1-2 MB per frame) and the NVR ignores `width` and `height` for them.

### `high_quality` snapshot returns an error

`high_quality` fetches the live frame from the Protect public API and needs a Protect API key (`UNIFI_PROTECT_API_KEY`). It never falls back to the default live snapshot, so a failure is an error rather than a smaller image. The error names the likely cause:

1. **The API key was rejected.** A refused request says so and names the key setting. A rejected or revoked key can also come back as no image at all, so "returned no image" names the key setting too. Check the key has public API access.
2. **The camera has no full-HD snapshot.** When `high_quality=true` returns no image and the camera does not report full-HD snapshot support, the error says so. Retry with `high_quality=false`, or leave `high_quality` unset for the default live snapshot.

Any other failure names only the error type.

## HTTP Transport Issues

### HTTP endpoint not starting

**Check:**
1. Verify `UNIFI_MCP_HTTP_ENABLED=true` is set
2. If not running as PID 1 (non-container), set `UNIFI_MCP_HTTP_FORCE=true`
3. Check that port 3001 is not already in use (or change `UNIFI_MCP_PORT`)

## Docker Issues

### Container exits immediately

**Check:**
1. Ensure `-i` flag is set (stdin must be open for stdio transport)
2. Check logs: `docker logs <container>`
3. If the process stays up but only reports setup status, configure the console host and credentials in the [server settings](configuration.md) and restart. A missing host starts setup mode. Let the server detect the console type automatically.

### Cannot connect to NVR from Docker

**Fix options:**
1. Use `--network host` to share the host network stack
2. Or ensure the Docker network can route to the NVR IP
3. Verify the NVR IP is not a localhost address (use the actual network IP)

### "ModuleNotFoundError" in Docker

**Cause:** Usually a build issue.

**Fix:** Pull the latest image:
```bash
docker pull ghcr.io/sirkirby/unifi-protect-mcp:latest
```

## Debug Logging

Enable verbose logging to diagnose issues:

```bash
export UNIFI_MCP_LOG_LEVEL=DEBUG
export UNIFI_MCP_DIAGNOSTICS=true
```

This outputs detailed information about:
- Protect connection and authentication
- WebSocket connection state
- Permission decisions
- Tool registration
- API request method, duration and outcome (no request or response bodies)
- Tool call timing

All logs go to stderr (stdout is reserved for MCP JSON-RPC in stdio mode).
