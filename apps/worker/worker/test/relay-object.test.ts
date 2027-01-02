// test/relay-object.test.ts
//
// Unit tests for RelayObject pure-logic methods and the RelayStub interface.
// We cannot instantiate a real Durable Object or use SQLite/WebSockets in
// vitest (that requires miniflare), so we test the exported pure functions
// and validate the meta-tool definitions and routing logic indirectly.

import { describe, it, expect, vi } from "vitest";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { fileURLToPath } from "node:url";
import type { AgentScope, ToolInfo, AggregatedResponse, RelayServer } from "../src/types";
import { ADMIN_API, FULL_AGENT_SCOPE } from "../src/types";

// ---------------------------------------------------------------------------
// Since RelayObject depends on Cloudflare Durable Object runtime, we extract
// and test the logic that can be exercised without the DO context.
// We import the class type for interface verification and test the RelayStub
// contract through the MCP handler integration.
// ---------------------------------------------------------------------------

import { handleMcpRequest, type RelayStub } from "../src/mcp-handler";
import { buildToolIndexResponse, toolInputSchema, toolServerOrigin } from "../src/tool-info";
import { hashToken } from "../src/auth";

// The lifecycle tests below instantiate the real RelayObject with a fake
// Durable Object context, so mock the Cloudflare runtime module the class
// imports. No network or real Cloudflare infrastructure is used.
vi.mock("cloudflare:workers", () => ({ DurableObject: class {} }));
import { RelayObject } from "../src/relay-object";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Create a minimal RelayStub mock backed by an in-memory tool map */
function createMockRelay(
  locationToolsMap: Map<string, ToolInfo[]> = new Map(),
): RelayStub & {
  locationTools: Map<string, ToolInfo[]>;
  getAggregatedTools: () => ToolInfo[];
} {
  const locationTools = locationToolsMap;

  // Build toolToLocations from locationTools
  const toolToLocations = new Map<string, string[]>();
  for (const [locId, tools] of locationTools) {
    for (const tool of tools) {
      if (!toolToLocations.has(tool.name)) {
        toolToLocations.set(tool.name, []);
      }
      const locs = toolToLocations.get(tool.name)!;
      if (!locs.includes(locId)) {
        locs.push(locId);
      }
    }
  }

  function getAggregatedTools(): ToolInfo[] {
    const seen = new Set<string>();
    const tools: ToolInfo[] = [];
    for (const locationToolList of locationTools.values()) {
      for (const tool of locationToolList) {
        if (!seen.has(tool.name)) {
          seen.add(tool.name);
          tools.push(tool);
        }
      }
    }
    return tools;
  }

  const stub: RelayStub & {
    locationTools: Map<string, ToolInfo[]>;
    getAggregatedTools: () => ToolInfo[];
  } = {
    locationTools,
    getAggregatedTools,

    async getToolList(mode: string): Promise<ToolInfo[]> {
      if (mode === "lazy" || mode === "meta_only") {
        // Return meta-tools
        return [
          {
            name: "unifi_tool_index",
            title: "UniFi Tool Index",
            description: "List all available UniFi tools",
            annotations: { readOnlyHint: true, idempotentHint: true, openWorldHint: false },
          },
          {
            name: "unifi_execute",
            title: "UniFi Execute",
            description: "Execute a UniFi tool by name",
            annotations: { readOnlyHint: false, openWorldHint: false },
          },
          {
            name: "unifi_batch",
            title: "UniFi Batch",
            description: "Execute multiple UniFi tools in a single request",
            annotations: { readOnlyHint: false, openWorldHint: false },
          },
        ];
      }
      return getAggregatedTools();
    },

    async handleToolCall(
      toolName: string,
      args: Record<string, unknown>,
    ): Promise<Record<string, unknown> | AggregatedResponse> {
      if (toolName === "unifi_tool_index") {
        return buildToolIndexResponse(locationTools, toolToLocations, args);
      }
      return { success: false, error: `Tool not found: ${toolName}` };
    },

    async isMultiLocation(): Promise<boolean> {
      return locationTools.size > 1;
    },

    async listResources() {
      return [];
    },

    async listResourceTemplates() {
      return [];
    },

    async readResource() {
      return { contents: [] };
    },
  };

  return stub;
}

function sampleTools(): ToolInfo[] {
  return [
    {
      name: "list_clients",
      title: "List Clients",
      description: "List all connected clients",
      inputSchema: { type: "object", properties: { site: { type: "string" } } },
      annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false },
    },
    {
      name: "list_devices",
      title: "List Devices",
      description: "List all network devices",
      inputSchema: { type: "object", properties: { type: { type: "string" } } },
      annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false },
    },
    {
      name: "restart_device",
      title: "Restart Device",
      description: "Restart a network device",
      inputSchema: { type: "object", properties: { mac: { type: "string" } } },
      annotations: { readOnlyHint: false, destructiveHint: true, openWorldHint: false },
    },
  ];
}

function relayRegisterFixture(): Record<string, unknown> {
  const fixturePath = fileURLToPath(
    String(new URL("../../../../tests/fixtures/relay_register_with_metadata.json", import.meta.url)),
  );
  return JSON.parse(
    readFileSync(fixturePath, "utf8"),
  ) as Record<string, unknown>;
}

// ---------------------------------------------------------------------------
// getAggregatedTools
// ---------------------------------------------------------------------------
describe("getAggregatedTools", () => {
  it("returns empty array when no locations are registered", () => {
    const relay = createMockRelay(new Map());
    expect(relay.getAggregatedTools()).toEqual([]);
  });

  it("returns all tools from a single location", () => {
    const tools = sampleTools();
    const relay = createMockRelay(new Map([["loc-1", tools]]));
    const result = relay.getAggregatedTools();
    expect(result).toHaveLength(3);
    expect(result.map((t) => t.name)).toEqual(["list_clients", "list_devices", "restart_device"]);
    expect(result.map((t) => t.title)).toEqual(["List Clients", "List Devices", "Restart Device"]);
  });

  it("deduplicates tools that appear in multiple locations", () => {
    const tools1: ToolInfo[] = [
      { name: "list_clients", description: "List all connected clients" },
      { name: "list_devices", description: "List all network devices" },
    ];
    const tools2: ToolInfo[] = [
      { name: "list_clients", description: "List all connected clients" },
      { name: "get_system_info", description: "Get system information" },
    ];

    const relay = createMockRelay(
      new Map([
        ["loc-1", tools1],
        ["loc-2", tools2],
      ]),
    );

    const result = relay.getAggregatedTools();
    expect(result).toHaveLength(3);
    const names = result.map((t) => t.name);
    expect(names).toContain("list_clients");
    expect(names).toContain("list_devices");
    expect(names).toContain("get_system_info");
  });

  it("keeps the first occurrence when tools are duplicated across locations", () => {
    const tools1: ToolInfo[] = [{ name: "list_clients", description: "From location 1" }];
    const tools2: ToolInfo[] = [{ name: "list_clients", description: "From location 2" }];

    const relay = createMockRelay(
      new Map([
        ["loc-1", tools1],
        ["loc-2", tools2],
      ]),
    );

    const result = relay.getAggregatedTools();
    expect(result).toHaveLength(1);
    expect(result[0].description).toBe("From location 1");
  });

  it("keeps title metadata when tools are aggregated", () => {
    const relay = createMockRelay(
      new Map([["loc-1", [{ name: "list_clients", title: "List Clients", description: "List clients" }]]]),
    );

    expect(relay.getAggregatedTools()[0].title).toBe("List Clients");
  });
});

// ---------------------------------------------------------------------------
// Python relay wire contract
// ---------------------------------------------------------------------------
describe("Python relay wire contract", () => {
  it("accepts relay register tool metadata fields serialized as snake_case", () => {
    const fixture = relayRegisterFixture();
    const tools = fixture.tools as ToolInfo[];
    const tool = tools[0];

    expect(tool.title).toBe("List Devices");
    expect(toolInputSchema(tool)).toEqual({ type: "object", properties: { site: { type: "string" } } });
    expect(toolServerOrigin(tool)).toBe("unifi-network-mcp");
  });
});

// ---------------------------------------------------------------------------
// getToolList
// ---------------------------------------------------------------------------
describe("getToolList", () => {
  it("returns meta-tools in lazy mode", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));
    const tools = await relay.getToolList("lazy", FULL_AGENT_SCOPE);

    expect(tools).toHaveLength(3);
    const names = tools.map((t) => t.name);
    expect(names).toContain("unifi_tool_index");
    expect(names).toContain("unifi_execute");
    expect(names).toContain("unifi_batch");
    expect(tools.find((tool) => tool.name === "unifi_tool_index")?.title).toBe("UniFi Tool Index");
  });

  it("returns meta-tools in meta_only mode", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));
    const tools = await relay.getToolList("meta_only", FULL_AGENT_SCOPE);

    expect(tools).toHaveLength(3);
    const names = tools.map((t) => t.name);
    expect(names).toContain("unifi_tool_index");
    expect(names).toContain("unifi_execute");
    expect(names).toContain("unifi_batch");
  });

  it("returns all aggregated tools in eager mode", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));
    const tools = await relay.getToolList("eager", FULL_AGENT_SCOPE);

    expect(tools).toHaveLength(3);
    const names = tools.map((t) => t.name);
    expect(names).toContain("list_clients");
    expect(names).toContain("list_devices");
    expect(names).toContain("restart_device");
  });

  it("returns deduplicated tools in eager mode for multi-location", async () => {
    const tools1: ToolInfo[] = [{ name: "list_clients", description: "List clients" }];
    const tools2: ToolInfo[] = [
      { name: "list_clients", description: "List clients" },
      { name: "list_devices", description: "List devices" },
    ];

    const relay = createMockRelay(
      new Map([
        ["loc-1", tools1],
        ["loc-2", tools2],
      ]),
    );

    const tools = await relay.getToolList("eager", FULL_AGENT_SCOPE);
    expect(tools).toHaveLength(2);
  });
});

// ---------------------------------------------------------------------------
// isMultiLocation
// ---------------------------------------------------------------------------
describe("isMultiLocation", () => {
  it("returns false when no locations are registered", async () => {
    const relay = createMockRelay(new Map());
    expect(await relay.isMultiLocation(FULL_AGENT_SCOPE)).toBe(false);
  });

  it("returns false for a single location", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));
    expect(await relay.isMultiLocation(FULL_AGENT_SCOPE)).toBe(false);
  });

  it("returns true for multiple locations", async () => {
    const relay = createMockRelay(
      new Map([
        ["loc-1", [{ name: "list_clients", description: "List clients" }]],
        ["loc-2", [{ name: "list_devices", description: "List devices" }]],
      ]),
    );
    expect(await relay.isMultiLocation(FULL_AGENT_SCOPE)).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// MCP handler integration with RelayStub
// ---------------------------------------------------------------------------
describe("MCP handler with relay stub", () => {
  it("tools/list forces lazy mode for multi-location", async () => {
    const relay = createMockRelay(
      new Map([
        ["loc-1", sampleTools()],
        ["loc-2", sampleTools()],
      ]),
    );

    const spyGetToolList = vi.spyOn(relay, "getToolList");

    const response = await handleMcpRequest(
      { jsonrpc: "2.0", id: 1, method: "tools/list" },
      relay,
      "eager",
    );

    // Multi-location should force lazy mode regardless of the mode param
    expect(spyGetToolList).toHaveBeenCalledWith("lazy", FULL_AGENT_SCOPE);
    expect(response!.error).toBeUndefined();

    const result = response!.result as Record<string, unknown>;
    const tools = result.tools as ToolInfo[];
    expect(tools).toHaveLength(3);
    expect(tools.map((t) => t.name)).toContain("unifi_tool_index");
  });

  it("tools/list uses the configured mode for single location", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));
    const spyGetToolList = vi.spyOn(relay, "getToolList");

    await handleMcpRequest(
      { jsonrpc: "2.0", id: 1, method: "tools/list" },
      relay,
      "eager",
    );

    expect(spyGetToolList).toHaveBeenCalledWith("eager", FULL_AGENT_SCOPE);
  });

  it("tools/call dispatches unifi_tool_index and returns tool catalog", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));

    const response = await handleMcpRequest(
      {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: { name: "unifi_tool_index", arguments: {} },
      },
      relay,
      "lazy",
    );

    expect(response!.error).toBeUndefined();
    const result = response!.result as Record<string, unknown>;
    const content = result.content as Array<Record<string, unknown>>;
    expect(content).toHaveLength(1);

    const parsed = JSON.parse(content[0].text as string);
    expect(parsed.success).toBe(true);
    expect(parsed.data.tools).toHaveLength(3);
    expect(parsed.data.tools[0].title).toBe("List Clients");
    expect(parsed.data.multi_location).toBe(false);
  });

  it("unifi_tool_index omits schemas by default", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));

    const response = await handleMcpRequest(
      {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: { name: "unifi_tool_index", arguments: {} },
      },
      relay,
      "lazy",
    );

    const result = response!.result as Record<string, unknown>;
    const content = result.content as Array<Record<string, unknown>>;
    const parsed = JSON.parse(content[0].text as string);
    const tools = parsed.data.tools as Array<Record<string, unknown>>;
    expect(tools).toHaveLength(3);
    for (const tool of tools) {
      expect(tool.inputSchema).toBeUndefined();
    }
  });

  it("unifi_tool_index includes schemas when include_schemas=true", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));

    const response = await handleMcpRequest(
      {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: { name: "unifi_tool_index", arguments: { include_schemas: true } },
      },
      relay,
      "lazy",
    );

    const result = response!.result as Record<string, unknown>;
    const content = result.content as Array<Record<string, unknown>>;
    const parsed = JSON.parse(content[0].text as string);
    const tools = parsed.data.tools as Array<Record<string, unknown>>;
    expect(tools).toHaveLength(3);
    for (const tool of tools) {
      expect(tool.inputSchema).toBeDefined();
    }
  });

  it("unifi_tool_index name returns the exact tool and rejects combined filters", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));
    const call = async (args: Record<string, unknown>) => {
      const response = await handleMcpRequest(
        { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "unifi_tool_index", arguments: args } },
        relay,
        "lazy",
      );
      const content = (response!.result as Record<string, unknown>).content as Array<Record<string, unknown>>;
      return JSON.parse(content[0].text as string);
    };

    const named = await call({ name: "list_clients", include_schemas: true });
    expect(named.data.tools.map((tool: Record<string, unknown>) => tool.name)).toEqual(["list_clients"]);
    expect(named.data.tools[0].inputSchema).toBeDefined();

    expect((await call({ name: "List_Clients" })).data.tools).toEqual([]);

    const conflict = await call({ name: "list_clients", category: "" });
    expect(conflict).toEqual({ success: false, error: "Tool index name cannot be combined with category or search." });
  });

  it("unifi_tool_index category filter narrows results", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));

    const response = await handleMcpRequest(
      {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: { name: "unifi_tool_index", arguments: { search: "client" } },
      },
      relay,
      "lazy",
    );

    const result = response!.result as Record<string, unknown>;
    const content = result.content as Array<Record<string, unknown>>;
    const parsed = JSON.parse(content[0].text as string);
    expect(parsed.data.tools).toHaveLength(1);
    expect(parsed.data.tools[0].name).toBe("list_clients");
  });

  it("tools/call returns error for unknown tool", async () => {
    const relay = createMockRelay(new Map([["loc-1", sampleTools()]]));

    const response = await handleMcpRequest(
      {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: { name: "nonexistent_tool", arguments: {} },
      },
      relay,
      "lazy",
    );

    expect(response!.error).toBeUndefined();
    const result = response!.result as Record<string, unknown>;
    const content = result.content as Array<Record<string, unknown>>;
    const parsed = JSON.parse(content[0].text as string);
    expect(parsed.success).toBe(false);
    expect(parsed.error).toContain("not found");
  });
});

// ---------------------------------------------------------------------------
// Meta-tool definitions validation
// ---------------------------------------------------------------------------
describe("meta-tool definitions", () => {
  it("all three meta-tools have valid annotations", async () => {
    const relay = createMockRelay(new Map());
    const tools = await relay.getToolList("lazy", FULL_AGENT_SCOPE);

    for (const tool of tools) {
      expect(tool.annotations).toBeDefined();
      expect(typeof tool.annotations!.readOnlyHint).toBe("boolean");
    }
  });

  it("unifi_tool_index is read-only", async () => {
    const relay = createMockRelay(new Map());
    const tools = await relay.getToolList("lazy", FULL_AGENT_SCOPE);
    const index = tools.find((t) => t.name === "unifi_tool_index");

    expect(index).toBeDefined();
    expect(index!.annotations?.readOnlyHint).toBe(true);
    expect(index!.annotations?.idempotentHint).toBe(true);
  });

});

// ---------------------------------------------------------------------------
// RelayObject WebSocket lifecycle
//
// These tests exercise the real class methods (handleRegister,
// handleCatalogUpdate, rebuildInMemoryState, cleanupWebSocket,
// findWebSocketForLocation) against a minimal in-memory fake of the Durable
// Object state. getWebSockets() documents no iteration order, so the fixture
// deliberately returns the newer socket before the superseded one.
// ---------------------------------------------------------------------------

interface SocketAttachment {
  locationId?: string;
  locationName?: string;
  superseded?: boolean;
}

