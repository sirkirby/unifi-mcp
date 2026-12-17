// src/targeting.ts
// The console targeting rules, implemented against the versioned cross-runtime
// contract (unifi-console-targeting v1). The Python rules in unifi_core.targeting
// and this module pass the same cases; worker/test/targeting.test.ts reads the
// contract file from unifi-core itself, so the two cannot drift.
//
// Pure functions only: nothing here performs I/O or reads relay state.

export const TARGETING_CONTRACT_VERSION = 1;
export const FAN_OUT = "*";
export const CONSOLE_HANDLE_PATTERN = "^[a-z](?:[a-z0-9-]{0,30}[a-z0-9])?$";
export const RESERVED_CONSOLE_HANDLES: readonly string[] = Object.freeze(["all", "any", "default", "none"]);
export const RISK_CLASSES: readonly string[] = Object.freeze(["erases_data", "reachability", "none"]);
export const READ_ACTION = "read";
export const WRITE_ACTIONS: readonly string[] = Object.freeze(["create", "update", "delete"]);

export type Operation = "read" | "write";

export type RefusalCode = "target_required" | "unknown_console" | "fan_out_write" | "invalid_target" | "unclassified_tool";
export const REFUSAL_CODES: readonly RefusalCode[] = Object.freeze([
  "target_required",
  "unknown_console",
  "fan_out_write",
  "invalid_target",
  "unclassified_tool",
]);

/** Contract configuration codes, plus the worker's own for a name that cannot be a handle */
export type ConfigurationCode =
  | "no_consoles"
  | "duplicate_console"
  | "duplicate_endpoint"
  | "duplicate_identity"
  | "identity_required"
  | "invalid_handle";
export const CONFIGURATION_CODES: readonly ConfigurationCode[] = Object.freeze([
  "no_consoles",
  "duplicate_console",
  "duplicate_endpoint",
  "duplicate_identity",
  "identity_required",
]);

/** A request refused before anything is sent. `code` is part of the contract. */
export class TargetRefused extends Error {
  constructor(
    readonly code: RefusalCode,
    message: string,
  ) {
    super(message);
    this.name = "TargetRefused";
  }
}

/** A set of consoles that cannot be used as configured. `code` is part of the contract. */
export class ConsoleConfigurationError extends Error {
  constructor(
    readonly code: ConfigurationCode,
    message: string,
  ) {
    super(message);
    this.name = "ConsoleConfigurationError";
  }
}

const HANDLE_RE = new RegExp(CONSOLE_HANDLE_PATTERN);

/** Whether `value` is a well-formed, unreserved console handle */
export function isConsoleHandle(value: unknown): value is string {
  return typeof value === "string" && HANDLE_RE.test(value) && !RESERVED_CONSOLE_HANDLES.includes(value);
}

/** A site name: 1-128 code points, no control characters, no U+0020 at either end. Nothing is trimmed. */
export function isValidSite(site: unknown): site is string {
  if (typeof site !== "string") return false;
  const points = Array.from(site);
  if (points.length === 0 || points.length > 128) return false;
  if (points[0] === " " || points[points.length - 1] === " ") return false;
  return points.every((point) => {
    const code = point.codePointAt(0)!;
    return !(code < 0x20 || (code >= 0x7f && code <= 0x9f));
  });
}

const MAC_RE = /^(?:[0-9a-f]{2}([:-]))(?:[0-9a-f]{2}\1){4}[0-9a-f]{2}$|^[0-9a-f]{12}$/;

// Python's str.strip() whitespace (str.isspace), which differs from
// String.prototype.trim(): it includes U+001C-U+001F and U+0085, not U+FEFF.
const PY_SPACE = "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0  -     　";
const PY_SURROUNDING_SPACE = new RegExp(`^[${PY_SPACE}]|[${PY_SPACE}]$`, "u");

/**
 * A console identity token (`mac:<address>` or `controller:<uuid>`) in its one
 * canonical spelling, or null when it is not one. Surrounding whitespace, as
 * Python's str.strip() sees it, is refused, not trimmed; the value is 1-64
 * code points, as Core counts it.
 */
