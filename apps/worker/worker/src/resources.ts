// src/resources.ts
// Which console an MCP resource URI is read from: Core's rule
// (unifi_core.targeting.resources), held to the contract's resource_cases and
// resource_uri_cases in test/targeting.test.ts so the two cannot drift.
//
// With more than one console the console is part of the URI, right after the
// scheme: protect://consoles/barn/events/stream. A resource is one document
// from one console: it never fans out. URIs are compared exactly as given:
// nothing is percent-decoded, trimmed or case-folded.
//
// A server with one console hands out its resources' own URIs; with more than
// one console in view the worker labels what it read from such a server
// (resourceUrisFromConsole) so every URI in it reads back as written.
//
// Pure functions only: nothing here performs I/O or reads relay state.

import { ConsoleRegistry, FAN_OUT, TargetRefused, isConsoleHandle, resolveTargets, type Target } from "./targeting";

export const RESOURCE_CONSOLE_SEGMENT = "consoles";
/** The template variable a resource names in place of a handle, so one template serves every console */
export const CONSOLE_URI_VARIABLE = "{console}";

const URI_RE = /^([a-z][a-z0-9+.-]*):\/\/([\s\S]+)$/;
const PREFIX = `${RESOURCE_CONSOLE_SEGMENT}/`;
/** A simple template variable, {name}: the only expression a label match expands */
const VARIABLE_RE = /\{([A-Za-z0-9_]+)\}/g;

function parts(uri: unknown): [string, string] | null {
  if (typeof uri !== "string") return null;
  const match = URI_RE.exec(uri);
  return match ? [match[1], match[2]] : null;
}

function namesConsole(rest: string): boolean {
  return rest === RESOURCE_CONSOLE_SEGMENT || rest.startsWith(PREFIX);
}

/**
 * `uri` read from `console`: a handle, or CONSOLE_URI_VARIABLE for a template.
 * Throws an Error for a URI that is not scheme://path, one that already starts
 * with the consoles segment, or a console that is neither: programming errors.
 */
export function consoleResourceUri(uri: string, console: string): string {
  const found = parts(uri);
  if (found === null) throw new Error("a resource URI is scheme://path with a lower-case scheme");
  const [scheme, rest] = found;
  if (namesConsole(rest)) {
    throw new Error(`a resource's own URI cannot start with the '${RESOURCE_CONSOLE_SEGMENT}' segment`);
  }
  if (console !== CONSOLE_URI_VARIABLE && !isConsoleHandle(console)) {
    throw new Error("console must be a console handle or the {console} template variable");
  }
  return `${scheme}://${PREFIX}${console}/${rest}`;
}

/**
 * The console a URI names (null when it names none), exactly as written, and
 * the resource's own URI. Refuses (invalid_target) a URI that is not
 * scheme://path, or that names a console with no resource after it.
 */
export function splitConsoleResourceUri(uri: unknown): { console: string | null; uri: string } {
  const found = parts(uri);
  if (found === null) throw new TargetRefused("invalid_target", "a resource URI is scheme://path with a lower-case scheme");
  const [scheme, rest] = found;
  if (!namesConsole(rest)) return { console: null, uri: `${scheme}://${rest}` };
  const after = rest.slice(PREFIX.length);
  const slash = after.indexOf("/");
  const console = slash < 0 ? after : after.slice(0, slash);
  const path = slash < 0 ? "" : after.slice(slash + 1);
  if (!console || slash < 0 || !path) {
    throw new TargetRefused(
      "invalid_target",
      `a resource URI that names a console continues with the resource: scheme://${PREFIX}<console>/<resource>`,
    );
  }
  return { console, uri: `${scheme}://${path}` };
}

/** The target of a read whose URI named `console` (null: it named none); steps 3 and 4 of the rule */
export function resolveResourceConsole(registry: ConsoleRegistry, console: string | null): Target {
  if (console === FAN_OUT) {
    throw new TargetRefused("invalid_target", "a resource is read from one console; name it in the URI");
  }
  return resolveTargets(registry, console, "read")[0];
}