class FakeSocket {
  attachment: SocketAttachment;
  readyState: number;
  closed = false;
  sent: unknown[] = [];

  constructor(
    public name: string,
    attachment: SocketAttachment,
    readyState = 1,
  ) {
    this.attachment = attachment;
    this.readyState = readyState;
  }

  deserializeAttachment(): SocketAttachment {
    return this.attachment;
  }

  serializeAttachment(value: unknown): void {
    this.attachment = value as SocketAttachment;
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }

  send(data: string): void {
    this.sent.push(JSON.parse(data));
  }
}

function createLifecycleRelay(sockets: FakeSocket[]): any {
  const relay = Object.create(RelayObject.prototype) as any;
  relay.locationTools = new Map();
  relay.toolToLocations = new Map();
  relay.locationWebSockets = new Map();
  relay.pending = new Map();
  relay.stateRebuilt = true;
  relay.ctx = {
    getWebSockets: () => sockets,
    storage: {
      sql: {
        exec: (query: string) => ({
          toArray: () =>
            query.includes("WHERE relay_token_hash = ?")
              ? [{ location_id: "A", location_name: "A", relay_token_hash: "hash" }]
              : [],
        }),
      },
    },
  };
  return relay;
}

async function registerSocket(relay: any, ws: FakeSocket, locationName = "A"): Promise<void> {
  await relay.handleRegister(ws, {
    type: "register",
    protocol_version: 1,
    token: "synthetic-token",
    location_name: locationName,
    tools: [],
  });
}

describe("RelayObject WebSocket lifecycle", () => {
  it("keeps the newest registration when another location rebuilds the catalog", async () => {
    const fresh = new FakeSocket("newer-A", { locationId: "A" });
    const older = new FakeSocket("older-A", { locationId: "A" });
    const other = new FakeSocket("B", { locationId: "B" });
    const relay = createLifecycleRelay([fresh, older, other]);

    await registerSocket(relay, fresh);
    expect(relay.findWebSocketForLocation("A")).toBe(fresh);

    relay.handleCatalogUpdate(other, { type: "catalog_update", tools: [] });

    expect(relay.findWebSocketForLocation("A")).toBe(fresh);
  });

  it("keeps the replacement route when a superseded socket closes late", async () => {
    const fresh = new FakeSocket("newer-A", { locationId: "A" });
    const older = new FakeSocket("older-A", { locationId: "A" });
    const relay = createLifecycleRelay([fresh, older]);

    await registerSocket(relay, fresh);
    expect(relay.findWebSocketForLocation("A")).toBe(fresh);

    // A close/error event for the superseded connection arrives afterwards.
    older.readyState = 3;
    relay.cleanupWebSocket(older);

    expect(relay.findWebSocketForLocation("A")).toBe(fresh);
  });

  it("still clears the route when the active socket closes", async () => {
    const fresh = new FakeSocket("newer-A", { locationId: "A" });
    const relay = createLifecycleRelay([fresh]);

    await registerSocket(relay, fresh);
    expect(relay.findWebSocketForLocation("A")).toBe(fresh);

    fresh.readyState = 3;
    relay.cleanupWebSocket(fresh);

    expect(relay.findWebSocketForLocation("A")).toBeNull();
  });

  it("ignores a superseded CLOSING socket during an in-memory rebuild", () => {
    const fresh = new FakeSocket("newer-A", { locationId: "A" });
    // getWebSockets() may return a CLOSING socket; the superseded marker kept
    // in its attachment must keep it from reclaiming the active route.
    const older = new FakeSocket("older-A", { locationId: "A", superseded: true }, 2);
    const relay = createLifecycleRelay([fresh, older]);
    relay.stateRebuilt = false;

    relay.rebuildInMemoryState();

    expect(relay.findWebSocketForLocation("A")).toBe(fresh);
  });
});

// ---------------------------------------------------------------------------
// Scoped agent tokens
//
// These tests run the real admin handlers, scope resolution and routing
// against an in-memory SQLite database (node:sqlite) standing in for the
// Durable Object's storage. Tool calls stop at sendToolCall/fanOutToolCall,
// which are replaced with spies, so no WebSocket is needed.
// ---------------------------------------------------------------------------

const STATIC_AGENT_TOKEN = "static-agent-token-fixture";

function createScopedRelay(): any {
  const db = new DatabaseSync(":memory:");
  const relay = Object.create(RelayObject.prototype) as any;
  relay.locationTools = new Map();
  relay.toolToLocations = new Map();
  relay.locationWebSockets = new Map();
  relay.pending = new Map();
  relay.locationServers = new Map();
  relay.stateRebuilt = true;
  relay.env = { AGENT_TOKEN: STATIC_AGENT_TOKEN, TOOL_REGISTRATION_MODE: "lazy" };
  relay.ctx = {
    getWebSockets: () => [],
    storage: {
      sql: {
        exec: (query: string, ...bindings: any[]) => {
          const rows = db.prepare(query).all(...bindings);
          return { toArray: () => rows };
        },
      },
    },
  };
  relay.ensureTables();
  relay.sendToolCall = vi.fn(async (locationId: string, toolName: string) => ({
    success: true,
    data: { locationId, toolName },
  }));
  relay.fanOutToolCall = vi.fn(async (toolName: string, _args: unknown, slots: any[]) => ({
    success: true,
    results: slots.map((slot) => ({
      location_id: slot.locationId,
      location_name: slot.locationName,
      console: slot.console,
      data: toolName,
    })),
    partial: false,
    locations_total: slots.length,
    locations_responded: slots.length,
  }));
  return relay;
}

/** The locations a fan-out spy was called with, in order */
function fannedOutTo(relay: any, call = 0): string[] {
  return relay.fanOutToolCall.mock.calls[call][2].map((slot: any) => slot.locationId);
}

function addLocation(
  relay: any,
  locationId: string,
  locationName: string,
  tools: ToolInfo[],
  servers: RelayServer[] | null = null,
): void {
  relay.locationServers.set(locationId, servers);
  relay.ctx.storage.sql.exec(
    `INSERT INTO locations (location_id, location_name, relay_token_hash, created_at, last_seen) VALUES (?, ?, ?, 0, 0)`,
    locationId,
    locationName,
    `hash-${locationId}`,
  );
  relay.locationTools.set(locationId, tools);
  for (const tool of tools) {
    const locs = relay.toolToLocations.get(tool.name) ?? [];
    locs.push(locationId);
    relay.toolToLocations.set(tool.name, locs);
  }
}

const NETWORK = "unifi-network-mcp";

/** A Network tool as a console-targeting relay registers it, with its declared classification */
function networkTool(
  name: string,
  action: string | null,
  risk: string | null = null,
  server: string = NETWORK,
): ToolInfo {
  const tool: ToolInfo = {
    name,
    description: "",
    annotations: { readOnlyHint: action === "read" },
    serverOrigin: server,
    permission_action: action,
    risk,
  };
  if (action !== null && action !== "read") {
    // A change previews with confirm=false, as every server's mutating tools do.
    tool.inputSchema = { type: "object", properties: { mac: { type: "string" }, confirm: { type: "boolean" } } };
  }
  return tool;
}

function networkTools(): ToolInfo[] {
  return [
    networkTool("list_clients", "read"),
    networkTool("list_devices", "read"),
    networkTool("restart_device", "update", "reachability"),
  ];
}

const PROTECT = "unifi-protect-mcp";

/** A spy that answers a preview (confirm=false) as a server that issues no preview_token does */
function previewingServer() {
  return vi.fn(async (locationId: string, toolName: string, args: Record<string, unknown>) =>
    args.confirm === false
      ? { success: true, requires_confirmation: true, preview: { locationId, toolName } }
      : { success: true, data: { locationId, toolName, applied: true } },
  );
}

/** A location whose Network server serves one named console with a recorded identity */
function addNamedLocation(
  relay: any,
  locationId: string,
  locationName: string,
  handle: string,
  macByte: string,
  tools: ToolInfo[] = networkTools(),
): void {
  addLocation(relay, locationId, locationName, tools, [
    { server: NETWORK, consoles: [{ console: handle, identity: `mac:02:00:00:00:00:${macByte}`, default_site: "default" }] },
  ]);
}

