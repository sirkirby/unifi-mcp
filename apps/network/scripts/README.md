# Build Scripts

## generate_tool_manifest.py

Generates the static tool manifest, `src/unifi_network_mcp/tools_manifest.json`.

### Purpose

In `lazy` and `meta_only` modes most domain tools are not registered with the MCP client at startup, and the lazy loader uses the manifest's `module_map` to find the module that registers a tool on first use. In `lazy` mode `unifi_tool_index` also answers from this manifest; in `meta_only` mode it lists only the tools registered so far. The manifest is committed and packaged with the wheel; it is not regenerated during the build.

### Usage

From `apps/network`:

```bash
make manifest
```

Or from the repository root:

```bash
uv run --package unifi-network-mcp python apps/network/scripts/generate_tool_manifest.py
```

Regenerate it after adding, removing or changing a tool (name, description, parameters, permission category or action, risk class), and commit the result. `make pre-commit` runs it too.

### How It Works

The script is a thin wrapper around `generate_and_write` in `unifi_mcp_shared.manifest_generator`, which every server shares:

1. Forces eager registration mode
2. Registers the meta-tools and imports every module under `unifi_network_mcp.tools`, so each tool decorator records its metadata
3. Writes each tool's metadata, sorted by name, plus a `module_map` from tool name to module

### Output

```json
{
  "tools": [
    {
      "name": "unifi_adopt_device",
      "title": "Adopt Device",
      "description": "Adopt a pending device into the Unifi Network by MAC address",
      "auth_method": "local_only",
      "schema": {"input": {...}, "output": {...}},
      "annotations": {"readOnlyHint": false, "destructiveHint": false, ...},
      "permission_category": "devices",
      "permission_action": "create",
      "risk": "none"
    },
    ...
  ],
  "module_map": {"unifi_adopt_device": "unifi_network_mcp.tools.devices", ...},
  "count": 225,
  "generated_by": "scripts/generate_tool_manifest.py",
  "note": "Auto-generated with full schemas from tool decorators. Do not edit manually."
}
```

`count` includes the meta-tools; `module_map` lists only domain tools. A data-erasing tool, or one with inputs that need the destructive gate, also carries `destructive_gate`, the variables that enable it. If tool loading fails, the script writes a fallback manifest with empty schemas and an `error` field; do not commit that.
