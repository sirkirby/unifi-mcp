# UniFi Network MCP Examples

These examples show MCP clients using the UniFi Network server's tool index,
batch execution, and async jobs. Code-based processing runs in the calling
client, not inside the MCP server.

## What's Here

### Python Examples (`python/`)

Practical, working examples showing how to:

- **Query the tool index** - Discover available tools programmatically
- **Use async jobs** - Start and monitor long-running operations
- **Build custom clients** - Create reusable Python clients for UniFi operations

**Why Python?**
- Works today with no compatibility issues
- Integrates with existing Python tooling
- Easy to adapt for your specific needs
- Perfect for automation scripts

See: [Python Examples README](python/README.md)

### Claude Desktop Guide (`CLAUDE_DESKTOP.md`)

How Claude Desktop uses the tool index and batch jobs:

- How Claude discovers and uses tools
- Keeping tool results small with the tools' own filters
- Batch job management in conversations
- Best practices and example prompts

`claude_desktop_meta_only.json` is a matching Claude Desktop configuration in
`meta_only` mode.

See: [Claude Desktop Guide](CLAUDE_DESKTOP.md)

---

## Quick Start

### Python Examples

```bash
# Install the MCP client library and the server (the scripts run `unifi-network-mcp`)
pip install mcp unifi-network-mcp

# Set environment variables; the scripts pass their environment to the server
export UNIFI_NETWORK_HOST="192.0.2.1"
export UNIFI_NETWORK_USERNAME="unifi-mcp"
export UNIFI_NETWORK_PASSWORD_FILE="/absolute/path/to/password-file"

# Run examples
python examples/python/query_tool_index.py
python examples/python/use_async_jobs.py
python examples/python/programmatic_client.py
```

### Claude Desktop

Add the server to Claude Desktop (see `claude_desktop_meta_only.json`). In the
default `lazy` mode Claude starts with the meta-tools and a few read-only tools,
and finds the rest with the tool index.

Example prompt:
```
Show me the top 10 clients by traffic over the last day
```

Claude looks up the right tool with `unifi_tool_index`, then runs
`unifi_get_top_clients` with `limit: 10` through `unifi_execute`.

---

## Key Features

### 1. Tool Index API

Programmatically discover available tools:

```python
from mcp import ClientSession, stdio_client

result = await session.call_tool("unifi_tool_index", {})
# Returns: {"tools": [{"name": "...", "description": "...", ...}, ...], "count": ..., "categories": [...]}
# Pass {"include_schemas": True} for full parameter schemas
# Pass {"category": "clients"} or {"search": "firewall"} to filter
# Pass {"name": "unifi_list_clients", "include_schemas": True} for one tool
```

**Use cases:**
- Dynamic UI generation
- SDK/wrapper generation
- IDE autocomplete
- Documentation generation

### 2. Tool Execution

Execute discovered tools synchronously or in parallel batches:

```python
# Single execution (returns result directly)
result = await session.call_tool("unifi_execute", {"tool": "unifi_list_clients", "arguments": {"limit": 10}})

# Batch execution (returns job IDs; reads run concurrently, writes one at a time in order)
batch = await session.call_tool(
    "unifi_batch",
    {
        "operations": [
            {"tool": "unifi_get_client_details", "arguments": {"mac_address": "..."}},
            {"tool": "unifi_get_device_details", "arguments": {"mac_address": "..."}},
        ]
    },
)

# Check batch status
status = await session.call_tool("unifi_batch_status", {"jobIds": [job["jobId"] for job in batch["jobs"]]})
```

**Use cases:**
- Bulk operations across multiple devices
- Parallel data collection
- Long-running tasks (upgrades, exports)
- Network-wide changes

### 3. Code-Based Processing

A script can process results before anything reaches a model:

```python
# Fetch wireless clients, only the fields needed
result = await session.call_tool(
    "unifi_execute",
    {"tool": "unifi_list_clients", "arguments": {"filter_type": "wireless", "fields": "mac,name,essid"}},
)

# Filter, group and count in code, then pass only the summary on
```

**Benefits:**
- Smaller model inputs
- Transformations a model would do slowly or unreliably
- Repeatable results

---

## Architecture

```
┌─────────────────────────────────────────┐
│     UniFi Network MCP Server            │
│  ┌──────────────┐  ┌──────────────┐    │
│  │ Tool Index   │  │  Async Jobs  │    │
│  │     API      │  │     API      │    │
│  └──────────────┘  └──────────────┘    │
└────────────┬────────────────────────────┘
             │
    ┌────────┴────────┐
    │                 │
┌───▼────────┐  ┌────▼──────────┐
│   Claude   │  │    Python     │
│  Desktop   │  │   Scripts     │
└────────────┘  └───────────────┘
(uses features    (direct MCP
 automatically)    access)
```

---

## What Happened to TypeScript?

**Short version:** Removed due to Node.js compatibility issues and limited practical value.

**Long version:**

The original plan included TypeScript examples with `isolated-vm` for sandboxed
code execution. They were removed for four reasons:

- Node.js v25.x broke `isolated-vm` compilation.
- Claude Desktop already has code execution built in.
- A custom code-execution runtime belongs to the application, not every MCP
  server deployment.
- Python examples are simpler for existing MCP clients. Custom applications can
  use [`unifi-api-server`](../apps/api/) directly.

The **server features** (tool index, async jobs) work with ANY MCP client - you don't need our TypeScript examples to use them.

For a custom runtime, use GraphQL for field-selective reads or REST for typed
resource reads. Process the results inside the application's own isolation
boundary, invoke supported operations through `POST /v1/actions/{tool_name}`,
and use SSE for live events. If the final client requires MCP, an MCP adapter
can expose tools while using `unifi-api-server` as its backend.

---

## See Also

- [Main README](../README.md) - Server setup and configuration
- [Tool Catalog](../apps/network/docs/tools.md) - All Network tools
- [Python Examples](python/README.md) - Detailed Python usage
- [Claude Desktop Guide](CLAUDE_DESKTOP.md) - Using with Claude Desktop