function adminRequest(method: string, path: string, body?: unknown): Request {
  return new Request(`https://relay-do${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body),
  });
}

async function mintAgentToken(relay: any, body: Record<string, unknown>): Promise<Record<string, any>> {
  const res: Response = await relay.fetch(adminRequest("POST", "/api/agent-tokens", body));
  expect(res.status).toBe(201);
  return res.json();
}

function bearer(token: string): Request {
  return new Request("https://relay-do/mcp", { method: "POST", headers: { Authorization: `Bearer ${token}` } });
}

describe("scoped agent tokens: admin API", () => {
  it("mints a read-only token for every location by default and lists it without the secret", async () => {
    const relay = createScopedRelay();
    const minted = await mintAgentToken(relay, { name: "dashboards" });

    expect(minted).toMatchObject({ name: "dashboards", read_only: true, locations: null });
    expect(minted.token).toMatch(/^[A-Za-z0-9_-]{43}$/);

    const res: Response = await relay.fetch(adminRequest("GET", "/api/agent-tokens"));
    const listing: any = await res.json();
    expect(listing.agent_tokens).toEqual([
      { token_id: minted.token_id, name: "dashboards", level: "look", read_only: true, locations: null, created_at: expect.any(Number) },
    ]);
    expect(JSON.stringify(listing)).not.toContain(minted.token);

    expect(await relay.resolveAgentScope(bearer(minted.token))).toMatchObject({ level: "look", locations: null });
  });

  it("resolves location names and IDs to location IDs", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", sampleTools());
    addLocation(relay, "loc-b", "Office", sampleTools());

    const minted = await mintAgentToken(relay, { name: "ops", read_only: false, locations: ["Home", "loc-b", "loc-a"] });

    expect(minted.locations).toEqual(["loc-a", "loc-b"]);
    expect(await relay.resolveAgentScope(bearer(minted.token))).toMatchObject({ level: "disrupt", locations: ["loc-a", "loc-b"] });
  });

  it("resolves an exact location ID before a location named the same", async () => {
    const relay = createScopedRelay();
    // The decoy is stored first, so an unordered ID-or-name match would find it first.
    addLocation(relay, "loc-b", "loc-a", sampleTools());
    addLocation(relay, "loc-a", "Home", sampleTools());

    const minted = await mintAgentToken(relay, { name: "home-only", locations: ["loc-a"] });

    expect(minted.locations).toEqual(["loc-a"]);
    expect(await relay.resolveAgentScope(bearer(minted.token))).toMatchObject({ level: "look", locations: ["loc-a"] });
  });

  it.each([
    [{}, "Missing name"],
    [{ name: "x".repeat(129) }, "maximum length"],
    [{ name: "t", read_only: "false" }, "read_only must be a boolean"],
    [{ name: "t", level: "change", read_only: false }, "not both"],
    [{ name: "t", level: "write" }, "level must be one of look, change, disrupt"],
    [{ name: "t", locations: [] }, "non-empty array"],
    [{ name: "t", locations: "Home" }, "non-empty array"],
    [{ name: "t", locations: ["Nowhere"] }, "Unknown location: Nowhere"],
  ])("refuses %j", async (body, message) => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", sampleTools());

    const res: Response = await relay.fetch(adminRequest("POST", "/api/agent-tokens", body));

    expect(res.status).toBe(400);
    expect(((await res.json()) as any).error).toContain(message);
    const listing = await (await relay.fetch(adminRequest("GET", "/api/agent-tokens"))).json();
    expect(listing.agent_tokens).toEqual([]);
  });

  it("rotates the secret and replaces the scope when a name is minted again", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", sampleTools());
    const first = await mintAgentToken(relay, { name: "ops", read_only: false });
    const second = await mintAgentToken(relay, { name: "ops", locations: ["Home"] });

    expect(second.token_id).toBe(first.token_id);
    expect(await relay.resolveAgentScope(bearer(first.token))).toBeNull();
    expect(await relay.resolveAgentScope(bearer(second.token))).toMatchObject({ level: "look", locations: ["loc-a"] });
  });

  it("takes a level, and an old client minting the name again does not raise it", async () => {
    const relay = createScopedRelay();
    const levelOf = async (token: string) => (await relay.resolveAgentScope(bearer(token))).level;
    const mint = (body: object) => mintAgentToken(relay, { name: "ops", ...body });

    const change = await mint({ level: "change" });
    expect(change).toMatchObject({ level: "change", read_only: false });
    expect(await levelOf(change.token)).toBe("change");
    const again = await mint({ read_only: false });
    expect(again).toMatchObject({ level: "change", read_only: false });
    expect(await levelOf(again.token)).toBe("change");

    expect(await mint({ level: "disrupt" })).toMatchObject({ level: "disrupt", read_only: false });
    expect(await mint({ read_only: true })).toMatchObject({ level: "look", read_only: true });
    expect(await mint({ read_only: false })).toMatchObject({ level: "disrupt", read_only: false });
    expect(await mint({})).toMatchObject({ level: "look", read_only: true });
    expect(await mintAgentToken(relay, { name: "new", read_only: false })).toMatchObject({ level: "disrupt" });
  });

  it.each([[0, "disrupt"], [1, "look"], [2, "change"], [3, "look"], [-1, "look"]])("reads a stored %d as %s", async (stored, level) => {
    const relay = createScopedRelay();
    const { token } = await mintAgentToken(relay, { name: "ops" });
    relay.ctx.storage.sql.exec(`UPDATE agent_tokens SET read_only = ? WHERE name = 'ops'`, stored);

    expect(await relay.resolveAgentScope(bearer(token))).toMatchObject({ level });
    const listing: any = await (await relay.fetch(adminRequest("GET", "/api/agent-tokens"))).json();
    expect(listing.agent_tokens).toMatchObject([{ level, read_only: level === "look" }]);
  });

  it("revokes a token by ID or name", async () => {
    const relay = createScopedRelay();
    const byId = await mintAgentToken(relay, { name: "one" });
    const byName = await mintAgentToken(relay, { name: "two" });

    expect((await relay.fetch(adminRequest("DELETE", `/api/agent-tokens/${byId.token_id}`))).status).toBe(204);
    expect((await relay.fetch(adminRequest("DELETE", "/api/agent-tokens/two"))).status).toBe(204);
    expect((await relay.fetch(adminRequest("DELETE", "/api/agent-tokens/two"))).status).toBe(404);

    expect(await relay.resolveAgentScope(bearer(byId.token))).toBeNull();
    expect(await relay.resolveAgentScope(bearer(byName.token))).toBeNull();
  });

  it("revokes the token with a matching ID before a token named the same", async () => {
    const relay = createScopedRelay();
    // The decoy is stored first, so an unordered ID-or-name match would find it first.
    const decoy = await mintAgentToken(relay, { name: "decoy" });
    const target = await mintAgentToken(relay, { name: "compromised" });
    relay.ctx.storage.sql.exec(`UPDATE agent_tokens SET name = ? WHERE name = 'decoy'`, target.token_id);

    expect((await relay.fetch(adminRequest("DELETE", `/api/agent-tokens/${target.token_id}`))).status).toBe(204);

    expect(await relay.resolveAgentScope(bearer(target.token))).toBeNull();
    expect(await relay.resolveAgentScope(bearer(decoy.token))).toMatchObject({ level: "look", locations: null });
  });

  it("keeps the static AGENT_TOKEN at full scope and rejects unknown bearers", async () => {
    const relay = createScopedRelay();

    expect(await relay.resolveAgentScope(bearer(STATIC_AGENT_TOKEN))).toEqual(FULL_AGENT_SCOPE);
    expect(await relay.resolveAgentScope(bearer("not-a-token"))).toBeNull();
    expect(await relay.resolveAgentScope(new Request("https://relay-do/mcp", { method: "POST" }))).toBeNull();
  });

  it("does not match an empty AGENT_TOKEN", async () => {
    const relay = createScopedRelay();
    relay.env.AGENT_TOKEN = "";

    expect(await relay.resolveAgentScope(bearer("anything"))).toBeNull();
  });
});

describe("scoped agent tokens: enforcement", () => {
  const readOnly: AgentScope = { level: "look", locations: null };

  it("refuses a write tool for a read-only token at a single location and allows a read", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", sampleTools());

    const denied = await relay.handleToolCall("unifi_execute", { tool: "restart_device" }, readOnly);
    const allowed = await relay.handleToolCall("unifi_execute", { tool: "list_clients" }, readOnly);

    expect(denied).toEqual({ success: false, error: expect.stringContaining("read-only") });
    expect(allowed).toMatchObject({ success: true, data: { locationId: "loc-a", toolName: "list_clients" } });
    expect(relay.sendToolCall).toHaveBeenCalledTimes(1);
  });

  it("refuses every write in a batch for a read-only token", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", sampleTools());

    const result = await relay.handleToolCall(
      "unifi_batch",
      { calls: [{ tool: "list_devices" }, { tool: "restart_device" }] },
      readOnly,
    );

    expect(result.data.results[0].result).toMatchObject({ success: true });
    expect(result.data.results[1].result).toEqual({ success: false, error: expect.stringContaining("read-only") });
    expect(relay.sendToolCall).toHaveBeenCalledTimes(1);
  });

  it("refuses a write with __location for a read-only token across locations", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", sampleTools());
    addLocation(relay, "loc-b", "Office", sampleTools());

    const result = await relay.handleToolCall(
      "unifi_execute",
      { tool: "restart_device", __location: "loc-a" },
      readOnly,
    );

    expect(result).toEqual({ success: false, error: expect.stringContaining("read-only") });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("refuses a read-only fan-out when any target annotates the tool as a write", async () => {
    const relay = createScopedRelay();
    addNamedLocation(relay, "loc-a", "Home", "home", "0a");
    addNamedLocation(relay, "loc-b", "Office", "office", "0b", [
      { ...networkTool("list_clients", "read"), annotations: { readOnlyHint: false } },
    ]);

    const fanned = await relay.handleToolCall("unifi_execute", { tool: "list_clients", arguments: { console: "*" } }, readOnly);
    const one = await relay.handleToolCall("unifi_execute", { tool: "list_clients", arguments: { console: "home" } }, readOnly);

    expect(fanned).toEqual({ success: false, error: expect.stringContaining("read-only") });
    expect(one).toMatchObject({ success: true, data: { locationId: "loc-a" } });
    expect(relay.fanOutToolCall).not.toHaveBeenCalled();
  });

  it("routes a location-scoped token as a single console and fans out only within the scope", async () => {
    const relay = createScopedRelay();
    addNamedLocation(relay, "loc-a", "Home", "home", "0a");
    addNamedLocation(relay, "loc-b", "Office", "office", "0b");
    addNamedLocation(relay, "loc-c", "Lab", "lab", "0c");

    const single: AgentScope = { level: "disrupt", locations: ["loc-b"] };
    const write = await relay.handleToolCall("restart_device", {}, single);
    expect(write).toMatchObject({ success: true, data: { locationId: "loc-b" } });

    const pair: AgentScope = { level: "disrupt", locations: ["loc-a", "loc-c"] };
    await relay.handleToolCall("list_clients", { console: "*" }, pair);
    expect(fannedOutTo(relay)).toEqual(["loc-a", "loc-c"]);
    const outside = await relay.handleToolCall("list_clients", { console: ["home", "office"] }, pair);
    expect(outside).toMatchObject({ success: false, refused: "unknown_console" });
  });

  it("refuses a write targeted at a location outside the scope", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", sampleTools());
    addLocation(relay, "loc-b", "Office", sampleTools());
    addLocation(relay, "loc-c", "Lab", sampleTools());

    const result = await relay.handleToolCall(
      "unifi_execute",
      { tool: "restart_device", __location: "loc-c" },
      { level: "disrupt", locations: ["loc-a", "loc-b"] },
    );

    expect(result).toEqual({ success: false, error: expect.stringContaining("not available to this connection") });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  describe("a one-location scope on a two-location deployment", () => {
    const scope: AgentScope = { level: "disrupt", locations: ["loc-a"] };

    function twoLocationRelay(): any {
      const relay = createScopedRelay();
      addLocation(relay, "loc-a", "Home", sampleTools());
      addLocation(relay, "loc-b", "Office", sampleTools());
      return relay;
    }

    it.each([
      ["an out-of-scope location", "loc-b"],
      ["an unknown location", "loc-z"],
    ])("refuses a write, a read and a batched call naming %s", async (_label, location) => {
      const relay = twoLocationRelay();
      const denied = { success: false, error: `Location not available to this connection: ${location}` };

      const write = await relay.handleToolCall("unifi_execute", { tool: "restart_device", __location: location }, scope);
      const read = await relay.handleToolCall("unifi_execute", { tool: "list_clients", __location: location }, scope);
      const direct = await relay.handleToolCall("restart_device", { __location: location }, scope);
      const batch = await relay.handleToolCall(
        "unifi_batch",
        { calls: [{ tool: "restart_device", __location: location }] },
        scope,
      );

      expect(write).toEqual(denied);
      expect(read).toEqual(denied);
      expect(direct).toEqual(denied);
      expect(batch.data.results[0].result).toEqual(denied);
      expect(relay.sendToolCall).not.toHaveBeenCalled();
      expect(relay.fanOutToolCall).not.toHaveBeenCalled();
    });

    it("routes a write with the in-scope __location stripped, and one without __location", async () => {
      const relay = twoLocationRelay();

      const named = await relay.handleToolCall(
        "unifi_execute",
        { tool: "restart_device", arguments: { mac: "aa" }, __location: "loc-a" },
        scope,
      );
      const omitted = await relay.handleToolCall("unifi_execute", { tool: "restart_device", arguments: { mac: "aa" } }, scope);

      expect(named).toMatchObject({ success: true, data: { locationId: "loc-a", toolName: "restart_device" } });
      expect(omitted).toMatchObject({ success: true, data: { locationId: "loc-a", toolName: "restart_device" } });
      expect(relay.sendToolCall.mock.calls).toEqual([
        ["loc-a", "restart_device", { mac: "aa" }],
        ["loc-a", "restart_device", { mac: "aa" }],
      ]);
    });
  });

  it("reports a tool registered only outside the scope as not found", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", sampleTools());
    addLocation(relay, "loc-b", "Office", [{ name: "office_only", description: "", annotations: { readOnlyHint: true } }]);

    const result = await relay.handleToolCall("office_only", {}, { level: "disrupt", locations: ["loc-a"] });

    expect(result).toEqual({ success: false, error: "Tool not found: office_only" });
  });

  it("limits the tool index, eager tool list and location count to what the token can call", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", sampleTools());
    addLocation(relay, "loc-b", "Office", [{ name: "office_only", description: "", annotations: { readOnlyHint: true } }]);
    const scope: AgentScope = { level: "look", locations: ["loc-a"] };

    const metaNames = (await relay.getToolList("lazy", scope)).map((tool: ToolInfo) => tool.name);
    const eager = (await relay.getToolList("eager", scope)).map((tool: ToolInfo) => tool.name);
    expect(eager.filter((name: string) => !metaNames.includes(name)).sort()).toEqual(["list_clients", "list_devices"]);
    expect(await relay.isMultiLocation(scope)).toBe(false);
    expect(await relay.isMultiLocation(FULL_AGENT_SCOPE)).toBe(true);

    const index = JSON.stringify(await relay.handleToolCall("unifi_tool_index", {}, scope));
    expect(index).toContain("list_clients");
    expect(index).not.toContain("restart_device");
    expect(index).not.toContain("office_only");
  });

  it("holds the static token to the same console targeting", async () => {
    const relay = createScopedRelay();
    addNamedLocation(relay, "loc-a", "Home", "home", "0a");
    addNamedLocation(relay, "loc-b", "Office", "office", "0b");

    const missing = await relay.handleToolCall("restart_device", {}, FULL_AGENT_SCOPE);
    const targeted = await relay.handleToolCall("restart_device", { console: "office" }, FULL_AGENT_SCOPE);

    expect(missing).toMatchObject({ success: false, refused: "target_required", mutation_applied: false });
    expect(targeted).toMatchObject({ success: true, data: { locationId: "loc-b" } });
  });
});

// ---------------------------------------------------------------------------
// Catalog names the worker answers itself
// ---------------------------------------------------------------------------

describe("location tools named like the worker's meta-tools", () => {
  function storeTools(relay: any, locationId: string, locationName: string, names: string[]): void {
    relay.ctx.storage.sql.exec(
      `INSERT INTO locations (location_id, location_name, relay_token_hash, created_at, last_seen) VALUES (?, ?, ?, 0, 0)`,
      locationId,
      locationName,
      `hash-${locationId}`,
    );
    for (const name of names) {
      relay.ctx.storage.sql.exec(
        `INSERT INTO location_tools (location_id, tool_name, description, annotations) VALUES (?, ?, ?, ?)`,
        locationId,
        name,
        `${name} at ${locationName}`,
        JSON.stringify({ readOnlyHint: name.includes("list") || name.endsWith("_status") }),
      );
    }
  }

  function relayWithServerMetaTools(): any {
    const relay = createScopedRelay();
    storeTools(relay, "loc-a", "Home", [
      "unifi_tool_index",
      "unifi_execute",
      "unifi_batch",
      "unifi_batch_status",
      "unifi_batch_cancel",
      "unifi_location_timeline",
      "unifi_list_clients",
      "protect_batch",
      "protect_batch_status",
      "protect_list_cameras",
    ]);
    relay.rebuildInMemoryState();
    return relay;
  }

  const kept = ["protect_list_cameras", "unifi_list_clients"];

  it("leaves them out of the tool index", async () => {
    const relay = relayWithServerMetaTools();

    const index = await relay.handleToolCall("unifi_tool_index", {}, FULL_AGENT_SCOPE);

    expect(index.data.tools.map((tool: ToolInfo) => tool.name).sort()).toEqual(kept);
  });

  it("lists each worker meta-tool once, with the worker's schema, in eager mode", async () => {
    for (const relay of [relayWithServerMetaTools(), createScopedRelay()]) {
      const workerMetaTools: ToolInfo[] = await relay.getToolList("lazy", FULL_AGENT_SCOPE);
      const eager: ToolInfo[] = await relay.getToolList("eager", FULL_AGENT_SCOPE);

      expect(workerMetaTools.map((tool) => tool.name).sort()).toEqual([
        "unifi_change",
        "unifi_disrupt",
        "unifi_location_timeline",
        "unifi_read",
        "unifi_tool_index",
      ]);
      for (const meta of workerMetaTools) {
        expect(eager.filter((tool) => tool.name === meta.name)).toEqual([meta]);
      }
      const locationTools = eager.filter((tool) => !workerMetaTools.includes(tool)).map((tool) => tool.name);
      expect(locationTools.sort()).toEqual(relay.locationTools.size ? kept : []);
    }
  });

  it("does not route them through the worker's execute, batch or by name", async () => {
    const relay = relayWithServerMetaTools();

    for (const name of ["unifi_execute", "unifi_batch", "unifi_tool_index", "unifi_batch_status", "unifi_batch_cancel"]) {
      const wrapped = await relay.handleToolCall("unifi_execute", { tool: name, arguments: {} }, FULL_AGENT_SCOPE);
      expect(wrapped).toEqual({ success: false, error: `Tool not found: ${name}` });
    }
    const batched = await relay.handleToolCall("unifi_batch", { calls: [{ tool: "unifi_batch" }] }, FULL_AGENT_SCOPE);
    const direct = await relay.handleToolCall("unifi_batch_status", { jobId: "job-1" }, FULL_AGENT_SCOPE);

    expect(batched.data.results[0].result).toEqual({ success: false, error: "Tool not found: unifi_batch" });
    expect(direct).toEqual({ success: false, error: "Tool not found: unifi_batch_status" });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("keeps routing another server's meta-tools for clients that call them by name", async () => {
    const relay = relayWithServerMetaTools();

    const result = await relay.handleToolCall("protect_batch", { operations: [] }, FULL_AGENT_SCOPE);

    expect(result).toMatchObject({ success: true, data: { locationId: "loc-a", toolName: "protect_batch" } });
  });
});

// ---------------------------------------------------------------------------
// __location validation
// ---------------------------------------------------------------------------

describe("an explicit __location", () => {
  const home = { id: "loc-a", name: "Home" };
  const office = { id: "loc-b", name: "Office" };

  function choicesError(toolName: string, location: unknown, choices: Array<{ id: string; name: string }>) {
    return {
      success: false,
      error:
        `__location must be the id of a location with ${toolName}; got ${JSON.stringify(location)}. ` +
        `Available locations: ${JSON.stringify(choices)}`,
    };
  }

  describe("with one location", () => {
    function oneLocationRelay(): any {
      const relay = createScopedRelay();
      addLocation(relay, "loc-a", "Home", sampleTools());
      return relay;
    }

    it.each([
      ["an unknown location", "Nowhere"],
      ["the location's name instead of its id", "Home"],
    ])("rejects %s on every call path, listing the location", async (_label, location) => {
      const relay = oneLocationRelay();

      const write = await relay.handleToolCall("unifi_execute", { tool: "restart_device", __location: location }, FULL_AGENT_SCOPE);
      const read = await relay.handleToolCall("unifi_execute", { tool: "list_clients", __location: location }, FULL_AGENT_SCOPE);
      const direct = await relay.handleToolCall("restart_device", { __location: location }, FULL_AGENT_SCOPE);
      const batch = await relay.handleToolCall(
        "unifi_batch",
        { calls: [{ tool: "list_devices", __location: location }] },
        FULL_AGENT_SCOPE,
      );

      expect(write).toEqual(choicesError("restart_device", location, [home]));
      expect(read).toEqual(choicesError("list_clients", location, [home]));
      expect(direct).toEqual(choicesError("restart_device", location, [home]));
      expect(batch.data.results[0].result).toEqual(choicesError("list_devices", location, [home]));
      expect(relay.sendToolCall).not.toHaveBeenCalled();
    });

    it.each([
      ["an empty string", ""],
      ["a number", 7],
    ])("treats a supplied __location of %s as an invalid target, not as no target", async (_label, location) => {
      const relay = oneLocationRelay();

      const direct = await relay.handleToolCall("restart_device", { __location: location }, FULL_AGENT_SCOPE);
      const execute = await relay.handleToolCall(
        "unifi_execute",
        { tool: "restart_device", __location: location },
        FULL_AGENT_SCOPE,
      );
      const batch = await relay.handleToolCall(
        "unifi_batch",
        { calls: [{ tool: "restart_device", __location: location }] },
        FULL_AGENT_SCOPE,
      );

      const refused = choicesError("restart_device", location, [home]);
      expect(direct).toEqual(refused);
      expect(execute).toEqual(refused);
      expect(batch.data.results[0].result).toEqual(refused);
      expect(relay.sendToolCall).not.toHaveBeenCalled();
    });

    it("treats __location: null as absent on direct, execute and batch calls", async () => {
      const relay = oneLocationRelay();

      const direct = await relay.handleToolCall("restart_device", { mac: "aa", __location: null }, FULL_AGENT_SCOPE);
      const execute = await relay.handleToolCall(
        "unifi_execute",
        { tool: "restart_device", arguments: { mac: "aa" }, __location: null },
        FULL_AGENT_SCOPE,
      );
      const batch = await relay.handleToolCall(
        "unifi_batch",
        { calls: [{ tool: "restart_device", arguments: { mac: "aa" }, __location: null }] },
        FULL_AGENT_SCOPE,
      );

      const routed = {
        success: true,
        data: { locationId: "loc-a", toolName: "restart_device" },
        target: { console: "Home", location_id: "loc-a", location_name: "Home" },
      };
      expect(direct).toEqual(routed);
      expect(execute).toEqual(routed);
      expect(batch.data.results[0].result).toEqual(routed);
      expect(relay.sendToolCall.mock.calls).toEqual([
        ["loc-a", "restart_device", { mac: "aa" }],
        ["loc-a", "restart_device", { mac: "aa" }],
        ["loc-a", "restart_device", { mac: "aa" }],
      ]);
    });

    it("still refuses an empty __location as outside a location-scoped token first", async () => {
      const relay = oneLocationRelay();

      const result = await relay.handleToolCall(
        "unifi_execute",
        { tool: "restart_device", __location: "" },
        { level: "disrupt", locations: ["loc-a"] },
      );

      expect(result).toEqual({ success: false, error: "Location not available to this connection: " });
      expect(relay.sendToolCall).not.toHaveBeenCalled();
    });

    it("routes the location's id with __location stripped, and a call without __location", async () => {
      const relay = oneLocationRelay();

      const named = await relay.handleToolCall(
        "unifi_execute",
        { tool: "restart_device", arguments: { mac: "aa" }, __location: "loc-a" },
        FULL_AGENT_SCOPE,
      );
      const omitted = await relay.handleToolCall("list_clients", {}, FULL_AGENT_SCOPE);

      expect(named).toMatchObject({ success: true, data: { locationId: "loc-a", toolName: "restart_device" } });
      expect(omitted).toMatchObject({ success: true, data: { locationId: "loc-a", toolName: "list_clients" } });
      expect(relay.sendToolCall.mock.calls).toEqual([
        ["loc-a", "restart_device", { mac: "aa" }],
        ["loc-a", "list_clients", {}],
      ]);
    });
  });

  describe("with several consoles", () => {
    function twoLocationRelay(): any {
      const relay = createScopedRelay();
      addNamedLocation(relay, "loc-a", "Home", "home", "0a");
      addNamedLocation(relay, "loc-b", "Office", "office", "0b");
      addLocation(relay, "loc-c", "Lab", [{ name: "lab_only", description: "", annotations: { readOnlyHint: true } }]);
      return relay;
    }

    it.each([
      ["a known location", "loc-a"],
      ["an unknown location", "Nowhere"],
      ["a location without the tool", "loc-c"],
      ["an empty string", ""],
    ])("refuses __location naming %s and asks for the console instead", async (_label, location) => {
      const relay = twoLocationRelay();

      const write = await relay.handleToolCall("restart_device", { __location: location }, FULL_AGENT_SCOPE);
      const read = await relay.handleToolCall("unifi_execute", { tool: "list_clients", __location: location }, FULL_AGENT_SCOPE);

      expect(write).toEqual({
        success: false,
        error: "Failed to run restart_device: __location is no longer accepted; name the console instead (console: one of home, office)",
        refused: "invalid_target",
        mutation_applied: false,
      });
      expect(read).toMatchObject({ success: false, refused: "invalid_target" });
      expect(relay.sendToolCall).not.toHaveBeenCalled();
      expect(relay.fanOutToolCall).not.toHaveBeenCalled();
    });

    it("treats __location: null like an absent one, which then needs a console", async () => {
      const relay = twoLocationRelay();

      const write = await relay.handleToolCall("restart_device", { __location: null }, FULL_AGENT_SCOPE);
      const read = await relay.handleToolCall("list_clients", { __location: null }, FULL_AGENT_SCOPE);

      expect(write).toMatchObject({ success: false, refused: "target_required" });
      expect(read).toMatchObject({ success: false, refused: "target_required" });
      expect(relay.fanOutToolCall).not.toHaveBeenCalled();
    });
  });
});

// ---------------------------------------------------------------------------
// Console targeting
//
// With more than one console in a token's view, every call names its console:
// reads may fan out explicitly, writes run on exactly one console, and a
// console without a recorded identity is a configuration problem.
// ---------------------------------------------------------------------------

function relayRegisterConsolesFixture(): Record<string, any> {
  const fixturePath = fileURLToPath(
    String(new URL("../../../../tests/fixtures/relay_register_with_consoles.json", import.meta.url)),
  );
  return JSON.parse(readFileSync(fixturePath, "utf8")) as Record<string, any>;
}

/** Register a relay message for a new location through the real handler, as a relay would */
async function registerLocation(relay: any, locationId: string, message: Record<string, any>): Promise<FakeSocket> {
  relay.ctx.storage.sql.exec(
    `INSERT INTO locations (location_id, location_name, relay_token_hash, created_at, last_seen) VALUES (?, ?, ?, 0, 0)`,
    locationId,
    message.location_name,
    await hashToken(message.token),
  );
  const ws = new FakeSocket(locationId, {});
  await relay.handleRegister(ws, message);
  expect(ws.sent).toEqual([expect.objectContaining({ type: "registered", location_id: locationId })]);
  return ws;
}

/** Answer every tool_call a socket was sent, so the real sendToolCall resolves */
function answerCalls(relay: any, ws: FakeSocket, result: (call: any) => unknown): void {
  for (const call of ws.sent.filter((message: any) => message.type === "tool_call") as any[]) {
    relay.handleToolResult(ws, { type: "tool_result", call_id: call.call_id, result: result(call) });
  }
}

describe("console targeting", () => {
  function twoConsoles(): any {
    const relay = createScopedRelay();
    addNamedLocation(relay, "loc-a", "Home", "home", "0a");
    addNamedLocation(relay, "loc-b", "Office", "office", "0b");
    return relay;
  }

  it("refuses a read or a write that names no console, sending nothing", async () => {
    const relay = twoConsoles();

    const read = await relay.handleToolCall("list_clients", {}, FULL_AGENT_SCOPE);
    const write = await relay.handleToolCall(
      "unifi_execute",
      { tool: "restart_device", arguments: { mac: "aa" } },
      FULL_AGENT_SCOPE,
    );

    expect(read).toEqual({
      success: false,
      error: expect.stringContaining("Failed to run list_clients:"),
      refused: "target_required",
    });
    expect(write).toMatchObject({ success: false, refused: "target_required", mutation_applied: false });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
    expect(relay.fanOutToolCall).not.toHaveBeenCalled();
  });

  it("fans a read out only when asked, to every console or the ones listed", async () => {
    const relay = twoConsoles();

    await relay.handleToolCall("list_clients", { console: "*" }, FULL_AGENT_SCOPE);
    await relay.handleToolCall(
      "unifi_execute",
      { tool: "list_clients", arguments: { console: ["office"] } },
      FULL_AGENT_SCOPE,
    );
    const one = await relay.handleToolCall("list_clients", { console: "office" }, FULL_AGENT_SCOPE);

    expect(fannedOutTo(relay, 0)).toEqual(["loc-a", "loc-b"]);
    expect(fannedOutTo(relay, 1)).toEqual(["loc-b"]);
    expect(one).toEqual({
      success: true,
      data: { locationId: "loc-b", toolName: "list_clients" },
      target: { console: "office", location_id: "loc-b", location_name: "Office" },
    });
  });

  it("runs a write on exactly the one console it names", async () => {
    const relay = twoConsoles();

    const all = await relay.handleToolCall("restart_device", { console: "*" }, FULL_AGENT_SCOPE);
    const list = await relay.handleToolCall("restart_device", { console: ["home"] }, FULL_AGENT_SCOPE);
    const unknown = await relay.handleToolCall("restart_device", { console: "lake" }, FULL_AGENT_SCOPE);
    relay.sendToolCall = previewingServer();
    const preview = await relay.handleToolCall("restart_device", { console: "home", mac: "aa" }, FULL_AGENT_SCOPE);
    const one = await relay.handleToolCall(
      "restart_device",
      { console: "home", mac: "aa", confirm: true, preview_token: preview.preview_token },
      FULL_AGENT_SCOPE,
    );

    expect(all).toMatchObject({ success: false, refused: "fan_out_write", mutation_applied: false });
    expect(list).toMatchObject({ success: false, refused: "fan_out_write" });
    expect(unknown).toMatchObject({ success: false, refused: "unknown_console" });
    expect(preview).toMatchObject({ success: true, requires_confirmation: true, target: { console: "home" } });
    expect(one).toMatchObject({ success: true, data: { applied: true }, target: { console: "home", location_id: "loc-a" } });
    // A single-console server takes no console argument; the preview is sent
    // with confirm=false, and the confirmed change without the worker's token.
    expect(relay.sendToolCall.mock.calls).toEqual([
      ["loc-a", "restart_device", { mac: "aa", confirm: false }, expect.any(Number), NETWORK],
      ["loc-a", "restart_device", { mac: "aa", confirm: true }, expect.any(Number), NETWORK],
    ]);
  });

  it("lists each tool taking a required console, only once more than one console is in view", async () => {
    const relay = twoConsoles();
    const single = createScopedRelay();
    addNamedLocation(single, "loc-a", "Home", "home", "0a");

    const eager: ToolInfo[] = await relay.getToolList("eager", FULL_AGENT_SCOPE);
    const index = await relay.handleToolCall("unifi_tool_index", { include_schemas: true }, FULL_AGENT_SCOPE);
    const schemaOf = (tools: any[], name: string) => tools.find((tool) => tool.name === name).inputSchema;

    expect(schemaOf(eager, "restart_device")).toEqual({
      type: "object",
      properties: {
        mac: { type: "string" },
        confirm: { type: "boolean" },
        console: { type: "string", enum: ["home", "office"], description: expect.any(String) },
        // The server's schema has none, but the confirm needs the worker's token.
        preview_token: { type: "string", description: expect.stringContaining("preview") },
      },
      required: ["console"],
    });
    expect(schemaOf(eager, "list_clients").properties).not.toHaveProperty("preview_token");
    expect(schemaOf(eager, "list_clients").properties.console.anyOf).toEqual([
      { type: "string", enum: ["home", "office", "*"] },
      { type: "array", items: { type: "string", enum: ["home", "office"] }, minItems: 1, uniqueItems: true },
    ]);
    expect(schemaOf(index.data.tools, "restart_device")).toEqual(schemaOf(eager, "restart_device"));
    const singleEager: ToolInfo[] = await single.getToolList("eager", FULL_AGENT_SCOPE);
    expect(singleEager.find((tool) => tool.name === "restart_device")!.inputSchema!.properties).not.toHaveProperty("console");
  });

  it("refuses a tool that declares no action once more than one console is in view", async () => {
    const relay = createScopedRelay();
    addNamedLocation(relay, "loc-a", "Home", "home", "0a", [...networkTools(), networkTool("mystery", null)]);
    addNamedLocation(relay, "loc-b", "Office", "office", "0b");

    const result = await relay.handleToolCall("mystery", { console: "home" }, FULL_AGENT_SCOPE);

    expect(result).toMatchObject({ success: false, refused: "unclassified_tool" });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("treats a tool any location declares a write as a write everywhere", async () => {
    const relay = createScopedRelay();
    addNamedLocation(relay, "loc-a", "Home", "home", "0a");
    addNamedLocation(relay, "loc-b", "Office", "office", "0b", [networkTool("list_clients", "update")]);

    const result = await relay.handleToolCall("list_clients", { console: "*" }, FULL_AGENT_SCOPE);

    expect(result).toMatchObject({ success: false, refused: "fan_out_write" });
    expect(relay.fanOutToolCall).not.toHaveBeenCalled();
  });

  it("refuses a write for a read-only token even when it names one console", async () => {
    const relay = twoConsoles();

    const result = await relay.handleToolCall("restart_device", { console: "home" }, { level: "look", locations: null });

    expect(result).toEqual({ success: false, error: expect.stringContaining("read-only") });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  describe("an unnamed console beside others", () => {
    function withUnnamed(): any {
      const relay = createScopedRelay();
      addNamedLocation(relay, "loc-a", "Home", "home", "0a");
      addLocation(relay, "loc-b", "Office", networkTools(), [{ server: NETWORK, consoles: null }]);
      return relay;
    }

    it("is refused with the one-command setup fix, and never guessed", async () => {
      const relay = withUnnamed();

      const named = await relay.handleToolCall("restart_device", { console: "home" }, FULL_AGENT_SCOPE);
      const unnamed = await relay.handleToolCall("restart_device", { console: "Office" }, FULL_AGENT_SCOPE);

      for (const result of [named, unnamed]) {
        expect(result).toMatchObject({ success: false, refused: "console_configuration", mutation_applied: false });
        expect(result.error).toContain("location 'Office'");
        expect(result.error).toContain("set-env.sh --target <target> UNIFI_NETWORK_CONSOLE_NAME=<name>");
      }
      expect(relay.sendToolCall).not.toHaveBeenCalled();
    });

    it("is reported for the location in the location list and the tool index", async () => {
      const relay = withUnnamed();

      const listed: any = await (await relay.fetch(adminRequest("GET", "/api/locations"))).json();
      const index = await relay.handleToolCall("unifi_tool_index", {}, FULL_AGENT_SCOPE);

      expect(listed.console_mode).toBe("multi");
      const office = listed.locations.find((location: any) => location.location_id === "loc-b");
      const home = listed.locations.find((location: any) => location.location_id === "loc-a");
      expect(office.configuration_problems).toEqual([expect.stringContaining("UNIFI_NETWORK_CONSOLE_NAME=<name>")]);
      expect(office.consoles).toEqual([
        { console: "Office", location_id: "loc-b", location_name: "Office", server: NETWORK, identity_recorded: false },
      ]);
      expect(home.configuration_problems).toEqual([]);
      expect(index.data.console_mode).toBe("multi");
      expect(index.data.configuration_problems).toEqual(office.configuration_problems);
      expect(index.data.console_rule).toContain("exactly one console");
    });

    it("works as before while it is the only console a token sees", async () => {
      const relay = withUnnamed();

      const result = await relay.handleToolCall("restart_device", { mac: "aa" }, { level: "disrupt", locations: ["loc-b"] });

      expect(result).toMatchObject({ success: true, target: { console: "Office", location_id: "loc-b" } });
    });
  });

  it("reports one console name used at two locations as a configuration error naming both", async () => {
    const relay = createScopedRelay();
    addNamedLocation(relay, "loc-a", "Home", "home", "0a");
    addNamedLocation(relay, "loc-b", "Office", "home", "0b");
    addNamedLocation(relay, "loc-c", "Lab", "lab", "0c");

    const result = await relay.handleToolCall("list_clients", { console: "lab" }, FULL_AGENT_SCOPE);

    expect(result).toMatchObject({ success: false, refused: "console_configuration" });
    expect(result.error).toContain("console name 'home' is used by more than one console");
    expect(result.error).toContain("location 'Home'");
    expect(result.error).toContain("location 'Office'");
    expect(relay.fanOutToolCall).not.toHaveBeenCalled();
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("refuses an implicit timeline across consoles", async () => {
    const relay = createScopedRelay();
    const tools = [...networkTools(), networkTool("unifi_get_incident_evidence", "read")];
    addNamedLocation(relay, "loc-a", "Home", "home", "0a", tools);
    addNamedLocation(relay, "loc-b", "Office", "office", "0b", tools);

    const result = await relay.handleToolCall(
      "unifi_location_timeline",
      { start: "2026-01-01T00:00:00Z", end: "2026-01-01T01:00:00Z" },
      FULL_AGENT_SCOPE,
    );

    expect(result).toMatchObject({ success: false, refused: "target_required" });
    expect(result.error).toContain("console");
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  describe("a relay serving a multi-console server", () => {
    async function registered(): Promise<{ relay: any; ws: FakeSocket }> {
      const relay = createScopedRelay();
      relay.sendToolCall = (RelayObject.prototype as any).sendToolCall;
      relay.fanOutToolCall = (RelayObject.prototype as any).fanOutToolCall;
      const ws = await registerLocation(relay, "loc-l", relayRegisterConsolesFixture());
      relay.locationWebSockets.set("loc-l", ws);
      return { relay, ws };
    }

    function toolCalls(ws: FakeSocket): any[] {
      return ws.sent.filter((message: any) => message.type === "tool_call");
    }

    it("registers each published console under its own name", async () => {
      const { relay } = await registered();

      const index = await relay.handleToolCall("unifi_tool_index", {}, FULL_AGENT_SCOPE);

      expect(index.data.console_mode).toBe("multi");
      expect(index.data.consoles.map((c: any) => [c.console, c.server, c.identity_recorded])).toEqual([
        ["lake", NETWORK, true],
        ["barn", NETWORK, true],
        ["lake", "unifi-protect-mcp", true],
      ]);
      expect(index.data.configuration_problems).toBeUndefined();
    });

    it("forwards console and confirm, and the server's own token only after a preview, pinned to the server", async () => {
      const { relay, ws } = await registered();

      const previewing = relay.handleToolCall("unifi_update_wlan", { console: "barn", wlan_id: "w1" }, FULL_AGENT_SCOPE);
      await vi.waitFor(() => expect(toolCalls(ws)).toHaveLength(1));
      answerCalls(relay, ws, () => ({
        success: true,
        requires_confirmation: true,
        preview_token: "server-issued",
        preview_token_expires_in: 120,
      }));
      const previewed = await previewing;
      ws.sent.length = 0;

      const pending = relay.handleToolCall(
        "unifi_update_wlan",
        { console: "barn", wlan_id: "w1", confirm: true, preview_token: previewed.preview_token },
        FULL_AGENT_SCOPE,
      );
      await vi.waitFor(() => expect(toolCalls(ws)).toHaveLength(1));
      answerCalls(relay, ws, () => ({ success: true, data: { applied: true }, target: { console: "barn", site: "default" } }));
      const result = await pending;

      // The caller only ever sees the worker's token; the server's own is held back.
      expect(previewed.preview_token).toMatch(/^wpt_/);
      expect(JSON.stringify(previewed)).not.toContain("server-issued");
      expect(previewed.preview_token_expires_in).toBe(300);
      expect(toolCalls(ws)[0]).toMatchObject({
        tool_name: "unifi_update_wlan",
        server: NETWORK,
        arguments: { console: "barn", wlan_id: "w1", confirm: true, preview_token: "server-issued" },
      });
      expect(result).toEqual({
        success: true,
        data: { applied: true },
        target: { console: "barn", site: "default", location_id: "loc-l", location_name: "lake-house" },
      });
    });

    it("fans a read out as one call per console, each naming its console", async () => {
      const { relay, ws } = await registered();

      const pending = relay.handleToolCall("unifi_list_clients", { console: "*" }, FULL_AGENT_SCOPE);
      await vi.waitFor(() => expect(toolCalls(ws)).toHaveLength(2));
      answerCalls(relay, ws, (call) => ({ success: true, data: [`${call.arguments.console}-client`] }));
      const result = await pending;

      expect(toolCalls(ws).map((call) => [call.arguments.console, call.server])).toEqual([
        ["lake", NETWORK],
        ["barn", NETWORK],
      ]);
      expect(result.results).toEqual([
        { location_id: "loc-l", location_name: "lake-house", console: "lake", success: true, data: { success: true, data: ["lake-client"] } },
        { location_id: "loc-l", location_name: "lake-house", console: "barn", success: true, data: { success: true, data: ["barn-client"] } },
      ]);
      expect(result).toMatchObject({ consoles_total: 2, consoles_succeeded: 2 });
    });

    it("strips console for a single-console server at the same location", async () => {
      const { relay, ws } = await registered();

      const pending = relay.handleToolCall("protect_list_cameras", { console: "lake" }, FULL_AGENT_SCOPE);
      await vi.waitFor(() => expect(toolCalls(ws)).toHaveLength(1));
      answerCalls(relay, ws, () => ({ success: true, data: [] }));
      const result = await pending;

      expect(toolCalls(ws)[0]).toMatchObject({ tool_name: "protect_list_cameras", server: "unifi-protect-mcp", arguments: {} });
      expect(result).toMatchObject({ success: true, target: { console: "lake", location_id: "loc-l" } });
    });

    it("keeps a relay without console targeting routed as one unnamed console per location", async () => {
      const relay = createScopedRelay();
      const legacy = relayRegisterConsolesFixture();
      legacy.capabilities = ["fan_out_v1"];
      await registerLocation(relay, "loc-l", legacy);

      expect(relay.serversOf("loc-l")).toBeNull();
      const listed: any = await (await relay.fetch(adminRequest("GET", "/api/locations"))).json();
      expect(listed.console_mode).toBe("single");
      expect(listed.admin_api).toBe(ADMIN_API);
      expect(listed.locations[0].consoles.map((c: any) => c.console)).toEqual(["lake-house", "lake-house"]);
    });

    it("reports a second server serving the same tool names instead of routing to it", async () => {
      const relay = createScopedRelay();
      const twice = relayRegisterConsolesFixture();
      const second = `${NETWORK}#2`;
      twice.tools.push({ ...twice.tools[0], server_origin: second });
      twice.servers.push({ server: second, consoles: [{ console: "dock", identity: "mac:02:00:00:00:00:0d" }] });
      await registerLocation(relay, "loc-l", twice);

      const listed: any = await (await relay.fetch(adminRequest("GET", "/api/locations"))).json();
      const dock = await relay.handleToolCall("unifi_list_clients", { console: "dock" }, FULL_AGENT_SCOPE);

      expect(listed.locations[0].configuration_problems).toEqual([
        expect.stringContaining(`the server ${second} at location 'lake-house' cannot be used: it serves unifi_list_clients`),
      ]);
      expect(dock).toMatchObject({ success: false, refused: "unknown_console" });
      expect(relay.sendToolCall).not.toHaveBeenCalled();
    });

    it("refuses a server whose relay reported its consoles unusable", async () => {
      const relay = createScopedRelay();
      const broken = relayRegisterConsolesFixture();
      broken.servers[0] = {
        server: NETWORK,
        consoles: null,
        error: "its tools take console but it publishes none; upgrade the server",
      };
      await registerLocation(relay, "loc-l", broken);

      const result = await relay.handleToolCall("unifi_list_clients", { console: "lake" }, FULL_AGENT_SCOPE);

      expect(result).toMatchObject({ success: false, refused: "console_configuration" });
      expect(result.error).toContain("upgrade the server");
      expect(relay.sendToolCall).not.toHaveBeenCalled();
    });
  });
});

