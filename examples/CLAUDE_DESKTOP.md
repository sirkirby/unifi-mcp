# Using UniFi Network MCP with Claude Desktop

Claude Desktop calls the UniFi Network MCP server's tools directly: it finds
tools with the tool index, runs them, and starts batch jobs for several
operations at once. [`claude_desktop_meta_only.json`](claude_desktop_meta_only.json)
is an example configuration.

## How It Works

### 1. Tool Discovery

In the default `lazy` mode, Claude starts with the meta-tools
(`unifi_tool_index`, `unifi_execute`, `unifi_batch`, `unifi_batch_status`,
`unifi_batch_cancel`, `unifi_load_tools`, `unifi_get_support_bundle`) and two
read-only tools listed directly (`unifi_get_incident_evidence`,
`unifi_get_client_details`).

```
You: "What UniFi tools are available?"
```

Claude calls `unifi_tool_index` and presents a categorized list. The modes are
compared in [Context Optimization Comparison](../docs/context-optimization-comparison.md).

### 2. Keeping Results Small

Every tool result Claude receives enters its context, so ask for what you
need and let the tool do the filtering:

```
You: "Show me the top 10 clients by traffic over the last day"
```

Claude's workflow:
1. Finds `unifi_get_top_clients` with `unifi_tool_index`
2. Runs it through `unifi_execute` with `limit: 10` and `duration: "daily"`
3. Presents formatted results

Most list tools take filters that shrink the result before it reaches Claude:
`unifi_list_clients` takes `filter_type` (`wired`, `wireless`), `search`,
`limit` and `fields`; `unifi_list_devices` takes `device_type`, `status`,
`search`, `limit` and `fields`.

### 3. Batch Operations

Claude can run several operations as background jobs:

```
You: "Get the details of every access point"
```

Claude's workflow:
1. Lists access points with `unifi_execute` → `unifi_list_devices` (`device_type: "ap"`)
2. Starts one `unifi_get_device_details` job per device with `unifi_batch`
3. Polls with `unifi_batch_status`
4. Reports the results

Reads in a batch run concurrently; writes run one at a time in submission
order. Changes that can cut a device off from the controller or erase data
are refused in a batch and must be previewed one by one.

---

## Example Conversations

### Network Analysis

```
You: "Which wireless clients are on the guest network?"
```

What Claude does:
```text
unifi_execute(tool="unifi_list_clients",
              arguments={"filter_type": "wireless", "fields": "mac,name,essid,ip"})
```

Then it picks out the guest SSID's clients and shows them as a table.

---

### Device Management

```
You: "Find all offline devices and tell me when they were last seen"
```

What Claude does:
```text
unifi_execute(tool="unifi_list_devices", arguments={"status": "offline"})
```

Result: a list of offline devices with their last-seen times.

---

### Changes

```
You: "Block the client named old-laptop, but show me what will change first"
```

What Claude does:
1. Finds the client's MAC address
2. Calls `unifi_block_client` with `confirm: false`, which returns a preview and changes nothing
3. Shows you the preview and waits for your answer
4. Repeats the call with `confirm: true`

In the default `confirm` permission mode the server previews every change
before it applies it; Claude asking you first is the client's part.

---

## Best Practices

### 1. Be Specific

Vague:
```
"Show me clients"
```

Specific:
```
"Show me wireless clients on the main SSID, name and IP only, top 20"
```

Specific requests let Claude pass `filter_type`, `fields` and `limit` instead
of reading every client.

### 2. Use Batch Jobs for Many Reads

```
"Get the uplink details of every switch"
```

Claude uses `unifi_batch` and polls with `unifi_batch_status`.

### 3. Ask for Summaries

```
"How many clients are on each SSID?"
```

Claude can count from a narrow `fields` projection rather than full records.

---

## Tool Index Usage

### Discovering Tools

```
You: "List all firewall-related tools"
```

Claude calls `unifi_tool_index` with `category` or `search`.

### Schema Inspection

```
You: "Show me what parameters the unifi_create_firewall_policy tool accepts"
```

Claude calls `unifi_tool_index` with `name: "unifi_create_firewall_policy"` and
`include_schemas: true`.

### Dynamic Capabilities

```
You: "What can you help me do with my UniFi network?"
```

Claude uses the tool index to generate a capabilities summary.

---

## Tool Execution

### Single Operations

```text
unifi_execute(tool="unifi_list_clients", arguments={})
# Returns the tool's result directly
```

### Batch Operations

```text
unifi_batch(operations=[
    {"tool": "unifi_get_device_details", "arguments": {"mac_address": "<device MAC>"}},
    {"tool": "unifi_get_device_details", "arguments": {"mac_address": "<device MAC>"}},
])
# Returns a job ID for each operation
```

### Monitoring Batch Progress

```text
unifi_batch_status(jobIds=["<job id>", "<job id>"])
# Status of each job: queued (with its position), running, done, error or cancelled
```

`unifi_batch_cancel` withdraws jobs that are still queued.

---

## Security Notes

### Changes Preview First

In `confirm` mode (the default), a change called without `confirm: true`
returns a preview and changes nothing. `UNIFI_TOOL_PERMISSION_MODE=bypass`
skips the preview, except for changes that can cut a device off or erase data,
which always preview.

### Policy Gates

Environment variables turn whole actions off, for example:

```bash
UNIFI_POLICY_NETWORK_CREATE=false
UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_UPDATE=false
UNIFI_READ_ONLY=true    # denies every action that is not a read
```

A denied tool stays listed and returns an error naming the variable. See
[Permissions](../docs/permissions.md).

---

## Advanced Patterns

### Multi-Step Workflows

```
You: "Find devices with old firmware, create a report,
      and upgrade them if I approve"
```

Claude:
1. Lists devices
2. Compares firmware versions
3. Writes a markdown report
4. Asks for approval
5. Previews and confirms each upgrade with `unifi_upgrade_device`

### Data Transformation

```
You: "Export my network topology as a diagram"
```

Claude:
1. Gets devices and their uplinks
2. Works out the relationships
3. Writes Mermaid diagram syntax

### Scheduled Operations

```
You: "Check network health every hour and alert me of issues"
```

Claude Desktop does not schedule tasks. It can write a script that uses the MCP
client, like the [Python examples](python/), for you to run from cron or
another scheduler.

---

## Limitations

- Tool results enter Claude's context; very large results can still hit its limits.
- Batch jobs run in the server process, not in Claude Desktop.
- Claude Desktop's own code execution runs in a sandbox that cannot call MCP tools.

---

## See Also

- [Python Examples](python/) - Programmatic usage from Python
- [Main README](../README.md) - Server setup and configuration
- [Tool Catalog](../apps/network/docs/tools.md) - All Network tools
