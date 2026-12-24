// src/mcp-handler.ts
import type { JsonRpcRequest, JsonRpcResponse, ToolInfo, AggregatedResponse, AgentScope } from "./types";
import {
  FULL_AGENT_SCOPE,
  MCP_LATEST_PROTOCOL_VERSION,
  MCP_SUPPORTED_PROTOCOL_VERSIONS,
  PROJECT_WEBSITE_URL,
  RELAY_SERVER_ICONS,
} from "./types";
import { attachImages } from "./result-images";
import { toolInputSchema } from "./tool-info";

// Replaced by one tool per effect; answered until the next major version.
const DEPRECATED_TOOLS: Readonly<Record<string, string>> = {
  unifi_execute: "Use unifi_read to look things up, unifi_change to create or edit, and unifi_disrupt to delete or interrupt.",
  unifi_batch: "Use unifi_read with calls to run several lookups together. Changes run one at a time through unifi_change or unifi_disrupt.",
};

/** A resource as resources/list presents it */
export interface McpResource {
  uri: string;
  name: string;
  title?: string;
  description?: string;
  mimeType?: string;
  annotations?: Record<string, unknown>;
  _meta?: Record<string, unknown>;
}

/** A resource template as resources/templates/list presents it */
export type McpResourceTemplate = Omit<McpResource, "uri"> & { uriTemplate: string };

/** A resource read that failed, with the JSON-RPC error code to answer it with */
export class ResourceReadError extends Error {
  constructor(
    readonly rpcCode: number,
    message: string,
  ) {
    super(message);
    this.name = "ResourceReadError";
  }
}

/** Interface that the Durable Object will implement */
export interface RelayStub {
  getToolList(mode: string, scope: AgentScope): Promise<ToolInfo[]>;
  handleToolCall(
    toolName: string,
    args: Record<string, unknown>,
    scope: AgentScope,
  ): Promise<Record<string, unknown> | AggregatedResponse>;
  isMultiLocation(scope: AgentScope): Promise<boolean>;
  listResources(scope: AgentScope): Promise<McpResource[]>;
  listResourceTemplates(scope: AgentScope): Promise<McpResourceTemplate[]>;
  /** Throws ResourceReadError for a read refused or failed */
  readResource(uri: unknown, scope: AgentScope): Promise<{ contents: unknown[] }>;
}

function jsonRpcError(id: string | number, code: number, message: string): JsonRpcResponse {
  return { jsonrpc: "2.0", id, error: { code, message } };
}

function jsonRpcResult(id: string | number, result: unknown): JsonRpcResponse {
  return { jsonrpc: "2.0", id, result };
}

export async function handleMcpRequest(
  body: JsonRpcRequest | Omit<JsonRpcRequest, "id">,
  stub: RelayStub,
  mode: string,
  scope: AgentScope = FULL_AGENT_SCOPE,
): Promise<JsonRpcResponse | null> {
  if (!("id" in body)) {
    return null;
  }

  const { method, params, id } = body;

  if (method === "initialize") {
    const requestedVersion = params?.protocolVersion;
    const protocolVersion = typeof requestedVersion === "string" && MCP_SUPPORTED_PROTOCOL_VERSIONS.includes(requestedVersion)
      ? requestedVersion
      : MCP_LATEST_PROTOCOL_VERSION;
    return jsonRpcResult(id, {
      protocolVersion,
      serverInfo: {
        name: "unifi-mcp-relay",
        version: "1.0.0",
        websiteUrl: PROJECT_WEBSITE_URL,
        icons: RELAY_SERVER_ICONS,
      },
      capabilities: { tools: {}, resources: {} },
    });
  }

  if (method === "tools/list") {
    const multiLocation = await stub.isMultiLocation(scope);
    const effectiveMode = multiLocation ? "lazy" : mode;
    const tools = await stub.getToolList(effectiveMode, scope);
    return jsonRpcResult(id, {
      tools: tools.map((tool) => ({
        ...tool,
        inputSchema: toolInputSchema(tool) ?? { type: "object" },
      })),
    });
  }

  if (method === "tools/call") {
    const toolName = (params as Record<string, unknown>)?.name as string;
    const args = ((params as Record<string, unknown>)?.arguments ?? {}) as Record<string, unknown>;

    if (!toolName) {
      return jsonRpcError(id, -32602, "Missing tool name");
    }

    try {
      const result = await stub.handleToolCall(toolName, args, scope);
      const { result: attached, images } = attachImages(result);
      const content: Array<Record<string, string>> = [{ type: "text", text: JSON.stringify(attached) }, ...images];
      if (Object.hasOwn(DEPRECATED_TOOLS, toolName)) {
        // A block of its own, so a client parsing the first one is unaffected.
        content.push({
          type: "text",
          text: `${toolName} is deprecated and will be removed in the next major version of the relay. ${DEPRECATED_TOOLS[toolName]}`,
        });
        console.warn(`Deprecated tool ${toolName} called by ${scope.principal ?? "unknown"}`);
      }
      return jsonRpcResult(id, { content });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Unknown error";
      return jsonRpcError(id, -32000, msg);
    }
  }

  if (method === "resources/list") {
    return jsonRpcResult(id, { resources: await stub.listResources(scope) });
  }

  if (method === "resources/templates/list") {
    return jsonRpcResult(id, { resourceTemplates: await stub.listResourceTemplates(scope) });
  }

  if (method === "resources/read") {
    try {
      return jsonRpcResult(id, await stub.readResource((params as Record<string, unknown> | undefined)?.uri, scope));
    } catch (err) {
      if (err instanceof ResourceReadError) return jsonRpcError(id, err.rpcCode, err.message);
      return jsonRpcError(id, -32000, err instanceof Error ? err.message : "Unknown error");
    }
  }

  return jsonRpcError(id, -32601, `Method not found: ${method}`);
}