// ---------------------------------------------------------------------------
// Review follow-ups: products at one location, previews in multi mode,
// legacy relays and servers, and name conflicts across a token's view
// ---------------------------------------------------------------------------

const HOME_IDENTITY = "mac:02:00:00:00:00:0a";

function protectTool(name: string, action: string = "read"): ToolInfo {
  return networkTool(name, action, null, PROTECT);
}

describe("several products at one location", () => {
  it("asks an unnamed product to name its console, suggesting the name already used there", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", [...networkTools(), protectTool("protect_list_cameras")], [
      { server: NETWORK, consoles: [{ console: "home", identity: HOME_IDENTITY, default_site: "default" }] },
      { server: PROTECT, consoles: null },
    ]);

    const cameras = await relay.handleToolCall("protect_list_cameras", { console: "Home" }, FULL_AGENT_SCOPE);

    expect(cameras).toMatchObject({ success: false, refused: "console_configuration" });
    expect(cameras.error).toContain("set-env.sh --target <target> UNIFI_PROTECT_CONSOLE_NAME=<name>");
    expect(cameras.error).toContain("set-env.sh --target <target> UNIFI_PROTECT_CONSOLE_NAME=home");
    expect(cameras.error).toContain("join them into one console");
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("keeps a product named after its location apart from a published console of the same name", async () => {
    // The location is called home, Network publishes home, Protect publishes
    // nothing: Protect has no identity, so these are two consoles, not one.
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "home", [...networkTools(), protectTool("protect_list_cameras")], [
      { server: NETWORK, consoles: [{ console: "home", identity: HOME_IDENTITY, default_site: "default" }] },
      { server: PROTECT, consoles: null },
    ]);

    const listed: any = await (await relay.fetch(adminRequest("GET", "/api/locations"))).json();
    const cameras = await relay.handleToolCall("protect_list_cameras", { console: "home" }, FULL_AGENT_SCOPE);
    const unnamed = await relay.handleToolCall("restart_device", { mac: "aa", confirm: true }, FULL_AGENT_SCOPE);
    const unpreviewed = await relay.handleToolCall(
      "restart_device",
      { mac: "aa", console: "home", confirm: true },
      FULL_AGENT_SCOPE,
    );

    expect(listed.console_mode).toBe("multi");
    expect(cameras).toMatchObject({ success: false, refused: "console_configuration" });
    expect(cameras.error).toContain("UNIFI_PROTECT_CONSOLE_NAME=home");
    expect(unnamed).toMatchObject({ success: false, refused: "target_required", mutation_applied: false });
    expect(unpreviewed).toMatchObject({ success: false, refused: "preview_required", mutation_applied: false });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("is one console once both products name it alike with the same identity", async () => {
    const relay = createScopedRelay();
    const home = { console: "home", identity: HOME_IDENTITY, default_site: "default" };
    addLocation(relay, "loc-a", "Home", [...networkTools(), protectTool("protect_list_cameras")], [
      { server: NETWORK, consoles: [home] },
      { server: PROTECT, consoles: [{ ...home, default_site: null }] },
    ]);

    const listed: any = await (await relay.fetch(adminRequest("GET", "/api/locations"))).json();
    const cameras = await relay.handleToolCall("protect_list_cameras", {}, FULL_AGENT_SCOPE);
    const restart = await relay.handleToolCall("restart_device", { mac: "aa" }, FULL_AGENT_SCOPE);

    expect(listed.console_mode).toBe("single");
    expect(listed.locations[0].configuration_problems).toEqual([]);
    expect(cameras).toMatchObject({ success: true, target: { console: "home" } });
    expect(restart).toMatchObject({ success: true, target: { console: "home" } });
    expect(relay.sendToolCall.mock.calls).toEqual([
      ["loc-a", "protect_list_cameras", {}, expect.any(Number), PROTECT],
      ["loc-a", "restart_device", { mac: "aa" }, expect.any(Number), NETWORK],
    ]);
  });

  it("pins each timeline source to the server serving it", async () => {
    const relay = createScopedRelay();
    const home = { console: "home", identity: HOME_IDENTITY, default_site: null };
    addLocation(
      relay,
      "loc-a",
      "Home",
      [networkTool("unifi_get_incident_evidence", "read"), protectTool("protect_get_incident_evidence")],
      [
        { server: NETWORK, consoles: [home] },
        { server: PROTECT, consoles: [home] },
      ],
    );
    relay.findWebSocketForLocation = () => ({});

    await relay.handleToolCall(
      "unifi_location_timeline",
      { start: "2026-01-01T00:00:00Z", end: "2026-01-01T01:00:00Z" },
      FULL_AGENT_SCOPE,
    );

    const pinned = relay.sendToolCall.mock.calls.map((call: any[]) => [call[1], call[4]]);
    expect(pinned.sort()).toEqual([
      ["protect_get_incident_evidence", PROTECT],
      ["unifi_get_incident_evidence", NETWORK],
    ]);
  });
});

