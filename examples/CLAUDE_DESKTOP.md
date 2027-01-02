# Using UniFi Network MCP with Claude Desktop

Claude Desktop calls the UniFi Network MCP server's tools directly: it finds
tools with the tool index, runs them, and runs several reads at once
with `calls`. [`claude_desktop_meta_only.json`](claude_desktop_meta_only.json)
is an example configuration.

## How It Works

### 1. Tool Discovery

In the default `lazy` mode, Claude starts with the meta-tools
(`unifi_tool_index`, `unifi_read`, `unifi_change`, `unifi_disrupt`,
`unifi_load_tools`, `unifi_get_support_bundle`) and two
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
2. Runs it through `unifi_read` with `limit: 10` and `duration: "daily"`
3. Presents formatted results

Most list tools take filters that shrink the result before it reaches Claude:
`unifi_list_clients` takes `filter_type` (`wired`, `wireless`), `search`,
`limit` and `fields`; `unifi_list_devices` takes `device_type`, `status`,
`search`, `limit` and `fields`.

### 3. Several Reads Together

Claude can run several reads in one call:

```
You: "Get the details of every access point"
```

Claude's workflow:
1. Lists access points with `unifi_read` → `unifi_list_devices` (`device_type: "ap"`)
2. Sends one `unifi_get_device_details` call per device in `calls` on `unifi_read`
3. Reports the results, which come back in the order sent

The reads in `calls` run together, up to 25 at a time. Changes run one at a time
through `unifi_change` or `unifi_disrupt`. Changes that can cut a device off from
the controller or erase data need their own preview and run through
`unifi_disrupt`.

---

## Example Conversations

### Network Analysis

```
You: "Which wireless clients are on the guest network?"
```

What Claude does:
```text
unifi_read(tool="unifi_list_clients",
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
unifi_read(tool="unifi_list_devices", arguments={"status": "offline"})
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

### 2. Use Several Reads in One Call

```
"Get the uplink details of every switch"
```

Claude uses `calls` on `unifi_read`.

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

### One Read

```text
unifi_read(tool="unifi_list_clients", arguments={})
# Returns the tool's result directly
```

### Several Reads

```text
unifi_read(calls=[
    {"tool": "unifi_get_device_details", "arguments": {"mac_address": "<device MAC>"}},
    {"tool": "unifi_get_device_details", "arguments": {"mac_address": "<device MAC>"}},
])
# Returns one result per call, in the order sent (up to 25 calls)
```

### Changes

```text
unifi_change(tool="<tool that creates or edits>", arguments={...})
unifi_disrupt(tool="<tool that deletes or interrupts service>", arguments={...})
# One tool at a time. A tool sent to the wrong one is refused with refused="wrong_tool"
# and run_with naming the right one. unifi_tool_index shows run_with for each tool.
```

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
- Reads in `calls` run in the server process, not in Claude Desktop.
- Claude Desktop's own code execution runs in a sandbox that cannot call MCP tools.

---

## See Also

- [Python Examples](python/) - Programmatic usage from Python
- [Main README](../README.md) - Server setup and configuration
- [Tool Catalog](../apps/network/docs/tools.md) - All Network tools
