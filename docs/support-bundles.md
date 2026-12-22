# Support Bundles

Use a support bundle when a UniFi Network, Protect, or Access MCP server starts but behaves unexpectedly. It gathers a small, structured set of troubleshooting facts without collecting raw controller responses or ordinary diagnostic logs.

The InnerSpace server has no support-bundle tool either: for its problems, follow its [troubleshooting guide](../apps/innerspace/docs/troubleshooting.md) and fill in the bug form's manual fields, without the console login, console address, plan names, MAC addresses or plan images.

The Drive server has no support-bundle tool either. The bundle is one closed privacy schema shared by the Network, Protect and Access servers, and adding a product would change that contract for all three. For a Drive problem, follow its [troubleshooting guide](../apps/drive/docs/troubleshooting.md), run `drive_get_system_info` for the NAS model and firmware (or `drive_setup_status` in setup mode), and fill in the bug form's manual fields, without the NAS login or address, NFS client addresses, shared drive names, disk serial numbers or MAC addresses.

The Site Manager server has no support-bundle tool, and support bundles stay scoped to the three console servers. For a Site Manager problem, follow its [troubleshooting guide](../apps/sitemanager/docs/troubleshooting.md), use [`sitemanager_setup_status`](../apps/sitemanager/docs/configuration.md#the-api-key) when the server is in setup mode, and fill in the bug form's manual fields. Include the trace id from Ubiquiti when an error shows one, never the API key.

The shortest path is:

1. Generate a `summary` with the matching product support skill or MCP tool.
2. Review the returned JSON locally.
3. Paste the reviewed JSON into the bug form, or save and inspect it before attaching the `.json` file.

Support bundles are sanitized, not anonymous. Versions, runtime modes, capability flags, and coarse structural shapes can still correlate or fingerprint an environment.

## Marketplace flow

Use the product-qualified skill installed with the matching plugin:

```text
$unifi-network-support Show me what will be collected first, then prepare a Network support bundle.
$unifi-protect-support Show me what will be collected first, then prepare a Protect support bundle.
$unifi-access-support Show me what will be collected first, then prepare an Access support bundle.
```

The skill explains the selected probe before collection, generates the JSON, and pauses for your review. It does not post, upload, attach, or open an issue.

## Direct MCP flow

Start with the local/cache-only `summary` probe:

```text
unifi_get_support_bundle(probe="summary")
protect_get_support_bundle(probe="summary")
access_get_support_bundle(probe="summary")
```

If a connection or authentication failure is relevant, explicitly confirm that you want the one-shot `connectivity` probe before calling it:

```text
unifi_get_support_bundle(probe="connectivity")
protect_get_support_bundle(probe="connectivity")
access_get_support_bundle(probe="connectivity")
```

Connectivity performs one bounded read-only request through the product server's existing authenticated session. It has a 10-second request timeout, does not retry, reconnect, reauthenticate, refresh bootstrap state, or start websocket work, and returns only a fixed outcome plus a duration bucket. Only one live probe runs at a time, and the same probe has a 30-second cooldown.

Protect also defines this currently unsupported call:

```text
protect_get_support_bundle(probe="resource_shape", resource="sensors")
```

This invocation documents the contract, not an available diagnostic: in the current version it returns `unsupported` because the installed Protect client and available reference controller did not expose a verified UP-AirQuality sensor shape. Do not request or call it in this release; use `summary` for environment evidence instead, and do not present the bundle as sensor coverage. Network and Access resource-shape probes are also unsupported. Ask before running a `connectivity` probe.

When one server serves more than one console, the support tool takes `console` like any other read: name the console the problem concerns, or pass a list or `"*"` only when every console should be checked.

Support tools are intentionally unavailable through every cloud relay path. Generate the bundle against the direct Network, Protect, or Access MCP server. Do not route it through `*_read`, `*_change`, `*_disrupt`, or a multi-location fan-out.

## What the bundle includes

The closed, versioned JSON schema can include:

- support schema and sanitizer policy versions;
- product package, Python, and selected dependency versions;
- operating-system family and architecture enums;
- configured transport, content, and tool-registration modes;
- generated manifest tool count and fixed feature flags;
- normalized connection state, TLS-verification state, last-attempt category, remediation code, and, when the operating system gave one, the transport reason (a fixed name such as `host_unreachable`, read from the error's type and `errno`, never its text);
- controller application and UniFi OS versions when already available in trusted memory (Network reads them once on connecting and on each system-info read);
- fixed product capability flags, such as whether an authenticated session or API key path is configured;
- for connectivity, a fixed outcome and coarse duration bucket;
- sanitizer bounds and suppression/truncation indicators;
- the controller operation gate's state, when the server runs one: whether a write holds its turn and whether it is over budget, the queue depth (bucketed), read slots in use and the read cap, the write hold budget, and bucketed counts of completed, busy-refused and withdrawn writes. It names no controller and no tool.

The entire successful response envelope is valid JSON and limited to 32 KiB. Structural traversal, where supported, is limited to 100 items, 16 variants, depth 6, 64 fields per object, and 2,000 nodes.

## What it excludes

A support bundle does not include:

- credentials, cookies, API keys, tokens, passwords, or raw authentication headers;
- controller addresses, IP or MAC addresses, hostnames, URLs, serial numbers, UUIDs, site IDs, usernames, email addresses, or user-assigned names;
- SSIDs, door or camera names, event media, images, recordings, or raw resource scalar values;
- raw controller request or response bodies;
- raw exception text, tracebacks, application logs, shell history, MCP transcripts, crash dumps, or configuration files;
- arbitrary caller-supplied endpoints, paths, filenames, environment names, tools, or queries;
- hashes, encodings, pseudonyms, or correlation tokens derived from suppressed identifiers.

Turning ordinary response redaction off does not change this boundary. The support-bundle sanitizer is independent and always enforced.

## Support bundles versus diagnostic logs

`UNIFI_MCP_DIAGNOSTICS` is an operator-oriented logging facility. It can preserve operational identifiers such as controller hosts and uses broader fallback serialization. Those logs are not automatically safe to post publicly, even when response redaction is enabled.

Prefer a support bundle first. Share raw tool output or diagnostics only when a maintainer specifically asks for it and only after manual sanitization.

## Review before sharing

Inspect the complete JSON locally. You may remove optional sections or values you do not want to publish. When possible, keep `schema_version`, the product/tool identity, the selected `probe`, and the evidence relevant to the report.

Before submitting, confirm:

- the product and probe match the report;
- you did not manually add raw payloads, logs, configuration, credentials, or controller identifiers;
- the bundle does not contain security-vulnerability details;
- you understand that the remaining version and capability metadata may fingerprint or correlate your environment.

For a suspected vulnerability, stop and use [GitHub Security Advisories](https://github.com/sirkirby/unifi-mcp/security/advisories) instead of a public issue.

## Paste or attach

The recommended option is to paste the reviewed JSON into the bug form's **Support bundle (optional)** field as a fenced block:

````text
```json
{
  "success": true,
  "data": {
    "server": {
      "schema_version": 1
    }
  }
}
```
````

Pasted JSON can be read and searched in the issue. Do not use a screenshot of JSON.

Alternatively, save the response as a `.json` file and inspect the local file before dragging it into GitHub. Dragging a file into GitHub begins publication/upload. An attachment on a public issue is publicly accessible.

## If the tool is missing or the server cannot start

If the support tool is missing:

1. Update the matching plugin ([plugin upgrade guide](plugin-upgrade.md)) or MCP package.
2. Restart the MCP client so its tool catalog refreshes.
3. Use `$unifi-network-setup`, `$unifi-protect-setup`, or `$unifi-access-setup` for product setup help.

A support bundle cannot diagnose a failure that prevents the server from starting or registering tools. In that case, use the bug form's existing manual version, controller, install method, MCP client, operating system, expected/actual behavior, and reproduction fields. Do not post credentials, raw configuration, or unsanitized logs.

The MCP host, model provider, transcript retention, and any later GitHub publication are outside the server-enforced boundary. The server performs no secondary upload, callback, paste creation, telemetry submission, or issue comment; it returns JSON only through the configured MCP transport.

## Repeatable acceptance checks

From the repository root, run `uv run --all-packages python scripts/live_smoke.py --server all --phase support`.
Selecting this phase explicitly authorizes the bounded, read-only connectivity probes. It starts real stdio
servers in lazy, eager, and meta-only modes with adaptive responses and checks discovery, summary/connectivity schemas, the 32 KiB
envelope limit, configured identity/secret canaries (raw, SHA256, base64, JSON-escaped), cooldown, invalid-input rejection,
and sanitizer independence from ordinary response redaction. It never runs mutations or collects resource shapes.
Reports contain only product/mode, pass/fail, and byte counts; bundles and subprocess logs are not saved.
Failure stops the matrix without retrying authentication.
Canary checks also cover stderr emitted after catalog discovery, during support calls and shutdown.
Ordinary startup diagnostics are outside this support-tool privacy check and may include controller addresses;
they remain private and must not be posted as support evidence.
Non-empty configured identity/secret values shorter than four characters stop the phase before server startup,
because reliable token matching cannot be claimed for those values. They are never silently excluded.
This phase accepts credentials from the process environment or the repository `.env` only. `CONFIG_PATH`
and a repository-local `config/config.yaml` are rejected before launch, since literal YAML credentials are
not covered by its environment canaries. Child servers start in an empty directory with automatic dotenv
loading and Python path/home/user-site overrides disabled, preserving installed-package isolation.

For installed-wheel verification, use an isolated Python environment with the app wheels installed and invoke
`uv run --no-project --python /path/to/venv/bin/python scripts/live_smoke.py --server all --phase support`.
This uses that interpreter's installed app entrypoints, not workspace imports.

After release/version sync, add `--support-plugin-root /path/to/fresh/marketplace-checkout` to validate the
complete packaged support skills and both host manifests against the repository's canonical artifacts
(allowing release-version/pin changes only), then launch the actual Claude Code launcher declared in
`.claude-plugin/plugin.json` through `uvx` with a fresh temporary cache. The returned bundle version must match the plugin pin.
This verifies the packaged skill/tool pair; separately check skill discovery in the MCP host after install/upgrade.
Unit coverage is in `tests/test_live_smoke_harness.py`. The broader readonly/preview/disposable-resource and API
release matrix remains a separate gate; ordinary `--phase safe` alone does not prove support acceptance.

## Maintainer request examples

Ask for the smallest probe that can answer the open question:

```text
Please run unifi_get_support_bundle with probe="summary", review the JSON locally, and paste the reviewed result in the Support bundle field. Guide: https://github.com/sirkirby/unifi-mcp/blob/main/docs/support-bundles.md
```

```text
Please run protect_get_support_bundle with probe="connectivity" only if you agree to one bounded controller request, review the JSON locally, and paste the reviewed result. Guide: https://github.com/sirkirby/unifi-mcp/blob/main/docs/support-bundles.md
```