export function canonicalIdentity(token: unknown): string | null {
  if (typeof token !== "string") return null;
  const colon = token.indexOf(":");
  if (colon < 0) return null;
  const kind = token.slice(0, colon);
  const value = token.slice(colon + 1);
  const length = Array.from(value).length;
  if (length === 0 || length > 64 || PY_SURROUNDING_SPACE.test(value)) return null;
  if (kind === "controller") return `controller:${value.toLowerCase()}`;
  if (kind !== "mac") return null;
  const lower = value.toLowerCase();
  if (!MAC_RE.test(lower)) return null;
  const digits = lower.replace(/[:-]/g, "");
  const mac = digits.match(/../g)!.join(":");
  if (mac === "00:00:00:00:00:00" || mac === "ff:ff:ff:ff:ff:ff") return null;
  return `mac:${mac}`;
}

/**
 * Whether a tool reads or writes, from its declared permission_action and risk
 * class only, compared exactly as declared. Anything else is refused.
 */
export function operationFor(permissionAction: unknown, risk: unknown = null): Operation {
  if (risk !== null && risk !== undefined && !(typeof risk === "string" && RISK_CLASSES.includes(risk))) {
    throw new TargetRefused("unclassified_tool", `the risk class must be one of ${[...RISK_CLASSES].sort().join(", ")}`);
  }
  if (typeof permissionAction !== "string") {
    throw new TargetRefused("unclassified_tool", "the tool's declared action must be text");
  }
  if (WRITE_ACTIONS.includes(permissionAction)) return "write";
  if (permissionAction === READ_ACTION) {
    return risk === null || risk === undefined || risk === "none" ? "read" : "write";
  }
  throw new TargetRefused(
    "unclassified_tool",
    "the tool declares no read, create, update or delete action, so where it may run cannot be decided",
  );
}

/** One console a registry holds. `endpoint` is an opaque label for where it is reached. */
export interface ConsoleEntry {
  console: string;
  endpoint: string;
  identity: string | null;
  defaultSite?: string | null;
}

/** A resolved target: one console handle and the site the request runs on */
export interface Target {
  console: string;
  site: string | null;
}

export interface RegistryOptions {
  /**
   * The mode to resolve requests in. Defaults to the count of entries. A
   * surface whose caller sees more consoles than this registry holds (the
   * worker: a token's whole view, a tool's consoles) passes "multi".
   */
  mode?: "single" | "multi";
}

/**
 * The closed set of consoles a request may reach. Construction refuses what
 * the contract refuses, checked in contract order: an empty set; then per
 * console a repeated handle, endpoint or identity; then, in multi mode, any
 * console without an identity. A name that is not a valid handle is refused
 * too (`invalid_handle`), as a console profile refuses it.
 */
export class ConsoleRegistry<T extends ConsoleEntry = ConsoleEntry> {
  readonly mode: "single" | "multi";
  private readonly byHandle = new Map<string, T>();

  constructor(entries: readonly T[], options: RegistryOptions = {}) {
    if (entries.length === 0) {
      throw new ConsoleConfigurationError("no_consoles", "at least one console must be configured");
    }
    const endpoints = new Map<string, string>();
    const identities = new Map<string, string>();
    for (const entry of entries) {
      if (!isConsoleHandle(entry.console)) {
        throw new ConsoleConfigurationError(
          "invalid_handle",
          "a console name must be 1-32 lower-case letters, digits and inner hyphens, starting with a letter, " +
            `and not one of ${RESERVED_CONSOLE_HANDLES.join(", ")}`,
        );
      }
      if (this.byHandle.has(entry.console)) {
        throw new ConsoleConfigurationError("duplicate_console", `console '${entry.console}' is configured twice`);
      }
      const sameEndpoint = endpoints.get(entry.endpoint);
      if (sameEndpoint !== undefined) {
        throw new ConsoleConfigurationError(
          "duplicate_endpoint",
          `consoles '${sameEndpoint}' and '${entry.console}' point at the same place`,
        );
      }
      endpoints.set(entry.endpoint, entry.console);
      if (entry.identity !== null) {
        const identity = canonicalIdentity(entry.identity) ?? entry.identity;
        const sameIdentity = identities.get(identity);
        if (sameIdentity !== undefined) {
          throw new ConsoleConfigurationError(
            "duplicate_identity",
            `consoles '${sameIdentity}' and '${entry.console}' are the same console`,
          );
        }
        identities.set(identity, entry.console);
      }
      this.byHandle.set(entry.console, entry);
    }
    this.mode = options.mode ?? (this.byHandle.size === 1 ? "single" : "multi");
    if (this.mode === "multi") {
      const missing = [...this.byHandle.values()]
        .filter((entry) => entry.identity === null || canonicalIdentity(entry.identity) === null)
        .map((entry) => entry.console)
        .sort();
      if (missing.length > 0) {
        throw new ConsoleConfigurationError(
          "identity_required",
          "with more than one console, each needs the identity recorded when it was added; " +
            `missing for ${missing.join(", ")}`,
        );
      }
    }
  }

