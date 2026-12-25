// src/types.ts
// All TypeScript interfaces and constants for the UniFi MCP relay worker.

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

export const PROTOCOL_VERSION = 1;
export const MCP_PROTOCOL_VERSION_HEADER = "MCP-Protocol-Version";
export const MCP_DEFAULT_PROTOCOL_VERSION = "2025-03-26";
export const MCP_LATEST_PROTOCOL_VERSION = "2025-11-25";
export const MCP_SUPPORTED_PROTOCOL_VERSIONS: readonly string[] = [
  MCP_DEFAULT_PROTOCOL_VERSION,
  "2025-06-18",
  MCP_LATEST_PROTOCOL_VERSION,
];
export const TOOL_CALL_TIMEOUT_MS = 30_000;
export const HEARTBEAT_INTERVAL_MS = 30_000;
export const HEARTBEAT_ACK_TIMEOUT_MS = 10_000;
export const PROJECT_WEBSITE_URL = "https://github.com/sirkirby/unifi-mcp";
/**
 * Relay capability: tools carry permission_action and risk, registration lists
 * each local server with the consoles it serves, and tool_call may name the
 * server. A relay without it is routed as one unnamed console per server.
 */
export const CONSOLE_TARGETING_CAPABILITY = "console_targeting_v1";
/**
 * Relay capability: each registered server lists the MCP resources it serves,
 * by their own URI, and the relay answers resource_read for one server. A
 * relay without it contributes no resources.
 */
export const RESOURCES_CAPABILITY = "resources_v1";
/** The argument a caller names its target console with, as the MCP servers take it */
export const CONSOLE_ARGUMENT = "console";

export interface IconInfo {
  src: string;
  mimeType?: string;
  sizes?: string[];
}

const RELAY_ICON_SRC =
  "data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%20192%20192%22%3E%3Crect%20width%3D%22192%22%20height%3D%22192%22%20rx%3D%2238%22%20fill%3D%22%23111827%22%2F%3E%3Cpath%20d%3D%22M54%2096h84M96%2054v84%22%20stroke%3D%22%2338bdf8%22%20stroke-width%3D%2214%22%20stroke-linecap%3D%22round%22%2F%3E%3Ccircle%20cx%3D%2254%22%20cy%3D%2296%22%20r%3D%2218%22%20fill%3D%22%2322c55e%22%2F%3E%3Ccircle%20cx%3D%22138%22%20cy%3D%2296%22%20r%3D%2218%22%20fill%3D%22%2322c55e%22%2F%3E%3Ccircle%20cx%3D%2296%22%20cy%3D%2254%22%20r%3D%2218%22%20fill%3D%22%2322c55e%22%2F%3E%3Ccircle%20cx%3D%2296%22%20cy%3D%22138%22%20r%3D%2218%22%20fill%3D%22%2322c55e%22%2F%3E%3C%2Fsvg%3E";

export const RELAY_SERVER_ICONS: IconInfo[] = [
  {
    src: RELAY_ICON_SRC,
    mimeType: "image/svg+xml",
    sizes: ["192x192"],
  },
];

// ---------------------------------------------------------------------------
// Environment (Cloudflare bindings)
// ---------------------------------------------------------------------------

export interface Env {
  OAUTH_KV?: KVNamespace;
  OAUTH_PUBLIC_ORIGIN?: string;
  RELAY: DurableObjectNamespace;
  /** One per home: its control page, for someone who is away. */
  HOME_PAGE: DurableObjectNamespace;
  /** What one address may ask of any home's control page. */
  PAGE_LIMIT: RateLimit;
  AGENT_TOKEN: string;
  ADMIN_TOKEN: string;
  TOOL_REGISTRATION_MODE: string;
  /** Comma-separated browser origins allowed by CORS and /mcp (unset: any) */
  CORS_ALLOWED_ORIGINS?: string;
}

// ---------------------------------------------------------------------------
// Agent authorization
// ---------------------------------------------------------------------------

/** look only reads, change also makes ordinary changes, disrupt runs everything the home allows */
export type AccessLevel = "look" | "change" | "disrupt";

