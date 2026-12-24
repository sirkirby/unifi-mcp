// src/consoles.ts
// The consoles a caller can reach through the relays it sees, and how one tool
// call is resolved to them. Pure functions over registered catalogs; the
// targeting rules themselves live in targeting.ts.
//
// Every local server behind a relay serves one or more consoles:
// - a server that publishes more than one console (a multi-console MCP server)
//   serves each under its own handle and takes the `console` argument itself;
// - a server that publishes one named console serves it under that handle;
// - a server that publishes none (an unnamed single console) serves one console
//   named after its location, with no recorded identity. It works while it is
//   the only console a caller sees, and is refused in multi mode until setup
//   names it;
// - a legacy server (its tools take `console` but it publishes none), or any
//   server behind a relay that predates console targeting, is also one console
//   named after its location. Calls to it pass through unchanged, exactly as
//   before console targeting, while it is the only console a caller sees; in
//   multi mode it is refused until it (and its relay) is upgraded.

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
  /**
   * What predates console targeting here: "relay" (it registered no servers)
   * or "server" (its tools take console but it lists no consoles). Calls to a
   * legacy console pass through unchanged in single mode.
   */
  legacy: "relay" | "server" | null;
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
    // A server that registered resources but no tools still serves a console a caller can read.
    for (const server of location.servers ?? []) {
      if ((server.resources?.length ?? 0) > 0 && !toolsByServer.has(server.server)) {
        toolsByServer.set(server.server, new Set());
      }
    }
    for (const [key, tools] of toolsByServer) {
      const server = registered.get(key);
      const legacy = location.servers === null ? "relay" : server?.legacy_console ? "server" : null;
      const fallback: ConsoleSlot = {
        locationId: location.locationId,
        locationName: location.locationName,
        server: key === UNNAMED_SERVER ? null : key,
        tools,
        console: location.locationName,
        endpoint: endpointOf(location.locationId, key, location.locationName),
        identity: null,
        defaultSite: null,
        forwardConsole: false,
        published: false,
        legacy,
        problem: null,
      };
      if (server?.error) {
        slots.push({ ...fallback, legacy: null, problem: server.error });
        continue;
      }
      const consoles = server?.consoles ?? null;
      if (consoles === null || consoles.length === 0) {
        slots.push(fallback);
        continue;
      }
      for (const published of consoles) {
        slots.push({
          ...fallback,
          console: published.console,
          endpoint: endpointOf(location.locationId, key, published.console),
          identity: canonicalIdentity(published.identity),
          defaultSite: published.default_site ?? null,
          forwardConsole: consoles.length > 1,
          published: true,
          legacy: null,
        });
      }
    }
  }
  return slots;
}

function endpointOf(locationId: string, server: string, handle: string): string {
  return JSON.stringify([locationId, server, handle]);
}

/**
 * Which console a slot is, for counting them. Products that publish a console
 * are one console only when both name and identity match. A console named
 * after its location is never the same as a published one, even under the
 * same name, since nothing recorded says it is; the unnamed products at one
 * location count as one console between them, as before console targeting.
 */
export function consoleKey(slot: ConsoleSlot): string {
  return slot.published
    ? JSON.stringify(["published", slot.console, canonicalIdentity(slot.identity)])
    : JSON.stringify(["location", slot.locationId]);
}

