# Python Examples - UniFi Network MCP

Practical examples demonstrating how to use the UniFi Network MCP server programmatically from Python.

## Prerequisites

```bash
pip install mcp unifi-network-mcp
```

Each script starts `unifi-network-mcp` over stdio, so the server's console
script must be on `PATH`, and passes its own environment to the server.

## Examples

### 1. Query Tool Index

**File:** `query_tool_index.py`

Demonstrates how to discover available tools and their schemas programmatically.

```bash
python examples/python/query_tool_index.py
```

**What it shows:**
- Connecting to the MCP server
- Querying the tool index
- Organizing tools by category
- Inspecting tool schemas

**Use cases:**
- Building dynamic UIs
- Auto-generating documentation
- Creating SDK wrappers
- IDE autocomplete integration

---

### 2. Several Reads Together

**File:** `use_async_jobs.py`

Demonstrates how to run one read, then several reads together, with `unifi_read`. The file keeps its old name so existing links still work.

```bash
python examples/python/use_async_jobs.py
```

**What it shows:**
- One read with `unifi_read`
- Up to 25 reads at once with `calls`, results in the order sent
- What happens when a tool is sent to the wrong dispatcher (`refused: "wrong_tool"`)

**Use cases:**
- Collecting several lookups in one call
- Checking a device, its clients and the system in one round trip

---

### 3. Programmatic Client

**File:** `programmatic_client.py`

Demonstrates building a custom Python client class for UniFi operations.

```bash
python examples/python/programmatic_client.py
```

**What it shows:**
- Creating a reusable client class
- Wrapping common operations in methods
- Processing data in Python (filtering, sorting, aggregating)
- Building workflows that combine multiple operations

**Use cases:**
- Network monitoring scripts
- Automated network management
- Custom dashboards
- Integration with other systems

---

## Key Benefits of Programmatic Access

### Token Efficiency

Instead of sending full datasets through an LLM:

```python
# Inefficient: every client record goes to the LLM
clients = await session.call_tool("unifi_list_clients", {})

# Efficient: process in code, send a summary
clients = await client.list_clients()
wireless = [c for c in clients if c.get("connection_type") == "Wireless"]
by_ssid = {}
for c in wireless:
    by_ssid[c.get("essid")] = by_ssid.get(c.get("essid"), 0) + 1
# The LLM sees only the per-SSID counts
```

### Complex Workflows

Chain operations without LLM involvement:

```python
# Get offline devices and their details
result = await client.call_tool("unifi_list_devices", {"status": "offline", "fields": "mac,name,model"})
for device in result.get("devices", []):
    details = await client.call_tool("unifi_get_device_details", {"mac_address": device["mac"]})
    print(device.get("name"), details.get("success"))
```

### Data Processing

Transform data into custom formats:

```python
# Generate CSV export
import csv

clients = await client.list_clients()
with open("clients.csv", "w", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(["Name", "IP", "MAC", "Connection"])
    for c in clients:
        writer.writerow([c.get("name"), c.get("ip"), c.get("mac"), c.get("connection_type")])
```

---

## Environment Variables

All examples need the controller connection in the environment that runs
them. The product-specific `UNIFI_NETWORK_*` names win over the shared
`UNIFI_*` ones:

```bash
export UNIFI_NETWORK_HOST="192.0.2.1"
export UNIFI_NETWORK_USERNAME="unifi-mcp"
export UNIFI_NETWORK_PASSWORD_FILE="/absolute/path/to/password-file"
export UNIFI_NETWORK_PORT="443"                      # Optional
export UNIFI_NETWORK_SITE="default"                  # Optional
export UNIFI_NETWORK_SSL_FINGERPRINT="<sha256 fingerprint>"  # Optional, pins the certificate
```

The server never reads a project `.env` file. To load one, export it in the
shell first or start the script with `uv run --env-file .env`. See
[Credential providers](../../docs/credential-providers.md) for the
`_FILE` and `_COMMAND` spellings.

---

## Next Steps

1. **Modify examples** - Adapt to your specific needs
2. **Build workflows** - Combine multiple operations
3. **Create dashboards** - Visualize network data
4. **Automate tasks** - Schedule regular operations

---

## Integration Examples

### With Grafana

```python
# Export metrics to Grafana/Prometheus
async with UniFiMCPClient() as client:
    stats = await client.get_network_stats()
    # Push to Prometheus pushgateway
```

### With Home Assistant

```python
# Create Home Assistant sensor
async with UniFiMCPClient() as client:
    result = await client.call_tool("unifi_list_devices", {"status": "online", "fields": "mac"})
    online_count = result.get("total_count", 0)
    # Update HA sensor
```

### With Jupyter Notebooks

```python
# Data analysis in Jupyter
import pandas as pd

async with UniFiMCPClient() as client:
    top = await client.get_top_clients(limit=20)
    df = pd.DataFrame(top)
    df.plot(x="hostname", y="total_bytes", kind="bar")
```

---

## See Also

- [Main README](../../README.md) - Server setup and configuration
- [Tool Catalog](../../apps/network/docs/tools.md) - All Network tools
- [Claude Desktop Guide](../CLAUDE_DESKTOP.md) - Using with Claude Desktop
