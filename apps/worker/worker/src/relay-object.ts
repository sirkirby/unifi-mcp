// src/relay-object.ts
import { OAuthState } from "./oauth-state";
import { DurableObject } from "cloudflare:workers";
import type { McpResource, McpResourceTemplate, RelayStub } from "./mcp-handler";
import { handleMcpRequest, ResourceReadError } from "./mcp-handler";
import { hashToken, generateToken, extractBearerToken, validateBearerToken } from "./auth";
import { HomeCodes } from "./home-codes";
import { collectIncidentEvidence } from "./incident-evidence";
import { buildToolIndexResponse, TOOL_INDEX_META_TOOL, toolInputSchema, toolServerOrigin, type ToolIndexEntry } from "./tool-info";
import type {
  Env,
  OAuthAction,
  ToolInfo,
  ToolAnnotations,
  RegisterMessage,
  ToolCallResponse,
  CatalogUpdateMessage,
  InboundMessage,
  RegisteredMessage,
  ToolCallRequest,
  HeartbeatAckMessage,
  ErrorMessage,
  PendingRequest,
  FanOutResult,
  AggregatedResponse,
  EvidenceTarget,
  AccessLevel,
  AgentScope,
  JsonRpcRequest,
  RelayResource,
  RelayServer,
  ResourceReadRequest,
} from "./types";
import {
  ADMIN_API,
  CONSOLE_ARGUMENT,
  CONSOLE_TARGETING_CAPABILITY,
  FULL_AGENT_SCOPE,
  MCP_DEFAULT_PROTOCOL_VERSION,
  MCP_PROTOCOL_VERSION_HEADER,
  MCP_SUPPORTED_PROTOCOL_VERSIONS,
  STATIC_PRINCIPAL,
  MAX_AGENT_TOKEN_NAME_LENGTH,
  PROTOCOL_VERSION,
  RESOURCES_CAPABILITY,
  TOOL_CALL_TIMEOUT_MS,
} from "./types";
import { ConsoleRegistry, FAN_OUT, isConsoleHandle, TargetRefused, resolveTargets, type Operation } from "./targeting";
import {
  configurationProblem,
  configurationProblems,
  consoleMode,
  consoleSlots,
  describeConsoles,
  isServerDispatcher,
  routingRegistry,
  takesArgument,
  toolEffect,
  toolOperation,
  type ToolEffect,
  upgradeFix,
  withConsoleArgument,
  type ConsoleSlot,
  type LocationCatalog,
} from "./consoles";
import {
  MAX_PREVIEW_TOKENS,
  MAX_PREVIEW_TOKENS_PER_PRINCIPAL,
  PREVIEW_REFUSAL,
  PREVIEW_TOKEN_ARGUMENT,
  WORKER_PREVIEW_TOKEN_PREFIX,
  WORKER_PREVIEW_TTL_SECONDS,
  base64Url,
  isWorkerPreviewToken,
  openServerToken,
  previewDigest,
  sameText,
  sealServerToken,
} from "./preview";
import {
  CONSOLE_URI_VARIABLE,
  consoleResourceUri,
  resolveResourceTarget,
  resourceUrisFromConsole,
  splitConsoleResourceUri,
  templateMatches,
} from "./resources";
import {
  accessAnswer,
  levelFrom,
  levelNeeded,
  mayRun,
  reaches,
  requestedLevel,
  reviewedEffect,
  listedAsOrdinary,
  withReviewedHints,
  runsEverything,
  storedLevel,
} from "./access";
import LOCATION_TIMELINE_TOOL from "./location-timeline-tool.json";

// ---------------------------------------------------------------------------
// Meta-tool definitions (virtual tools served by the relay itself)
// ---------------------------------------------------------------------------

const MAX_LOCATION_NAME_LENGTH = 128;

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const CALL_PROPERTIES = {
  tool: { type: "string", description: "Name of the UniFi tool to run, from unifi_tool_index" },
  arguments: {
    type: "object",
    description: "Arguments for that tool, including console when the connection reaches more than one",
    additionalProperties: true,
  },
  __location: {
    type: "string",
    description:
      "Location ID, accepted only while the connection reaches a single console; otherwise name arguments.console",
  },
};

const PICK_BY_RUN_WITH = "Find the tool with unifi_tool_index first; its run_with says which of these tools runs it. ";

/** Most calls one unifi_read may carry */
const MAX_READ_CALLS = 25;

// One tool per effect, so a client's own controls (always allow, ask, block)
// can tell a lookup from a change and a change from something disruptive.
const META_TOOL_READ: ToolInfo = {
  name: "unifi_read",
  title: "Look things up in UniFi",
  description:
    "Run a UniFi tool that only reads. " + PICK_BY_RUN_WITH +
    `To run several at once, pass calls (up to ${MAX_READ_CALLS}) instead of tool; results come back in order. ` +
    'When the index reports console_mode multi, name the console in arguments.console: one, a list, or "*" for all.',
  inputSchema: {
    type: "object",
    properties: {
      ...CALL_PROPERTIES,
      calls: {
        type: "array",
        maxItems: MAX_READ_CALLS,
        items: { type: "object", properties: CALL_PROPERTIES, required: ["tool"] },
        description: "Several reads to run together, instead of tool",
      },
    },
  },
  annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
};

const META_TOOL_CHANGE: ToolInfo = {
  name: "unifi_change",
  title: "Change UniFi settings",
  description:
    "Run one UniFi tool that creates or edits something. " + PICK_BY_RUN_WITH +
    "Most changes return a preview first; show it to the person, then repeat with confirm=true. " +
    "When the index reports console_mode multi, name exactly one console in arguments.console.",
  inputSchema: { type: "object", properties: CALL_PROPERTIES, required: ["tool"] },
  annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: false },
};

const META_TOOL_DISRUPT: ToolInfo = {
  name: "unifi_disrupt",
  title: "Disruptive or permanent UniFi actions",
  description:
    "Run one UniFi tool that deletes something or interrupts service or access: delete, reboot, power off, " +
    "block a client, unlock a door. " + PICK_BY_RUN_WITH +
    "Most return a preview first; show it to the person and run it only when they agree. " +
    "When the index reports console_mode multi, name exactly one console in arguments.console.",
  inputSchema: { type: "object", properties: CALL_PROPERTIES, required: ["tool"] },
  annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: false },
};

const EFFECT_TOOLS: Record<ToolEffect, ToolInfo> = {
  read: META_TOOL_READ,
  change: META_TOOL_CHANGE,
  disrupt: META_TOOL_DISRUPT,
};

// The dispatchers before the effect tools. No longer listed, since one name ran
// anything; still answered for bearer-token clients set up with them.
const LEGACY_EXECUTE = "unifi_execute";
const LEGACY_BATCH = "unifi_batch";

// Defined in JSON so repository checks read the schema the worker serves.
const META_TOOL_LOCATION_TIMELINE: ToolInfo = LOCATION_TIMELINE_TOOL;

const META_TOOLS: ToolInfo[] = [
  TOOL_INDEX_META_TOOL,
  META_TOOL_READ,
  META_TOOL_CHANGE,
  META_TOOL_DISRUPT,
  META_TOOL_LOCATION_TIMELINE,
];

// handleToolCall answers the worker's own meta-tool names before routing, so a
// location tool with one of those names cannot be called by name. Network's
// server meta-tools share them; listed, they would sit in the index and the
// eager tool list beside the worker's own, reachable only by wrapping them in
// the worker's execute. Leave them out of the catalog. The relay serves a
// server's batch status and cancel only for jobs that server's batch started
// through it, so those go with the batch tool they belong to.
const WORKER_OWNED_TOOL_NAMES: ReadonlySet<string> = new Set([
  ...META_TOOLS.map((tool) => tool.name),
  LEGACY_EXECUTE,
  LEGACY_BATCH,
  `${LEGACY_BATCH}_status`,
  `${LEGACY_BATCH}_cancel`,
]);

// ---------------------------------------------------------------------------
// Agent scope helpers
// ---------------------------------------------------------------------------

function canSeeLocation(scope: AgentScope, locationId: string): boolean {
  return scope.locations === null || scope.locations.includes(locationId);
}

/**
 * Whether the caller supplied a __location target. Absent and null both name no
 * target: some MCP clients send null for every unset optional field, and null
 * can never route a call somewhere the caller did not name.
 */
function hasLocation(args: object): boolean {
  return (
    Object.prototype.hasOwnProperty.call(args, "__location") &&
    (args as { __location?: unknown }).__location != null
  );
}

const MAX_SERVERS = 64;
const MAX_CONSOLES_PER_SERVER = 64;
const MAX_REGISTERED_TEXT = 512;

function boundedText(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= MAX_REGISTERED_TEXT;
}

const MAX_RESOURCES_PER_SERVER = 64;
const MAX_RESOURCE_DESCRIPTION = 4096;
const MAX_RESOURCE_OBJECT_JSON = 4096;

function boundedObject(value: unknown): value is Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  try {
    return JSON.stringify(value).length <= MAX_RESOURCE_OBJECT_JSON;
  } catch {
    return false;
  }
}

/**
 * A server's registered resources, each by its own URI. An entry naming a
 * console, repeating a URI or not readable is dropped: the worker names the
 * console itself. Whether a resource is a template is read from its URI.
 */
function sanitizeResources(value: unknown): RelayResource[] {
  if (!Array.isArray(value)) return [];
  const resources: RelayResource[] = [];
  const seen = new Set<string>();
  for (const entry of value.slice(0, MAX_RESOURCES_PER_SERVER)) {
    if (!entry || typeof entry !== "object") continue;
    const { uri, name, title, description, mimeType, annotations, _meta } = entry as Record<string, unknown>;
    if (!boundedText(uri) || !boundedText(name) || seen.has(uri)) continue;
    try {
      if (splitConsoleResourceUri(uri).console !== null) continue;
    } catch {
      continue;
    }
    seen.add(uri);
    const resource: RelayResource = { uri, name, template: uri.includes("{") };
    if (boundedText(title)) resource.title = title;
    if (typeof description === "string" && description.length <= MAX_RESOURCE_DESCRIPTION) {
      resource.description = description;
    }
    if (boundedText(mimeType)) resource.mimeType = mimeType;
    if (boundedObject(annotations)) resource.annotations = annotations;
    if (boundedObject(_meta)) resource._meta = _meta;
    resources.push(resource);
  }
  return resources;
}

/**
 * A relay's registered servers, kept only in the shape routing reads. A server
 * entry that cannot be read is kept as unusable rather than dropped, so its
 * tools are refused with a reason instead of routed as an unnamed console.
 * Resources are kept only for a relay that announced them (`withResources`).
 */
function sanitizeServers(value: unknown, withResources = true): RelayServer[] {
  const servers = sanitizeServerConsoles(value);
  if (!withResources || !Array.isArray(value)) return servers;
  const listed = new Map<string, unknown>();
  for (const entry of value.slice(0, MAX_SERVERS)) {
    if (entry && typeof entry === "object" && boundedText((entry as RelayServer).server)) {
      const name = (entry as RelayServer).server;
      if (!listed.has(name)) listed.set(name, (entry as RelayServer).resources);
    }
  }
  for (const server of servers) {
    if (server.error) continue;
    const resources = sanitizeResources(listed.get(server.server));
    if (resources.length > 0) server.resources = resources;
  }
  return servers;
}

function sanitizeServerConsoles(value: unknown): RelayServer[] {
  if (!Array.isArray(value)) return [];
  const servers: RelayServer[] = [];
  for (const entry of value.slice(0, MAX_SERVERS)) {
    if (!entry || typeof entry !== "object" || !boundedText((entry as RelayServer).server)) continue;
    const { server, consoles, error } = entry as RelayServer;
    if (error !== undefined && error !== null) {
      servers.push({
        server,
        consoles: null,
        error: boundedText(error) ? error : "the relay reported a problem with this server's consoles",
      });
      continue;
    }
    if (consoles === null || consoles === undefined) {
      servers.push(
        (entry as RelayServer).legacy_console === true
          ? { server, consoles: null, legacy_console: true }
          : { server, consoles: null },
      );
      continue;
    }
    const readable =
      Array.isArray(consoles) &&
      consoles.length <= MAX_CONSOLES_PER_SERVER &&
      consoles.every(
        (c) =>
          c &&
          typeof c === "object" &&
          boundedText(c.console) &&
          (c.identity === null || c.identity === undefined || boundedText(c.identity)) &&
          (c.default_site === null || c.default_site === undefined || boundedText(c.default_site)),
      );
    servers.push(
      readable
        ? {
            server,
            consoles: consoles.map((c) => ({
              console: c.console,
              identity: c.identity ?? null,
              default_site: c.default_site ?? null,
            })),
          }
        : { server, consoles: null, error: "the relay registered its consoles in a form the worker cannot read" },
    );
  }
  return servers;
}

