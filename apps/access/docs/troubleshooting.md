# Troubleshooting

## Generate a reviewed support bundle first

If the server starts, run `access_get_support_bundle(probe="summary")` and review the JSON locally before sharing it. Use `probe="connectivity"` only after agreeing to one bounded read-only controller request. See the canonical [support bundle guide](../../../docs/support-bundles.md) for the privacy boundary, direct and marketplace flows, and pre-start fallback. Ordinary `UNIFI_MCP_DIAGNOSTICS` logs are not automatically safe to post publicly.

## Connection Issues

### Cannot connect to controller

**Symptoms:** Connection timeout, refused, or "cannot reach host" errors.

**Check:**
1. Verify the controller is reachable: `curl -k https://<UNIFI_HOST>:<UNIFI_PORT>`
2. Confirm `UNIFI_ACCESS_HOST` and `UNIFI_ACCESS_PORT` are correct
3. If using Docker, ensure the container can reach the controller (use `--network host` or the correct Docker network)
4. Check firewall rules between the MCP server and the controller
5. Read the reason in the failure log line or the support bundle's `transport_reason`: a fixed name such as `host_unreachable`, `connection_refused`, `name_not_resolved` or `tls_failed`. If `curl` reaches the controller but the server reports `host_unreachable`, something on this machine is blocking the server's process, not the network. On macOS, give the app that launches the server (your terminal, IDE or desktop client) Local Network access under System Settings > Privacy & Security > Local Network. Endpoint-security software can also block Python while leaving `curl` alone.

### Authentication failures (proxy session)

**Symptoms:** 401 Unauthorized on port 443, "invalid credentials" or "No UniFi Access credentials are configured" errors. The last one means no username and password or API key reached the server, so no login was sent.

**Check:**
1. Look for `UNIFI_PASSWORD is set but not used` (or `UNIFI_USERNAME`, `UNIFI_API_KEY`) in the login error a tool call returns or in the startup log. Newer server releases send the shared credentials only to the `UNIFI_HOST` console, so when `UNIFI_ACCESS_HOST` names another console (an IP address and a hostname for one console count as different) or `UNIFI_HOST` is unset, set `UNIFI_ACCESS_USERNAME` and `UNIFI_ACCESS_PASSWORD` (or `UNIFI_ACCESS_API_KEY`). See [credentials follow the host](configuration.md).
2. Verify `UNIFI_ACCESS_USERNAME` and `UNIFI_ACCESS_PASSWORD` are correct
3. Ensure the account is a **local admin** (not a Ubiquiti SSO account)
4. Try logging into the UniFi OS Console web UI with the same credentials
5. Confirm the Access application is installed and running on the controller

### API key auth failing (port 12445)

**Symptoms:** 401 on port 12445, `py-unifi-access` connection errors.

**Check:**
1. Verify `UNIFI_ACCESS_API_KEY` is correct and has not been revoked
2. Confirm port 12445 is reachable from the MCP server: `curl -k https://<HOST>:12445`
3. Check that the Access application exposes port 12445 (some network configurations or Docker setups may block non-standard ports)
4. Make the key in UniFi Access, under Settings > General > API Token. A key from the console's own Integrations page belongs to other apps, and Access refuses it

### Proxy session fallback

**Symptoms:** Some tools work but others return "proxy session required" errors.

**Explanation:** Credential management, policies, and other proxy-backed mutations require the local session (port 443 with username/password). Visitor operations are different: list/get/create/delete use the Access Developer API and require `UNIFI_ACCESS_API_KEY` on port 12445.

**Fix:** Configure both `UNIFI_ACCESS_USERNAME`/`UNIFI_ACCESS_PASSWORD` and `UNIFI_ACCESS_API_KEY` for full functionality. For visitor-only failures, verify the Access API token and port 12445 first.

### "Access application not found" errors

**Symptoms:** Connection succeeds but the server reports Access is not available.

**Check:**
1. Log into the UniFi OS Console and verify the Access application is installed
2. Ensure the Access application is running (not stopped or updating)
3. Check that your admin account has access to the Access application

### "The console now answers as a different console"

**Symptoms:** The log shows `Not logging in` with `now answers as a different console than the one recorded when it was added`, or that the console `did not report an identity`, and tools report the server is not connected.

**Cause:** Setup recorded the console's identity (`UNIFI_ACCESS_CONSOLE_IDENTITY`, or `UNIFI_CONSOLE_IDENTITY` in a console file), and before every login the server checks that the address still reports it. When it does not, or the identity cannot be read, the server sends no credentials.

