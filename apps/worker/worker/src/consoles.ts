// src/consoles.ts
// The consoles a caller can reach through the relays it sees, and how one tool
// call is resolved to them. Pure functions over registered catalogs; the
// targeting rules themselves live in targeting.ts.
//
// Every local server behind a relay serves one or more consoles:
// - a server that publishes more than one console (a multi-console MCP server)
//   serves each under its own handle and takes the `console` argument itself;
// - a server that publishes one named console serves it under that handle;
// - a server that publishes none (an unnamed single console, or a relay that
//   predates console targeting) serves one console named after its location,
//   with no recorded identity. It works while it is the only console a caller
//   sees, and is refused in multi mode until setup names it.

import type { RelayServer, ToolInfo } from "./types";
import { toolInputSchema, toolServerOrigin } from "./tool-info";
import {
  ConsoleConfigurationError,
  ConsoleRegistry,
  FAN_OUT,
  TargetRefused,
  canonicalIdentity,
  isConsoleHandle,
  operationFor,
  type ConsoleEntry,
  type Operation,
} from "./targeting";

/** A location's registered catalog, as the worker stores it */
export interface LocationCatalog {
  locationId: string;
  locationName: string;
  tools: ToolInfo[];
  /** null: the relay predates console targeting and registered no servers */
  servers: RelayServer[] | null;
}

/** One console a caller can name, at one location, behind one local server */
export interface ConsoleSlot extends ConsoleEntry {
  locationId: string;
  locationName: string;
  /** The registered server key to route to; null lets the relay pick by tool name */
  server: string | null;
  /** The server takes `console` itself (it serves more than one) */
  forwardConsole: boolean;
  /** The server published this console's name; false when named after the location */
  published: boolean;
  /** Why this console cannot be used, as the relay or worker found it */
  problem: string | null;
  tools: ReadonlySet<string>;
}

const UNNAMED_SERVER = "";

/** Every console the given locations serve, in location then server order */
export function consoleSlots(locations: readonly LocationCatalog[]): ConsoleSlot[] {
  const slots: ConsoleSlot[] = [];
  for (const location of locations) {
    const toolsByServer = new Map<string, Set<string>>();
    for (const tool of location.tools) {
      const server = toolServerOrigin(tool) ?? UNNAMED_SERVER;
      if (!toolsByServer.has(server)) toolsByServer.set(server, new Set());
      toolsByServer.get(server)!.add(tool.name);
    }
    const registered = new Map((location.servers ?? []).map((server) => [server.server, server]));
    for (const [key, tools] of toolsByServer) {
      const server = registered.get(key);
      const base = {
        locationId: location.locationId,
        locationName: location.locationName,
        server: key === UNNAMED_SERVER ? null : key,
        tools,
      };
      const fallback: ConsoleSlot = {
        ...base,
        console: location.locationName,
        endpoint: endpointOf(location.locationId, key, location.locationName),
        identity: null,
        defaultSite: null,
        forwardConsole: false,
        published: false,
        problem: null,
      };
      if (server?.error) {
        slots.push({ ...fallback, problem: server.error });
        continue;
      }
      const consoles = server?.consoles ?? null;
      if (consoles === null || consoles.length === 0) {
        slots.push(fallback);
        continue;
      }
      for (const published of consoles) {
        slots.push({
          ...base,
          console: published.console,
          endpoint: endpointOf(location.locationId, key, published.console),
          identity: canonicalIdentity(published.identity),
          defaultSite: published.default_site ?? null,
          forwardConsole: consoles.length > 1,
          published: true,
          problem: null,
        });
      }
    }
  }
  return slots;
}

function endpointOf(locationId: string, server: string, handle: string): string {
  return JSON.stringify([locationId, server, handle]);
}

/** single when the caller can reach one console name, multi otherwise */
export function consoleMode(slots: readonly ConsoleSlot[]): "single" | "multi" {
  return new Set(slots.map((slot) => slot.console)).size > 1 ? "multi" : "single";
}

