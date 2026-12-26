// src/home-page.ts
import { DurableObject } from "cloudflare:workers";
import type { Env } from "./types";
import { extractBearerToken, hashToken } from "./auth";
import page from "./page-files.json";

/**
 * A home's control page, for its owner who is away.
 *
 * The home's page process connects here by itself, while its owner has turned that on, and answers what the page asks.
 * The Worker brings the page's files and passes questions on. It decides nothing: the home checks who is asking.
 * What the home then wants to know or change about its bots, it asks the relay itself, with its own token.
 *
 * This has its own object for each home, apart from the one bots use, so the page stays reachable while the home's
 * servers start again, and only as many strangers as may wait here can ask anything of the one for bots.
 */

const HOME = /^\/manage\/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(\/[a-z_/-]+)?$/;
const FILES: Record<string, { type: string; text?: string; base64?: string }> = page.files;
const HEADERS = { ...page.headers, "Strict-Transport-Security": "max-age=31536000" };

export const HOME_PAGE_LIMITS = {
  body: 64 * 1024,
  /** As it is sent to the home, which hangs up on more than 256 KB. JSON can make a body six times as long. */
  sent: 192 * 1024,
  session: 100,
  answer: 1024 * 1024,
  /** Signing in to a console can take a while. */
  waitMs: 60_000,
  waiting: 16,
  waitingFromOne: 4,
};
const REPLACED = 4000;
const NOT_THIS_HOME = 4001;

export function isForHomePage(request: Request, url: URL): boolean {
  return url.pathname === "/manage" || url.pathname.startsWith("/manage/") || (url.pathname === "/" && request.method === "GET");
}

function problem(status: number, error: string, message: string): Response {
  return Response.json({ error, message }, { status, headers: HEADERS });
}
const nothingHere = () => problem(404, "bad_request", "There is nothing here.");
const notReached = () => problem(503, "unreachable",
  "Your home isn't connected right now. Check that your home device is on, and that this page is turned on there under Sign-in.");

function file(name: string): Response {
  const { type, text, base64 } = FILES[name];
  return new Response(text ?? Uint8Array.from(atob(base64!), (char) => char.charCodeAt(0)), {
    headers: { ...HEADERS, "Content-Type": type },
  });
}

export async function openHomePage(request: Request, env: Env, url: URL): Promise<Response> {
  const path = url.pathname;
  if (path === "/manage/link") return linkHome(request, env);
  if (path === "/manage/connections") return askAboutConnections(request, env);
  const [, home, asked] = HOME.exec(path) ?? [];
  if (request.method === "GET" || request.method === "HEAD") {
    // The same page whether or not there is such a home. What it asks tells.
    if (path === "/" || path === "/manage") return new Response(null, { status: 302, headers: { ...HEADERS, Location: "/manage/" } });
    if (path === "/manage/" || (home && !asked)) return file("/");
    const name = path.slice("/manage".length);
    return Object.hasOwn(FILES, name) ? file(name) : nothingHere();
  }
  if (request.method !== "POST" || !home || !asked) return nothingHere();
  if (request.headers.get("Origin") !== url.origin) return problem(403, "bad_request", "Only the page itself can ask that.");
  if (request.headers.get("Content-Type") !== "application/json") return problem(415, "bad_request", "Only JSON is understood here.");
  const address = networkOf(request.headers.get("CF-Connecting-IP") ?? "unknown");
  if (!await admit(env, `page ${address}`)) return problem(429, "wait", "Too many requests. Wait a minute.");
  const [body, session] = [await read(request), request.headers.get("X-Session") ?? ""];
  if (body === null || session.length > HOME_PAGE_LIMITS.session
    || new TextEncoder().encode(JSON.stringify({ path: asked, body, session })).length > HOME_PAGE_LIMITS.sent) {
    return problem(413, "bad_request", "That is more than this page sends.");
  }
  const answer = await objectOf(env, home).fetch(new Request("https://home-page/ask", {
    method: "POST",
    body: JSON.stringify({ home, path: asked, body, session, address }),
  }));
  // Read here first: the object cannot rest, and costs its owner, for as long as someone takes to read an answer.
  return new Response(await answer.arrayBuffer(), { status: answer.status, headers: { ...HEADERS, "Content-Type": "application/json" } });
}

const objectOf = (env: Env, home: string) => env.HOME_PAGE.get(env.HOME_PAGE.idFromName(home));