**Fix:** Check that the address still reaches the console you meant: a DHCP change can hand it to another device. If the change is expected (the console was replaced or reset), re-run setup for that console so it records the new identity, or read it with `python -m unifi_core.targeting.read_identity --host <host>` and update the setting. See [More Than One Console](configuration.md#more-than-one-console).

## SSL Issues

### SSL certificate verification errors

**Symptoms:** A `CertificateVerificationError`, `CERTIFICATE_VERIFY_FAILED` or similar error.

**Cause:** `UNIFI_VERIFY_SSL=true` is set and the certificate isn't trusted for that address, or a pinned fingerprint no longer matches.

**Fix:** For a self-signed console certificate, pin it:

```bash
openssl s_client -connect <console>:443 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256
export UNIFI_ACCESS_SSL_FINGERPRINT=AB:CD:...    # the value printed above
```

If a fingerprint is already set, the certificate has changed. Confirm the change is expected before you update it.

To turn the check off instead, clear any fingerprint and set `UNIFI_ACCESS_VERIFY_SSL=false`.

### A tool says port 12445 failed its certificate check

The API key port can present a different certificate from port 443, so it has its own pin. Run the command above with port 12445 and set `UNIFI_ACCESS_API_SSL_FINGERPRINT`.

See [Checking the controller's identity](../../../docs/tls-verification.md).

## Missing Tools

### Tool not appearing in client tool list

Policy gates do not hide tools. In `lazy` mode, domain tools are discovered
through `access_tool_index` and called through `access_read`, `access_change` or `access_disrupt`; they are not all
registered directly with the client at startup. In `meta_only` mode, the index
initially contains only meta-tools, and those three can run a domain tool
when its name is already known. That execution lazily registers the tool's
module, so later client lists and index results can include its domain tools.

**Fix:**
1. Use the default `lazy` mode with `access_tool_index` for discovery
2. Use `access_read`, `access_change` or `access_disrupt` to call the tool (`access_tool_index` says which in `run_with`), or set `UNIFI_TOOL_REGISTRATION_MODE=eager` to register all tools directly
3. In `eager` mode, check whether `UNIFI_ENABLED_CATEGORIES` or `UNIFI_ENABLED_TOOLS` is limiting registration

### Tool returns "... is disabled by policy" via access_change or access_disrupt

**Cause:** A policy gate is denying the action at call time. Policy checks run
before preview/confirmation, so `confirm=true` does not bypass a denied policy.

**Fix:** Check [permissions.md](permissions.md) for the relevant category, set the
current policy variable named in the error, and restart the server.

**Example:** To allow Access door updates:
```bash
export UNIFI_POLICY_ACCESS_DOORS_UPDATE=true
```

### Policy variable set but the action is still denied

**Cause:** The variable name does not match a gate this server registers, so it
is never read. Category names in `UNIFI_POLICY_ACCESS_<CATEGORY>_<ACTION>`
are the config keys listed in [permissions.md](permissions.md), which differ from
the `permission_category` shorthand in `tools_manifest.json`.

**Fix:** At startup the server logs every unrecognized `UNIFI_POLICY_*` variable
with the closest valid names:
```
[policy] Unrecognized env var UNIFI_POLICY_ACCESS_DOOR_UPDATE: no gate in the access tool manifest matches it. Did you mean UNIFI_POLICY_ACCESS_DOORS_UPDATE, ...?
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

**Symptoms:** `access_recent_events` returns empty results; `access://events/stream` resource is empty.

**Check:**
1. Verify `ACCESS_WEBSOCKET_ENABLED=true` (default)
2. Check server logs for websocket connection errors
3. Ensure `UNIFI_ACCESS_API_KEY` is configured: the websocket listener runs only through the API key, and without one the log shows `Cannot start websocket listener: API client not available`
4. Verify Access devices are generating events (try unlocking a door manually)
5. Use `access_list_events` to verify events exist on the controller (REST API works independently)

### Events disappearing from buffer

**Cause:** Buffer overflow or TTL expiration.

**Fix:**
- Increase `ACCESS_EVENT_BUFFER_SIZE` (default 100) for high-traffic environments
- Increase `ACCESS_EVENT_BUFFER_TTL` (default 300 seconds) if you poll less frequently
- Poll more frequently (every 2-5 seconds) to process events before they expire

## Docker Issues

### Container exits immediately

**Check:**
1. Ensure `-i` flag is set (stdin must be open for stdio transport)
2. Check logs: `docker logs <container>`
3. If the process stays up but only reports setup status, configure the console host and credentials in the [server settings](configuration.md) and restart. A missing host starts setup mode. Let the server detect the console type automatically.

### Cannot connect to controller from Docker

**Fix options:**
1. Use `--network host` to share the host network stack
2. Or ensure the Docker network can route to the controller IP
3. Verify the controller IP is not a localhost address (use the actual network IP)
4. For API key auth, ensure port 12445 is accessible from the container (not just port 443)

### Environment variable setup for Docker

```bash
docker run -i --rm \
  -e UNIFI_ACCESS_HOST=192.168.1.1 \
  -e UNIFI_ACCESS_USERNAME=admin \
  -e UNIFI_ACCESS_PASSWORD=your-password \
  -e UNIFI_ACCESS_API_KEY=your-api-key \
  -e UNIFI_POLICY_ACCESS_DOORS_UPDATE=true \
  ghcr.io/sirkirby/unifi-access-mcp:latest
```

Or use an env file:
```bash
docker run -i --rm --env-file .env ghcr.io/sirkirby/unifi-access-mcp:latest
```

## Debug Logging

Enable verbose logging to diagnose issues:

```bash
export UNIFI_MCP_LOG_LEVEL=DEBUG
export UNIFI_MCP_DIAGNOSTICS=true
```

This outputs detailed information about:
- Access connection and dual-path authentication
- WebSocket connection state
- Permission decisions
- Tool registration
- API request method, duration and outcome (no request or response bodies)
- Tool call timing

All logs go to stderr (stdout is reserved for MCP JSON-RPC in stdio mode).
