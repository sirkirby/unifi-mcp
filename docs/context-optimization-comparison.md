# Context Optimization Comparison

How much of the model's context each `UNIFI_TOOL_REGISTRATION_MODE` spends on
tool definitions, and what a request costs in each mode. The modes and the
meta-tools are described in [MCP Discovery and Lazy-Loading Meta-Tools](tool-index.md).

## What `tools/list` Returns

Measured on 2026-12-20 from the Network server's generated
`tools_manifest.json` (network/v0.60.2, 218 domain tools and 7 meta-tools).
Size is the JSON of each listed tool's name, description and input schema,
which is what a client puts in the model's context. Tokens are estimated at
four bytes per token, so treat them as a guide, not a bill.

| Mode | Tools in `tools/list` | Size | About |
|------|-----------------------|------|-------|
| `eager` | 224: every domain tool and the meta-tools except `unifi_load_tools` | 192 KB | 48,000 tokens |
| `lazy` (default) | 9: `unifi_tool_index`, `unifi_execute`, `unifi_batch`, `unifi_batch_status`, `unifi_batch_cancel`, `unifi_load_tools`, `unifi_get_support_bundle`, and the read-only `unifi_get_incident_evidence` and `unifi_get_client_details` | 8 KB | 2,000 tokens |
| `meta_only` | 6: the lazy meta-tools without `unifi_load_tools` and the direct reads | 4 KB | 1,000 tokens |

The figures above were measured on that release. Newer releases list `unifi_read`, `unifi_change` and `unifi_disrupt` in place of `unifi_execute` and `unifi_batch`, and no longer list `unifi_batch_status` or `unifi_batch_cancel`.

Clients that also keep output schemas pay more in `eager` mode: with output
schemas the eager list is about 500 KB.

The other servers are smaller, and the gap shrinks with them. Each server's
`tools_manifest.json` is the source for its own figures.

## Scenario: "Show me my wireless clients"

### Eager

1. `tools/list` returns all 224 tools. Their definitions stay in context for
   the whole conversation.
2. The model calls `unifi_list_clients` directly.

No discovery step, but every turn carries the full catalog.

### Lazy (default)

1. `tools/list` returns the 9 tools above.
2. The model calls `unifi_tool_index` with `search: "wireless clients"`. The
   ranked result has 3 compact entries, about 3.6 KB. A
   `category: "clients"` call returns 13 entries, about 7 KB.
3. Optionally it calls `unifi_tool_index` with `name: "unifi_list_clients"`
   and `include_schemas: true` for that one tool's schemas, about 4.9 KB.
4. It runs the tool with `unifi_read`
   (`{"tool": "unifi_list_clients", "arguments": {...}}`), or calls
   `unifi_load_tools` and then `unifi_list_clients` directly once the client
   has refreshed its tool list.

The index results stay in the conversation history, so later turns reuse them.

### Meta-only

The same as lazy, without `unifi_load_tools` and the direct reads: domain
tools run only through `unifi_read`, `unifi_change` and `unifi_disrupt`. A domain module is
registered once one of its tools has run, so later index results include it.

In both modes, running a tool leaves `tools/list` as it was, for the client that
ran it and for every other client of the server. Only `unifi_load_tools` adds to
the list.

## When Each Mode Fits

- **`lazy`**: the default, and the right choice for most LLM clients. The
  catalog is one index call away, and read-only clients can still call the
  directly listed reads.
- **`eager`**: clients that handle large tool lists well, dev consoles, and
  parity checks. `UNIFI_ENABLED_CATEGORIES` and `UNIFI_ENABLED_TOOLS` narrow
  what eager mode registers.
- **`meta_only`**: the smallest start, for clients that already know the tool
  names they need. A client that allows only read-only tools can still run
  reads in this mode through `unifi_read`, which is read-only.

The relay Worker has its own `TOOL_REGISTRATION_MODE` for the list it serves
cloud agents; see the [Worker README](../apps/worker/README.md#environment-variables).