/**
 * Whether a tool reads or writes, from the classification every location
 * declares for it. Any location declaring a write makes it a write, so it can
 * never fan out; otherwise any unclassified record leaves it unclassified (null).
 */
export function toolOperation(records: readonly ToolInfo[]): Operation | null {
  let unclassified = records.length === 0;
  for (const record of records) {
    try {
      if (operationFor(record.permission_action ?? null, record.risk ?? null) === "write") return "write";
    } catch (error) {
      if (!(error instanceof TargetRefused)) throw error;
      unclassified = true;
    }
  }
  return unclassified ? null : "read";
}

/** The product in a server key such as unifi-network-mcp, upper-cased for its settings prefix */
function productPrefix(server: string | null): string {
  const match = server?.match(/^unifi-([a-z]+)-mcp/);
  return match ? match[1].toUpperCase() : "<PRODUCT>";
}

/** What to do about a console that has no recorded identity: the one-command setup fix */
export function nameConsoleFix(slot: ConsoleSlot): string {
  const prefix = productPrefix(slot.server);
  const where = `at location '${slot.locationName}'${slot.server ? ` (${slot.server})` : ""}`;
  if (slot.forwardConsole || slot.published) {
    return (
      `console '${slot.console}' ${where} has no recorded identity; re-run that server's setup for it ` +
      `(set-env.sh --target <target> UNIFI_${prefix}_CONSOLE_NAME=${slot.console}) so the identity is recorded, ` +
      "restart the server, and the relay registers it on its next refresh"
    );
  }
  return (
    `the console ${where} has no name or recorded identity; name it with that server's setup: ` +
    `set-env.sh --target <target> UNIFI_${prefix}_CONSOLE_NAME=<name> (setup reads and records its identity; ` +
    `a server configured only by environment sets UNIFI_${prefix}_CONSOLE_NAME and UNIFI_${prefix}_CONSOLE_IDENTITY, ` +
    "read with python -m unifi_core.targeting.read_identity), then restart the server; the relay registers it on " +
    "its next refresh"
  );
}


/** Why a set of consoles cannot be routed, and the locations it concerns */
export interface ConsoleProblem {
  message: string;
  locationIds: string[];
}

function place(slot: ConsoleSlot): string {
  return `location '${slot.locationName}'${slot.server ? ` (${slot.server})` : ""}`;
}

/**
 * Why a set of consoles (the consoles serving one tool) cannot be routed, with
 * what to do about it, or null when it can. `mode` is the caller's whole view:
 * in multi mode every console needs a valid name and a recorded identity.
 * Checked in the contract's order: an unusable server, a name used twice, then
 * a missing identity, then the registry's own rules.
 */
export function configurationProblem(slots: readonly ConsoleSlot[], mode: "single" | "multi"): ConsoleProblem | null {
  const broken = slots.find((slot) => slot.problem !== null);
  if (broken) {
    return {
      message: unusableServer(broken.server ?? "(unnamed)", broken.locationName, broken.problem!),
      locationIds: [broken.locationId],
    };
  }
  const byName = new Map<string, ConsoleSlot[]>();
  for (const slot of slots) byName.set(slot.console, [...(byName.get(slot.console) ?? []), slot]);
  for (const [name, named] of byName) {
    if (named.length > 1) {
      return {
        message:
          `console name '${name}' is used by more than one console (${named.map(place).join(", ")}); ` +
          "each console a token sees needs its own name: rename one with its server's setup, or rename the location",
        locationIds: [...new Set(named.map((slot) => slot.locationId))],
      };
    }
  }
  // One console in view routes without a name, as before console targeting,
  // so its name (perhaps its location's) need not be a valid handle.
  if (mode === "single") return null;
  const unnamed = slots.find((slot) => !isConsoleHandle(slot.console) || canonicalIdentity(slot.identity) === null);
  if (unnamed) return { message: nameConsoleFix(unnamed), locationIds: [unnamed.locationId] };
  return registryProblem(slots, mode);
}