function parseStoredServers(value: unknown): RelayServer[] | null {
  if (typeof value !== "string") return null;
  try {
    // Stored only as a relay registered them: resources are there only if it announced them.
    return sanitizeServers(JSON.parse(value));
  } catch {
    return null;
  }
}

/** A resource read refused before anything is sent, with the code a caller can act on */
function refusedRead(code: string, message: string): ResourceReadError {
  return new ResourceReadError(-32602, `Failed to read the resource: ${message} (refused: ${code})`);
}

/** A resource as resources/list or resources/templates/list presents it */
function presentResource(resource: RelayResource, uri: string, console: string | null): McpResource {
  const presented: McpResource = {
    uri,
    name: console === null ? resource.name : `${resource.name} (${console})`,
  };
  if (resource.title !== undefined) presented.title = resource.title;
  if (resource.description !== undefined) presented.description = resource.description;
  if (resource.mimeType !== undefined) presented.mimeType = resource.mimeType;
  if (resource.annotations !== undefined) presented.annotations = resource.annotations;
  if (resource._meta !== undefined) presented._meta = resource._meta;
  return presented;
}

/** Whether a registered resource is the one a URI (the resource's own) asks for */
function servesResource(resource: RelayResource, uri: string): boolean {
  return resource.template ? templateMatches(resource.uri, uri) : resource.uri === uri;
}

/** A refusal before anything is sent, with the contract code a caller can act on */
function refusal(toolName: string, code: string, message: string, operation: Operation | null): Record<string, unknown> {
  const result: Record<string, unknown> = { success: false, error: `Failed to run ${toolName}: ${message}`, refused: code };
  if (operation === "write") result.mutation_applied = false;
  return result;
}

/** A refusal because the consoles a caller sees are not configured so they can be routed */
function configurationRefused(toolName: string, message: string, operation: Operation | null): Record<string, unknown> {
  return refusal(toolName, "console_configuration", message, operation);
}

/**
 * A result labelled with where it ran: the location, and the console within
 * it. A server from before console targeting that names its own console keeps
 * that name, since the worker only knows its location.
 */
function labelled(result: Record<string, unknown>, slot: ConsoleSlot): Record<string, unknown> {
  const existing = result.target && typeof result.target === "object" ? (result.target as Record<string, unknown>) : {};
  const name = slot.legacy !== null && typeof existing.console === "string" ? existing.console : slot.console;
  return {
    ...result,
    target: { ...existing, console: name, location_id: slot.locationId, location_name: slot.locationName },
  };
}

const EVIDENCE_TOOLS = { network: "unifi_get_incident_evidence", protect: "protect_get_incident_evidence" } as const;

/** Whether a console serves Network or Protect incident evidence */
function hasEvidenceTool(slot: ConsoleSlot): boolean {
  return slot.tools.has(EVIDENCE_TOOLS.network) || slot.tools.has(EVIDENCE_TOOLS.protect);
}

/** The request's console, or null when it names none (absent and null alike) */
function requestedConsole(args: Record<string, unknown>): unknown {
  return Object.prototype.hasOwnProperty.call(args, CONSOLE_ARGUMENT) ? (args[CONSOLE_ARGUMENT] ?? null) : null;
}

function locationDenied(locationId: string): Record<string, unknown> {
  return { success: false, error: `Location not available to this connection: ${locationId}` };
}

const EFFECT_MEANING: Record<ToolEffect, string> = {
  read: "only reads",
  change: "is an ordinary change",
  disrupt: "can delete something, interrupt service, or change who gets in or what is protected",
};

/** Why a connection's level does not run a tool at these places, and what would */
function levelDenied(toolName: string, level: AccessLevel, checks: ToolInfo[][]): Record<string, unknown> {
  const reason = reaches(level, "change")
    ? `${toolName} ${beyondOrdinary(checks.flat())}, and this connection may only look and make ordinary changes`
    : `Tool ${toolName} is not read-only and this connection is read-only`;
  return {
    success: false,
    error:
      `${reason}. It needs the ${levelNeeded(checks)} level. The relay's owner can change what this connection may do. ` +
      "Nothing was sent.",
  };
}

function beyondOrdinary(places: ToolInfo[]): string {
  if (places.some((tool) => isServerDispatcher(tool.name))) return "runs other tools";
  if (toolEffect(places) === "change") {
    return places.every((tool) => listedAsOrdinary(tool.name))
      ? "is not marked as an ordinary change by its server (upgrade that server)"
      : "is not on this relay's list of ordinary changes (if it should be, upgrade the relay)";
  }
  return EFFECT_MEANING.disrupt;
}

function wrongEffectTool(toolName: string, through: ToolEffect, effect: ToolEffect): Record<string, unknown> {
  return {
    success: false,
    refused: "wrong_tool",
    run_with: EFFECT_TOOLS[effect].name,
    error:
      `${toolName} ${EFFECT_MEANING[effect]}, so ${EFFECT_TOOLS[through].name} does not run it. ` +
      `Call it with ${EFFECT_TOOLS[effect].name}. Nothing was sent.`,
  };
}

/** Whether the caller signed in with OAuth, rather than presenting a bearer token */
function signedIn(scope: AgentScope): boolean {
  return scope.principal?.startsWith("oauth:") === true;
}

function legacyDispatcherRetired(toolName: string): Record<string, unknown> {
  return {
    success: false,
    refused: "retired_tool",
    error:
      `${toolName} is no longer available to signed-in connections. Refresh the connector's tools, then use ` +
      `${Object.values(EFFECT_TOOLS).map((tool) => tool.name).join(", ")}.`,
  };
}

// ---------------------------------------------------------------------------
// Relay Durable Object
// ---------------------------------------------------------------------------

/** Tells a relay its token no longer works, so reconnecting with it is pointless. */
const TOKEN_REPLACED_CLOSE_CODE = 4001;
/** "Service restart": a relay reconnects at once. */
const CONFIRMED_CLOSE_CODE = 1012;

function locationTokenResponse(locationId: string, locationName: string, token: string): Response {
  return Response.json({ location_id: locationId, location_name: locationName, token }, { status: 201 });
}

function locationNotFound(): Response {
  return Response.json({ error: "Location not found" }, { status: 404 });
}

