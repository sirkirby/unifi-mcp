# Troubleshooting

## Generate a reviewed support bundle first

If the server starts, run `unifi_get_support_bundle(probe="summary")` and review the JSON locally before sharing it. Use `probe="connectivity"` only after agreeing to one bounded read-only controller request. See the canonical [support bundle guide](../../../docs/support-bundles.md) for the privacy boundary, direct and marketplace flows, and pre-start fallback. Ordinary `UNIFI_MCP_DIAGNOSTICS` logs are not automatically safe to post publicly.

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

**Symptoms:** 401 Unauthorized, "invalid credentials" or "no Network controller credentials are configured" errors. The last one means no username and password or API key reached the server, so no login was sent.

**Check:**
1. Look for `UNIFI_PASSWORD is set but not used` (or `UNIFI_USERNAME`, `UNIFI_API_KEY`) in the login error a tool call returns or in the startup log. Newer server releases send the shared credentials only to the `UNIFI_HOST` console, so when `UNIFI_NETWORK_HOST` names another console (an IP address and a hostname for one console count as different) or `UNIFI_HOST` is unset, set `UNIFI_NETWORK_USERNAME` and `UNIFI_NETWORK_PASSWORD` (or `UNIFI_NETWORK_API_KEY`). See [credentials follow the host](configuration.md).
2. Verify `UNIFI_USERNAME` and `UNIFI_PASSWORD` are correct
3. Ensure the account is a **local admin** (not a Ubiquiti SSO account)
4. Try logging into the controller web UI with the same credentials
5. If using an API key: device, active-client, network and WLAN lists can run without username/password. Legacy-key support varies by controller; public fallback exposes limited fields and separate Integration UUIDs. Full details, legacy mutations and websockets may still require session credentials. Check each tool's auth requirement in the tool index.

### SSO/MFA auth fails but tools say "Not connected"

If logs show `SSO MFA required but no totp_secret configured`, the controller is reachable but the configured account requires an MFA flow that Network MCP does not currently expose in configuration. Configure a dedicated local UniFi admin/service account without SSO MFA or local 2FA, then restart the MCP client so the updated environment is loaded.

### Statistics tools return 403 and ask for Full Admin

**Symptoms:** `unifi_get_top_clients`, `unifi_get_network_stats`, `unifi_get_gateway_stats` or another statistics tool returns `HTTP 403` from `/v2/api/stats`, with an error that asks for the Full Admin role.

**Cause:** Network 11 controllers keep historical statistics in the Network 11 statistics engine behind `/v2/api/stats`. That API needs a local Network account with the **Full Admin** role. An account set to **Network: Read Only** (or a custom role without Full Admin) gets HTTP 403 from the statistics engine.

**Fix:**
1. For historical statistics, use a local Network account with the **Full Admin** role.
2. If the account must stay **Network: Read Only**, inventory reads such as `unifi_list_clients`, `unifi_list_devices` and `unifi_get_client_details` still work, but tools that read `/v2/api/stats` report the permission error instead of returning empty data.

### 404 errors on API calls

**Symptoms:** Tools return 404 Not Found or "endpoint not found" errors.

**Cause:** Wrong API path structure for your controller type.

**Fix:**
1. Try setting `UNIFI_CONTROLLER_TYPE=proxy` (for UniFi OS / UDM-Pro / Cloud Gateway)
2. Or `UNIFI_CONTROLLER_TYPE=direct` (for standalone controllers)
3. If `auto` detection fails, manual override eliminates the guessing

### "The console now answers as a different console"

**Symptoms:** The log shows `Not logging in` with `now answers as a different console than the one recorded when it was added`, or that the console `did not report an identity`, and tools report the server is not connected.

**Cause:** Setup recorded the console's identity (`UNIFI_NETWORK_CONSOLE_IDENTITY`, or `UNIFI_CONSOLE_IDENTITY` in a console file), and before every login the server checks that the address still reports it. When it does not, or the identity cannot be read, the server sends no credentials.

