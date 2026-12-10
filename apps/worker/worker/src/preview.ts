// src/preview.ts
// Preview tokens the worker issues itself. With more than one console in a
// token's view, every change runs after its own preview on the console that
// preview showed. A server that issues its own preview_token enforces that
// itself; for one that does not, the worker issues a token bound to the exact
// request and redeems it before sending the change. The binding mirrors Core's
// request digest: tool, arguments (without confirm, preview_token and
// console, which the target carries), target and caller.

import type { ConsoleSlot } from "./consoles";

export const PREVIEW_TOKEN_ARGUMENT = "preview_token";
/** Worker tokens carry this prefix, so one is never mistaken for a server's token */
export const WORKER_PREVIEW_TOKEN_PREFIX = "wpt_";
export const WORKER_PREVIEW_TTL_SECONDS = 300;
/** Outstanding tokens one caller may hold, and the store's total */
export const MAX_PREVIEW_TOKENS_PER_PRINCIPAL = 64;
export const MAX_PREVIEW_TOKENS = 1024;
/** The refusal code for a change that has not followed its own preview */
export const PREVIEW_REFUSAL = "preview_required";

const DIGEST_EXCLUDED_ARGUMENTS: ReadonlySet<string> = new Set(["confirm", PREVIEW_TOKEN_ARGUMENT, "console"]);

export function isWorkerPreviewToken(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.startsWith(WORKER_PREVIEW_TOKEN_PREFIX) &&
    value.length > WORKER_PREVIEW_TOKEN_PREFIX.length &&
    value.length <= 256
  );
}

/** JSON with every object's keys sorted, so equal values have one spelling */
export function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== "object") {
    const text = JSON.stringify(value);
    return text === undefined ? "null" : text;
  }
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  const entries = Object.keys(value as Record<string, unknown>)
    .sort()
    .map((key) => `${JSON.stringify(key)}:${canonicalJson((value as Record<string, unknown>)[key])}`);
  return `{${entries.join(",")}}`;
}

/** SHA-256 of one request: tool, arguments, where it runs and who asked */
export async function previewDigest(
  toolName: string,
  args: Record<string, unknown>,
  slot: Pick<ConsoleSlot, "locationId" | "server" | "console">,
  principal: string,
): Promise<string> {
  const payload: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(args)) {
    if (!DIGEST_EXCLUDED_ARGUMENTS.has(key)) payload[key] = value;
  }
  const canonical = canonicalJson({
    v: 1,
    tool: toolName,
    target: [slot.locationId, slot.server ?? "", slot.console],
    principal,
    args: payload,
  });
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical));
  return Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function base64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** Compare two digests without stopping at the first difference */
export function sameText(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let difference = 0;
  for (let i = 0; i < a.length; i++) difference |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return difference === 0;
}