export class RelayObject extends DurableObject<Env> implements RelayStub {
  /** location_id -> list of tools registered by that location */
  private locationTools = new Map<string, ToolInfo[]>();
  /** tool_name -> list of location_ids that provide it */
  private toolToLocations = new Map<string, string[]>();
  /** location_id -> active WebSocket for O(1) lookup */
  private locationWebSockets = new Map<string, WebSocket>();
  /** Homes linked with a code that nobody has confirmed yet */
  private heldLocations = new Set<string>();
  /** call_id -> pending promise waiting for a tool_result */
  private pending = new Map<string, PendingRequest>();
  /** location_id -> its local servers and their consoles; null for a relay without console targeting */
  private locationServers = new Map<string, RelayServer[] | null>();
  /** Whether in-memory state has been rebuilt from SQLite since last wake */
  private stateRebuilt = false;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    this.ctx.blockConcurrencyWhile(() => this.ensureTables());
  }

  // -------------------------------------------------------------------------
  // SQLite schema
  // -------------------------------------------------------------------------

  private get oauth() {
    return new OAuthState(this.ctx.storage, this.env);
  }

  private get homeCodes() {
    return new HomeCodes(this.ctx.storage);
  }

  async alarm() {
    await this.oauth.alarm();
  }

  private async ensureTables(): Promise<void> {
    this.oauth.initialize();
    this.homeCodes.initialize();
    this.ctx.storage.sql.exec(`
      CREATE TABLE IF NOT EXISTS locations (
        location_id TEXT PRIMARY KEY,
        location_name TEXT NOT NULL UNIQUE,
        relay_token_hash TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        last_seen INTEGER NOT NULL
      );
    `);
    this.ctx.storage.sql.exec(`
      CREATE TABLE IF NOT EXISTS location_tools (
        location_id TEXT NOT NULL,
        tool_name TEXT NOT NULL,
        title TEXT,
        description TEXT NOT NULL DEFAULT '',
        input_schema TEXT,
        annotations TEXT,
        server_origin TEXT,
        PRIMARY KEY (location_id, tool_name),
        FOREIGN KEY (location_id) REFERENCES locations(location_id)
      );
    `);
    this.ctx.storage.sql.exec(`
      CREATE TABLE IF NOT EXISTS agent_tokens (
        token_id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        token_hash TEXT NOT NULL UNIQUE,
        read_only INTEGER NOT NULL,
        locations TEXT,
        created_at INTEGER NOT NULL
      );
    `);
    // Preview tokens the worker issues for a change previewed on a server that
    // issued none, held by hash: single use, expiring, bound to the request.
    this.ctx.storage.sql.exec(`
      CREATE TABLE IF NOT EXISTS worker_preview_tokens (
        token_hash TEXT PRIMARY KEY,
        principal TEXT NOT NULL,
        digest TEXT NOT NULL,
        expires_at INTEGER NOT NULL,
        server_token TEXT
      );
    `);
    this.ensureColumn("location_tools", "title");
    // Console targeting: each tool's declared classification, and each
    // location's local servers with the consoles they serve (JSON; NULL for a
    // relay that predates console targeting).
    this.ensureColumn("location_tools", "permission_action");
    this.ensureColumn("location_tools", "risk");
    this.ensureColumn("locations", "servers");
    this.ensureColumn("locations", "pending_link");
    this.ensureColumn("worker_preview_tokens", "server_token");
  }

  private ensureColumn(table: "location_tools" | "locations" | "worker_preview_tokens", column: string): void {
    const columns = this.ctx.storage.sql.exec(`PRAGMA table_info(${table})`).toArray();
    if (!columns.some((existing) => existing.name === column)) {
      this.ctx.storage.sql.exec(`ALTER TABLE ${table} ADD COLUMN ${column} TEXT`);
    }
  }

  // -------------------------------------------------------------------------
  // In-memory state rebuild from SQLite
  // -------------------------------------------------------------------------

  private rebuildInMemoryState(): void {
    this.locationTools.clear();
    this.toolToLocations.clear();

    // Rebuild WebSocket map from hibernation-managed sockets.
    // getWebSockets() documents no iteration order, so a socket that was
    // replaced must be skipped rather than winning by enumeration order.
    this.locationWebSockets.clear();
    // No call reaches a device nobody has confirmed yet. Its home still counts as one: were it
    // left out, a call meant for it could go to another home, or skip the preview several need.
    this.heldLocations = new Set(
      this.ctx.storage.sql.exec(`SELECT location_id FROM locations WHERE pending_link IS NOT NULL`).toArray()
        .map((row) => row.location_id as string),
    );
    for (const ws of this.ctx.getWebSockets()) {
      try {
        const attachment = ws.deserializeAttachment() as { locationId?: string; superseded?: boolean } | null;
        if (attachment?.locationId && !attachment.superseded && !this.heldLocations.has(attachment.locationId)) {
          this.locationWebSockets.set(attachment.locationId, ws);
        }
      } catch {
        // skip websockets without valid attachment
      }
    }

    this.locationServers = new Map();
    for (const row of this.ctx.storage.sql.exec(`SELECT location_id, servers FROM locations`).toArray()) {
      this.locationServers.set(row.location_id as string, parseStoredServers(row.servers));
    }

    // Load all tools grouped by location
    const rows = this.ctx.storage.sql.exec(
      `SELECT lt.location_id, lt.tool_name, lt.title, lt.description, lt.input_schema, lt.annotations, lt.server_origin,
              lt.permission_action, lt.risk
       FROM location_tools lt
       JOIN locations l ON lt.location_id = l.location_id`,
    ).toArray();

    for (const row of rows) {
      const locationId = row.location_id as string;
      const tool: ToolInfo = {
        name: row.tool_name as string,
        description: (row.description as string) || "",
      };
      if (row.server_origin) {
        tool.serverOrigin = row.server_origin as string;
      }
      if (WORKER_OWNED_TOOL_NAMES.has(tool.name)) {
        continue;
      }

      if (row.title) {
        tool.title = row.title as string;
      }
      if (row.input_schema) {
        try {
          tool.inputSchema = JSON.parse(row.input_schema as string);
        } catch {
          // skip invalid schema
        }
      }
      if (row.annotations) {
        try {
          tool.annotations = JSON.parse(row.annotations as string) as ToolAnnotations;
        } catch {
          // skip invalid annotations
        }
      }
      if (row.permission_action) {
        tool.permission_action = row.permission_action as string;
      }
      if (row.risk) {
        tool.risk = row.risk as string;
      }

      // Add to locationTools
      if (!this.locationTools.has(locationId)) {
        this.locationTools.set(locationId, []);
      }
      this.locationTools.get(locationId)!.push(tool);

      // Add to toolToLocations
      if (!this.toolToLocations.has(tool.name)) {
        this.toolToLocations.set(tool.name, []);
      }
      const locs = this.toolToLocations.get(tool.name)!;
      if (!locs.includes(locationId)) {
        locs.push(locationId);
      }
    }

    this.stateRebuilt = true;
  }

  // -------------------------------------------------------------------------
  // HTTP fetch handler
  // -------------------------------------------------------------------------

  async fetch(request: Request): Promise<Response> {
    if (!this.stateRebuilt) {
      this.rebuildInMemoryState();
    }

    const url = new URL(request.url);
    const path = url.pathname;

    // The Worker forwards external URLs only for /ws and /api/*. Match
    // private paths literally, without decoding, suffix or header routing.
    if (path === "/_oauth/state" && request.method === "POST") {
      return this.oauth.command(await request.json<OAuthAction>());
    }
    if (path === "/_oauth/mcp" && request.method === "POST") {
      const key = request.headers.get("X-OAuth-Grant") ?? "";
      return this.handleMcp(request, this.oauth.scope(key));
    }
    if (path === "/_home/of" && request.method === "POST") {
      return jsonResponse(this.homeOf(await request.text()));
    }
    if (path.startsWith("/api/oauth/")) {
      return this.oauth.admin(request, value => this.resolveLocationIds(value));
    }
    if (path === "/ws") {
      return this.handleWebSocketUpgrade(request);
    }
    if (path === "/mcp" && request.method === "POST") {
      return this.handleMcp(request, await this.resolveAgentScope(request));
    }
    if (path === "/api/locations" && request.method === "GET") {
      return this.handleGetLocations();
    }
    if (path === "/api/locations/token" && request.method === "POST") {
      return this.handleGenerateToken(request);
    }
    if (path === "/api/home-codes" && request.method === "POST") {
      return this.handleCreateHomeCode(request);
    }
    if (path.startsWith("/api/home-codes/")) {
      return this.handleHomeCode(request.method, path.slice("/api/home-codes/".length));
    }
    if (path === "/enroll" && request.method === "POST") {
      return this.handleEnroll(request);
    }
    if (path.startsWith("/api/locations/") && request.method === "DELETE") {
      return this.handleDeleteLocation(decodeURIComponent(path.slice("/api/locations/".length)));
    }
    if (path === "/api/agent-tokens" && request.method === "GET") {
      return this.handleListAgentTokens();
    }
    if (path === "/api/agent-tokens" && request.method === "POST") {
      return this.handleCreateAgentToken(request);
    }
    if (path.startsWith("/api/agent-tokens/") && request.method === "DELETE") {
      return this.handleDeleteAgentToken(decodeURIComponent(path.slice("/api/agent-tokens/".length)));
    }
    if (path === "/tools" && request.method === "GET") {
      return this.handleGetTools();
    }

    return new Response("Not found", { status: 404 });
  }

  /** The home a relay token belongs to, by the token's hash. It is waiting until someone confirms it. */
  private homeOf(tokenHash: string): { location_id: string; waiting: boolean } | null {
    const row = this.ctx.storage.sql.exec(
      `SELECT location_id, pending_link IS NOT NULL AS waiting FROM locations WHERE relay_token_hash = ?`, tokenHash,
    ).toArray()[0];
    return row ? { location_id: String(row.location_id), waiting: Boolean(row.waiting) } : null;
  }

  // -------------------------------------------------------------------------
  // WebSocket upgrade
  // -------------------------------------------------------------------------

  private async handleWebSocketUpgrade(request: Request): Promise<Response> {
    const upgradeHeader = request.headers.get("Upgrade");
    if (!upgradeHeader || upgradeHeader.toLowerCase() !== "websocket") {
      return new Response("Expected WebSocket upgrade", { status: 426 });
    }

    // Pre-authenticate: require a valid Bearer token that matches a registered location
    const token = extractBearerToken(request);
    if (!token) {
      return new Response("Unauthorized: missing Bearer token", { status: 401 });
    }

    const tokenHash = await hashToken(token);
    const rows = this.ctx.storage.sql.exec(
      `SELECT location_id FROM locations WHERE relay_token_hash = ?`,
      tokenHash,
    ).toArray();

    if (rows.length === 0) {
      return new Response("Unauthorized: invalid relay token", { status: 401 });
    }

    const pair = new WebSocketPair();
    const [client, server] = [pair[0], pair[1]];

    // Accept with hibernation API
    this.ctx.acceptWebSocket(server);

    return new Response(null, {
      status: 101,
      webSocket: client,
    });
  }

  // -------------------------------------------------------------------------
  // MCP handler
  // -------------------------------------------------------------------------

  private async handleMcp(request: Request, scope: AgentScope | null): Promise<Response> {
    // Authenticate before reading the body, so an unauthenticated caller
    // learns nothing from parse errors.
    if (!scope) {
      return new Response("Unauthorized", { status: 401 });
    }

    const protocolVersion = request.headers.get(MCP_PROTOCOL_VERSION_HEADER) ?? MCP_DEFAULT_PROTOCOL_VERSION;
    if (!MCP_SUPPORTED_PROTOCOL_VERSIONS.includes(protocolVersion)) {
      return jsonResponse({
        jsonrpc: "2.0",
        id: null,
        error: { code: -32600, message: `Unsupported ${MCP_PROTOCOL_VERSION_HEADER}` },
      }, 400);
    }

    let body: JsonRpcRequest;
    try {
      body = (await request.json()) as JsonRpcRequest;
    } catch {
      return jsonResponse({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } }, 400);
    }

    try {
      const mode = this.env.TOOL_REGISTRATION_MODE || "lazy";
      const result = await handleMcpRequest(body, this, mode, scope);
      if (result === null) {
        return new Response(null, { status: 202 });
      }
      return new Response(JSON.stringify(result), {
        headers: { "Content-Type": "application/json" },
      });
    } catch {
      return new Response(JSON.stringify({ error: "Invalid request" }), {
        status: 400,
        headers: { "Content-Type": "application/json" },
      });
    }
  }

  // -------------------------------------------------------------------------
  // Admin: GET /api/locations
  // -------------------------------------------------------------------------

  private handleGetLocations(): Response {
    const rows = this.ctx.storage.sql.exec(
      `SELECT location_id, location_name, created_at, last_seen, pending_link FROM locations ORDER BY location_name`,
    ).toArray();

    const view = this.consoleView(FULL_AGENT_SCOPE);
    const problems = configurationProblems(view.slots, view.mode, view.locations);

    // Determine which locations are currently connected via WebSocket
    const connectedLocationIds = new Set<string>();
    for (const ws of this.ctx.getWebSockets()) {
      try {
        const attachment = ws.deserializeAttachment() as { locationId?: string; superseded?: boolean } | null;
        if (attachment?.locationId && !attachment.superseded) {
          connectedLocationIds.add(attachment.locationId);
        }
      } catch {
        // skip websockets without valid attachment
      }
    }

    const locations = rows.map((row) => ({
      location_id: row.location_id as string,
      location_name: row.location_name as string,
      created_at: row.created_at as number,
      last_seen: row.last_seen as number,
      connected: connectedLocationIds.has(row.location_id as string),
      // The home code link an administrator still has to confirm; bots cannot reach this home until then.
      awaiting_confirmation: (row.pending_link as string | null) ?? null,
      // The consoles it serves and anything stopping a call reaching them, as
      // a token that sees every location finds them.
      consoles: describeConsoles(view.slots.filter((slot) => slot.locationId === row.location_id)),
      configuration_problems: problems.get(row.location_id as string) ?? [],
    }));

    return new Response(JSON.stringify({ locations, console_mode: view.mode, admin_api: ADMIN_API }), {
      headers: { "Content-Type": "application/json" },
    });
  }

  // -------------------------------------------------------------------------
  // Admin: POST /api/locations/token
  // -------------------------------------------------------------------------

  private async handleGenerateToken(request: Request): Promise<Response> {
    let body: Record<string, unknown>;
    try {
      body = (await request.json()) as Record<string, unknown>;
    } catch {
      return new Response(JSON.stringify({ error: "Invalid JSON body" }), {
        status: 400,
        headers: { "Content-Type": "application/json" },
      });
    }

    // An id names the location whatever it is called now: a relay can rename it.
    if (body.location_id !== undefined) {
      return this.replaceLocationToken(body.location_id);
    }

    const locationName = body.location_name as string | undefined;
    if (!locationName || typeof locationName !== "string") {
      return new Response(JSON.stringify({ error: "Missing location_name" }), {
        status: 400,
        headers: { "Content-Type": "application/json" },
      });
    }

    if (locationName.length > MAX_LOCATION_NAME_LENGTH) {
      return new Response(
        JSON.stringify({ error: `location_name exceeds maximum length of ${MAX_LOCATION_NAME_LENGTH} characters` }),
        { status: 400, headers: { "Content-Type": "application/json" } },
      );
    }

    const token = generateToken();
    const tokenHash = await hashToken(token);
    const locationId = crypto.randomUUID();
    const now = Date.now();

    this.ctx.storage.sql.exec(
      `INSERT INTO locations (location_id, location_name, relay_token_hash, created_at, last_seen)
       VALUES (?, ?, ?, ?, ?)
       ON CONFLICT(location_name) DO UPDATE SET
         relay_token_hash = excluded.relay_token_hash,
         last_seen = excluded.last_seen`,
      locationId,
      locationName,
      tokenHash,
      now,
      now,
    );

    // When the conflict fires, the original location_id is preserved.
    // Query back the actual ID so the response is correct.
    const rows = this.ctx.storage.sql.exec(
      `SELECT location_id FROM locations WHERE location_name = ?`,
      locationName,
    ).toArray();
    const actualLocationId = (rows[0]?.location_id as string) || locationId;
    this.homeCodes.void(locationName, actualLocationId);
    this.homeCodes.release(actualLocationId);
    this.retireSockets(actualLocationId, null, TOKEN_REPLACED_CLOSE_CODE, "relay token replaced");
    return locationTokenResponse(actualLocationId, locationName, token);
  }

  private async replaceLocationToken(locationId: unknown): Promise<Response> {
    const token = generateToken();
    const tokenHash = await hashToken(token);
    const row = typeof locationId === "string"
      ? this.ctx.storage.sql.exec(
        `UPDATE locations SET relay_token_hash = ? WHERE location_id = ? RETURNING location_id, location_name`,
        tokenHash,
        locationId,
      ).toArray()[0]
      : undefined;
    if (!row) return locationNotFound();
    this.homeCodes.void(String(row.location_name), String(row.location_id));
    this.homeCodes.release(String(row.location_id));
    this.retireSockets(String(row.location_id), null, TOKEN_REPLACED_CLOSE_CODE, "relay token replaced");
    return locationTokenResponse(String(row.location_id), String(row.location_name), token);
  }

  // -------------------------------------------------------------------------
  // Home codes: POST /api/home-codes (admin) and POST /enroll (the container)
  // -------------------------------------------------------------------------

  /** A code for a name that is taken replaces that home's token, so it must be asked for. */
  private async handleCreateHomeCode(request: Request): Promise<Response> {
    const body = await request.json<Record<string, unknown>>().catch(() => null);
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      return Response.json({ error: "Invalid JSON body" }, { status: 400 });
    }
    const { location_name: given, replace = false } = body;
    // Exactly as given: a location's name can start or end with a space, and is another's without it.
    const name = typeof given === "string" ? given : "";
    if (!name.trim() || name.length > MAX_LOCATION_NAME_LENGTH || typeof replace !== "boolean") {
      return Response.json(
        { error: `Give a location_name of 1-${MAX_LOCATION_NAME_LENGTH} characters; replace must be true or false` },
        { status: 400 },
      );
    }
    const taken = this.ctx.storage.sql.exec(
      `SELECT location_id FROM locations WHERE location_name = ?`, name,
    ).toArray()[0];
    if (taken && !replace) {
      return Response.json(
        { error: "A location with this name exists. Send replace: true to disconnect it and link a new device.", exists: true },
        { status: 409 },
      );
    }
    const made = await this.homeCodes.create(name, taken ? String(taken.location_id) : null);
    return Response.json(
      { ...made, location_name: name, replaces: taken !== undefined },
      { status: 201, headers: { "Cache-Control": "no-store" } },
    );
  }

  /** GET /:id says what became of a code; POST /:id/confirm and /:id/reject decide about the home that used it. */
  private async handleHomeCode(method: string, path: string): Promise<Response> {
    const [id, action, extra] = path.split("/");
    const status = extra === undefined ? this.homeCodes.status(id) : null;
    if (!status) return Response.json({ error: "Home code not found" }, { status: 404 });
    if (method === "GET" && action === undefined) return Response.json(status);
    if (method === "POST" && action === "confirm") {
      const home = this.homeCodes.confirm(id);
      if (!home) {
        return Response.json({ error: "No home is waiting to be confirmed for this code" }, { status: 409 });
      }
      // The device reconnects by itself, and what it says then is kept.
      this.retireSockets(home, null, CONFIRMED_CLOSE_CODE, "confirmed; register again");
      this.rebuildInMemoryState();
      return Response.json({ confirmed: true });
    }
    if (method === "POST" && action === "reject") {
      const home = await this.homeCodes.reject(id);
      if (home === "changed") {
        return Response.json({ error: "The home that used this code was confirmed or changed since" }, { status: 409 });
      }
      if (home?.remove) return this.handleDeleteLocation(home.location_id);
      if (home) {
        this.retireSockets(home.location_id, null, TOKEN_REPLACED_CLOSE_CODE, "link refused");
        this.rebuildInMemoryState();
      }
      return new Response(null, { status: 204 });
    }
    return Response.json({ error: "Not found" }, { status: 404 });
  }

  private async handleEnroll(request: Request): Promise<Response> {
    if (!this.homeCodes.admit(request.headers.get("X-Client-Address") ?? "unknown")) {
      return Response.json({ error: "too_many_attempts" }, { status: 429, headers: { "Retry-After": "60" } });
    }
    const body = await request.json<Record<string, unknown>>().catch(() => null);
    const home = await this.homeCodes.redeem(body?.code, body?.token);
    // One answer for an unknown, used or expired code.
    if (!home) return Response.json({ error: "code_not_accepted" }, { status: 403 });
    if (home.replaced) {
      this.retireSockets(home.location_id, null, TOKEN_REPLACED_CLOSE_CODE, "relay token replaced");
    }
    this.rebuildInMemoryState();
    const { location_id, location_name, token } = home;
    return Response.json({ location_id, location_name, token }, { status: 201, headers: { "Cache-Control": "no-store" } });
  }

  // -------------------------------------------------------------------------
  // Admin: DELETE /api/locations/:id
  // -------------------------------------------------------------------------

  /**
   * Forget a location: its token, connection and catalog. A grant or agent
   * token scoped to it keeps the dead id, so it never widens to the others.
   */
  private handleDeleteLocation(locationId: string): Response {
    const known = this.ctx.storage.sql.exec(
      `SELECT location_name FROM locations WHERE location_id = ?`, locationId,
    ).toArray()[0];
    if (!known) return locationNotFound();
    this.homeCodes.void(String(known.location_name), locationId);
    this.ctx.storage.sql.exec(`DELETE FROM location_tools WHERE location_id = ?`, locationId);
    this.ctx.storage.sql.exec(`DELETE FROM locations WHERE location_id = ?`, locationId);
    this.retireSockets(locationId, null, TOKEN_REPLACED_CLOSE_CODE, "location removed");
    this.rebuildInMemoryState();
    return new Response(null, { status: 204 });
  }

  // -------------------------------------------------------------------------
  // Agent authorization
  // -------------------------------------------------------------------------

  /**
   * The static AGENT_TOKEN keeps full access. Any other bearer must match a
   * scoped agent token minted through /api/agent-tokens. Returns null when the
   * request carries neither.
   */
  async resolveAgentScope(request: Request): Promise<AgentScope | null> {
    if (this.env.AGENT_TOKEN && validateBearerToken(request, this.env.AGENT_TOKEN)) {
      return FULL_AGENT_SCOPE;
    }

    const token = extractBearerToken(request);
    if (!token) {
      return null;
    }

    const rows = this.ctx.storage.sql.exec(
      `SELECT token_id, read_only, locations FROM agent_tokens WHERE token_hash = ?`,
      await hashToken(token),
    ).toArray();
    if (rows.length === 0) {
      return null;
    }

    const locations = rows[0].locations === null ? null : (JSON.parse(rows[0].locations as string) as string[]);
    return { level: levelFrom(rows[0].read_only), locations, principal: `agent:${rows[0].token_id as string}` };
  }

  // -------------------------------------------------------------------------
  // Admin: /api/agent-tokens
  // -------------------------------------------------------------------------

  private handleListAgentTokens(): Response {
    const rows = this.ctx.storage.sql.exec(
      `SELECT token_id, name, read_only, locations, created_at FROM agent_tokens ORDER BY name`,
    ).toArray();

    const agentTokens = rows.map((row) => ({
      token_id: row.token_id as string,
      name: row.name as string,
      ...accessAnswer(levelFrom(row.read_only)),
      locations: row.locations === null ? null : (JSON.parse(row.locations as string) as string[]),
      created_at: row.created_at as number,
    }));

    return jsonResponse({ agent_tokens: agentTokens });
  }

  private async handleCreateAgentToken(request: Request): Promise<Response> {
    let body: Record<string, unknown>;
    try {
      body = (await request.json()) as Record<string, unknown>;
    } catch {
      return jsonResponse({ error: "Invalid JSON body" }, 400);
    }
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      return jsonResponse({ error: "Invalid JSON body" }, 400);
    }

    const name = body.name;
    if (typeof name !== "string" || name.length === 0) {
      return jsonResponse({ error: "Missing name" }, 400);
    }
    if (name.length > MAX_AGENT_TOKEN_NAME_LENGTH) {
      return jsonResponse({ error: `name exceeds maximum length of ${MAX_AGENT_TOKEN_NAME_LENGTH} characters` }, 400);
    }

    // A null read_only has always meant the default. A null level names no level, so it is refused.
    const wanted = { level: body.level, read_only: body.read_only ?? undefined };
    const valid = requestedLevel(wanted);
    if ("error" in valid) {
      return jsonResponse({ error: valid.error }, 400);
    }

    let locationIds: string[] | null = null;
    if (body.locations !== undefined && body.locations !== null) {
      const resolved = this.resolveLocationIds(body.locations);
      if ("error" in resolved) {
        return jsonResponse({ error: resolved.error }, 400);
      }
      locationIds = resolved.ids;
    }

    const token = generateToken();
    const tokenHash = await hashToken(token);
    const tokenId = crypto.randomUUID();
    const locationsJson = locationIds === null ? null : JSON.stringify(locationIds);

    // Read after the last wait, so nothing changes it before the write below.
    const [existing] = this.ctx.storage.sql.exec(`SELECT read_only FROM agent_tokens WHERE name = ?`, name).toArray();
    const asked = requestedLevel(wanted, existing ? levelFrom(existing.read_only) : null);
    // A token only looks unless the caller asks for more.
    const level = ("level" in asked && asked.level) || "look";

    // Minting an existing name rotates its secret and replaces its scope.
    this.ctx.storage.sql.exec(
      `INSERT INTO agent_tokens (token_id, name, token_hash, read_only, locations, created_at)
       VALUES (?, ?, ?, ?, ?, ?)
       ON CONFLICT(name) DO UPDATE SET
         token_hash = excluded.token_hash,
         read_only = excluded.read_only,
         locations = excluded.locations`,
      tokenId,
      name,
      tokenHash,
      storedLevel(level),
      locationsJson,
      Date.now(),
    );

    const rows = this.ctx.storage.sql.exec(
      `SELECT token_id FROM agent_tokens WHERE name = ?`,
      name,
    ).toArray();

    return jsonResponse(
      {
        token_id: (rows[0]?.token_id as string) || tokenId,
        name,
        ...accessAnswer(level),
        locations: locationIds,
        token,
      },
      201,
    );
  }

  private handleDeleteAgentToken(idOrName: string): Response {
    // A token ID wins over a name, so a token named after another token's ID
    // cannot redirect a revocation.
    const tokenId = this.lookupByIdThenName(
      `SELECT token_id AS id FROM agent_tokens WHERE token_id = ?`,
      `SELECT token_id AS id FROM agent_tokens WHERE name = ?`,
      idOrName,
    );
    if (tokenId === null) {
      return jsonResponse({ error: "Agent token not found" }, 404);
    }
    this.ctx.storage.sql.exec(`DELETE FROM agent_tokens WHERE token_id = ?`, tokenId);
    return new Response(null, { status: 204 });
  }

  /** Match an exact ID first and fall back to a name only when no ID matches */
  private lookupByIdThenName(byId: string, byName: string, value: string): string | null {
    for (const query of [byId, byName]) {
      const rows = this.ctx.storage.sql.exec(query, value).toArray();
      if (rows.length > 0) {
        return rows[0].id as string;
      }
    }
    return null;
  }

  /** Resolve location IDs or names to registered location IDs */
  private resolveLocationIds(value: unknown): { ids: string[] } | { error: string } {
    if (!Array.isArray(value) || value.length === 0) {
      return { error: "locations must be a non-empty array of location IDs or names" };
    }

    const ids: string[] = [];
    for (const entry of value) {
      if (typeof entry !== "string" || entry.length === 0) {
        return { error: "locations must be a non-empty array of location IDs or names" };
      }
      // An ID wins over a name, so a location named after another location's
      // ID cannot widen or move the scope.
      const id = this.lookupByIdThenName(
        `SELECT location_id AS id FROM locations WHERE location_id = ?`,
        `SELECT location_id AS id FROM locations WHERE location_name = ?`,
        entry,
      );
      if (id === null) {
        return { error: `Unknown location: ${entry}` };
      }
      if (!ids.includes(id)) {
        ids.push(id);
      }
    }
    return { ids };
  }

  // -------------------------------------------------------------------------
  // Internal: GET /tools
  // -------------------------------------------------------------------------

  private handleGetTools(): Response {
    const tools = this.getAggregatedTools();
    return new Response(JSON.stringify({ tools }), {
      headers: { "Content-Type": "application/json" },
    });
  }

  // -------------------------------------------------------------------------
  // WebSocket Hibernation API handlers
  // -------------------------------------------------------------------------

  async webSocketMessage(ws: WebSocket, message: string | ArrayBuffer): Promise<void> {
    const raw = typeof message === "string" ? message : new TextDecoder().decode(message);

    let parsed: InboundMessage;
    try {
      parsed = JSON.parse(raw) as InboundMessage;
    } catch {
      this.sendWs(ws, { type: "error", message: "Invalid JSON", code: "PARSE_ERROR" });
      return;
    }

    switch (parsed.type) {
      case "register":
        await this.handleRegister(ws, parsed as RegisterMessage);
        break;
      case "tool_result":
        this.handleToolResult(ws, parsed as ToolCallResponse);
        break;
      case "resource_result":
        // Same shape and pending-call bookkeeping as a tool result.
        this.handleToolResult(ws, parsed as unknown as ToolCallResponse);
        break;
      case "catalog_update":
        this.handleCatalogUpdate(ws, parsed as CatalogUpdateMessage);
        break;
      case "heartbeat":
        this.sendWs(ws, { type: "heartbeat_ack" });
        break;
      default:
        this.sendWs(ws, {
          type: "error",
          message: `Unknown message type: ${(parsed as Record<string, unknown>).type}`,
          code: "UNKNOWN_TYPE",
        });
    }
  }

  async webSocketClose(ws: WebSocket, code: number, reason: string, wasClean: boolean): Promise<void> {
    this.cleanupWebSocket(ws);
  }

  async webSocketError(ws: WebSocket, error: unknown): Promise<void> {
    this.cleanupWebSocket(ws);
  }

  // -------------------------------------------------------------------------
  // WebSocket message handlers
  // -------------------------------------------------------------------------

  private async handleRegister(ws: WebSocket, msg: RegisterMessage): Promise<void> {
    // Validate protocol version
    if (msg.protocol_version !== PROTOCOL_VERSION) {
      this.sendWs(ws, {
        type: "error",
        message: `Unsupported protocol version: ${msg.protocol_version}, expected ${PROTOCOL_VERSION}`,
        code: "PROTOCOL_MISMATCH",
      });
      return;
    }

    // Validate location name
    if (msg.location_name && msg.location_name.length > MAX_LOCATION_NAME_LENGTH) {
      this.sendWs(ws, {
        type: "error",
        message: `location_name exceeds maximum length of ${MAX_LOCATION_NAME_LENGTH} characters`,
        code: "INVALID_INPUT",
      });
      return;
    }

    // Hash the incoming token and look up matching location
    const incomingHash = await hashToken(msg.token);

    const rows = this.ctx.storage.sql.exec(
      `SELECT location_id, location_name, relay_token_hash, pending_link FROM locations WHERE relay_token_hash = ?`,
      incomingHash,
    ).toArray();

    if (rows.length === 0) {
      this.sendWs(ws, {
        type: "error",
        message: "Invalid relay token",
        code: "AUTH_FAILED",
      });
      return;
    }

    const locationId = rows[0].location_id as string;
    const storedName = rows[0].location_name as string;
    const now = Date.now();
    // A relay may rename its own location, but never to a name another one has.
    const nameTaken = Boolean(msg.location_name) && this.ctx.storage.sql.exec(
      `SELECT 1 FROM locations WHERE location_name = ? AND location_id <> ?`, msg.location_name, locationId,
    ).toArray().length > 0;
    // Nor before someone has confirmed the device: refusing it must leave the home as it was.
    const held = Boolean(rows[0].pending_link);
    const locationName = nameTaken || held ? storedName : msg.location_name || storedName;

    // Update last_seen and location_name (relay client may update its name)
    this.ctx.storage.sql.exec(
      `UPDATE locations SET last_seen = ?, location_name = ? WHERE location_id = ?`,
      now,
      locationName,
      locationId,
    );

    if (locationName !== storedName) this.homeCodes.void(locationName, locationId);

    this.storeCatalog(locationId, msg);

    // Attach location_id to the WebSocket before rebuilding so this socket is
    // identifiable and can be preferred over any superseded connection.
    ws.serializeAttachment({ locationId, locationName });

    // Retire any other socket still bound to this location so a later
    // in-memory rebuild cannot route calls back to a stale connection.
    this.retireSockets(locationId, ws, 1000, "superseded by a newer registration");

    // Rebuild in-memory state
    this.rebuildInMemoryState();

    // Cache the WebSocket for O(1) lookup
    if (!this.heldLocations.has(locationId)) this.locationWebSockets.set(locationId, ws);

    // Send confirmation
    const response: RegisteredMessage = {
      type: "registered",
      location_id: locationId,
      location_name: locationName,
    };
    this.sendWs(ws, response);
  }

  private handleToolResult(ws: WebSocket, msg: ToolCallResponse): void {
    const pending = this.pending.get(msg.call_id);
    if (!pending) {
      // Stale or duplicate result, ignore
      return;
    }

    // Verify the sender is the location that received the original tool_call
    try {
      const attachment = ws.deserializeAttachment() as { locationId?: string } | null;
      if (attachment?.locationId && attachment.locationId !== pending.locationId) {
        // Result from a different location than expected — reject it
        return;
      }
    } catch {
      // No attachment — unregistered WebSocket, ignore
      return;
    }

    clearTimeout(pending.timeout);
    this.pending.delete(msg.call_id);

    if (msg.error) {
      pending.reject(new Error(msg.error));
    } else {
      pending.resolve(msg.result);
    }
  }

  private handleCatalogUpdate(ws: WebSocket, msg: CatalogUpdateMessage): void {
    const attachment = ws.deserializeAttachment() as { locationId?: string; superseded?: boolean } | null;
    // A message can still be on its way from a connection that was replaced or refused.
    if (attachment?.superseded) return;
    if (!attachment?.locationId) {
      this.sendWs(ws, {
        type: "error",
        message: "Must register before sending catalog updates",
        code: "NOT_REGISTERED",
      });
      return;
    }

    const locationId = attachment.locationId;

    this.storeCatalog(locationId, msg);

    // Rebuild in-memory state
    this.rebuildInMemoryState();

    // Update last_seen
    this.ctx.storage.sql.exec(
      `UPDATE locations SET last_seen = ? WHERE location_id = ?`,
      Date.now(),
      locationId,
    );
  }

  /**
   * Replace a location's tools and servers. A relay that announces console
   * targeting registers its servers; one that does not is stored with none,
   * so each of its servers is one console named after the location. A tool
   * name served by two servers at one location is kept for the first only,
   * and the second server is marked unusable: the worker could not say which
   * console a call by that name reaches.
   */
  private storeCatalog(locationId: string, msg: RegisterMessage | CatalogUpdateMessage): void {
    // Nothing a device says is kept before someone has confirmed it. It registers again after that.
    const [row] = this.ctx.storage.sql.exec(`SELECT pending_link FROM locations WHERE location_id = ?`, locationId).toArray();
    if (row?.pending_link) return;

    const targeting = Array.isArray(msg.capabilities) && msg.capabilities.includes(CONSOLE_TARGETING_CAPABILITY);
    const resources = Array.isArray(msg.capabilities) && msg.capabilities.includes(RESOURCES_CAPABILITY);
    const servers = targeting ? sanitizeServers(msg.servers, resources) : null;
    const tools = Array.isArray(msg.tools) ? msg.tools : [];

    this.ctx.storage.sql.exec(`DELETE FROM location_tools WHERE location_id = ?`, locationId);
    const stored = new Map<string, string>();
    for (const tool of tools) {
      const origin = toolServerOrigin(tool) || "";
      const owner = stored.get(tool.name);
      if (owner !== undefined) {
        const clash = servers?.find((server) => server.server === origin && origin !== owner);
        if (clash) {
          clash.error =
            `it serves ${tool.name}, which server ${owner || "(unnamed)"} at this location serves too; ` +
            "run one multi-console server for these consoles instead";
          clash.consoles = null;
          delete clash.resources;
        }
        continue;
      }
      stored.set(tool.name, origin);
      this.ctx.storage.sql.exec(
        `INSERT INTO location_tools
           (location_id, tool_name, title, description, input_schema, annotations, server_origin, permission_action, risk)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        locationId,
        tool.name,
        tool.title || null,
        tool.description || "",
        toolInputSchema(tool) ? JSON.stringify(toolInputSchema(tool)) : null,
        tool.annotations ? JSON.stringify(tool.annotations) : null,
        origin || null,
        typeof tool.permission_action === "string" ? tool.permission_action : null,
        typeof tool.risk === "string" ? tool.risk : null,
      );
    }
    this.ctx.storage.sql.exec(
      `UPDATE locations SET servers = ? WHERE location_id = ?`,
      servers === null ? null : JSON.stringify(servers),
      locationId,
    );
  }

  private cleanupWebSocket(ws: WebSocket): void {
    try {
      const attachment = ws.deserializeAttachment() as { locationId?: string } | null;
      if (attachment?.locationId) {
        // Remove from WebSocket cache -- location is no longer routable.
        // Only clear the binding when this socket is still the active route:
        // a superseded connection closing late must not remove its replacement.
        // In-memory tool state stays (tools are still in SQLite) so the
        // location will become routable again when it reconnects.
        if (this.locationWebSockets.get(attachment.locationId) === ws) {
          this.locationWebSockets.delete(attachment.locationId);
        }
      }
    } catch {
      // No attachment, nothing to clean up
    }
  }

  /**
   * Mark every registered socket for a location, except the current one if
   * there is one, as superseded and close it. The attachment is durable
   * across hibernation, so a later
   * rebuildInMemoryState() will not resurrect the stale connection as the
   * active route.
   */
  private retireSockets(locationId: string, current: WebSocket | null, code: number, reason: string): void {
    // Unroutable at once: the close event of a retired socket arrives later.
    if (!current) this.locationWebSockets.delete(locationId);
    for (const ws of this.ctx.getWebSockets()) {
      if (ws === current) {
        continue;
      }
      try {
        const attachment = ws.deserializeAttachment() as { locationId?: string } | null;
        if (attachment?.locationId !== locationId) {
          continue;
        }
        ws.serializeAttachment({ ...attachment, locationId, superseded: true });
        try {
          ws.close(code, reason);
        } catch {
          // Socket may already be closing.
        }
      } catch {
        // No attachment, not a registered socket for this location.
      }
    }
  }

  // -------------------------------------------------------------------------
  // RelayStub interface implementation
  // -------------------------------------------------------------------------

  async getToolList(mode: string, scope: AgentScope = FULL_AGENT_SCOPE): Promise<ToolInfo[]> {
    const metaTools = this.metaTools(scope);
    if (mode === "lazy" || mode === "meta_only") {
      return metaTools;
    }

    // eager mode: the worker's own meta-tools, then every deduplicated tool
    // the caller can reach. The catalog holds no tool with a worker-owned
    // name, so each meta-tool is listed once, with the worker's schema.
    return [...metaTools, ...this.getAggregatedTools(scope)];
  }

  /** The worker's meta-tools; with more than one console in view the timeline names its consoles. */
  private metaTools(scope: AgentScope): ToolInfo[] {
    const view = this.consoleView(scope);
    const tools = META_TOOLS.filter((tool) => reaches(scope.level, toolEffect([tool])));
    if (view.mode !== "multi") return tools;
    const handles = [...new Set(view.slots.filter(hasEvidenceTool).map((slot) => slot.console))];
    return tools.map((tool) =>
      tool === META_TOOL_LOCATION_TIMELINE ? withConsoleArgument(tool, handles, "read") : tool,
    );
  }

  async handleToolCall(
    toolName: string,
    args: Record<string, unknown>,
    scope: AgentScope = FULL_AGENT_SCOPE,
  ): Promise<Record<string, unknown> | AggregatedResponse> {
    // Handle meta-tools
    if (toolName === "unifi_tool_index") {
      return this.handleToolIndex(args, scope);
    }
    if (toolName === META_TOOL_READ.name) {
      return args.calls === undefined ? this.handleExecute(args, scope, "read") : this.handleReads(args, scope);
    }
    if (toolName === META_TOOL_CHANGE.name) {
      return this.handleExecute(args, scope, "change");
    }
    if (toolName === META_TOOL_DISRUPT.name) {
      return this.handleExecute(args, scope, "disrupt");
    }
    if (toolName === LEGACY_EXECUTE || toolName === LEGACY_BATCH) {
      // A signed-in client that may write chose its permissions per listed
      // tool, so nothing unlisted runs a write for it.
      if (signedIn(scope) && reaches(scope.level, "change")) return legacyDispatcherRetired(toolName);
      return toolName === LEGACY_EXECUTE ? this.handleExecute(args, scope) : this.handleBatch(args, scope);
    }
    if (toolName === "unifi_location_timeline") {
      return this.handleLocationTimeline(args, scope);
    }

    // Direct tool call (eager mode)
    return this.routeToolCall(toolName, args, scope);
  }

  /**
   * The fixed resources the caller can read. With one console in view, each
   * by its own URI, as its server lists it. With more than one, each once per
   * console that serves it, under that console's URI (Core's rule).
   */
  async listResources(scope: AgentScope = FULL_AGENT_SCOPE): Promise<McpResource[]> {
    const { view, entries } = this.resourceSlots(scope);
    const listed = new Map<string, McpResource>();
    for (const { slot, resources } of entries) {
      if (configurationProblem([slot], view.mode, view.slots) !== null) continue;
      for (const resource of resources) {
        if (resource.template) continue;
        const multi = view.mode === "multi";
        const uri = multi ? consoleResourceUri(resource.uri, slot.console) : resource.uri;
        if (!listed.has(uri)) listed.set(uri, presentResource(resource, uri, multi ? slot.console : null));
      }
    }
    return [...listed.values()];
  }

  /**
   * The resource templates the caller can read. With more than one console in
   * view every resource, fixed or not, is one template naming {console}, as
   * the MCP servers list theirs.
   */
  async listResourceTemplates(scope: AgentScope = FULL_AGENT_SCOPE): Promise<McpResourceTemplate[]> {
    const { view, entries } = this.resourceSlots(scope);
    const listed = new Map<string, McpResourceTemplate>();
    for (const { slot, resources } of entries) {
      if (configurationProblem([slot], view.mode, view.slots) !== null) continue;
      for (const resource of resources) {
        if (view.mode === "single" && !resource.template) continue;
        const uriTemplate = view.mode === "multi" ? consoleResourceUri(resource.uri, CONSOLE_URI_VARIABLE) : resource.uri;
        if (listed.has(uriTemplate)) continue;
        const { uri: _uri, ...rest } = presentResource(resource, uriTemplate, null);
        listed.set(uriTemplate, { uriTemplate, ...rest });
      }
    }
    return [...listed.values()];
  }

  /**
   * Read one resource from the console its URI names, resolved with Core's
   * rule before anything is sent: with one console in view a URI may name it
   * or not; with more than one it must name a console the caller can see that
   * serves the resource. A resource is a read, so every access level may read
   * it. The local server gets the URI it serves itself: naming the console
   * when it serves several, its own URI otherwise.
   */
  async readResource(uri: unknown, scope: AgentScope = FULL_AGENT_SCOPE): Promise<{ contents: unknown[] }> {
    let own: string;
    let named: string | null;
    try {
      ({ uri: own, console: named } = splitConsoleResourceUri(uri));
    } catch (error) {
      if (error instanceof TargetRefused) throw refusedRead(error.code, error.message);
      throw error;
    }
    const { view, entries } = this.resourceSlots(scope);
    const candidates = entries
      .filter(({ resources }) => resources.some((resource) => servesResource(resource, own)))
      .map(({ slot }) => slot);
    if (candidates.length === 0) {
      throw new ResourceReadError(-32002, "Resource not found: no console this token can see serves it");
    }
    let slot: ConsoleSlot;
    if (view.mode === "single" && named === null) {
      const problem = configurationProblem(candidates, "single", view.slots);
      if (problem !== null) throw refusedRead("console_configuration", problem.message);
      [slot] = candidates;
    } else {
      const registry = routingRegistry(candidates, view.mode, view.slots);
      if (!("handles" in registry)) throw refusedRead("console_configuration", registry.message);
      try {
        slot = registry.get(resolveResourceTarget(registry, uri).target.console)!;
      } catch (error) {
        if (error instanceof TargetRefused) throw refusedRead(error.code, error.message);
        throw error;
      }
    }
    const forwarded = slot.forwardConsole ? consoleResourceUri(own, slot.console) : own;
    const result = await this.sendResourceRead(slot.locationId, slot.server!, forwarded);
    // Each content names the URI the caller asked for, not the one the server was sent;
    // with several consoles in view, a JSON text's resource URIs name the console too.
    return {
      contents: result.contents.map((content) => {
        if (!content || typeof content !== "object") return content;
        const labelledContent: Record<string, unknown> = { ...(content as Record<string, unknown>), uri };
        if (view.mode === "multi" && typeof labelledContent.text === "string") {
          labelledContent.text = this.labelResourceText(slot, labelledContent.text);
        }
        return labelledContent;
      }),
    };
  }

  /** A resource's text with its resource URIs labelled when it is a JSON document; any other text as it was */
  private labelResourceText(slot: ConsoleSlot, text: string): string {
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch {
      return text;
    }
    const labelledValue = this.labelResourceUris(slot, parsed);
    return JSON.stringify(labelledValue) === JSON.stringify(parsed) ? text : JSON.stringify(labelledValue);
  }

  /** Each console in the caller's view whose server registered resources, with them */
  private resourceSlots(scope: AgentScope): {
    view: ReturnType<RelayObject["consoleView"]>;
    entries: Array<{ slot: ConsoleSlot; resources: RelayResource[] }>;
  } {
    const view = this.consoleView(scope);
    const entries: Array<{ slot: ConsoleSlot; resources: RelayResource[] }> = [];
    for (const slot of view.slots) {
      if (slot.server === null || slot.legacy !== null || slot.problem !== null) continue;
      const resources = this.serversOf(slot.locationId)?.find((server) => server.server === slot.server)?.resources;
      if (resources && resources.length > 0) entries.push({ slot, resources });
    }
    return { view, entries };
  }

  private async sendResourceRead(locationId: string, server: string, uri: string): Promise<{ contents: unknown[] }> {
    const ws = this.findWebSocketForLocation(locationId);
    if (!ws) throw new ResourceReadError(-32000, `Failed to read the resource: location ${locationId} is not connected`);
    const callId = crypto.randomUUID();
    let result: unknown;
    try {
      result = await new Promise<unknown>((resolve, reject) => {
        const timeout = setTimeout(() => {
          this.pending.delete(callId);
          reject(new Error(`timed out after ${TOOL_CALL_TIMEOUT_MS}ms`));
        }, TOOL_CALL_TIMEOUT_MS);
        this.pending.set(callId, { resolve, reject, timeout, locationId });
        const request: ResourceReadRequest = {
          type: "resource_read",
          call_id: callId,
          uri,
          server,
          timeout_ms: TOOL_CALL_TIMEOUT_MS,
        };
        this.sendWs(ws, request);
      });
    } catch (error) {
      throw new ResourceReadError(
        -32000,
        `Failed to read the resource: ${error instanceof Error ? error.message : "unknown error"}`,
      );
    }
    const contents = (result as { contents?: unknown } | null)?.contents;
    if (!Array.isArray(contents)) {
      throw new ResourceReadError(-32000, "Failed to read the resource: the server answered without contents");
    }
    return { contents };
  }

  async isMultiLocation(scope: AgentScope = FULL_AGENT_SCOPE): Promise<boolean> {
    return this.visibleCatalog(scope).locationTools.size > 1;
  }

  // -------------------------------------------------------------------------
  // Meta-tool handlers
  // -------------------------------------------------------------------------

  private handleToolIndex(args: Record<string, unknown>, scope: AgentScope): Record<string, unknown> {
    const catalog = this.presentedCatalog(scope);
    const response = buildToolIndexResponse(catalog.locationTools, catalog.toolToLocations, args);
    if (response.success !== true) return response;
    // The consoles this token can name, and in multi mode the rule for naming them.
    const view = this.consoleView(scope);
    const problems = [...new Set([...configurationProblems(view.slots, view.mode, view.locations).values()].flat())];
    const data = response.data as Record<string, unknown>;
    // Which relay tool runs each one, by the same records routing goes by.
    data.tools = (data.tools as ToolIndexEntry[]).map((tool) => {
      const records = [...catalog.locationTools.values()].flatMap((tools) => tools.filter((t) => t.name === tool.name));
      return { ...tool, run_with: EFFECT_TOOLS[reviewedEffect(records)].name };
    });
    data.console_mode = view.mode;
    data.consoles = describeConsoles(view.slots);
    if (view.mode === "multi") {
      data.console_rule =
        "Every call names its console in arguments.console: a read takes one console, a list of consoles, " +
        'or "*" for all of them; a write takes exactly one console, and runs after its own preview: call it with ' +
        "confirm=false, then repeat the same arguments with confirm=true and the preview_token from that response.";
    }
    if (problems.length) data.configuration_problems = problems;
    return response;
  }

  private async handleReads(args: Record<string, unknown>, scope: AgentScope): Promise<Record<string, unknown>> {
    if (args.tool !== undefined || args.arguments !== undefined || hasLocation(args)) {
      return { success: false, error: "Pass either tool or calls, not both" };
    }
    if (Array.isArray(args.calls) && args.calls.length > MAX_READ_CALLS) {
      return { success: false, error: `calls takes at most ${MAX_READ_CALLS} reads; got ${args.calls.length}` };
    }
    return this.handleBatch(args, scope, "read");
  }

  private async handleExecute(
    args: Record<string, unknown>,
    scope: AgentScope,
    effect?: ToolEffect,
  ): Promise<Record<string, unknown> | AggregatedResponse> {
    const toolName = args.tool as string;
    if (!toolName) {
      return { success: false, error: "Missing required argument: tool" };
    }

    const toolArgs = { ...((args.arguments as Record<string, unknown>) || {}) };
    // A supplied __location is passed on as given, even empty, so routing can
    // refuse an invalid target rather than route as if none was named.
    if (hasLocation(args)) {
      toolArgs.__location = args.__location;
    }

    return this.routeToolCall(toolName, toolArgs, scope, effect);
  }

  private async handleBatch(
    args: Record<string, unknown>,
    scope: AgentScope,
    effect?: ToolEffect,
  ): Promise<Record<string, unknown>> {
    const calls = args.calls as Array<{ tool: string; arguments?: Record<string, unknown>; __location?: string }>;
    if (!calls || !Array.isArray(calls)) {
      return { success: false, error: "Missing required argument: calls (array)" };
    }

    const settled = await Promise.allSettled(
      calls.map((call) => {
        const callArgs = { ...(call.arguments || {}) };
        if (hasLocation(call)) {
          callArgs.__location = call.__location;
        }
        return this.routeToolCall(call.tool, callArgs, scope, effect);
      }),
    );

    const results: Array<{ tool: string; result?: unknown; error?: string }> = settled.map((outcome, i) => {
      if (outcome.status === "fulfilled") {
        return { tool: calls[i].tool, result: outcome.value };
      }
      const msg = outcome.reason instanceof Error ? outcome.reason.message : "Unknown error";
      return { tool: calls[i].tool, error: msg };
    });

    return { success: true, data: { results, total: results.length } };
  }

  private async handleLocationTimeline(
    args: Record<string, unknown>,
    scope: AgentScope,
  ): Promise<Record<string, unknown>> {
    const products = ["network", "protect"] as const;
    const view = this.consoleView(scope);
    // With more than one console in view nothing fans out implicitly: the
    // caller names the consoles to collect from, as for any read.
    if (view.mode === "multi") return this.collectFromConsoles(args, scope, view);
    // With one console in view a console the caller names is still resolved,
    // as for any read, so a name that is not this console reads nothing.
    if (requestedConsole(args) !== null) {
      const routing = this.timelineRouting(args, view);
      if ("refused" in routing) return routing.refused;
    }
    const { [CONSOLE_ARGUMENT]: _console, ...rest } = args;
    args = rest;
    const targets: EvidenceTarget[] = [];
    const servers = new Map<string, string | null>();
    const locations = this.ctx.storage.sql.exec(`SELECT location_id FROM locations`).toArray();
    for (const row of locations) {
      const locationId = row.location_id as string;
      if (!canSeeLocation(scope, locationId)) {
        continue;
      }
      const tools = this.locationTools.get(locationId) ?? [];
      for (const product of products) {
        const toolName = product === "network" ? "unifi_get_incident_evidence" : "protect_get_incident_evidence";
        // A source is collected only from a server serving one console that
        // routes as it stands; a multi-console server needs `console`, which
        // this tool does not take, and is reported as unsupported.
        const slots = view.slots.filter((slot) => slot.locationId === locationId && slot.tools.has(toolName));
        const routable =
          slots.length === 1 &&
          !slots[0].forwardConsole &&
          configurationProblem(slots, view.mode, view.slots) === null;
        if (routable) servers.set(`${locationId}\n${toolName}`, slots[0].legacy === "relay" ? null : slots[0].server);
        targets.push({ location_id: locationId, product, available: tools.some((tool) => tool.name === toolName) && routable });
      }
    }
    return collectIncidentEvidence(args, targets, async (target, tool, parameters) => {
      // The evidence tools are sent directly, not through routeToolCall, so a
      // connection's level is checked here too. A refusal is reported as that
      // source's permission_denied outcome.
      this.requireEvidenceLevel(scope, target.location_id, tool);
      // Pinned to the server serving that source, as any routed call is.
      const server = servers.get(`${target.location_id}\n${tool}`);
      const response = await this.sendToolCall(
        target.location_id, tool, parameters, parameters.max_elapsed_ms as number, server ?? undefined,
      );
      return response.success === true && response.data === null ? null : response;
    });
  }

  /**
   * The timeline with more than one console in view: `console` names one
   * console, a list, or "*", resolved as any read is. Each console's Network
   * and Protect evidence is read from its own server and labelled with the
   * console, so evidence from several consoles combines into one document.
   */
  private async collectFromConsoles(
    args: Record<string, unknown>,
    scope: AgentScope,
    view: { slots: ConsoleSlot[]; mode: "single" | "multi" },
  ): Promise<Record<string, unknown>> {
    if (args.location_id !== undefined && args.location_id !== null) {
      const handles = [...new Set(view.slots.filter(hasEvidenceTool).map((slot) => slot.console))].sort();
      return refusal(
        META_TOOL_LOCATION_TIMELINE.name,
        "invalid_target",
        "location_id is not accepted with more than one console in view; name the console instead (console: one of " +
          `${handles.join(", ")}, or "${FAN_OUT}")`,
        "read",
      );
    }
    const routing = this.timelineRouting(args, view);
    if ("refused" in routing) return routing.refused;
    const { consoles, perProduct, named } = routing;
    const { [CONSOLE_ARGUMENT]: _console, ...collected } = args;
    const route = new Map<string, ConsoleSlot>();
    const targets: EvidenceTarget[] = consoles.flatMap((console) =>
      (["network", "protect"] as const).map((product) => {
        const slot = perProduct.get(product)?.get(console);
        if (slot) route.set(`${console}\n${product}`, slot);
        return { location_id: (slot ?? named.get(console)!).locationId, product, available: slot !== undefined, console };
      }),
    );
    return collectIncidentEvidence(collected, targets, async (target, tool, parameters) => {
      const slot = route.get(`${target.console}\n${target.product}`)!;
      this.requireEvidenceLevel(scope, slot.locationId, tool);
      const response = await this.sendToConsole(slot, tool, parameters, parameters.max_elapsed_ms as number);
      return response.success === true && response.data === null ? null : response;
    });
  }

  /**
   * The consoles a timeline request names, resolved as any read is. Consoles are
   * discovered from every server with an evidence tool, so a console whose
   * requested product is unsupported can still be named; only the requested
   * products' servers must route, so an unrelated product's configuration never
   * blocks a read. One console may be served by a different server per product.
   */
  private timelineRouting(
    args: Record<string, unknown>,
    view: { slots: ConsoleSlot[]; mode: "single" | "multi" },
  ):
    | { consoles: string[]; perProduct: Map<"network" | "protect", ConsoleRegistry<ConsoleSlot>>; named: Map<string, ConsoleSlot> }
    | { refused: Record<string, unknown> } {
    const name = META_TOOL_LOCATION_TIMELINE.name;
    const candidates = view.slots.filter(hasEvidenceTool);
    if (candidates.length === 0) {
      return { refused: { success: false, error: "Failed to collect location evidence: no console in view serves incident evidence" } };
    }
    const listed = args.products === undefined ? ["network", "protect"] : Array.isArray(args.products) ? args.products : [];
    const requested = (["network", "protect"] as const).filter((product) => listed.includes(product));
    const perProduct = new Map<"network" | "protect", ConsoleRegistry<ConsoleSlot>>();
    for (const product of requested) {
      const serving = candidates.filter((slot) => slot.tools.has(EVIDENCE_TOOLS[product]));
      if (serving.length === 0) continue;
      const legacy = serving.find((slot) => slot.legacy !== null);
      if (legacy) return { refused: configurationRefused(name, upgradeFix(legacy), "read") };
      const registry = routingRegistry(serving, view.mode, view.slots);
      if (!("handles" in registry)) return { refused: configurationRefused(name, registry.message, "read") };
      perProduct.set(product, registry);
    }
    // A server not yet named carries its location's name, which is no handle; a requested product
    // served that way is refused above with its fix, and any other product's never blocks a read.
    const named = new Map<string, ConsoleSlot>();
    for (const slot of candidates) if (isConsoleHandle(slot.console) && !named.has(slot.console)) named.set(slot.console, slot);
    try {
      const registry = new ConsoleRegistry([...named.values()], { mode: view.mode });
      const consoles = resolveTargets(registry, requestedConsole(args), "read").map((target) => target.console);
      return { consoles, perProduct, named };
    } catch (error) {
      if (!(error instanceof TargetRefused)) throw error;
      return { refused: refusal(name, error.code, error.message, "read") };
    }
  }

  // -------------------------------------------------------------------------
  // Tool call routing
  // -------------------------------------------------------------------------

  /**
   * The consoles the caller can reach, and whether it is in single or multi
   * mode: multi when it can reach more than one console name across its
   * locations. The view is the same at every access level, so connections to the
   * same locations name consoles alike; a tool beyond the level is then refused
   * as such, not reported missing.
   */
  private consoleView(scope: AgentScope): {
    slots: ConsoleSlot[];
    mode: "single" | "multi";
    locations: LocationCatalog[];
  } {
    const locations = [...this.locationTools]
      .filter(([locationId]) => canSeeLocation(scope, locationId))
      .map(([locationId, tools]) => ({
        locationId,
        locationName: this.getLocationName(locationId),
        tools,
        servers: this.serversOf(locationId),
      }));
    const slots = consoleSlots(locations);
    return { slots, mode: consoleMode(slots), locations };
  }

  private serversOf(locationId: string): RelayServer[] | null {
    return this.locationServers?.get(locationId) ?? null;
  }

  /**
   * Route one tool call to the console it names.
   *
   * With one console in view, a call that names none runs on it, as before
   * console targeting. Otherwise every call names its console(s) in `console`,
   * resolved with the contract rules: a read may name one console, a list, or
   * "*"; a write names exactly one. Read vs write comes from the tool's declared
   * permission_action and risk; an undeclared tool is refused. Nothing is sent
   * until the whole request resolves, and every result says where it ran.
   *
   * `through` is the effect the calling relay tool may have: a tool with any
   * other effect is refused, naming the relay tool that runs it.
   */
  private async routeToolCall(
    toolName: string,
    args: Record<string, unknown>,
    scope: AgentScope = FULL_AGENT_SCOPE,
    through?: ToolEffect,
  ): Promise<Record<string, unknown> | AggregatedResponse> {
    // A tool that exists only at locations outside the scope reads as missing.
    const view = this.consoleView(scope);
    const candidates = view.slots.filter((slot) => slot.tools.has(toolName));
    if (candidates.length === 0) {
      return { success: false, error: `Tool not found: ${toolName}` };
    }
    const operation = toolOperation(candidates.map((slot) => this.toolRecord(slot.locationId, toolName)!));

    // An explicit __location is held to the scope on every path, so a token
    // that sees one location cannot name another and have the call land here.
    if (hasLocation(args)) {
      const targetLocation = args.__location;
      if (typeof targetLocation === "string" && !canSeeLocation(scope, targetLocation)) {
        return locationDenied(targetLocation);
      }
    }
    // Whether the connection's level runs this tool anywhere it can see; where
    // it runs is checked again once the targets resolve.
    const places = this.registrations(candidates.map((slot) => slot.locationId), toolName);
    if (!mayRun(scope.level, places)) return levelDenied(toolName, scope.level, [places]);
    if (isServerDispatcher(toolName) && (through !== undefined || (signedIn(scope) && reaches(scope.level, "change")))) {
      return {
        success: false,
        refused: "wrong_tool",
        error: `${toolName} runs other tools. Call the tool you want directly; unifi_tool_index lists it.`,
      };
    }
    // From the places this connection may run it, as the index works out run_with.
    const effect = reviewedEffect(places.filter((place) => mayRun(scope.level, [place])));
    if (through !== undefined && effect !== through) return wrongEffectTool(toolName, through, effect);
    if (hasLocation(args)) {
      const targetLocation = args.__location;
      if (view.mode === "multi") {
        return refusal(
          toolName,
          "invalid_target",
          `__location is no longer accepted; name the console instead (console: one of ${[
            ...new Set(candidates.map((slot) => slot.console)),
          ].join(", ")})`,
          operation,
        );
      }
      // One console in view: the location's id is accepted and dropped, as before.
      const locations = [...new Set(candidates.map((slot) => slot.locationId))];
      if (typeof targetLocation !== "string" || !locations.includes(targetLocation)) {
        return {
          success: false,
          error:
            `__location must be the id of a location with ${toolName}; got ${JSON.stringify(targetLocation)}. ` +
            `Available locations: ${JSON.stringify(this.locationChoices(locations))}`,
        };
      }
    }
    const { __location, ...cleanArgs } = args;
    const requested = requestedConsole(cleanArgs);

    if (view.mode === "single") {
      // A console that predates console targeting routes exactly as before it:
      // console and every other argument pass through, classified or not.
      if (requested === null || candidates.every((slot) => slot.legacy !== null)) {
        return this.routeToTheOnlyConsole(toolName, cleanArgs, candidates, view.slots, scope, operation);
      }
    } else {
      const legacy = candidates.find((slot) => slot.legacy !== null);
      if (legacy) return configurationRefused(toolName, upgradeFix(legacy), operation);
    }
    if (operation === null) {
      return refusal(
        toolName,
        "unclassified_tool",
        "the tool declares no read, create, update or delete action, so where it may run cannot be decided " +
          "(upgrade the relay and the server so their tool index declares it)",
        operation,
      );
    }
    const registry = routingRegistry(candidates, view.mode, view.slots);
    if (!("handles" in registry)) {
      return configurationRefused(toolName, registry.message, operation);
    }
    let slots: ConsoleSlot[];
    try {
      slots = resolveTargets(registry, requested, operation).map((target) => registry.get(target.console)!);
    } catch (error) {
      if (!(error instanceof TargetRefused)) throw error;
      return refusal(toolName, error.code, error.message, operation);
    }
    const denied = this.deniedAt(scope, slots, toolName);
    if (denied) return denied;
    if (requested === FAN_OUT || Array.isArray(requested)) {
      return this.fanOutToolCall(toolName, cleanArgs, slots, view.mode === "multi");
    }
    if (operation === "write" && view.mode === "multi") {
      return this.dispatchPreviewedWrite(slots[0], toolName, cleanArgs, scope);
    }
    return this.dispatch(slots[0], toolName, cleanArgs, view.mode === "multi");
  }

  /**
   * A change in multi mode runs only after its own preview through the worker,
   * on the console that preview showed. Every confirm needs a worker preview
   * token (wpt_): single use, expiring, bound to the tool, the arguments, the
   * console it ran on and the caller, and redeemed here before the change is
   * sent. When the server issues a preview_token of its own, the worker keeps
   * it sealed in the wpt record and hands the caller only the wpt; the confirm
   * forwards the server's token, so the server checks it as well. A server
   * token can therefore reach the server only after a real preview through the
   * worker, whatever mode the server runs in. A preview is sent with
   * confirm=false, so a server in bypass mode previews rather than applies.
   */
  private async dispatchPreviewedWrite(
    slot: ConsoleSlot,
    toolName: string,
    args: Record<string, unknown>,
    scope: AgentScope,
  ): Promise<Record<string, unknown>> {
    const record = this.toolRecord(slot.locationId, toolName);
    if (!takesArgument(record, "confirm")) {
      return refusal(
        toolName,
        PREVIEW_REFUSAL,
        "this change takes no confirm argument, so it cannot be previewed; with more than one console in view " +
          "every change runs after its own preview. Upgrade the server, or use a token that sees one console",
        "write",
      );
    }
    const presented = args[PREVIEW_TOKEN_ARGUMENT];
    const principal = scope.principal ?? STATIC_PRINCIPAL;
    const digest = await previewDigest(toolName, args, slot, principal);
    const { [PREVIEW_TOKEN_ARGUMENT]: _presented, ...withoutToken } = args;

    if (args.confirm === true) {
      if (!isWorkerPreviewToken(presented)) {
        return refusal(
          toolName,
          PREVIEW_REFUSAL,
          "with more than one console in view, a change needs the preview_token the worker returned from its own " +
            "preview. Call it with confirm=false first, then repeat the same arguments with confirm=true and the " +
            "preview_token from that response.",
          "write",
        );
      }
      const redeemed = await this.redeemPreviewToken(presented, digest);
      if (typeof redeemed === "string") {
        return refusal(
          toolName,
          PREVIEW_REFUSAL,
          `the preview_token was refused because ${redeemed}. Request a new preview with confirm=false.`,
          "write",
        );
      }
      const confirmed: Record<string, unknown> =
        redeemed.serverToken === null ? withoutToken : { ...withoutToken, [PREVIEW_TOKEN_ARGUMENT]: redeemed.serverToken };
      return this.dispatch(slot, toolName, confirmed, true);
    }

    const result = await this.dispatch(slot, toolName, { ...withoutToken, confirm: false }, true);
    if (result.success !== true || result.requires_confirmation !== true) {
      return result;
    }
    const serverToken = result[PREVIEW_TOKEN_ARGUMENT];
    const { [PREVIEW_TOKEN_ARGUMENT]: _server, preview_token_expires_in: _serverTtl, ...preview } = result;
    return {
      ...preview,
      [PREVIEW_TOKEN_ARGUMENT]: await this.issuePreviewToken(
        digest,
        principal,
        typeof serverToken === "string" && serverToken.length > 0 ? serverToken : null,
      ),
      preview_token_expires_in: WORKER_PREVIEW_TTL_SECONDS,
    };
  }

  /** The current time in milliseconds; a method so tests can move the clock */
  now(): number {
    return Date.now();
  }

  /**
   * Mint a worker preview token for a request digest, keeping the store
   * bounded. A server's own token is stored sealed with a key derived from the
   * worker token, which only the caller holds.
   */
  private async issuePreviewToken(digest: string, principal: string, serverToken: string | null): Promise<string> {
    const bytes = new Uint8Array(32);
    crypto.getRandomValues(bytes);
    const token = WORKER_PREVIEW_TOKEN_PREFIX + base64Url(bytes);
    const tokenHash = await hashToken(token);
    const sealed = serverToken === null ? null : await sealServerToken(token, serverToken);
    // No await from here on: eviction and insert run as one step, so issues
    // running side by side (a batch) cannot overshoot the bounds.
    const sql = this.ctx.storage.sql;
    const now = this.now();
    sql.exec(`DELETE FROM worker_preview_tokens WHERE expires_at <= ?`, now);
    // Room for one more: the caller's oldest tokens first, then anyone's.
    sql.exec(
      `DELETE FROM worker_preview_tokens WHERE token_hash IN (
         SELECT token_hash FROM worker_preview_tokens WHERE principal = ? ORDER BY rowid DESC LIMIT -1 OFFSET ?)`,
      principal,
      MAX_PREVIEW_TOKENS_PER_PRINCIPAL - 1,
    );
    sql.exec(
      `DELETE FROM worker_preview_tokens WHERE token_hash IN (
         SELECT token_hash FROM worker_preview_tokens ORDER BY rowid DESC LIMIT -1 OFFSET ?)`,
      MAX_PREVIEW_TOKENS - 1,
    );
    sql.exec(
      `INSERT INTO worker_preview_tokens (token_hash, principal, digest, expires_at, server_token)
       VALUES (?, ?, ?, ?, ?)`,
      tokenHash,
      principal,
      digest,
      now + WORKER_PREVIEW_TTL_SECONDS * 1000,
      sealed,
    );
    return token;
  }

  /**
   * Spend a worker preview token: the server token it holds (or null) when it
   * was issued for this request, else why not. It is spent whatever the
   * outcome, so a refused confirm needs a fresh preview.
   */
  private async redeemPreviewToken(token: string, digest: string): Promise<{ serverToken: string | null } | string> {
    const sql = this.ctx.storage.sql;
    const tokenHash = await hashToken(token);
    const rows = sql.exec(
      `SELECT digest, expires_at, server_token FROM worker_preview_tokens WHERE token_hash = ?`,
      tokenHash,
    ).toArray();
    sql.exec(`DELETE FROM worker_preview_tokens WHERE token_hash = ?`, tokenHash);
    if (rows.length === 0) return "it is unknown or was already used";
    if ((rows[0].expires_at as number) <= this.now()) return "it has expired";
    if (!sameText(rows[0].digest as string, digest)) {
      return "it was issued for a different request (tool, arguments, console or caller)";
    }
    const sealed = rows[0].server_token;
    if (typeof sealed !== "string") return { serverToken: null };
    const serverToken = await openServerToken(token, sealed);
    return serverToken === null ? "the server's preview token it held could not be read" : { serverToken };
  }

  /** One console in view and none named: run there, exactly as before console targeting */
  private async routeToTheOnlyConsole(
    toolName: string,
    args: Record<string, unknown>,
    candidates: ConsoleSlot[],
    view: ConsoleSlot[],
    scope: AgentScope,
    operation: Operation | null,
  ): Promise<Record<string, unknown>> {
    const problem = configurationProblem(candidates, "single", view);
    if (problem !== null) {
      return configurationRefused(toolName, problem.message, operation);
    }
    const [slot] = candidates;
    return this.deniedAt(scope, [slot], toolName) ?? this.dispatch(slot, toolName, args);
  }

  /**
   * Send a call to one console and label the result with where it ran. A
   * multi-console server gets `console` (the handle the caller named, or for
   * a fan-out the one entry it is running); any other server gets none.
   * preview_token, confirm and every other argument pass through unchanged.
   * With more than one console in view, the result's resource URIs name the
   * console too (labelResourceUris).
   */
  private async dispatch(
    slot: ConsoleSlot,
    toolName: string,
    args: Record<string, unknown>,
    severalConsoles = false,
  ): Promise<Record<string, unknown>> {
    const result = await this.sendToConsole(slot, toolName, args);
    return labelled(severalConsoles ? this.labelResourceUris(slot, result) : result, slot);
  }

  /**
   * `value` read from `slot`, with each resource URI its server hands out
   * naming the slot's console (Core's resource_uris_from_console), so a caller
   * with several consoles in view can read it back as written.
   */
  private labelResourceUris<T>(slot: ConsoleSlot, value: T): T {
    if (slot.server === null || slot.legacy !== null || !isConsoleHandle(slot.console)) return value;
    const resources = this.serversOf(slot.locationId)?.find((server) => server.server === slot.server)?.resources;
    if (!resources || resources.length === 0) return value;
    return resourceUrisFromConsole(value, slot.console, resources.map((resource) => resource.uri)) as T;
  }

  private async sendToConsole(
    slot: ConsoleSlot,
    toolName: string,
    args: Record<string, unknown>,
    timeoutMs?: number,
  ): Promise<Record<string, unknown>> {
    const forwarded: Record<string, unknown> = { ...args };
    if (slot.legacy !== null) {
      // Routed as before console targeting: every argument as the caller sent it.
    } else if (slot.forwardConsole) {
      forwarded[CONSOLE_ARGUMENT] = slot.console;
    } else {
      delete forwarded[CONSOLE_ARGUMENT];
    }
    // A relay from before console targeting picks the server by tool name, as it always has.
    if (slot.server === null || slot.legacy === "relay") {
      return timeoutMs === undefined
        ? this.sendToolCall(slot.locationId, toolName, forwarded)
        : this.sendToolCall(slot.locationId, toolName, forwarded, timeoutMs);
    }
    return this.sendToolCall(slot.locationId, toolName, forwarded, timeoutMs ?? TOOL_CALL_TIMEOUT_MS, slot.server);
  }

  private async sendToolCall(
    locationId: string,
    toolName: string,
    args: Record<string, unknown>,
    timeoutMs: number = TOOL_CALL_TIMEOUT_MS,
    server?: string,
  ): Promise<Record<string, unknown>> {
    const ws = this.findWebSocketForLocation(locationId);
    if (!ws) {
      return { success: false, error: `Location ${locationId} is not connected` };
    }

    const callId = crypto.randomUUID();

    const result = await new Promise<unknown>((resolve, reject) => {
      const timeout = setTimeout(() => {
        this.pending.delete(callId);
        reject(new DOMException("Tool call timed out", "TimeoutError"));
      }, timeoutMs);

      this.pending.set(callId, { resolve, reject, timeout, locationId });

      const request: ToolCallRequest = {
        type: "tool_call",
        call_id: callId,
        tool_name: toolName,
        arguments: args,
        timeout_ms: timeoutMs,
      };
      if (server !== undefined) {
        request.server = server;
      }

      this.sendWs(ws, request);
    });

    // If the result is already a structured response, return it
    if (result && typeof result === "object" && "success" in (result as Record<string, unknown>)) {
      return result as Record<string, unknown>;
    }

    return { success: true, data: result };
  }

  /** An explicit read fan-out: one call per named console, each entry labelled with where it ran */
  private async fanOutToolCall(
    toolName: string,
    args: Record<string, unknown>,
    slots: ConsoleSlot[],
    severalConsoles: boolean,
  ): Promise<AggregatedResponse> {
    const results = await Promise.all(
      slots.map(async (slot): Promise<FanOutResult> => {
        const where = { location_id: slot.locationId, location_name: slot.locationName, console: slot.console };
        if (!this.findWebSocketForLocation(slot.locationId)) {
          return { ...where, success: false, error: "Not connected" };
        }
        try {
          const sent = await this.sendToConsole(slot, toolName, args);
          const data = severalConsoles ? this.labelResourceUris(slot, sent) : sent;
          return { ...where, success: (data as { success?: unknown }).success !== false, data };
        } catch (err) {
          return { ...where, success: false, error: err instanceof Error ? err.message : "Unknown error" };
        }
      }),
    );
    const responded = results.filter((entry) => !entry.error).length;
    return {
      success: responded > 0,
      results,
      partial: responded > 0 && responded < slots.length,
      locations_total: slots.length,
      locations_responded: responded,
      consoles_total: slots.length,
      consoles_succeeded: results.filter((entry) => entry.success).length,
    };
  }

  // -------------------------------------------------------------------------
  // Helper methods
  // -------------------------------------------------------------------------

  /** Get deduplicated tools across the caller's locations (for eager mode) */
  getAggregatedTools(scope: AgentScope = FULL_AGENT_SCOPE): ToolInfo[] {
    const seen = new Set<string>();
    const tools: ToolInfo[] = [];

    for (const locationToolList of this.presentedCatalog(scope).locationTools.values()) {
      for (const tool of locationToolList) {
        if (!seen.has(tool.name)) {
          seen.add(tool.name);
          tools.push(tool);
        }
      }
    }

    return tools;
  }

  /**
   * The catalog as the caller sees it: each tool with its reviewed labels, and
   * with the `console` argument the caller must name when it reaches more than one console.
   */
  private presentedCatalog(scope: AgentScope): ReturnType<RelayObject["visibleCatalog"]> {
    const visible = this.visibleCatalog(scope);
    const records = new Map<string, ToolInfo[]>();
    for (const tool of [...visible.locationTools.values()].flat()) {
      records.set(tool.name, [...(records.get(tool.name) ?? []), tool]);
    }
    const catalog = {
      ...visible,
      locationTools: new Map(
        [...visible.locationTools].map(([id, tools]) => [
          id,
          tools.filter((tool) => !isServerDispatcher(tool.name)).map((tool) => withReviewedHints(tool, records.get(tool.name)!)),
        ]),
      ),
    };
    const view = this.consoleView(scope);
    if (view.mode === "single") return catalog;
    const presented = new Map<string, ToolInfo>();
    const present = (tool: ToolInfo): ToolInfo => {
      if (!presented.has(tool.name)) {
        const slots = view.slots.filter((slot) => slot.tools.has(tool.name));
        const operation = toolOperation(slots.map((slot) => this.toolRecord(slot.locationId, tool.name)!));
        // Only the consoles where this connection's level runs it; the rest would be refused.
        const open = slots.filter((slot) => mayRun(scope.level, [this.toolRecord(slot.locationId, tool.name)!]));
        presented.set(tool.name, withConsoleArgument(tool, [...new Set(open.map((slot) => slot.console))], operation));
      }
      return presented.get(tool.name)!;
    };
    const locationTools = new Map([...catalog.locationTools].map(([id, tools]) => [id, tools.map(present)]));
    return { locationTools, toolToLocations: catalog.toolToLocations };
  }

  /** The tool as registered at this location */
  private toolRecord(locationId: string, toolName: string): ToolInfo | undefined {
    return this.locationTools.get(locationId)?.find((t) => t.name === toolName);
  }

  /** The tool as registered at each of these locations that has it */
  private registrations(locationIds: string[], toolName: string): ToolInfo[] {
    return [...new Set(locationIds)].flatMap((locationId) => {
      const tool = this.toolRecord(locationId, toolName);
      return tool ? [tool] : [];
    });
  }

  /** The refusal when the connection's level does not run the tool at every one of these consoles */
  private deniedAt(scope: AgentScope, slots: ConsoleSlot[], toolName: string): Record<string, unknown> | null {
    const refused = this.registrations(slots.map((slot) => slot.locationId), toolName)
      .filter((place) => !mayRun(scope.level, [place]));
    return refused.length > 0 ? levelDenied(toolName, scope.level, refused.map((place) => [place])) : null;
  }

  private requireEvidenceLevel(scope: AgentScope, locationId: string, toolName: string): void {
    // The same two checks as a routed call: everywhere in view, then where it goes.
    const inView = [...this.locationTools.keys()].filter((id) => canSeeLocation(scope, id));
    const checks = [this.registrations(inView, toolName), this.registrations([locationId], toolName)];
    if (checks.every((places) => mayRun(scope.level, places))) return;
    throw Object.assign(new Error(levelDenied(toolName, scope.level, checks).error as string), { status: 403 });
  }

  /** The catalog as the caller sees it: only its locations, and only the tools its level runs there. */
  private visibleCatalog(scope: AgentScope): {
    locationTools: Map<string, ToolInfo[]>;
    toolToLocations: Map<string, string[]>;
  } {
    if (scope.locations === null && runsEverything(scope.level)) {
      return { locationTools: this.locationTools, toolToLocations: this.toolToLocations };
    }

    const inView = [...this.locationTools].filter(([locationId]) => canSeeLocation(scope, locationId));
    const everywhere = new Map<string, ToolInfo[]>();
    for (const [locationId, tools] of inView) {
      for (const tool of tools) {
        everywhere.set(tool.name, [...(everywhere.get(tool.name) ?? []), tool]);
      }
    }
    const locationTools = new Map<string, ToolInfo[]>();
    const toolToLocations = new Map<string, string[]>();
    for (const [locationId, tools] of inView) {
      const visible = tools.filter((tool) =>
        mayRun(scope.level, everywhere.get(tool.name)!) && mayRun(scope.level, [tool]));
      locationTools.set(locationId, visible);
      for (const tool of visible) {
        const locs = toolToLocations.get(tool.name) ?? [];
        if (!locs.includes(locationId)) locs.push(locationId);
        toolToLocations.set(tool.name, locs);
      }
    }
    return { locationTools, toolToLocations };
  }

  private findWebSocketForLocation(locationId: string): WebSocket | null {
    return this.locationWebSockets.get(locationId) ?? null;
  }

  /** The id and name of each location, for errors that ask the caller to pick one */
  private locationChoices(locationIds: string[]): Array<{ id: string; name: string }> {
    return locationIds.map((id) => ({ id, name: this.getLocationName(id) }));
  }

  private getLocationName(locationId: string): string {
    const rows = this.ctx.storage.sql.exec(
      `SELECT location_name FROM locations WHERE location_id = ?`,
      locationId,
    ).toArray();
    return (rows[0]?.location_name as string) || locationId;
  }

  private sendWs(
    ws: WebSocket,
    msg: RegisteredMessage | ToolCallRequest | ResourceReadRequest | HeartbeatAckMessage | ErrorMessage,
  ): void {
    try {
      ws.send(JSON.stringify(msg));
    } catch {
      // WebSocket may already be closed
    }
  }
}