/** What an authenticated /mcp caller may do */
export interface AgentScope {
  /** How far the tools it runs may reach; `mayRun` in access.ts decides */
  level: AccessLevel;
  /** Location IDs the caller may see and call; null means every location */
  locations: string[] | null;
  /** Who is calling, for binding worker preview tokens: the agent token's id, or "static" */
  principal?: string;
}

/** The principal of the static AGENT_TOKEN */
export const STATIC_PRINCIPAL = "static";

/** The static AGENT_TOKEN: every tool at every location */
export const FULL_AGENT_SCOPE: AgentScope = Object.freeze({ level: "disrupt", locations: null, principal: STATIC_PRINCIPAL });

export const MAX_AGENT_TOKEN_NAME_LENGTH = 128;

// ---------------------------------------------------------------------------
// Tool metadata
// ---------------------------------------------------------------------------

export interface ToolAnnotations {
  readOnlyHint?: boolean;
  destructiveHint?: boolean;
  idempotentHint?: boolean;
  openWorldHint?: boolean;
}

export interface ToolInfo {
  name: string;
  title?: string;
  description: string;
  inputSchema?: Record<string, unknown>;
  input_schema?: Record<string, unknown>;
  annotations?: ToolAnnotations;
  serverOrigin?: string;
  server_origin?: string;
  /** Declared classification from the server's tool index (console_targeting_v1 relays) */
  permission_action?: string | null;
  risk?: string | null;
}

/** One console a local server publishes in its tool index */
export interface PublishedConsole {
  console: string;
  identity: string | null;
  default_site?: string | null;
}

/**
 * One MCP resource a local server serves, by the resource's own URI (never
 * one naming a console). template: uri is an RFC 6570 template.
 */
export interface RelayResource {
  uri: string;
  name: string;
  template: boolean;
  title?: string;
  description?: string;
  mimeType?: string;
  annotations?: Record<string, unknown>;
  _meta?: Record<string, unknown>;
}

/**
 * One local server behind a relay. consoles is null for a server that publishes
 * none: a single console the worker names after the location. error says why
 * its consoles cannot be used.
 */
export interface RelayServer {
  server: string;
  consoles: PublishedConsole[] | null;
  error?: string;
  /** Its tools take `console` but it publishes none: a server older than console publishing */
  legacy_console?: boolean;
  /** The MCP resources it serves (resources_v1 relays only) */
  resources?: RelayResource[];
}

// ---------------------------------------------------------------------------
// WebSocket messages — relay client → worker (inbound)
// ---------------------------------------------------------------------------

export interface RegisterMessage {
  type: "register";
  protocol_version: number;
  token: string;
  location_name: string;
  tools: ToolInfo[];
  capabilities: string[];
  servers?: RelayServer[];
}

export interface ToolCallResponse {
  type: "tool_result";
  call_id: string;
  result?: unknown;
  error?: string;
}

/** A relay's answer to a resource_read: the server's resources/read result, or why it failed */
export interface ResourceResultMessage {
  type: "resource_result";
  call_id: string;
  result?: unknown;
  error?: string;
}

export interface CatalogUpdateMessage {
  type: "catalog_update";
  tools: ToolInfo[];
  capabilities: string[];
  servers?: RelayServer[];
}

export interface HeartbeatMessage {
  type: "heartbeat";
}

export type InboundMessage =
  | RegisterMessage
  | ToolCallResponse
  | ResourceResultMessage
  | CatalogUpdateMessage
  | HeartbeatMessage;

// ---------------------------------------------------------------------------
// WebSocket messages — worker → relay client (outbound)
// ---------------------------------------------------------------------------

export interface RegisteredMessage {
  type: "registered";
  location_id: string;
  location_name: string;
}

export interface ToolCallRequest {
  type: "tool_call";
  call_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  timeout_ms: number;
  /** The local server that must run the call; absent lets the relay pick by tool name */
  server?: string;
}

/** Read one resource from one local server, with the URI that server serves */
export interface ResourceReadRequest {
  type: "resource_read";
  call_id: string;
  uri: string;
  server: string;
  timeout_ms: number;
}