describe("a change with more than one console in view", () => {
  const OFFICE_IDENTITY = "mac:02:00:00:00:00:0b";

  /** home at loc-a, office at loc-b, and barn beside home on the same multi-console server */
  function relayWithConsoles(): any {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", networkTools(), [
      {
        server: NETWORK,
        consoles: [
          { console: "home", identity: HOME_IDENTITY, default_site: "default" },
          { console: "barn", identity: "mac:02:00:00:00:00:0c", default_site: "default" },
        ],
      },
    ]);
    addNamedLocation(relay, "loc-b", "Office", "office", "0b");
    relay.sendToolCall = previewingServer();
    return relay;
  }

  async function preview(relay: any, console: string, args: Record<string, unknown> = { mac: "aa" }, scope = FULL_AGENT_SCOPE) {
    return relay.handleToolCall("restart_device", { ...args, console }, scope);
  }

  async function confirm(relay: any, console: string, token: unknown, args: Record<string, unknown> = { mac: "aa" }, scope = FULL_AGENT_SCOPE) {
    return relay.handleToolCall("restart_device", { ...args, console, confirm: true, preview_token: token }, scope);
  }

  it("issues a worker preview token where the server issues none, and redeems it once", async () => {
    const relay = relayWithConsoles();

    const previewed = await preview(relay, "home");
    const applied = await confirm(relay, "home", previewed.preview_token);
    const replayed = await confirm(relay, "home", previewed.preview_token);

    expect(previewed).toMatchObject({ success: true, requires_confirmation: true, preview_token_expires_in: 300 });
    expect(previewed.preview_token).toMatch(/^wpt_[A-Za-z0-9_-]{43}$/);
    expect(applied).toMatchObject({ success: true, data: { applied: true }, target: { console: "home" } });
    expect(replayed).toMatchObject({ success: false, refused: "preview_required", mutation_applied: false });
    expect(replayed.error).toContain("unknown or was already used");
    // home is served by a multi-console server, which receives console; the token never reaches it.
    expect(relay.sendToolCall.mock.calls.map((call: any[]) => call[2])).toEqual([
      { mac: "aa", console: "home", confirm: false },
      { mac: "aa", console: "home", confirm: true },
    ]);
  });

  it("refuses a confirm without a token before sending anything", async () => {
    const relay = relayWithConsoles();

    const result = await confirm(relay, "office", undefined);
    const forged = await confirm(relay, "office", "not-a-server-token");

    for (const refused of [result, forged]) {
      expect(refused).toMatchObject({ success: false, refused: "preview_required", mutation_applied: false });
      expect(refused.error).toContain("confirm=false first");
    }
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it.each([
    ["another console on the same server", "barn"],
    ["a console at another location", "office"],
  ])("refuses a token from home on %s, and spends it", async (_label, other) => {
    const relay = relayWithConsoles();

    const previewed = await preview(relay, "home");
    const elsewhere = await confirm(relay, other, previewed.preview_token);
    const back = await confirm(relay, "home", previewed.preview_token);

    expect(elsewhere).toMatchObject({ success: false, refused: "preview_required", mutation_applied: false });
    expect(elsewhere.error).toContain("issued for a different request");
    expect(back.error).toContain("unknown or was already used");
    expect(relay.sendToolCall).toHaveBeenCalledTimes(1);
  });

  it("refuses a token for other arguments or another caller", async () => {
    const relay = relayWithConsoles();
    const other: AgentScope = { level: "disrupt", locations: null, principal: "agent:other" };

    const changed = await confirm(relay, "home", (await preview(relay, "home")).preview_token, { mac: "bb" });
    const stolen = await confirm(relay, "home", (await preview(relay, "home")).preview_token, { mac: "aa" }, other);

    expect(changed.error).toContain("issued for a different request");
    expect(stolen.error).toContain("issued for a different request");
    expect(relay.sendToolCall).toHaveBeenCalledTimes(2);
  });

  it("refuses an expired token", async () => {
    const relay = relayWithConsoles();
    let clock = 1_000_000;
    relay.now = () => clock;

    const previewed = await preview(relay, "home");
    clock += 300_000;
    const late = await confirm(relay, "home", previewed.preview_token);

    expect(late).toMatchObject({ success: false, refused: "preview_required" });
    expect(late.error).toContain("it has expired");
  });

  it("keeps at most 64 outstanding tokens per caller, dropping the oldest", async () => {
    const relay = relayWithConsoles();

    const first = await preview(relay, "home", { mac: "first" });
    for (let i = 0; i < 64; i++) await preview(relay, "home", { mac: `m${i}` });
    const dropped = await confirm(relay, "home", first.preview_token, { mac: "first" });

    expect(dropped.error).toContain("unknown or was already used");
    const stored = relay.ctx.storage.sql.exec(`SELECT COUNT(*) AS n FROM worker_preview_tokens`).toArray();
    expect(stored[0].n).toBe(64);
  });

  it("keeps to the bounds when previews are issued side by side", async () => {
    const relay = relayWithConsoles();

    await Promise.all(Array.from({ length: 80 }, (_, i) => preview(relay, "home", { mac: `m${i}` })));

    const stored = relay.ctx.storage.sql.exec(`SELECT COUNT(*) AS n FROM worker_preview_tokens`).toArray();
    expect(stored[0].n).toBe(64);
  });

  it.each([
    ["identity", { identity: "mac:02:00:00:00:00:0d" }],
    ["default site", { default_site: "branch" }],
  ])("refuses a token once home is registered again with another %s", async (_label, change) => {
    const relay = relayWithConsoles();
    const previewed = await preview(relay, "home");

    // Same names and routing; the console behind home, or its site, is not.
    relay.locationServers.set("loc-a", [
      {
        server: NETWORK,
        consoles: [
          { console: "home", identity: HOME_IDENTITY, default_site: "default", ...change },
          { console: "barn", identity: "mac:02:00:00:00:00:0c", default_site: "default" },
        ],
      },
    ]);
    const confirmed = await confirm(relay, "home", previewed.preview_token);

    expect(confirmed).toMatchObject({ success: false, refused: "preview_required", mutation_applied: false });
    expect(confirmed.error).toContain("issued for a different request");
    expect(relay.sendToolCall).toHaveBeenCalledTimes(1);
  });

  /** home and office, each on a server whose tools take its own preview_token and issue one on preview */
  function relayWithServerTokens(): any {
    const relay = createScopedRelay();
    const tool = () => {
      const t = networkTool("restart_device", "update", "reachability");
      (t.inputSchema as any).properties.preview_token = { type: "string" };
      return t;
    };
    addNamedLocation(relay, "loc-a", "Home", "home", "0a", [tool()]);
    addNamedLocation(relay, "loc-b", "Office", "office", "0b", [tool()]);
    relay.sendToolCall = vi.fn(async (locationId: string, _t: string, args: Record<string, unknown>) =>
      args.confirm === false
        ? { success: true, requires_confirmation: true, preview_token: `server-issued-${locationId}` }
        : { success: true, data: { applied: true } },
    );
    return relay;
  }

  it("refuses a server's token presented without the worker's preview, even where the tool takes one", async () => {
    // A server in bypass mode with preview tokens on would take this token
    // unchecked and apply the change; it never reaches the server.
    const relay = relayWithServerTokens();

    const result = await confirm(relay, "home", "x");

    expect(result).toMatchObject({ success: false, refused: "preview_required", mutation_applied: false });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("wraps a server's own preview token in a worker token, and forwards it on confirm", async () => {
    const relay = relayWithServerTokens();

    const previewed = await preview(relay, "home");
    const stored = relay.ctx.storage.sql.exec(`SELECT server_token FROM worker_preview_tokens`).toArray();
    const applied = await confirm(relay, "home", previewed.preview_token);

    expect(previewed.preview_token).toMatch(/^wpt_/);
    expect(JSON.stringify(previewed)).not.toContain("server-issued");
    expect(stored).toHaveLength(1);
    expect(String(stored[0].server_token)).not.toContain("server-issued");
    expect(applied).toMatchObject({ success: true, data: { applied: true } });
    expect(relay.sendToolCall.mock.calls.map((call: any[]) => call[2])).toEqual([
      { mac: "aa", confirm: false },
      { mac: "aa", confirm: true, preview_token: "server-issued-loc-a" },
    ]);
  });

  it("refuses a wrapped token from home on office, and spends it", async () => {
    const relay = relayWithServerTokens();

    const previewed = await preview(relay, "home");
    const elsewhere = await confirm(relay, "office", previewed.preview_token);
    const back = await confirm(relay, "home", previewed.preview_token);

    expect(elsewhere).toMatchObject({ success: false, refused: "preview_required", mutation_applied: false });
    expect(elsewhere.error).toContain("issued for a different request");
    expect(back.error).toContain("unknown or was already used");
    expect(relay.sendToolCall).toHaveBeenCalledTimes(1);
  });

  it("refuses any token that is not the worker's", async () => {
    const relay = relayWithServerTokens();
    await preview(relay, "home");

    const result = await confirm(relay, "home", "server-issued-loc-a");

    expect(result).toMatchObject({ success: false, refused: "preview_required", mutation_applied: false });
    expect(relay.sendToolCall).toHaveBeenCalledTimes(1);
  });

  it("passes a server's token through as before with one console in view", async () => {
    const relay = createScopedRelay();
    const tool = networkTool("restart_device", "update", "reachability");
    (tool.inputSchema as any).properties.preview_token = { type: "string" };
    addNamedLocation(relay, "loc-a", "Home", "home", "0a", [tool]);

    await relay.handleToolCall("restart_device", { mac: "aa", confirm: true, preview_token: "x" }, FULL_AGENT_SCOPE);

    expect(relay.sendToolCall.mock.calls[0][2]).toEqual({ mac: "aa", confirm: true, preview_token: "x" });
  });

  it("refuses a change that cannot be previewed", async () => {
    const relay = relayWithConsoles();
    relay.locationTools.get("loc-b").push({ ...networkTool("reboot_now", "update"), inputSchema: { type: "object" } });

    const result = await relay.handleToolCall("reboot_now", { console: "office" }, FULL_AGENT_SCOPE);

    expect(result).toMatchObject({ success: false, refused: "preview_required", mutation_applied: false });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("leaves a change with one console in view as it was", async () => {
    const relay = createScopedRelay();
    addNamedLocation(relay, "loc-a", "Home", "home", "0a");

    const result = await relay.handleToolCall("restart_device", { mac: "aa", confirm: true }, FULL_AGENT_SCOPE);

    expect(result).toMatchObject({ success: true });
    expect(relay.sendToolCall.mock.calls[0][2]).toEqual({ mac: "aa", confirm: true });
  });
});

describe("pieces from before console targeting", () => {
  const consoleTool = (): ToolInfo => ({
    name: "unifi_list_clients",
    description: "",
    annotations: { readOnlyHint: true },
    serverOrigin: NETWORK,
    inputSchema: { type: "object", properties: { console: { type: "string" } }, required: ["console"] },
  });

  it("routes an old relay's call that names console exactly as before, console and all", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", [consoleTool()], null);

    const result = await relay.handleToolCall("unifi_list_clients", { console: "lake", limit: 5 }, FULL_AGENT_SCOPE);

    expect(result).toMatchObject({ success: true, target: { location_id: "loc-a" } });
    // Unclassified, unpinned and unchanged, as main routes it.
    expect(relay.sendToolCall.mock.calls).toEqual([["loc-a", "unifi_list_clients", { console: "lake", limit: 5 }]]);
  });

  it("keeps the console an old server names in its own result, adding the location", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", [consoleTool()], null);
    relay.sendToolCall = vi.fn(async () => ({ success: true, data: [], target: { console: "lake", site: "default" } }));

    const result = await relay.handleToolCall("unifi_list_clients", { console: "lake" }, FULL_AGENT_SCOPE);

    expect(result.target).toEqual({ console: "lake", site: "default", location_id: "loc-a", location_name: "Home" });
  });

  it("routes a legacy server behind a new relay unchanged with one console in view", async () => {
    const relay = createScopedRelay();
    const legacy = relayRegisterConsolesFixture();
    legacy.servers[0] = { server: NETWORK, consoles: null, legacy_console: true };
    legacy.servers.pop();
    legacy.tools = legacy.tools.filter((tool: any) => tool.server_origin === NETWORK);
    await registerLocation(relay, "loc-l", legacy);

    const listed: any = await (await relay.fetch(adminRequest("GET", "/api/locations"))).json();
    const result = await relay.handleToolCall("unifi_list_clients", { console: "barn" }, FULL_AGENT_SCOPE);

    expect(relay.serversOf("loc-l")).toEqual([{ server: NETWORK, consoles: null, legacy_console: true }]);
    expect(listed.locations[0].configuration_problems).toEqual([]);
    expect(result).toMatchObject({ success: true });
    expect(relay.sendToolCall.mock.calls).toEqual([
      ["loc-l", "unifi_list_clients", { console: "barn" }, expect.any(Number), NETWORK],
    ]);
  });

  it.each([
    ["a legacy server", [{ server: NETWORK, consoles: null, legacy_console: true }], "upgrade that location's server (and relay)"],
    ["an old relay", null, "upgrade that relay and its Network server"],
  ])("refuses %s once more than one console is in view, naming its product", async (_label, servers, fix) => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", [{ ...consoleTool(), permission_action: "read" }], servers as any);
    addNamedLocation(relay, "loc-b", "Office", "office", "0b", [networkTool("unifi_list_clients", "read")]);

    const result = await relay.handleToolCall("unifi_list_clients", { console: "*" }, FULL_AGENT_SCOPE);
    const listed: any = await (await relay.fetch(adminRequest("GET", "/api/locations"))).json();

    expect(result).toMatchObject({ success: false, refused: "console_configuration" });
    expect(result.error).toContain(fix);
    expect(result.error).toContain("Network");
    expect(listed.locations.find((l: any) => l.location_id === "loc-a").configuration_problems).toEqual([
      expect.stringContaining(fix),
    ]);
    expect(relay.fanOutToolCall).not.toHaveBeenCalled();
  });

  it("reads stored servers it cannot parse as an old relay's", () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", networkTools());
    relay.ctx.storage.sql.exec(`UPDATE locations SET servers = ? WHERE location_id = ?`, "{not json", "loc-a");

    relay.stateRebuilt = false;
    relay.rebuildInMemoryState();

    expect(relay.serversOf("loc-a")).toBeNull();
  });
});