/**
 * Whether this one has not sent too much within a minute (how much is in wrangler.toml). It is asked before any object
 * is: anyone can make up a home, and each one is an object the owner's account pays for.
 */
const admit = async (env: Env, key: string) => (await env.PAGE_LIMIT.limit({ key })).success;

/** One connection to the internet has 2^64 or more IPv6 addresses, so those count as one. */
export function networkOf(address: string): string {
  if (!address.includes(":") || address.includes(".")) return address;
  const [start, end] = address.toLowerCase().split("::").map((part) => (part ? part.split(":") : []));
  const all = end ? [...start, ...Array(Math.max(0, 8 - start.length - end.length)).fill("0"), ...end] : start;
  return all.slice(0, 4).map((part) => part.replace(/^0+(?=.)/, "")).join(":");
}

interface Home {
  location_id: string;
  /** Nobody has confirmed it yet. */
  waiting: boolean;
}

/** The home a relay token's hash belongs to now. */
async function homeOf(env: Env, tokenHash: string): Promise<Home | null> {
  const answer = await env.RELAY.get(env.RELAY.idFromName("singleton")).fetch(
    new Request("https://relay-do/_home/of", { method: "POST", body: tokenHash }),
  );
  return answer.json<Home | null>();
}

/** What was sent along, or null when it is too much. */
async function read(request: Request): Promise<string | null> {
  let [text, size] = ["", 0];
  const decoder = new TextDecoder();
  for await (const chunk of request.body ?? []) {
    size += chunk.byteLength;
    if (size > HOME_PAGE_LIMITS.body) return null;
    text += decoder.decode(chunk, { stream: true });
  }
  return text + decoder.decode();
}

/**
 * A home asking about the bots that reach it, with its own token. A browser never does this: its page asks the home.
 * An error is a word for the home to explain, and a relay from before this answers 404.
 */
