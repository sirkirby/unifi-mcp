// src/access.ts
// What a connection may do: look, change or disrupt. The order of the levels,
// how they are stored, how an admin request names one and whether a tool is
// within one are all decided here, so every way of listing or calling a tool
// gets the same answer.

import { isServerDispatcher, toolEffect, toolOperation, type ToolEffect } from "./consoles";
import type { AccessLevel, ToolInfo } from "./types";

/** Narrowest first. Each level allows everything the ones before it do. */
const LEVELS: readonly AccessLevel[] = ["look", "change", "disrupt"];

/** The level that allows tools with each effect */
const LEVEL_FOR: Record<ToolEffect, AccessLevel> = { read: "look", change: "change", disrupt: "disrupt" };

/**
 * The number each level has in a `read_only` column. An earlier Worker reads
 * anything but 0 as read-only, so going back a version narrows a connection
 * and never widens it.
 */
const STORED: Record<AccessLevel, number> = { look: 1, disrupt: 0, change: 2 };

/** What each level allows, as the person approving a connection reads it */
export const LEVEL_MEANING: Record<AccessLevel, string> = {
  look: "Only look",
  change: "Look and make ordinary changes",
  disrupt: "Everything your home device allows, including what can disrupt or delete",
};

const covers = (level: AccessLevel, needed: AccessLevel) => LEVELS.indexOf(level) >= LEVELS.indexOf(needed);
const widest = (levels: AccessLevel[]) => LEVELS[Math.max(0, ...levels.map((level) => LEVELS.indexOf(level)))];

export const storedLevel = (level: AccessLevel): number => STORED[level];

/** The level a stored number stands for. One this version does not know only looks. */
export const levelFrom = (stored: unknown): AccessLevel => LEVELS.find((level) => STORED[level] === stored) ?? "look";

/** A level as the admin API answers it. `read_only` is for a CLI from before there were three. */
export const accessAnswer = (level: AccessLevel) => ({ level, read_only: level === "look" });

/**
 * The level an admin request asks for, or null when it names none. A CLI from
 * before there were three sends `read_only: false` again for a connection it
 * did not mean to change, so that keeps `current` when it is `change`.
 */
export function requestedLevel(
  body: { level?: unknown; read_only?: unknown },
  current: AccessLevel | null = null,
): { level: AccessLevel | null } | { error: string } {
  const { level, read_only } = body;
  if (level !== undefined && read_only !== undefined) return { error: "Send level or read_only, not both" };
  if (level !== undefined) {
    const known = LEVELS.find((one) => one === level);
    return known ? { level: known } : { error: `level must be one of ${LEVELS.join(", ")}` };
  }
  if (read_only === undefined) return { level: null };
  if (typeof read_only !== "boolean") return { error: "read_only must be a boolean" };
  if (read_only) return { level: "look" };
  return { level: current === "change" ? "change" : "disrupt" };
}

/** A tool as one location registered it */
export interface Registration {
  tool: ToolInfo;
  /** The server behind it lists a change tool of its own, so its labels tell an ordinary change from the rest */
  sortsChanges: boolean;
}

/**
 * The level it takes to run a tool where it is registered. Labels from servers
 * that did not yet sort their own changes called opening a port or disarming an
 * alarm an ordinary change, so every write there counts as disruptive. So does
 * a server's dispatcher that is not read-only, since it runs whatever it is given,
 * and a tool that does not say outright that it is not destructive.
 */
function levelAt({ tool, sortsChanges }: Registration): AccessLevel {
  if (tool.annotations?.readOnlyHint === true && toolOperation([tool]) !== "write") return "look";
  const ordinary =
    sortsChanges &&
    tool.annotations?.destructiveHint === false &&
    !isServerDispatcher(tool.name) &&
    toolEffect([tool]) === "change";
  return ordinary ? "change" : "disrupt";
}

/**
 * The least a tool's declared writes ask for. One location's declaration holds at every other, as it
 * does for the relay tool that runs it.
 */
function levelDeclared(tool: ToolInfo): AccessLevel {
  const { readOnlyHint, destructiveHint } = tool.annotations ?? {};
  if (destructiveHint === true && readOnlyHint !== true) return "disrupt";
  if (toolOperation([tool]) !== "write") return "look";
  return toolEffect([tool]) === "change" ? "change" : "disrupt";
}

/** The level that would run a tool at all of these places */
export const levelNeeded = (places: Registration[]): AccessLevel => widest(places.map(levelAt));

/**
 * Whether a connection may run a tool at one or more of the places it is
 * registered. Ask with every place in view first, then with each place a call
 * would reach.
 */
export function mayRun(level: AccessLevel, places: Registration[]): boolean {
  if (runsEverything(level)) return true;
  return (
    covers(level, widest(places.map(({ tool }) => levelDeclared(tool)))) &&
    places.some((place) => covers(level, levelAt(place)))
  );
}

/** Whether a connection may run every tool, so nothing needs looking up */
export const runsEverything = (level: AccessLevel): boolean => level === "disrupt";

/** Whether a connection may run tools with this effect at all */
export const reaches = (level: AccessLevel, effect: ToolEffect): boolean => covers(level, LEVEL_FOR[effect]);