describe("console names across a token's view", () => {
  it("refuses one name at two locations even when they serve different tools", async () => {
    const relay = createScopedRelay();
    addNamedLocation(relay, "loc-a", "Home", "home", "0a", [networkTool("list_clients", "read")]);
    addNamedLocation(relay, "loc-b", "Office", "home", "0b", [networkTool("list_devices", "read")]);
    addNamedLocation(relay, "loc-c", "Lab", "lab", "0c");

    const clients = await relay.handleToolCall("list_clients", { console: "home" }, FULL_AGENT_SCOPE);
    const lab = await relay.handleToolCall("list_devices", { console: "lab" }, FULL_AGENT_SCOPE);
    const listed: any = await (await relay.fetch(adminRequest("GET", "/api/locations"))).json();

    expect(clients).toMatchObject({ success: false, refused: "console_configuration" });
    expect(clients.error).toContain("console name 'home' is used by more than one console");
    expect(lab).toMatchObject({ success: false, refused: "console_configuration" });
    for (const id of ["loc-a", "loc-b"]) {
      expect(listed.locations.find((l: any) => l.location_id === id).configuration_problems).toEqual([
        expect.stringContaining("console name 'home'"),
      ]);
    }
    expect(listed.locations.find((l: any) => l.location_id === "loc-c").configuration_problems).toEqual([]);
  });

  it("says a location name cannot name a console, with one console in view", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", networkTools(), [{ server: NETWORK, consoles: null }]);

    const result = await relay.handleToolCall("list_clients", { console: "Home" }, FULL_AGENT_SCOPE);

    expect(result).toMatchObject({ success: false, refused: "console_configuration" });
    expect(result.error).toContain("the location name 'Home' cannot be used as a console name");
    expect(result.error).toContain("UNIFI_NETWORK_CONSOLE_NAME=<name>");
  });
});

describe("RelayObject /mcp authentication", () => {
  function mcpRequest(body: string, token?: string): Request {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (token) headers.Authorization = `Bearer ${token}`;
    return new Request("https://relay-do/mcp", { method: "POST", headers, body });
  }

  it("rejects a missing or unknown bearer before parsing the body", async () => {
    const relay = createScopedRelay();

    expect((await relay.fetch(mcpRequest("not json"))).status).toBe(401);
    expect((await relay.fetch(mcpRequest("not json", "unknown"))).status).toBe(401);
  });

  it("returns a JSON-RPC parse error to an authenticated caller", async () => {
    const relay = createScopedRelay();

    const res: Response = await relay.fetch(mcpRequest("not json", STATIC_AGENT_TOKEN));

    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } });
  });

  it("applies a scoped token's scope to tools/call", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", sampleTools());
    const minted = await mintAgentToken(relay, { name: "reader" });

    const body = JSON.stringify({ jsonrpc: "2.0", id: 7, method: "tools/call", params: { name: "restart_device" } });
    const res: Response = await relay.fetch(mcpRequest(body, minted.token));
    const rpc: any = await res.json();

    expect(res.status).toBe(200);
    expect(JSON.parse(rpc.result.content[0].text)).toEqual({ success: false, error: expect.stringContaining("read-only") });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });
});

describe("fan-out summary", () => {
  it("counts the consoles whose own call succeeded, as the MCP servers do", async () => {
    const relay = createScopedRelay();
    relay.fanOutToolCall = RelayObject.prototype["fanOutToolCall" as keyof RelayObject];
    relay.findWebSocketForLocation = (locationId: string) => (locationId === "gone" ? undefined : {});
    relay.sendToConsole = vi.fn(async (slot: any) =>
      slot.console === "lake" ? { success: false, error: "Failed to list clients: refused" } : { success: true, data: [] },
    );
    const slots = [
      { locationId: "loc-a", locationName: "home", console: "home" },
      { locationId: "loc-a", locationName: "home", console: "lake" },
      { locationId: "gone", locationName: "cabin", console: "cabin" },
    ];

    const result = await relay.fanOutToolCall("unifi_list_clients", {}, slots);

    expect(result.results.map((entry: any) => [entry.console, entry.success])).toEqual([
      ["home", true],
      ["lake", false],
      ["cabin", false],
    ]);
    expect(result).toMatchObject({
      success: true,
      partial: true,
      locations_total: 3,
      locations_responded: 2,
      consoles_total: 3,
      consoles_succeeded: 1,
    });
  });
});