/**
 * The console and site a resource read runs on, and the resource's own URI.
 * Checks run in contract order: the URI's form; a URI naming no console
 * (refused with more than one); "*" as the console; the console is configured.
 * With one console, a URI that names it is accepted too.
 */
export function resolveResourceTarget(registry: ConsoleRegistry, uri: unknown): { target: Target; uri: string } {
  const split = splitConsoleResourceUri(uri);
  if (split.console === null && registry.mode === "multi") {
    throw new TargetRefused(
      "target_required",
      "more than one console is available, so a resource URI must name one after the scheme, " +
        `as scheme://${PREFIX}<console>/<resource>; available consoles: ${registry.handles().join(", ")}`,
    );
  }
  return { target: resolveResourceConsole(registry, split.console), uri: split.uri };
}

/**
 * Whether `uri` is one `template` (RFC 6570) can produce, used to pick which
 * server serves a resource; that server still matches the URI itself. A simple
 * {var} never spans a "/", "?" or "#"; query and fragment expansions are optional.
 */
export function templateMatches(template: string, uri: string): boolean {
  let pattern = "";
  let index = 0;
  for (const match of template.matchAll(/\{([^}]*)\}/g)) {
    pattern += escapeRegExp(template.slice(index, match.index));
    const operator = match[1].charAt(0);
    pattern +=
      operator === "?" || operator === "&"
        ? "(?:[?&][^#]*)?"
        : operator === "#"
          ? "(?:#.*)?"
          : operator === "+"
            ? "[^?#]+"
            : operator === "/"
              ? "(?:/[^?#]*)?"
              : operator === "." || operator === ";"
                ? `(?:\\${operator}[^/?#]*)?`
                : "[^/?#]+";
    index = match.index! + match[0].length;
  }
  pattern += escapeRegExp(template.slice(index));
  return new RegExp(`^${pattern}$`).test(uri);
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Core's `resource_uri_served`: whether `uri` is the resource `resource` names,
 * that URI or one its template produces. A simple {name} variable stands for
 * one or more characters other than "/", "?" and "#"; a template with any other
 * expression, or a resource that names a console, serves no URI here, since
 * this match decides which strings are labelled.
 */
export function resourceUriServed(uri: string, resource: string): boolean {
  const found = parts(resource);
  if (found === null || namesConsole(found[1])) return false;
  if (!resource.includes("{") && !resource.includes("}")) return uri === resource;
  let pattern = "";
  let index = 0;
  for (const match of resource.matchAll(VARIABLE_RE)) {
    const literal = resource.slice(index, match.index);
    if (literal.includes("{") || literal.includes("}")) return false;
    pattern += escapeRegExp(literal) + "[^/?#]+";
    index = match.index! + match[0].length;
  }
  const tail = resource.slice(index);
  if (tail.includes("{") || tail.includes("}")) return false;
  return new RegExp(`^${pattern}${escapeRegExp(tail)}$`).test(uri);
}

/**
 * Core's `resource_uris_from_console`: `value`, a JSON value read from
 * `console`, with every string that is exactly a URI one of `resources` serves,
 * naming no console, put on that console. Object keys, strings that only contain
 * a URI and everything else are unchanged; `value` itself is not modified.
 * Throws an Error when `console` is not a handle: a programming error.
 */
export function resourceUrisFromConsole(value: unknown, console: string, resources: readonly string[]): unknown {
  if (!isConsoleHandle(console)) throw new Error("resource URIs are labelled with a console handle");
  const label = (item: unknown): unknown => {
    if (typeof item === "string") {
      const found = parts(item);
      if (found !== null && !namesConsole(found[1]) && resources.some((resource) => resourceUriServed(item, resource))) {
        return consoleResourceUri(item, console);
      }
      return item;
    }
    if (Array.isArray(item)) return item.map(label);
    if (item !== null && typeof item === "object") {
      return Object.fromEntries(Object.entries(item as Record<string, unknown>).map(([key, entry]) => [key, label(entry)]));
    }
    return item;
  };
  return label(value);
}