/** single when the caller can reach one console, multi otherwise */
export function consoleMode(slots: readonly ConsoleSlot[]): "single" | "multi" {
  return new Set(slots.map(consoleKey)).size > 1 ? "multi" : "single";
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

/** What running a tool can do, which decides the relay tool that may run it */
export type ToolEffect = "read" | "change" | "disrupt";

const EFFECT_ORDER: readonly ToolEffect[] = ["read", "change", "disrupt"];

/**
 * How far a tool can reach, from what every location declares for it; the
 * widest answer wins. Disruptive is any delete, any declared risk class and
 * anything annotated destructive (a reboot, a power cut, an unlocked door).
 * A tool that says nothing about itself counts as disruptive, as MCP's own
 * default for destructiveHint does.
 */
export function toolEffect(records: readonly ToolInfo[]): ToolEffect {
  const effects = records.map((record): ToolEffect => {
    const { readOnlyHint, destructiveHint } = record.annotations ?? {};
    const action = record.permission_action ?? null;
    if (readOnlyHint === true && (action === null || action === "read")) return "read";
    if (action === "delete" || destructiveHint === true) return "disrupt";
    if (record.risk && record.risk !== "none") return "disrupt";
    return destructiveHint === false || action !== null ? "change" : "disrupt";
  });
  return effects.reduce(
    (widest, effect) => (EFFECT_ORDER.indexOf(effect) > EFFECT_ORDER.indexOf(widest) ? effect : widest),
    effects.length ? "read" : "disrupt",
  );
}

/**
 * A server's own dispatcher, such as protect_execute. It runs whatever it is
 * given, so its own annotations say nothing about what a call through it does.
 * It is never listed and no effect tool runs it; the tools behind it are listed.
 */
export function isServerDispatcher(toolName: string): boolean {
  return /^(unifi|protect|access|sitemanager|innerspace|drive)_(read|change|disrupt|execute|batch|batch_status|batch_cancel|tool_index)$/.test(toolName);
}

/** The product in a server key such as unifi-network-mcp, upper-cased for its settings prefix */
function productPrefix(server: string | null): string {
  const match = server?.match(/^unifi-([a-z]+)-mcp/);
  return match ? match[1].toUpperCase() : "<PRODUCT>";
}

/** The product's name, as a person would say it, from a server key */
function productName(server: string | null): string {
  const match = server?.match(/^unifi-([a-z]+)-mcp/);
  if (!match) return "product";
  const word = match[1];
  return word === "innerspace" ? "InnerSpace" : word.charAt(0).toUpperCase() + word.slice(1);
}

function place(slot: ConsoleSlot): string {
  return `location '${slot.locationName}'${slot.server ? ` (${slot.server})` : ""}`;
}

/** The set-env form that names a product's console, which records its identity */
function setEnv(slot: ConsoleSlot, name: string): string {
  return `set-env.sh --target <target> UNIFI_${productPrefix(slot.server)}_CONSOLE_NAME=${name}`;
}

/**
 * What to do about a console with no name or recorded identity: the
 * one-command setup fix for that server's own product. When another product at
 * the same location already names its console, giving this one the same name
 * joins them into one console (the same physical console reached by two
 * products), which is usually what the user wants.
 */
export function nameConsoleFix(slot: ConsoleSlot, view: readonly ConsoleSlot[] = []): string {
  const restart = "then restart the server; the relay registers it on its next refresh";
  if (slot.published) {
    return (
      `console '${slot.console}' at ${place(slot)} has no recorded identity; re-run that server's setup for it ` +
      `(${setEnv(slot, slot.console)}) so the identity is recorded, ${restart}`
    );
  }
  const named = [
    ...new Set(
      view
        .filter(
          (other) =>
            other.locationId === slot.locationId &&
            other.server !== slot.server &&
            other.published &&
            canonicalIdentity(other.identity) !== null,
        )
        .map((other) => other.console),
    ),
  ];
  const join = named.length
    ? ` If it is the same console as ${named.map((name) => `'${name}'`).join(" or ")}, already named at this ` +
      `location, give it the same name (${setEnv(slot, named[0])}): the same name and identity join them into one ` +
      "console. Otherwise name it on its own."
    : "";
  return (
    `the ${productName(slot.server)} console at ${place(slot)} has no name or recorded identity; name it with that ` +
    `server's setup: ${setEnv(slot, "<name>")} (setup reads and records its identity; a server configured only by ` +
    `environment sets UNIFI_${productPrefix(slot.server)}_CONSOLE_NAME and ` +
    `UNIFI_${productPrefix(slot.server)}_CONSOLE_IDENTITY, read with python -m unifi_core.targeting.read_identity), ` +
    `${restart}.${join}`
  );
}

/** What to do about a console that predates console targeting, once more than one console is in view */
export function upgradeFix(slot: ConsoleSlot): string {
  const product = productName(slot.server);
  if (slot.legacy === "relay") {
    return (
      `the relay at location '${slot.locationName}' predates console targeting, so the worker cannot tell its ` +
      `consoles apart once a token sees more than one; upgrade that relay and its ${product} server, and name the ` +
      `console with the server's setup if asked (${setEnv(slot, "<name>")})`
    );
  }
  return (
    `the ${product} server at ${place(slot)} takes a console but does not list its consoles; upgrade that ` +
    "location's server (and relay) so the worker can route to its consoles once a token sees more than one"
  );
}

/** Why a set of consoles cannot be routed, and the locations it concerns */
export interface ConsoleProblem {
  message: string;
  locationIds: string[];
}

function unusableServer(server: string, locationName: string, problem: string): string {
  return `the server ${server} at location '${locationName}' cannot be used: ${problem}`;
}

/**
 * Names and identities that conflict across a caller's whole view, as Core's
 * registry refuses them: one console name used for consoles at two locations
 * or with two different identities (duplicate_console), then one identity
 * under two names (duplicate_identity). Keyed by the endpoint of each console
 * concerned. The same name and identity published by two products at one
 * location is one console, not a conflict.
 */
export function viewConflicts(view: readonly ConsoleSlot[]): Map<string, ConsoleProblem> {
  const conflicts = new Map<string, ConsoleProblem>();
  const mark = (slots: readonly ConsoleSlot[], message: string) => {
    const problem = { message, locationIds: [...new Set(slots.map((slot) => slot.locationId))] };
    for (const slot of slots) if (!conflicts.has(slot.endpoint)) conflicts.set(slot.endpoint, problem);
  };
  const byName = new Map<string, ConsoleSlot[]>();
  for (const slot of view) byName.set(slot.console, [...(byName.get(slot.console) ?? []), slot]);
  for (const [name, named] of byName) {
    const locations = new Set(named.map((slot) => slot.locationId));
    const identities = new Set(named.map((slot) => canonicalIdentity(slot.identity)).filter((id) => id !== null));
    if (locations.size > 1 || identities.size > 1) {
      mark(
        named,
        `console name '${name}' is used by more than one console (${[...new Set(named.map(place))].join(", ")}); ` +
          "each console a token sees needs its own name: rename one with its server's setup, or rename the location",
      );
    }
  }
  const byIdentity = new Map<string, ConsoleSlot[]>();
  for (const slot of view) {
    const identity = canonicalIdentity(slot.identity);
    if (identity !== null) byIdentity.set(identity, [...(byIdentity.get(identity) ?? []), slot]);
  }
  for (const same of byIdentity.values()) {
    const names = [...new Set(same.map((slot) => slot.console))];
    if (names.length > 1) {
      mark(
        same,
        `consoles ${names.map((name) => `'${name}'`).join(" and ")} are the same console ` +
          "under different names; give them one name with each server's setup, or remove one",
      );
    }
  }
  return conflicts;
}

/**
 * Why a set of consoles (the consoles serving one tool) cannot be routed, with
 * what to do about it, or null when it can. `mode` and `view` are the caller's
 * whole view. Checked in the contract's order: an unusable server, a name
 * used twice, one identity under two names, then (multi mode only) a console
 * that predates console targeting or has no name or recorded identity, then
 * the registry's own rules.
 */
export function configurationProblem(
  slots: readonly ConsoleSlot[],
  mode: "single" | "multi",
  view: readonly ConsoleSlot[] = slots,
): ConsoleProblem | null {
  const broken = slots.find((slot) => slot.problem !== null);
  if (broken) {
    return {
      message: unusableServer(broken.server ?? "(unnamed)", broken.locationName, broken.problem!),
      locationIds: [broken.locationId],
    };
  }
  const conflicts = viewConflicts(view);
  const conflict = slots.map((slot) => conflicts.get(slot.endpoint)).find((problem) => problem !== undefined);
  if (conflict) return conflict;
  // One console in view routes without a name, as before console targeting,
  // so its name (perhaps its location's) need not be a valid handle.
  if (mode === "single") return null;
  const legacy = slots.find((slot) => slot.legacy !== null);
  if (legacy) return { message: upgradeFix(legacy), locationIds: [legacy.locationId] };
  const unnamed = slots.find((slot) => !isConsoleHandle(slot.console) || canonicalIdentity(slot.identity) === null);
  if (unnamed) return { message: nameConsoleFix(unnamed, view), locationIds: [unnamed.locationId] };
  return registryProblem(slots, mode);
}

function registryProblem(slots: readonly ConsoleSlot[], mode: "single" | "multi"): ConsoleProblem | null {
  try {
    new ConsoleRegistry(slots, { mode });
  } catch (error) {
    if (!(error instanceof ConsoleConfigurationError)) throw error;
    if (error.code === "invalid_handle" && slots.length === 1 && !slots[0].published) {
      // One console in view, named after its location, and the caller named it.
      const [slot] = slots;
      return {
        message:
          `the location name '${slot.locationName}' cannot be used as a console name; leave console out while this ` +
          `is the only console, or name the console with its server's setup: ${setEnv(slot, "<name>")}`,
        locationIds: [slot.locationId],
      };
    }
    return { message: error.message, locationIds: [...new Set(slots.map((slot) => slot.locationId))] };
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
  view: readonly ConsoleSlot[] = slots,
): ConsoleRegistry<ConsoleSlot> | ConsoleProblem {
  return (
    configurationProblem(slots, mode, view) ?? registryProblem(slots, mode) ?? new ConsoleRegistry(slots, { mode })
  );
}

/**
 * Every configuration problem in a view, by location: each tool's consoles
 * are checked as a call to that tool would check them, every name or identity
 * conflict is reported wherever it is, and so is every server its relay
 * registered as unusable, even one left with no tools.
 */
export function configurationProblems(
  slots: readonly ConsoleSlot[],
  mode: "single" | "multi",
  locations: readonly LocationCatalog[] = [],
): Map<string, string[]> {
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
  for (const conflict of viewConflicts(slots).values()) {
    for (const locationId of conflict.locationIds) add(locationId, conflict.message);
  }
  const byTool = new Map<string, ConsoleSlot[]>();
  for (const slot of slots) {
    for (const tool of slot.tools) byTool.set(tool, [...(byTool.get(tool) ?? []), slot]);
  }
  for (const group of byTool.values()) {
    const problem = configurationProblem(group, mode, slots);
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
 * consoles than one server's. A write that can be previewed also takes
 * `preview_token`, which its confirm needs whatever the server's own schema
 * says. A tool that declares no action is left as it is: calls to it are
 * refused.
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
  if (operation === "write" && Object.prototype.hasOwnProperty.call(properties, "confirm")) {
    properties.preview_token = {
      type: "string",
      description: "The preview_token from this change's preview (confirm=false); required with confirm=true",
    };
  }
  const required = Array.isArray(schema.required) ? (schema.required as string[]) : [];
  const inputSchema = {
    ...schema,
    properties,
    required: required.includes("console") ? required : [...required, "console"],
  };
  const { input_schema: _legacy, ...rest } = tool;
  return { ...rest, inputSchema };
}

/** Whether a tool's input schema declares an argument */
export function takesArgument(tool: ToolInfo | undefined, name: string): boolean {
  const properties = tool ? (toolInputSchema(tool)?.properties as Record<string, unknown> | undefined) : undefined;
  return !!properties && Object.prototype.hasOwnProperty.call(properties, name);
}