export interface HeartbeatAckMessage {
  type: "heartbeat_ack";
}

export interface ErrorMessage {
  type: "error";
  message: string;
  code?: string;
}

export type OutboundMessage =
  | RegisteredMessage
  | ToolCallRequest
  | ResourceReadRequest
  | HeartbeatAckMessage
  | ErrorMessage;

// ---------------------------------------------------------------------------
// MCP JSON-RPC
// ---------------------------------------------------------------------------

export interface JsonRpcRequest {
  jsonrpc: "2.0";
  id: string | number;
  method: string;
  params?: Record<string, unknown>;
}

export interface JsonRpcResponse {
  jsonrpc: "2.0";
  id: string | number;
  result?: unknown;
  error?: unknown;
}

// ---------------------------------------------------------------------------
// Durable Object internal state
// ---------------------------------------------------------------------------

export interface PendingRequest {
  resolve: (value: unknown) => void;
  reject: (reason: unknown) => void;
  timeout: ReturnType<typeof setTimeout>;
  locationId: string;
}

export interface LocationInfo {
  locationId: string;
  locationName: string;
  relayTokenHash: string;
  lastSeen: number;
}

// ---------------------------------------------------------------------------
// Fan-out / aggregated responses
// ---------------------------------------------------------------------------

export interface FanOutResult {
  location_id: string;
  location_name: string;
  /** The console the entry ran on */
  console?: string;
  /** Whether the console's own call succeeded: it answered, and not with success false */
  success?: boolean;
  data?: unknown;
  error?: string;
}

export interface AggregatedResponse {
  success: boolean;
  results: FanOutResult[];
  partial: boolean;
  locations_total: number;
  locations_responded: number;
  /** The consoles called, and how many of them succeeded; the MCP servers report the same two counts */
  consoles_total?: number;
  consoles_succeeded?: number;
}

export interface EvidenceTarget {
  location_id: string;
  product: "network" | "protect";
  available: boolean;
  /** The console this source is read from, set when the caller names consoles (more than one in view) */
  console?: string;
}

export type EvidenceDocument = Record<string, any>;

// OAuth state lives in the singleton. Only the provider owns OAUTH_KV.
export const OAUTH_RESOURCE = "/oauth/mcp";
export const OAUTH_METADATA = "/.well-known/oauth-protected-resource" + OAUTH_RESOURCE;
export const OAUTH_TRANSACTION_MS = 10 * 60_000;
export const OAUTH_RETRY_MS = 60_000;
/** What the admin API can do, for the CLI to compare with what it needs. Raise it with anything the CLI relies on,
 * together with NEEDS_ADMIN_API there. */
export const ADMIN_API = 2;
export const OAUTH_IDLE_SECONDS = 30 * 86400;
export const OAUTH_RETENTION_MS = 90 * 86400_000;
export const OAUTH_RATE_LIMITS = {
  authorize: { ip: 60, global: 600 },
  check: { ip: 10, global: 100 },
  register: { ip: 10, global: 100 },
};
export type OAuthAction =
  | { op: "enabled" }
  | { op: "rate"; action: keyof typeof OAUTH_RATE_LIMITS; ip: string }
  | { op: "begin"; handle: string; browser: string; details: OAuthDetails; generation: number }
  | { op: "check"; handle: string; browser: string; hash: string }
  | { op: "deny"; handle: string }
  | { op: "approve"; handle: string; clientId: string }
  | { op: "exchange"; key: string; providerId: string; clientId: string; refresh: boolean }
  | { op: "codeIssued"; key: string }
  | { op: "retry"; hash: string }
  | { op: "rejected"; hash: string }
  | { op: "accepted"; key: string; issued: string; parent: string | null };

export type OAuthDetails = Pick<import("@cloudflare/workers-oauth-provider").ConsentDescription,
  "clientName" | "clientId" | "clientDomain" | "redirectHost" | "redirectIsLoopback">;
export interface OAuthReview {
  details: OAuthDetails;
  level: AccessLevel;
  locations: string[] | null;
}
