// src/preview.ts
// Preview tokens the worker issues itself. With more than one console in a
// token's view, every change runs after its own preview on the console that
// preview showed. The worker issues a token bound to the exact request and
// redeems it before sending the change; a server's own preview_token is kept
// sealed under that token and forwarded only with the confirm, since a server
// in bypass mode would accept one it never checks. The binding mirrors Core's
// request digest: tool, arguments (without confirm, preview_token and
// console, which the target carries), target and caller.

import type { ConsoleSlot } from "./consoles";
import { canonicalIdentity } from "./targeting";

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
  slot: Pick<ConsoleSlot, "locationId" | "server" | "console" | "identity" | "defaultSite">,
  principal: string,
): Promise<string> {
  // A null-prototype object, so an argument named "__proto__" is an own key
  // and is hashed like any other, not swallowed as the object's prototype.
  const payload: Record<string, unknown> = Object.create(null);
  for (const [key, value] of Object.entries(args)) {
    if (!DIGEST_EXCLUDED_ARGUMENTS.has(key)) payload[key] = value;
  }
  const canonical = canonicalJson({
    v: 1,
    tool: toolName,
    target: [slot.locationId, slot.server ?? "", slot.console, canonicalIdentity(slot.identity), slot.defaultSite ?? null],
    principal,
    args: payload,
  });
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical));
  return Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** An AES-GCM key derived from a worker token, which only its holder can present */
async function sealingKey(workerToken: string): Promise<CryptoKey> {
  const material = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`wpt-seal:${workerToken}`));
  return crypto.subtle.importKey("raw", material, "AES-GCM", false, ["encrypt", "decrypt"]);
}

/**
 * Seal a server's preview token under its worker token, so the stored record
 * alone does not reveal it: base64url of a 12-byte IV and the ciphertext.
 */
export async function sealServerToken(workerToken: string, serverToken: string): Promise<string> {
  const iv = new Uint8Array(12);
  crypto.getRandomValues(iv);
  const sealed = new Uint8Array(
    await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await sealingKey(workerToken), new TextEncoder().encode(serverToken)),
  );
  const combined = new Uint8Array(iv.length + sealed.length);
  combined.set(iv);
  combined.set(sealed, iv.length);
  return base64Url(combined);
}

/** The server token sealed under a worker token, or null when it cannot be opened */
export async function openServerToken(workerToken: string, sealed: string): Promise<string | null> {
  try {
    const padded = sealed.replace(/-/g, "+").replace(/_/g, "/");
    const bytes = Uint8Array.from(atob(padded + "=".repeat((4 - (padded.length % 4)) % 4)), (c) => c.charCodeAt(0));
    const plain = await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: bytes.slice(0, 12) },
      await sealingKey(workerToken),
      bytes.slice(12),
    );
    return new TextDecoder().decode(plain);
  } catch {
    return null;
  }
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