async function askAboutConnections(request: Request, env: Env): Promise<Response> {
  if (request.headers.has("Origin")) return new Response("Forbidden", { status: 403 });
  if (request.method !== "POST") return nothingHere();
  if (!await admit(env, `connections ${networkOf(request.headers.get("CF-Connecting-IP") ?? "unknown")}`)) {
    return Response.json({ error: "wait" }, { status: 429, headers: { "Retry-After": "60" } });
  }
  const [token, body] = [extractBearerToken(request), await read(request)];
  if (!token) return Response.json({ error: "unknown_home" }, { status: 401 });
  if (body === null) return Response.json({ error: "bad_request" }, { status: 413 });
  const answer = await env.RELAY.get(env.RELAY.idFromName("singleton")).fetch(new Request("https://relay-do/_home/connections", {
    method: "POST", headers: { "X-Token-Hash": await hashToken(token) }, body,
  }));
  return new Response(await answer.arrayBuffer(), {
    status: answer.status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

/** A home connecting. A browser never does this. */
async function linkHome(request: Request, env: Env): Promise<Response> {
  if (request.headers.has("Origin")) return new Response("Forbidden", { status: 403 });
  if (request.headers.get("Upgrade")?.toLowerCase() !== "websocket") return new Response("Expected WebSocket upgrade", { status: 426 });
  // Apart from the page's count, so someone at that address who asks a lot cannot keep the home itself out.
  if (!await admit(env, `home ${networkOf(request.headers.get("CF-Connecting-IP") ?? "unknown")}`)) return new Response("Too many requests", { status: 429 });
  const token = extractBearerToken(request);
  const tokenHash = token && await hashToken(token);
  const home = tokenHash && await homeOf(env, tokenHash);
  if (!home) return new Response("Unauthorized", { status: 401 });
  if (home.waiting) return new Response("Not confirmed yet", { status: 409 });
  return objectOf(env, home.location_id).fetch(new Request("https://home-page/link", {
    headers: { Upgrade: "websocket", "X-Home": home.location_id, "X-Token-Hash": tokenHash, "X-Last-Turn": request.headers.get("X-Last-Turn") ?? "" },
  }));
}

interface Link {
  tokenHash: string;
}
interface Asked {
  home: string;
  path: string;
  body: string;
  session: string;
  address: string;
}
interface Waiting {
  address: string;
  from: WebSocket;
  settle(answer: Response): void;
}

export class HomePage extends DurableObject<Env> {
  /** Lost when this object rests, which it does only while nothing waits. */
  private waiting = new Map<string, Waiting>();

  async fetch(request: Request): Promise<Response> {
    if (new URL(request.url).pathname === "/link") {
      return this.link(request.headers.get("X-Home")!, request.headers.get("X-Token-Hash")!, request.headers.get("X-Last-Turn")!);
    }
    return this.ask(await request.json<Asked>());
  }

  private link(home: string, tokenHash: string, last: string): Response {
    // Whether nobody was connected since this home was. If someone was, they had its token and may have been handed what
    // lets a person in, and the home ends all of that. Each connection counts, also one whose greeting never arrives.
    const same = last !== "" && this.ctx.storage.kv.get<string>("turn") === last;
    const turn = crypto.randomUUID();
    this.ctx.storage.kv.put("turn", turn);
    for (const old of this.ctx.getWebSockets()) this.drop(old, REPLACED, "replaced by a newer connection");
    const { 0: client, 1: server } = new WebSocketPair();
    this.ctx.acceptWebSocket(server);
    server.serializeAttachment({ tokenHash } satisfies Link);
    server.send(JSON.stringify({ type: "home", location_id: home, turn, same }));
    return new Response(null, { status: 101, webSocket: client });
  }

  private async ask({ home, address, ...asked }: Asked): Promise<Response> {
    const socket = this.ctx.getWebSockets().find((one) => one.readyState === WebSocket.OPEN && one.deserializeAttachment());
    if (!socket) return notReached();
    const from = [...this.waiting.values()].filter((one) => one.address === address).length;
    if (this.waiting.size >= HOME_PAGE_LIMITS.waiting || from >= HOME_PAGE_LIMITS.waitingFromOne) {
      return problem(429, "wait", "Your home is still busy with the last requests. Try again in a moment.");
    }
    const id = crypto.randomUUID();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const answer = new Promise<Response>((settle) => {
      this.waiting.set(id, { address, from: socket, settle });
      timer = setTimeout(() => settle(problem(504, "unreachable",
        "Your home did not answer in time. Reload the page to see whether it was done.")), HOME_PAGE_LIMITS.waitMs);
    });
    try {
      // Asked every time, so a home that was removed or got another token is out at once, whoever forgot to say so.
      const now = await homeOf(this.env, (socket.deserializeAttachment() as Link).tokenHash);
      if (now?.location_id !== home || now.waiting) {
        this.drop(socket, NOT_THIS_HOME, "this token is no longer this home's");
        return notReached();
      }
      try {
        socket.send(JSON.stringify({ type: "ask", id, ...asked }));
      } catch {
        return notReached();
      }
      return await answer;
    } finally {
      clearTimeout(timer);
      this.waiting.delete(id);
    }
  }

  async webSocketMessage(socket: WebSocket, message: string | ArrayBuffer): Promise<void> {
    if (typeof message !== "string" || message.length > HOME_PAGE_LIMITS.answer) return;
    let said: { id?: unknown; status?: unknown; body?: unknown };
    try {
      said = JSON.parse(message) ?? {};
    } catch {
      return;
    }
    const waiting = this.waiting.get(String(said.id));
    // Only the connection that was asked can answer.
    if (waiting?.from !== socket) return;
    const { status, body } = said;
    const usable = (status === 200 || (Number.isInteger(status) && Number(status) >= 400 && Number(status) <= 599))
      && typeof body === "object" && body;
    waiting.settle(usable ? Response.json(body, { status: Number(status) })
      : problem(502, "failed", "Your home gave an answer this relay does not understand."));
  }

  async webSocketClose(socket: WebSocket): Promise<void> {
    // The home waits for a goodbye before it connects again.
    this.drop(socket, 1000, "");
  }

  async webSocketError(socket: WebSocket): Promise<void> {
    this.forget(socket);
  }

  private drop(socket: WebSocket, code: number, reason: string): void {
    this.forget(socket);
    // It can stay in the list for a while after this.
    socket.serializeAttachment(null);
    try {
      socket.close(code, reason);
    } catch {
      // It is closing already.
    }
  }

  /** Nobody waits for an answer from a connection that is gone. */
  private forget(socket: WebSocket): void {
    for (const waiting of this.waiting.values()) {
      if (waiting.from === socket) {
        waiting.settle(problem(503, "unreachable",
          "The connection to your home was lost. Reload the page to see whether it was done."));
      }
    }
  }
}