function registryProblem(slots: readonly ConsoleSlot[], mode: "single" | "multi"): ConsoleProblem | null {
  try {
    new ConsoleRegistry(slots, { mode });
  } catch (error) {
    if (!(error instanceof ConsoleConfigurationError)) throw error;
    const suffix = error.code === "duplicate_identity" ? "; remove one of them from its server's setup" : "";
    return { message: `${error.message}${suffix}`, locationIds: [...new Set(slots.map((slot) => slot.locationId))] };
  }
  return null;
}

/**
 * The routing registry for a tool's consoles in the caller's mode, or why
 * they cannot be routed. With one console in view a caller may still name it,
 * which then needs a valid name like any other.
 */
export function routingRegistry(
  slots: readonly ConsoleSlot[],
  mode: "single" | "multi",
): ConsoleRegistry<ConsoleSlot> | ConsoleProblem {
  return configurationProblem(slots, mode) ?? registryProblem(slots, mode) ?? new ConsoleRegistry(slots, { mode });
}

function unusableServer(server: string, locationName: string, problem: string): string {
  return `the server ${server} at location '${locationName}' cannot be used: ${problem}`;
}

/**
 * Every configuration problem in a view, by location: each tool's consoles
 * are checked as a call to that tool would check them, and every server its
 * relay registered as unusable is reported, even one left with no tools.
 */
export function configurationProblems(
  slots: readonly ConsoleSlot[],
  mode: "single" | "multi",
  locations: readonly LocationCatalog[] = [],
): Map<string, string[]> {
  const byTool = new Map<string, ConsoleSlot[]>();
  for (const slot of slots) {
    for (const tool of slot.tools) byTool.set(tool, [...(byTool.get(tool) ?? []), slot]);
  }
  const problems = new Map<string, string[]>();
  const add = (locationId: string, message: string) => {
    const list = problems.get(locationId) ?? [];
    if (!list.includes(message)) list.push(message);
    problems.set(locationId, list);
  };
  for (const location of locations) {
    for (const server of location.servers ?? []) {
      if (server.error) add(location.locationId, unusableServer(server.server, location.locationName, server.error));
    }
  }
  for (const group of byTool.values()) {
    const problem = configurationProblem(group, mode);
    if (problem === null) continue;
    for (const locationId of problem.locationIds) add(locationId, problem.message);
  }
  return problems;
}

/** The consoles as a caller sees them, for the tool index and the location list */
export function describeConsoles(
  slots: readonly ConsoleSlot[],
): Array<{ console: string; location_id: string; location_name: string; server: string | null; identity_recorded: boolean }> {
  return slots.map((slot) => ({
    console: slot.console,
    location_id: slot.locationId,
    location_name: slot.locationName,
    server: slot.server,
    identity_recorded: canonicalIdentity(slot.identity) !== null,
  }));
}

/**
 * A tool as a caller in multi mode sees it: its input schema takes `console`,
 * required, naming the consoles that serve it, as the MCP servers describe
 * their own (a read also takes a list or "*"; a write exactly one). A server's
 * own `console` property is replaced, since the caller's view spans more
 * consoles than one server's. A tool that declares no action is left as it
 * is: calls to it are refused.
 */
export function withConsoleArgument(tool: ToolInfo, handles: readonly string[], operation: Operation | null): ToolInfo {
  if (operation === null || handles.length === 0) return tool;
  const schema = toolInputSchema(tool) ?? { type: "object", properties: {} };
  const properties = { ...((schema.properties as Record<string, unknown> | undefined) ?? {}) };
  const names = [...handles].sort();
  properties.console =
    operation === "write"
      ? { type: "string", enum: names, description: "The console to change (exactly one)" }
      : {
          anyOf: [
            { type: "string", enum: [...names, FAN_OUT] },
            { type: "array", items: { type: "string", enum: names }, minItems: 1, uniqueItems: true },
          ],
          description: `The console to read: one, a list, or "${FAN_OUT}" for every console with this tool`,
        };
  const required = Array.isArray(schema.required) ? (schema.required as string[]) : [];
  const inputSchema = {
    ...schema,
    properties,
    required: required.includes("console") ? required : [...required, "console"],
  };
  const { input_schema: _legacy, ...rest } = tool;
  return { ...rest, inputSchema };
}