describe("the timeline with more than one console in view", () => {
  // The relay fixture's Network server serves lake and barn; its Protect server serves lake only.
  const evidenceFixture = JSON.parse(
    readFileSync(
      fileURLToPath(
        String(new URL("../../../../tests/fixtures/incident_evidence/cases/network_protect_real_shapes.json", import.meta.url)),
      ),
      "utf8",
    ),
  ).expected;
  const request = {
    start: "2026-08-08T12:00:00Z",
    end: "2026-08-08T13:00:00Z",
    max_window_seconds: 7200,
    max_events: 500,
    max_calls: 10,
    max_elapsed_ms: 60000,
    detail: "full",
  };

  /** One product's share of the fixture, as a server at that location returns it */
  function productEvidence(product: string, location = "loc-l"): any {
    const document = structuredClone(evidenceFixture);
    document.sources = document.sources.filter((source: any) => source.product === product);
    document.records = document.records.filter((record: any) => record.provenance.product === product);
    for (const source of document.sources) source.scope.location_id = location;
    for (const record of document.records) record.provenance.scope.location_id = location;
    document.overall = "complete";
    return document;
  }

  function evidenceTool(name: string, server: string, consoles: string[] | null): Record<string, any> {
    const properties: Record<string, any> = { start: { type: "string" }, end: { type: "string" } };
    if (consoles) properties.console = { type: "string", enum: consoles };
    return {
      name,
      title: name,
      description: name,
      input_schema: { type: "object", properties, required: consoles ? ["console"] : [] },
      annotations: { readOnlyHint: true, openWorldHint: false },
      server_origin: server,
      permission_action: "read",
      risk: null,
    };
  }

  async function registered(): Promise<{ relay: any; ws: FakeSocket }> {
    const relay = createScopedRelay();
    relay.sendToolCall = (RelayObject.prototype as any).sendToolCall;
    const message = relayRegisterConsolesFixture();
    message.tools.push(
      evidenceTool("unifi_get_incident_evidence", "unifi-network-mcp", ["lake", "barn"]),
      evidenceTool("protect_get_incident_evidence", "unifi-protect-mcp", null),
    );
    const ws = await registerLocation(relay, "loc-l", message);
    relay.locationWebSockets.set("loc-l", ws);
    return { relay, ws };
  }

  async function timeline(relay: any, ws: FakeSocket, args: Record<string, unknown>, scope = FULL_AGENT_SCOPE): Promise<any> {
    const pending = relay.handleToolCall("unifi_location_timeline", { ...request, ...args }, scope);
    await new Promise((resolve) => setTimeout(resolve, 0));
    answerCalls(relay, ws, (call) => ({
      success: true,
      data: productEvidence(call.tool_name === "unifi_get_incident_evidence" ? "network" : "protect"),
    }));
    return pending;
  }

  function sentCalls(ws: FakeSocket): any[] {
    return ws.sent
      .filter((message: any) => message.type === "tool_call")
      .map((message: any) => [message.tool_name, message.server, message.arguments.console ?? null]);
  }

  it("lists the timeline with the consoles it can name", async () => {
    const { relay } = await registered();

    const tools: ToolInfo[] = await relay.getToolList("lazy", FULL_AGENT_SCOPE);
    const schema = toolInputSchema(tools.find((tool) => tool.name === "unifi_location_timeline")!)!;

    expect((schema.properties as any).console.anyOf[0].enum).toEqual(["barn", "lake", "*"]);
    expect(schema.required).toContain("console");
  });

  it("collects every console into one document, each source labelled with its console", async () => {
    const { relay, ws } = await registered();

    const result = await timeline(relay, ws, { console: "*" });

    expect(sentCalls(ws).sort()).toEqual([
      ["protect_get_incident_evidence", "unifi-protect-mcp", null],
      ["unifi_get_incident_evidence", "unifi-network-mcp", "barn"],
      ["unifi_get_incident_evidence", "unifi-network-mcp", "lake"],
    ]);
    expect(result.success).toBe(true);
    expect(result.data.sources.map((source: any) => [source.source_id, source.scope.controller_id, source.outcome])).toEqual([
      ["network.events.barn", "barn", "complete"],
      ["network.events.lake", "lake", "complete"],
      ["protect.events.lake", "lake", "complete"],
      // barn serves no Protect, so that share is reported, not silently dropped.
      [expect.stringMatching(/^protect\.incident_evidence\.[0-9a-f]+\.barn$/), "barn", "unsupported"],
    ]);
    const network = productEvidence("network").records.length;
    expect(result.data.records).toHaveLength(2 * network + productEvidence("protect").records.length);
    expect(result.data.coverage_complete).toBe(false);
  });

  it("collects only the consoles a list names", async () => {
    const { relay, ws } = await registered();

    const result = await timeline(relay, ws, { console: ["lake"] });

    expect(sentCalls(ws).sort()).toEqual([
      ["protect_get_incident_evidence", "unifi-protect-mcp", null],
      ["unifi_get_incident_evidence", "unifi-network-mcp", "lake"],
    ]);
    expect(result.data.sources.map((source: any) => source.source_id)).toEqual(["network.events.lake", "protect.events.lake"]);
    expect(result.data.coverage_complete).toBe(true);
  });

  it("collects for a read-only token", async () => {
    const { relay, ws } = await registered();

    const result = await timeline(relay, ws, { console: "lake" }, { ...FULL_AGENT_SCOPE, level: "look" });

    expect(result.success).toBe(true);
    expect(result.data.sources.map((source: any) => source.outcome)).toEqual(["complete", "complete"]);
  });

  /** A relay stubbed to answer every evidence call with the fixture's share for its product */
  function answering(relay: any): any {
    relay.sendToolCall = vi.fn(async (location: string, tool: string) => ({
      success: true,
      data: productEvidence(tool === "unifi_get_incident_evidence" ? "network" : "protect", location),
    }));
    return relay;
  }

  it("resolves a console named with one console in view, and never forwards it", async () => {
    const relay = answering(createScopedRelay());
    addNamedLocation(relay, "loc-a", "Home", "home", "0a", [networkTool("unifi_get_incident_evidence", "read")]);

    for (const [console, code] of [["attic", "unknown_console"], [[], "invalid_target"]] as const) {
      const refused = await relay.handleToolCall("unifi_location_timeline", { ...request, console }, FULL_AGENT_SCOPE);
      expect(refused).toMatchObject({ success: false, refused: code });
    }
    expect(relay.sendToolCall).not.toHaveBeenCalled();

    const result = await relay.handleToolCall(
      "unifi_location_timeline",
      { ...request, products: ["network"], console: "home" },
      FULL_AGENT_SCOPE,
    );

    expect(result.success).toBe(true);
    // One console in view: nothing is labelled, and console is not sent on.
    expect(result.data.sources.map((source: any) => source.source_id)).toEqual(["network.events"]);
    expect(relay.sendToolCall).toHaveBeenCalledTimes(1);
    expect(relay.sendToolCall.mock.calls[0][2]).not.toHaveProperty("console");
  });

  it("routes only the requested products, so an unnamed server for another product blocks nothing", async () => {
    const relay = answering(createScopedRelay());
    addLocation(
      relay,
      "loc-a",
      "Home",
      [networkTool("unifi_get_incident_evidence", "read"), protectTool("protect_get_incident_evidence")],
      [
        {
          server: NETWORK,
          consoles: [
            { console: "home", identity: HOME_IDENTITY, default_site: "default" },
            { console: "lake", identity: "mac:02:00:00:00:00:0c", default_site: "default" },
          ],
        },
        { server: PROTECT, consoles: null },
      ],
    );

    const network = await relay.handleToolCall(
      "unifi_location_timeline",
      { ...request, products: ["network"], console: "*" },
      FULL_AGENT_SCOPE,
    );
    const both = await relay.handleToolCall("unifi_location_timeline", { ...request, console: "home" }, FULL_AGENT_SCOPE);

    expect(network.success).toBe(true);
    expect(network.data.sources.map((source: any) => source.source_id)).toEqual(["network.events.home", "network.events.lake"]);
    expect(relay.sendToolCall.mock.calls.map((call: any[]) => [call[1], call[2].console])).toEqual([
      ["unifi_get_incident_evidence", "home"],
      ["unifi_get_incident_evidence", "lake"],
    ]);
    // Asking for Protect too reaches the unnamed Protect server, which is refused with its fix.
    expect(both).toMatchObject({ success: false, refused: "console_configuration" });
    expect(both.error).toContain("UNIFI_PROTECT_CONSOLE_NAME");
    expect(relay.sendToolCall).toHaveBeenCalledTimes(2);
  });

  it("refuses what the targeting contract refuses, and location_id, sending nothing", async () => {
    const { relay, ws } = await registered();

    for (const [args, code] of [
      [{}, "target_required"],
      [{ console: "attic" }, "unknown_console"],
      [{ console: [] }, "invalid_target"],
      [{ location_id: "loc-l" }, "invalid_target"],
      [{ console: "*", location_id: "loc-l" }, "invalid_target"],
    ] as const) {
      const result = await relay.handleToolCall("unifi_location_timeline", { ...request, ...args }, FULL_AGENT_SCOPE);
      expect(result).toMatchObject({ success: false, refused: code });
    }
    const named = await relay.handleToolCall("unifi_location_timeline", { ...request, location_id: "loc-l" }, FULL_AGENT_SCOPE);
    expect(named.error).toContain('console: one of barn, lake, or "*"');
    expect(sentCalls(ws)).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// MCP resources through the worker
// ---------------------------------------------------------------------------

function relayRegisterResourcesFixture(): Record<string, any> {
  const fixturePath = fileURLToPath(
    String(new URL("../../../../tests/fixtures/relay_register_with_resources.json", import.meta.url)),
  );
  return JSON.parse(readFileSync(fixturePath, "utf8")) as Record<string, any>;
}

describe("MCP resources through the worker", () => {
  const ACCESS = "unifi-access-mcp";

  /** The resources fixture: Protect serving lake and barn, Access serving lake, at one location */
  async function registered(message = relayRegisterResourcesFixture()): Promise<{ relay: any; ws: FakeSocket }> {
    const relay = createScopedRelay();
    const ws = await registerLocation(relay, "loc-l", message);
    relay.locationWebSockets.set("loc-l", ws);
    return { relay, ws };
  }

  function reads(ws: FakeSocket): any[] {
    return ws.sent.filter((message: any) => message.type === "resource_read");
  }

  /** Read through the real handler, answering the relay's resource_read as a relay would */
  async function read(relay: any, ws: FakeSocket, uri: string, scope = FULL_AGENT_SCOPE, answer?: Record<string, unknown>) {
    const before = reads(ws).length;
    const reading = handleMcpRequest({ jsonrpc: "2.0", id: 7, method: "resources/read", params: { uri } }, relay, "lazy", scope);
    const sent = reads(ws).slice(before);
    for (const request of sent) {
      await relay.webSocketMessage(
        ws,
        JSON.stringify({
          type: "resource_result",
          call_id: request.call_id,
          ...(answer ?? { result: { contents: [{ uri: request.uri, mimeType: "application/json", text: "[]" }] } }),
        }),
      );
    }
    return { response: (await reading)!, sent };
  }

  it("lists each fixed resource once per console that serves it, under that console's URI", async () => {
    const { relay } = await registered();

    const listed = await handleMcpRequest({ jsonrpc: "2.0", id: 1, method: "resources/list" }, relay, "lazy");
    const templates = await handleMcpRequest({ jsonrpc: "2.0", id: 2, method: "resources/templates/list" }, relay, "lazy");

    expect((listed!.result as any).resources.map((r: any) => [r.uri, r.name])).toEqual([
      ["protect://consoles/lake/events/stream", "Protect Event Stream (lake)"],
      ["protect://consoles/barn/events/stream", "Protect Event Stream (barn)"],
      ["access://consoles/lake/events/stream", "Access Event Stream (lake)"],
    ]);
    expect((listed!.result as any).resources[0]).toMatchObject({
      mimeType: "application/json",
      _meta: { "io.unifi.resourceKind": "event-buffer", "io.unifi.updateMode": "poll" },
    });
    expect((templates!.result as any).resourceTemplates.map((t: any) => t.uriTemplate)).toEqual([
      "protect://consoles/{console}/cameras/{camera_id}/snapshot",
      "protect://consoles/{console}/events/stream",
      "access://consoles/{console}/events/stream",
    ]);
  });

  it("reads from the console the URI names, sending each server the URI it serves", async () => {
    const { relay, ws } = await registered();

    const protect = await read(relay, ws, "protect://consoles/barn/events/stream");
    const snapshot = await read(relay, ws, "protect://consoles/lake/cameras/cam-1/snapshot");
    const access = await read(relay, ws, "access://consoles/lake/events/stream");

    expect(protect.sent.map((m) => [m.server, m.uri])).toEqual([[PROTECT, "protect://consoles/barn/events/stream"]]);
    expect(snapshot.sent.map((m) => [m.server, m.uri])).toEqual([[PROTECT, "protect://consoles/lake/cameras/cam-1/snapshot"]]);
    // Access serves one console, so it is sent the resource's own URI.
    expect(access.sent.map((m) => [m.server, m.uri])).toEqual([[ACCESS, "access://events/stream"]]);
    // Each content names the URI the caller asked for.
    expect(access.response.result).toEqual({
      contents: [{ uri: "access://consoles/lake/events/stream", mimeType: "application/json", text: "[]" }],
    });
  });

  it.each([
    ["protect://events/stream", "target_required"],
    ["protect://consoles/*/events/stream", "invalid_target"],
    ["protect://consoles/attic/events/stream", "unknown_console"],
    ["access://consoles/barn/events/stream", "unknown_console"],
    ["protect://consoles/barn", "invalid_target"],
    ["Protect://consoles/barn/events/stream", "invalid_target"],
  ])("refuses %s (%s) before anything is sent", async (uri, code) => {
    const { relay, ws } = await registered();

    const { response, sent } = await read(relay, ws, uri);

    expect(sent).toEqual([]);
    expect(response.error).toEqual({ code: -32602, message: expect.stringContaining(`(refused: ${code})`) });
  });

  it("answers a resource no console serves as not found, sending nothing", async () => {
    const { relay, ws } = await registered();

    const { response, sent } = await read(relay, ws, "network://consoles/lake/events/stream");

    expect(sent).toEqual([]);
    expect((response.error as any).code).toBe(-32002);
  });

  it("lets a read-only token read, and hides a location outside the token's scope", async () => {
    const { relay, ws } = await registered();
    const elsewhere: AgentScope = { level: "disrupt", locations: ["loc-other"], principal: "t" };

    const readOnly = await read(relay, ws, "protect://consoles/lake/events/stream", { level: "look", locations: null, principal: "r" });
    const hidden = await read(relay, ws, "protect://consoles/lake/events/stream", elsewhere);

    expect(readOnly.response.result).toBeDefined();
    expect(hidden.sent).toEqual([]);
    expect((hidden.response.error as any).code).toBe(-32002);
    expect(await relay.listResources(elsewhere)).toEqual([]);
    expect(await relay.listResourceTemplates(elsewhere)).toEqual([]);
  });

  it("reports a read the relay could not complete", async () => {
    const { relay, ws } = await registered();

    const { response } = await read(relay, ws, "protect://consoles/lake/events/stream", FULL_AGENT_SCOPE, {
      error: "MCP error: Unknown resource",
    });

    expect(response.error).toEqual({ code: -32000, message: "Failed to read the resource: MCP error: Unknown resource" });
  });

  describe("labelling the resource URIs a one-console server hands out", () => {
    const handedOut = {
      success: true,
      data: { resource_uri: "access://events/stream", note: "Read access://events/stream", other: "access://doors" },
    };

    /** Call Access's tool as a caller would, the server answering `answer` */
    async function callAccess(relay: any, args: Record<string, unknown>, answer: unknown) {
      relay.sendToolCall = vi.fn(async () => structuredClone(answer));
      relay.fanOutToolCall = (RelayObject.prototype as any).fanOutToolCall;
      return relay.handleToolCall("access_list_doors", args, FULL_AGENT_SCOPE);
    }

    it("puts the console into a tool result's resource URIs when several consoles are in view", async () => {
      const { relay } = await registered();

      const result = await callAccess(relay, { console: "lake" }, handedOut);

      // Exactly the URI the server registered gains the console; prose and other URIs do not.
      expect(result.data).toEqual({
        resource_uri: "access://consoles/lake/events/stream",
        note: "Read access://events/stream",
        other: "access://doors",
      });
      expect(result.target).toMatchObject({ console: "lake" });
    });

    it("labels each entry of a fan-out with its own console", async () => {
      const { relay } = await registered();

      const result = await callAccess(relay, { console: ["lake"] }, handedOut);

      expect(result.results.map((entry: any) => [entry.console, entry.data.data.resource_uri])).toEqual([
        ["lake", "access://consoles/lake/events/stream"],
      ]);
    });

    it("labels a JSON resource's URIs, and leaves other text as the server sent it", async () => {
      const { relay, ws } = await registered();
      const text = JSON.stringify([{ id: "e1", next: "access://events/stream" }]);

      const json = await read(relay, ws, "access://consoles/lake/events/stream", FULL_AGENT_SCOPE, {
        result: { contents: [{ uri: "access://events/stream", mimeType: "application/json", text }] },
      });
      const plain = await read(relay, ws, "access://consoles/lake/events/stream", FULL_AGENT_SCOPE, {
        result: { contents: [{ uri: "access://events/stream", mimeType: "text/plain", text: "access://events/stream" }] },
      });

      expect(JSON.parse((json.response.result as any).contents[0].text)).toEqual([
        { id: "e1", next: "access://consoles/lake/events/stream" },
      ]);
      // A JSON string document is labelled too; non-JSON text never is.
      expect((plain.response.result as any).contents[0].text).toBe("access://events/stream");
    });

    it("leaves a JSON resource's text byte for byte when nothing in it is a resource URI", async () => {
      const { relay, ws } = await registered();
      const text = '{ "events": [ ],  "spacing": "kept" }';

      const { response } = await read(relay, ws, "access://consoles/lake/events/stream", FULL_AGENT_SCOPE, {
        result: { contents: [{ uri: "access://events/stream", mimeType: "application/json", text }] },
      });

      expect((response.result as any).contents[0].text).toBe(text);
    });
  });

  describe("with one console in view", () => {
    function accessOnly(): Record<string, any> {
      const message = relayRegisterResourcesFixture();
      message.tools = message.tools.filter((tool: any) => tool.server_origin === ACCESS);
      message.servers = message.servers.filter((server: any) => server.server === ACCESS);
      return message;
    }

    it("lists and reads resources by their own URIs, and accepts a URI naming the console", async () => {
      const { relay, ws } = await registered(accessOnly());

      expect((await relay.listResources(FULL_AGENT_SCOPE)).map((r: any) => [r.uri, r.name])).toEqual([
        ["access://events/stream", "Access Event Stream"],
      ]);
      expect(await relay.listResourceTemplates(FULL_AGENT_SCOPE)).toEqual([]);

      const plain = await read(relay, ws, "access://events/stream");
      const named = await read(relay, ws, "access://consoles/lake/events/stream");
      const other = await read(relay, ws, "access://consoles/barn/events/stream");

      expect(plain.sent.map((m) => m.uri)).toEqual(["access://events/stream"]);
      expect(named.sent.map((m) => m.uri)).toEqual(["access://events/stream"]);
      expect((named.response.result as any).contents[0].uri).toBe("access://consoles/lake/events/stream");
      expect(other.sent).toEqual([]);
      expect(other.response.error).toEqual({ code: -32602, message: expect.stringContaining("(refused: unknown_console)") });
    });

    it("hands out the server's own URIs unchanged, since they read back as written", async () => {
      const { relay, ws } = await registered(accessOnly());

      relay.sendToolCall = vi.fn(async () => ({ success: true, data: { resource_uri: "access://events/stream" } }));
      const calling = relay.handleToolCall("access_list_doors", {}, FULL_AGENT_SCOPE);
      const text = JSON.stringify({ next: "access://events/stream" });
      const resource = await read(relay, ws, "access://events/stream", FULL_AGENT_SCOPE, {
        result: { contents: [{ uri: "access://events/stream", mimeType: "application/json", text }] },
      });

      expect((await calling).data).toEqual({ resource_uri: "access://events/stream" });
      expect((resource.response.result as any).contents[0].text).toBe(text);
    });
  });

  it("serves the resources of a server that registered no tools", async () => {
    const message = relayRegisterResourcesFixture();
    message.tools = message.tools.filter((tool: any) => tool.server_origin !== ACCESS);
    const { relay, ws } = await registered(message);

    const listed = (await relay.listResources(FULL_AGENT_SCOPE)).map((r: any) => r.uri);
    const { response, sent } = await read(relay, ws, "access://consoles/lake/events/stream");

    expect(listed).toContain("access://consoles/lake/events/stream");
    expect(sent.map((m) => [m.server, m.uri])).toEqual([[ACCESS, "access://events/stream"]]);
    expect(response.result).toBeDefined();
  });

  it("serves no resources from a relay that did not announce them", async () => {
    const message = relayRegisterResourcesFixture();
    message.capabilities = message.capabilities.filter((capability: string) => capability !== "resources_v1");
    const { relay, ws } = await registered(message);

    expect(await relay.listResources(FULL_AGENT_SCOPE)).toEqual([]);
    const { response, sent } = await read(relay, ws, "protect://consoles/lake/events/stream");
    expect(sent).toEqual([]);
    expect((response.error as any).code).toBe(-32002);
  });

  it("keeps registered resources across a rebuild from storage, dropping entries that name a console", async () => {
    const message = relayRegisterResourcesFixture();
    message.servers[1].resources.push(
      { uri: "access://consoles/lake/events/stream", name: "named", template: false },
      { uri: "access://events/stream", name: "repeat", template: false },
      { uri: "not a uri", name: "bad", template: false },
    );
    const { relay } = await registered(message);

    relay.rebuildInMemoryState();

    const access = relay.serversOf("loc-l").find((server: RelayServer) => server.server === ACCESS);
    expect(access.resources.map((r: any) => [r.uri, r.name])).toEqual([["access://events/stream", "Access Event Stream"]]);
  });
});

// ---------------------------------------------------------------------------
// One relay tool per effect
// ---------------------------------------------------------------------------

describe("read, change and disrupt tools", () => {
  const READ_ONLY: AgentScope = { level: "look", locations: null, principal: "oauth:reader" };
  const SIGNED_IN: AgentScope = { level: "disrupt", locations: null, principal: "oauth:writer" };
  const EFFECTS = { read: "unifi_read", change: "unifi_change", disrupt: "unifi_disrupt" } as const;
  const tool = (name: string, readOnlyHint?: boolean, destructiveHint?: boolean, action?: string, risk?: string): ToolInfo => ({
    name, description: name, annotations: { readOnlyHint, destructiveHint }, permission_action: action, risk,
  } as ToolInfo);
  // [tool, the effect it has]
  const CATALOG: Array<[ToolInfo, keyof typeof EFFECTS]> = [
    [tool("list_clients", true, undefined, "read"), "read"],
    [tool("unifi_rename_client", false, false, "update", "none"), "change"],
    [tool("unlock_door", false, true, "update", "none"), "disrupt"],
    [tool("set_uplink", false, false, "update", "reachability"), "disrupt"],
    [tool("delete_group", false, false, "delete", "none"), "disrupt"],
    [tool("old_relay_read", true), "read"],
    [tool("unifi_locate_device", false, false), "change"],
    [tool("says_nothing"), "disrupt"],
    // Ordinary to a server from before the review, but not on the relay's list.
    [tool("unifi_update_dns_record", false, false, "update", "none"), "disrupt"],
    [tool("unifi_set_device_led", true, undefined, "update", "none"), "disrupt"],
    [tool("protect_execute", false, false), "disrupt"],
    [tool("protect_disrupt", false, true), "disrupt"],
  ];
  function relayWithCatalog(): any {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", CATALOG.map(([info]) => info));
    return relay;
  }
  const domain = CATALOG.filter(([info]) => !info.name.startsWith("protect_"));

  it.each(domain.map(([info, effect]) => [info.name, effect] as const))("runs %s only through its %s tool", async (name, effect) => {
    const relay = relayWithCatalog();
    for (const [other, through] of Object.entries(EFFECTS)) {
      const result = await relay.handleToolCall(through, { tool: name }, FULL_AGENT_SCOPE);
      if (other === effect) expect(result).toMatchObject({ success: true });
      else expect(result).toMatchObject({ success: false, refused: "wrong_tool", run_with: EFFECTS[effect] });
    }
    expect(relay.sendToolCall).toHaveBeenCalledTimes(1);
  });

  it("names the same tool in the index as routing accepts, and leaves dispatchers out", async () => {
    const index = await relayWithCatalog().handleToolCall("unifi_tool_index", {}, FULL_AGENT_SCOPE);
    expect(Object.fromEntries(index.data.tools.map((t: any) => [t.name, t.run_with]))).toEqual(
      Object.fromEntries(domain.map(([info, effect]) => [info.name, EFFECTS[effect]])),
    );
  });

  it("takes the widest effect when locations disagree about a tool", async () => {
    const relay = createScopedRelay();
    addLocation(relay, "loc-a", "Home", [tool("unifi_rename_device", false, false, "update", "none")]);
    addLocation(relay, "loc-b", "Office", [tool("unifi_rename_device", false, true, "update", "none")]);
    const result = await relay.handleToolCall("unifi_change", { tool: "unifi_rename_device", arguments: { console: "Home" } }, FULL_AGENT_SCOPE);
    expect(result).toMatchObject({ refused: "wrong_tool", run_with: "unifi_disrupt" });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("does not run a server's own dispatcher through any of them", async () => {
    const relay = relayWithCatalog();
    const inner = { tool: "protect_execute", arguments: { tool: "protect_reboot_camera" } };
    for (const through of Object.values(EFFECTS)) {
      for (const tool of ["protect_execute", "protect_disrupt"]) {
        const result = await relay.handleToolCall(through, { ...inner, tool }, FULL_AGENT_SCOPE);
        expect(result).toMatchObject({ success: false, refused: "wrong_tool" });
      }
    }
    expect(await relay.handleToolCall("protect_execute", inner.arguments, SIGNED_IN)).toMatchObject({ success: false });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("reads several at once, in order, and sends none of the writes among them", async () => {
    const relay = relayWithCatalog();
    const result = await relay.handleToolCall(
      "unifi_read", { calls: [{ tool: "list_clients" }, { tool: "unlock_door" }, { tool: "old_relay_read" }] }, FULL_AGENT_SCOPE,
    );
    expect(result.data.results.map((r: any) => [r.tool, r.result.success])).toEqual([
      ["list_clients", true], ["unlock_door", false], ["old_relay_read", true],
    ]);
    expect(relay.sendToolCall).toHaveBeenCalledTimes(2);
  });

  it("refuses too many reads, or a tool beside a list", async () => {
    const relay = relayWithCatalog();
    const calls = Array.from({ length: 26 }, () => ({ tool: "list_clients" }));
    expect(await relay.handleToolCall("unifi_read", { calls }, FULL_AGENT_SCOPE)).toMatchObject({ success: false });
    expect(await relay.handleToolCall("unifi_read", { tool: "list_clients", calls: [] }, FULL_AGENT_SCOPE)).toMatchObject({ success: false });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("labels each one so a client can tell them apart", async () => {
    const tools: ToolInfo[] = await relayWithCatalog().getToolList("lazy", SIGNED_IN);
    const hints = Object.fromEntries(tools.map((t) => [t.name, [t.annotations?.readOnlyHint, t.annotations?.destructiveHint]]));
    expect(hints).toEqual({
      unifi_tool_index: [true, false], unifi_read: [true, false], unifi_location_timeline: [true, false],
      unifi_change: [false, false], unifi_disrupt: [false, true],
    });
  });

  it("shows a read-only connection nothing that writes", async () => {
    const relay = relayWithCatalog();
    const names = (await relay.getToolList("lazy", READ_ONLY)).map((t: ToolInfo) => t.name);
    expect(names).toEqual(["unifi_tool_index", "unifi_read", "unifi_location_timeline"]);
    for (const through of ["unifi_change", "unifi_disrupt"]) {
      expect(await relay.handleToolCall(through, { tool: "unlock_door" }, READ_ONLY)).toMatchObject({ success: false });
    }
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("answers the old names for bearer tokens and read-only sign-ins, not for a sign-in that can write", async () => {
    const relay = relayWithCatalog();
    expect(await relay.handleToolCall("unifi_execute", { tool: "unlock_door" }, FULL_AGENT_SCOPE)).toMatchObject({ success: true });
    expect(await relay.handleToolCall("unifi_execute", { tool: "list_clients" }, READ_ONLY)).toMatchObject({ success: true });
    for (const [name, args] of [["unifi_execute", { tool: "list_clients" }], ["unifi_batch", { calls: [{ tool: "unlock_door" }] }]] as const) {
      expect(await relay.handleToolCall(name, args, SIGNED_IN)).toMatchObject({ success: false, refused: "retired_tool" });
    }
    expect(relay.sendToolCall).toHaveBeenCalledTimes(2);
  });
});

// ---------------------------------------------------------------------------
// Access levels
// ---------------------------------------------------------------------------

describe("access levels", () => {
  const LEVELS = ["look", "change", "disrupt"] as const;
  const labelled = (name: string, readOnlyHint: boolean, destructiveHint: boolean, permission_action: string, risk: string | null = null) => ({
    name, description: name, annotations: { readOnlyHint, destructiveHint }, server_origin: PROTECT, permission_action, risk,
    input_schema: { type: "object", properties: { confirm: { type: "boolean" } } },
  });
  // [tool, the relay tool that runs it, the level it takes]
  const TOOLS = [
    [labelled("protect_list_cameras", true, false, "read"), "unifi_read", "look"],
    [labelled("protect_rename_camera_detection_area", false, false, "update", "none"), "unifi_change", "change"],
    [labelled("protect_update_chime", true, false, "update", "none"), "unifi_change", "change"],
    [labelled("protect_reboot_camera", false, true, "update", "none"), "unifi_disrupt", "disrupt"],
    [labelled("protect_open_stream", false, false, "update", "reachability"), "unifi_disrupt", "disrupt"],
    [labelled("protect_delete_clip", false, false, "delete", "none"), "unifi_disrupt", "disrupt"],
    [labelled("protect_risky_read", true, false, "read", "erases_data"), "unifi_disrupt", "disrupt"],
    // A risk this relay does not know yet, from a newer server that also calls the tool a read.
    [labelled("protect_new_risk", true, false, "update", "future_risk"), "unifi_disrupt", "disrupt"],
  ] as const;
  const WAYS: Record<string, (tool: string, through: string) => [string, object]> = {
    "by its own name": (tool) => [tool, {}],
    "through its relay tool": (tool, through) => [through, { tool }],
    "through unifi_execute": (tool) => ["unifi_execute", { tool }],
    "in a batch": (tool) => ["unifi_batch", { calls: [{ tool }] }],
    "in a list of reads": (tool) => ["unifi_read", { calls: [{ tool }] }],
  };

  const scopeOf = (level: AgentScope["level"], principal = "agent:t"): AgentScope => ({ level, locations: null, principal });
  const covers = (level: string, needed: string) => LEVELS.indexOf(level as any) >= LEVELS.indexOf(needed as any);
  const outcome = (result: any) => (result.data?.results ? result.data.results[0].result : result);

  async function home(relay: any, id: string, console: string, tools: readonly object[], server = PROTECT): Promise<void> {
    await registerLocation(relay, id, {
      type: "register", protocol_version: 1, token: `token-${id}`, location_name: id, capabilities: ["console_targeting_v1"],
      servers: [{ server, consoles: [{ console, identity: `mac:02:00:00:00:00:0${id.length}`, default_site: null }] }], tools,
    });
  }
  async function relayWith(tools: readonly object[]): Promise<any> {
    const relay = createScopedRelay();
    await home(relay, "home", "home", tools);
    return relay;
  }
  const current = () => relayWith([...TOOLS.map(([tool]) => tool)]);

  const table = LEVELS.flatMap((level) => TOOLS.flatMap(([tool, through, needed]) =>
    Object.keys(WAYS).map((way) => ({ level, name: tool.name, through, needed, way }))));
  it.each(table)("$level, $name $way", async ({ level, name, through, needed, way }) => {
    const relay = await current();
    const [entry, args] = WAYS[way](name, through);
    const result = outcome(await relay.handleToolCall(entry, args, scopeOf(level)));
    const wrongTool = way === "in a list of reads" && through !== "unifi_read";
    const allowed = covers(level, needed);

    expect(result.success).toBe(allowed && !wrongTool);
    expect(relay.sendToolCall).toHaveBeenCalledTimes(allowed && !wrongTool ? 1 : 0);
    if (!allowed) {
      expect(result.error).toContain(`needs the ${needed} level`);
      expect(result.error).toContain("owner can change what this connection may do");
      expect(result.refused).toBeUndefined();
    }
  });

  it.each(LEVELS)("lists for %s exactly the tools it may run", async (level) => {
    const relay = await current();
    const run = TOOLS.filter(([, , needed]) => covers(level, needed)).map(([tool, through]) => [tool.name, through]);
    const index = await relay.handleToolCall("unifi_tool_index", {}, scopeOf(level));
    expect(index.data.tools.map((t: any) => [t.name, t.run_with])).toEqual(run);

    const meta = ["unifi_tool_index", "unifi_read", "unifi_change", "unifi_disrupt", "unifi_location_timeline"]
      .filter((name) => covers(level, name === "unifi_change" ? "change" : name === "unifi_disrupt" ? "disrupt" : "look"));
    const names = async (mode: string) => (await relay.getToolList(mode, scopeOf(level))).map((t: ToolInfo) => t.name);
    expect(await names("lazy")).toEqual(meta);
    expect(await names("eager")).toEqual([...meta, ...run.map(([name]) => name)]);
  });

  // Released servers list a change tool of their own and still carry the labels from before the review.
  it.each(["protect_alarm_update_rule", "access_update_device_config", "unifi_create_wlan", "unifi_new_thing"])(
    "wants disrupt for %s, whatever its server calls it", async (name) => {
      const relay = await relayWith([labelled("protect_change", false, false, "update"), labelled(name, false, false, "update", "none")]);
      const index = await relay.handleToolCall("unifi_tool_index", {}, scopeOf("change"));
      expect(index.data.tools).toEqual([]);
      for (const way of ["by its own name", "through its relay tool", "through unifi_execute", "in a batch"]) {
        const [entry, args] = WAYS[way](name, "unifi_change");
        const result = outcome(await relay.handleToolCall(entry, args, scopeOf("change")));
        expect(result.error).toMatch(/not on this relay's list of ordinary changes.*needs the disrupt level/);
      }
      expect(relay.sendToolCall).not.toHaveBeenCalled();
      // Even a connection that may run it has to name the tool a client asks about.
      expect(await relay.handleToolCall("unifi_change", { tool: name }, scopeOf("disrupt")))
        .toMatchObject({ refused: "wrong_tool", run_with: "unifi_disrupt" });
      expect(relay.sendToolCall).not.toHaveBeenCalled();
      expect(await relay.handleToolCall("unifi_disrupt", { tool: name }, scopeOf("disrupt"))).toMatchObject({ success: true });
      const listed = (await relay.getToolList("eager", scopeOf("disrupt"))).find((tool: any) => tool.name === name);
      expect(listed.annotations).toMatchObject({ readOnlyHint: false, destructiveHint: true });
    });

  it("wants disrupt for a change that does not say it is not destructive", async () => {
    const { annotations: _, ...silent } = labelled("protect_trigger_chime", false, false, "update", "none");
    const relay = await relayWith([{ ...silent, annotations: { readOnlyHint: false } }]);
    expect(await relay.handleToolCall("protect_trigger_chime", {}, scopeOf("change")))
      .toMatchObject({ success: false, error: expect.stringContaining("by its server (upgrade that server)") });
    expect(await relay.handleToolCall("protect_trigger_chime", {}, scopeOf("disrupt"))).toMatchObject({ success: true });
  });

  it("does not list a change that another home labels destructive", async () => {
    const relay = createScopedRelay();
    await home(relay, "a", "a", [labelled("protect_rename_camera_detection_area", false, false, "update", "none")]);
    const { permission_action: _, risk: __, ...undeclared } = labelled("protect_rename_camera_detection_area", false, true, "update");
    await home(relay, "bb", "bb", [undeclared]);
    const index = await relay.handleToolCall("unifi_tool_index", {}, scopeOf("change"));
    expect(index.data.tools).toEqual([]);
    expect(await relay.handleToolCall("unifi_change", { tool: "protect_rename_camera_detection_area", arguments: { console: "a" } }, scopeOf("change")))
      .toMatchObject({ success: false });
    expect(relay.sendToolCall).not.toHaveBeenCalled();
  });

  it("wants disrupt for a server's own dispatcher, whatever it is labelled", async () => {
    const labels = { annotations: { readOnlyHint: false, destructiveHint: false }, server_origin: PROTECT, description: "" };
    const names = ["protect_execute", "protect_batch", "protect_change"];
    const relay = await relayWith(names.map((name) => ({ name, ...labels })));
    for (const name of names) {
      const args = { tool: "protect_reboot_camera" };
      for (const level of ["look", "change"] as const) {
        expect(await relay.handleToolCall(name, args, scopeOf(level))).toMatchObject({ success: false, error: expect.stringContaining("disrupt level") });
      }
      expect(relay.sendToolCall).not.toHaveBeenCalled();
      expect(await relay.handleToolCall(name, args, scopeOf("disrupt"))).toMatchObject({ success: true });
      expect(await relay.handleToolCall(name, args, scopeOf("disrupt", "oauth:b"))).toMatchObject({ success: false, refused: "wrong_tool" });
      relay.sendToolCall.mockClear();
    }
  });

  it("answers the old relay names for a sign-in only while it just looks", async () => {
    const relay = await current();
    for (const level of LEVELS) {
      const result = await relay.handleToolCall("unifi_execute", { tool: "protect_list_cameras" }, scopeOf(level, "oauth:b"));
      expect(result).toMatchObject(level === "look" ? { success: true } : { success: false, refused: "retired_tool" });
    }
  });

  describe("with two homes", () => {
    const rename = labelled("protect_rename_camera_detection_area", false, false, "update", "none");
    const list = labelled("protect_list_cameras", true, false, "read");
    const call = (relay: any, tool: string, console: unknown, more = {}) =>
      relay.handleToolCall("unifi_change", { tool, arguments: { console, confirm: false, ...more } }, scopeOf("change"));

    it("lets the more careful home decide when they label a tool differently", async () => {
      const relay = createScopedRelay();
      await home(relay, "home", "home", [rename]);
      await home(relay, "cabin", "cabin", [{ ...rename, risk: "reachability" }]);
      expect(await call(relay, rename.name, "home")).toMatchObject({ success: false, error: expect.stringContaining("needs the disrupt level") });
      expect((await relay.handleToolCall("unifi_tool_index", {}, scopeOf("change"))).data.tools).toEqual([]);
      expect(relay.sendToolCall).not.toHaveBeenCalled();
    });

    it.each([null, ["home", "cabin"]])("shows, lists and routes a tool the same way when a home leaves out a label (locations %j)", async (locations) => {
      const relay = createScopedRelay();
      await home(relay, "home", "home", [rename]);
      await home(relay, "cabin", "cabin", [{ ...rename, annotations: { readOnlyHint: false } }]);
      const scope = { ...scopeOf("disrupt"), locations } as AgentScope;
      const [entry] = (await relay.handleToolCall("unifi_tool_index", {}, scope)).data.tools;
      expect(entry).toMatchObject({ name: rename.name, run_with: "unifi_disrupt" });
      const listed = (await relay.getToolList("eager", scope)).find((tool: any) => tool.name === rename.name);
      expect(listed.annotations).toMatchObject({ destructiveHint: true });
      const args = { tool: rename.name, arguments: { console: "home", confirm: false } };
      expect(await relay.handleToolCall(entry.run_with, args, scope)).toMatchObject({ success: true });
    });

    it("offers only the homes where the level runs a tool", async () => {
      const relay = createScopedRelay();
      await home(relay, "home", "home", [rename]);
      await home(relay, "cabin", "cabin", [{ ...rename, annotations: { readOnlyHint: false } }]);
      const offered = async (level: "change" | "disrupt") =>
        (await relay.getToolList("eager", scopeOf(level))).find((tool: any) => tool.name === rename.name).inputSchema.properties.console.enum;
      expect(await offered("change")).toEqual(["home"]);
      expect((await offered("disrupt")).sort()).toEqual(["cabin", "home"]);
    });

    it("refuses a read across homes when one of them does not label it a read", async () => {
      const relay = createScopedRelay();
      await home(relay, "home", "home", [list]);
      await home(relay, "cabin", "cabin", [{ ...list, annotations: { readOnlyHint: false } }]);
      for (const level of ["look", "change"] as const) {
        const read = (console: unknown) => relay.handleToolCall("protect_list_cameras", { console }, scopeOf(level));
        expect(await read("*")).toMatchObject({ success: false });
        expect(await read("home")).toMatchObject({ success: true });
        const index = await relay.handleToolCall("unifi_tool_index", {}, scopeOf(level));
        expect(index.data.tools).toMatchObject([{ name: "protect_list_cameras", run_with: "unifi_read" }]);
        expect(await relay.handleToolCall("unifi_read", { tool: "protect_list_cameras", arguments: { console: "home" } }, scopeOf(level)))
          .toMatchObject({ success: true });
      }
      expect(relay.fanOutToolCall).not.toHaveBeenCalled();
    });

    it("sends the timeline's reads only where a direct call to them would run", async () => {
      const evidence = labelled("protect_get_incident_evidence", true, false, "read");
      const request = { start: "2026-01-01T00:00:00Z", end: "2026-01-01T01:00:00Z", console: "home" };
      for (const [cabins, sent] of [[evidence, 1], [{ ...evidence, risk: "reachability" }, 0]] as const) {
        const relay = createScopedRelay();
        await home(relay, "home", "home", [evidence]);
        await home(relay, "cabin", "cabin", [cabins]);
        await relay.handleToolCall("unifi_location_timeline", request, scopeOf("change"));
        expect(relay.sendToolCall).toHaveBeenCalledTimes(sent);
        relay.sendToolCall.mockClear();
        await relay.handleToolCall(evidence.name, { console: "home" }, scopeOf("change"));
        expect(relay.sendToolCall).toHaveBeenCalledTimes(sent);
      }
    });

    it("does not let a preview outlive the level it was made at", async () => {
      const relay = createScopedRelay();
      await home(relay, "home", "home", [rename]);
      await home(relay, "cabin", "cabin", [rename]);
      relay.sendToolCall = previewingServer();
      const preview = await call(relay, rename.name, "home");
      const confirm = { tool: rename.name, arguments: { console: "home", confirm: true, preview_token: preview.preview_token } };
      expect(await relay.handleToolCall("unifi_change", confirm, scopeOf("look"))).toMatchObject({ success: false });
      expect(relay.sendToolCall).toHaveBeenCalledTimes(1);
      expect(await relay.handleToolCall("unifi_change", confirm, scopeOf("change"))).toMatchObject({ success: true, data: { applied: true } });
    });
  });
});
