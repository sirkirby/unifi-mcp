// src/access.ts
// What a connection may do: look, change or disrupt. The order of the levels,
// how they are stored, how an admin request names one and whether a tool is
// within one are all decided here, so every way of listing or calling a tool
// gets the same answer.

import { toolEffect, type ToolEffect } from "./consoles";
import ORDINARY_CHANGES from "./ordinary-changes.json";
import type { AccessLevel, ToolInfo } from "./types";

/** Narrowest first. Each level allows everything the ones before it do. */
const LEVELS: readonly AccessLevel[] = ["look", "change", "disrupt"];

/** The level that allows tools with each effect */
const LEVEL_FOR: Record<ToolEffect, AccessLevel> = { read: "look", change: "change", disrupt: "disrupt" };
const EFFECT_AT: Record<AccessLevel, ToolEffect> = { look: "read", change: "change", disrupt: "disrupt" };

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

/** The locations a stored connection reaches, by id. Null is every one, also those added later. */
export const locationsOf = (stored: unknown): string[] | null => (stored === null ? null : (JSON.parse(String(stored)) as string[]));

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

/**
 * The changes reviewed as ordinary, by name. A server's label alone is not enough:
 * servers already installed call changes ordinary that have since been found to cut
 * someone off or let someone in, and they keep doing so until they are updated.
 */
const ORDINARY: ReadonlySet<string> = new Set(ORDINARY_CHANGES);

/**
 * Whether a tool only reads: its server says so, and nothing else it declares says otherwise. A risk or an
 * action this version does not know counts as saying otherwise.
 */
const onlyReads = ({ annotations, permission_action: action, risk }: ToolInfo): boolean =>
  annotations?.readOnlyHint === true && (action ?? "read") === "read" && (risk ?? "none") === "none";

function effectAt(tool: ToolInfo): ToolEffect {
  if (onlyReads(tool)) return "read";
  const ordinary = listedAsOrdinary(tool.name) && tool.annotations?.destructiveHint === false && toolEffect([tool]) === "change";
  return ordinary ? "change" : "disrupt";
}

/**
 * What a tool does, by its labels and the list; the widest answer of any place
 * wins. A write is ordinary only when it is on the list and its server says so
 * too. That leaves out a server's dispatcher, which runs whatever it is given.
 * This decides both the level a tool takes and the relay tool that runs it,
 * since a client may always allow `unifi_change`.
 */
export const reviewedEffect = (records: readonly ToolInfo[]): ToolEffect =>
  EFFECT_AT[records.length ? widest(records.map(levelAt)) : "disrupt"];

/** Whether a change was reviewed as ordinary, whatever the server that registered it says */
export const listedAsOrdinary = (toolName: string): boolean => ORDINARY.has(toolName);

/**
 * A tool with the labels to show for it, given everywhere the caller may run it.
 * A client goes by them when it decides what to ask about, so a write shows what
 * was reviewed here, not what an older server calls it.
 */
export function withReviewedHints(tool: ToolInfo, records: readonly ToolInfo[]): ToolInfo {
  const effect = reviewedEffect(records);
  if (effect === "read") return tool;
  return { ...tool, annotations: { ...tool.annotations, readOnlyHint: false, destructiveHint: effect === "disrupt" } };
}

/** The level it takes to run a tool as one location registered it */
const levelAt = (tool: ToolInfo): AccessLevel => LEVEL_FOR[effectAt(tool)];

/**
 * The least a tool's declared writes ask for. One location's declaration holds at every other, as it
 * does for the relay tool that runs it.
 */
function levelDeclared(tool: ToolInfo): AccessLevel {
  const { readOnlyHint, destructiveHint } = tool.annotations ?? {};
  if (destructiveHint === true && readOnlyHint !== true) return "disrupt";
  if ((tool.permission_action ?? "read") === "read" && (tool.risk ?? "none") === "none") return "look";
  return toolEffect([tool]) === "change" ? "change" : "disrupt";
}

/**
 * Whether a connection may run a tool at one or more of the places it is
 * registered. Ask with every place in view first, then with each place a call
 * would reach.
 */
export function mayRun(level: AccessLevel, places: ToolInfo[]): boolean {
  if (runsEverything(level)) return true;
  return (
    covers(level, widest(places.map(levelDeclared))) &&
    places.some((place) => covers(level, levelAt(place)))
  );
}

/** The least level that passes every one of these checks, each the places one `mayRun` was asked about */
export const levelNeeded = (checks: ToolInfo[][]): AccessLevel =>
  LEVELS.find((level) => checks.every((places) => mayRun(level, places))) ?? "disrupt";

/** Whether a connection may run every tool, so nothing needs looking up */
export const runsEverything = (level: AccessLevel): boolean => level === "disrupt";

/** Whether a connection may run tools with this effect at all */
export const reaches = (level: AccessLevel, effect: ToolEffect): boolean => covers(level, LEVEL_FOR[effect]);