**Fix:** Check that the address still reaches the console you meant: a DHCP change can hand it to another device. If the change is expected (the console was replaced or reset), re-run setup for that console so it records the new identity, or read it with `python -m unifi_core.targeting.read_identity --host <host>` and update the setting. See [More Than One Console](configuration.md#more-than-one-console).

## SSL Issues

### SSL certificate verification errors

**Symptoms:** A `CertificateVerificationError`, `CERTIFICATE_VERIFY_FAILED` or similar error.

**Cause:** `UNIFI_VERIFY_SSL=true` is set and the certificate isn't trusted for that address, or a pinned fingerprint no longer matches.

**Fix:** For a self-signed console certificate, pin it:

```bash
openssl s_client -connect <console>:443 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256
export UNIFI_NETWORK_SSL_FINGERPRINT=AB:CD:...    # the value printed above
```

If a fingerprint is already set, the certificate has changed. Confirm the change is expected before you update it.

To turn the check off instead, clear any fingerprint and set `UNIFI_VERIFY_SSL=false`.

See [Checking the controller's identity](../../../docs/tls-verification.md).

## Missing Tools

### Tool not appearing in client tool list

Policy gates do not hide tools. In `lazy` mode, domain tools are discovered
through `unifi_tool_index` and called through `unifi_read`, `unifi_change` or `unifi_disrupt`; they are not all
registered directly with the client at startup. In `meta_only` mode, the index
initially contains only meta-tools, and those three can run a domain tool
when its name is already known. That execution lazily registers the tool's
module, so later client lists and index results can include its domain tools.

**Fix:**
1. Use the default `lazy` mode with `unifi_tool_index` for discovery
2. Use `unifi_read`, `unifi_change` or `unifi_disrupt` to call the tool (`unifi_tool_index` says which in `run_with`), or set `UNIFI_TOOL_REGISTRATION_MODE=eager` to register all tools directly
3. In `eager` mode, check whether `UNIFI_ENABLED_CATEGORIES` or `UNIFI_ENABLED_TOOLS` is limiting registration

### Tool returns "... is disabled by policy" via unifi_change or unifi_disrupt

**Cause:** A policy gate is denying the action at call time. Policy checks run
before preview/confirmation, so `confirm=true` does not bypass a denied policy.

**Fix:** Check [permissions.md](permissions.md) for the relevant category and set
the exact policy variable named in the error, then restart the server so it
inherits the updated environment.

**Example:** To allow Network creation tools when the Networks category gate is
denying the call:
```bash
export UNIFI_POLICY_NETWORK_NETWORKS_CREATE=true
```

### Policy variable set but the action is still denied

**Cause:** The variable name does not match a gate this server registers, so it
is never read. Category names in `UNIFI_POLICY_NETWORK_<CATEGORY>_<ACTION>`
are the config keys listed in [permissions.md](permissions.md), which differ from
the `permission_category` shorthand in `tools_manifest.json`.

**Fix:** At startup the server logs every unrecognized `UNIFI_POLICY_*` variable
with the closest valid names:
```
[policy] Unrecognized env var UNIFI_POLICY_NETWORK_CLIENT_GROUP_DELETE: no gate in the network tool manifest matches it. Did you mean UNIFI_POLICY_NETWORK_CLIENT_GROUPS_DELETE, ...?
```
Rename the variable to the suggested name and restart the server. The same applies
in the deny direction: a misnamed variable set to `false` blocks nothing.

### No tools visible at all

**Check:**
1. Verify the server started successfully (check stderr logs)
2. Confirm your MCP client is connected
3. Try `UNIFI_TOOL_REGISTRATION_MODE=eager` to load all tools immediately
4. Check if `UNIFI_ENABLED_CATEGORIES` or `UNIFI_ENABLED_TOOLS` is set and limiting the tools

## HTTP Transport Issues

### HTTP endpoint not starting

**Check:**
1. Verify `UNIFI_MCP_HTTP_ENABLED=true` is set
2. If not running as PID 1 (non-container), set `UNIFI_MCP_HTTP_FORCE=true`
3. Check that the port is not already in use

### Host validation errors behind reverse proxy

**Symptoms:** 403 Forbidden or "host not allowed" errors.

**Fix:**
```bash
export UNIFI_MCP_ALLOWED_HOSTS=localhost,127.0.0.1,your-domain.com
```

If that does not resolve it:
```bash
export UNIFI_MCP_ENABLE_DNS_REBINDING_PROTECTION=false
```

## Docker Issues

### Container exits immediately

**Check:**
1. Ensure `-i` flag is set (stdin must be open for stdio transport)
2. Check logs: `docker logs <container>`
3. If the process stays up but only reports setup status, configure the console host and credentials in the [server settings](configuration.md) and restart. A missing host starts setup mode. Let the server detect the console type automatically. Network can also read limited inventory with a local API key alone on supported consoles.

### "ModuleNotFoundError" in Docker

**Cause:** Usually a build issue.

**Fix:** Pull the latest image:
```bash
docker pull ghcr.io/sirkirby/unifi-network-mcp:latest
```

## Debug Logging

Enable verbose logging to diagnose issues:

```bash
export UNIFI_MCP_LOG_LEVEL=DEBUG
export UNIFI_MCP_DIAGNOSTICS=true
```

This outputs detailed information about:
- Controller type detection
- Permission decisions
- Tool registration
- API request method, duration and outcome (no request or response bodies)
- Tool call timing

All logs go to stderr (stdout is reserved for MCP JSON-RPC in stdio mode).