  /** Every handle, in configuration order */
  handles(): string[] {
    return [...this.byHandle.keys()];
  }

  get(handle: unknown): T | undefined {
    return typeof handle === "string" ? this.byHandle.get(handle) : undefined;
  }

  only(): T {
    if (this.mode !== "single") throw new Error("more than one console is configured");
    return this.byHandle.values().next().value as T;
  }
}

/**
 * Turn a request's console and site into the targets it runs on. A write
 * always returns exactly one target. Checks run in contract order and the
 * first failure is the refusal; nothing has been sent when it throws.
 */
export function resolveTargets(
  registry: ConsoleRegistry,
  console: unknown,
  operation: unknown,
  site: unknown = null,
): Target[] {
  if (operation !== "read" && operation !== "write") {
    throw new TargetRefused("invalid_target", "operation must be 'read' or 'write'");
  }
  if (site !== null && site !== undefined && !isValidSite(site)) {
    throw new TargetRefused(
      "invalid_target",
      "site must be 1-128 characters with no control characters and no surrounding spaces",
    );
  }
  const handles = requestedHandles(registry, console, operation);
  return handles.map((handle) => {
    const entry = registry.get(handle);
    if (entry === undefined) {
      const named = isConsoleHandle(handle) ? `console '${handle}'` : "that console";
      throw new TargetRefused(
        "unknown_console",
        `${named} is not available; available consoles: ${registry.handles().join(", ")}`,
      );
    }
    const resolvedSite = site === null || site === undefined ? (entry.defaultSite ?? null) : (site as string);
    return { console: handle, site: resolvedSite };
  });
}

function requestedHandles(registry: ConsoleRegistry, console: unknown, operation: Operation): string[] {
  if (console === null || console === undefined) {
    if (registry.mode === "single") return [registry.only().console];
    throw new TargetRefused(
      "target_required",
      `more than one console is available, so every request must name one in its console argument: ${registry.handles().join(", ")}`,
    );
  }
  if (typeof console === "string") {
    if (console !== FAN_OUT) return [console];
    if (operation === "write") throw new TargetRefused("fan_out_write", "a change runs on exactly one console; name it");
    return registry.handles();
  }
  if (Array.isArray(console)) {
    if (operation === "write") {
      throw new TargetRefused("fan_out_write", "a change runs on exactly one console; name it as a single value");
    }
    if (console.length === 0) throw new TargetRefused("invalid_target", "a list of consoles must name at least one");
    if (!console.every((item) => typeof item === "string")) {
      throw new TargetRefused("invalid_target", "a list of consoles holds console names only");
    }
    if (console.includes(FAN_OUT)) throw new TargetRefused("invalid_target", `'${FAN_OUT}' stands alone, not inside a list`);
    if (new Set(console).size !== console.length) {
      throw new TargetRefused("invalid_target", "a list of consoles names each console once");
    }
    return [...console] as string[];
  }
  throw new TargetRefused("invalid_target", "console must be a console name, a list of names, or '*'");
}
