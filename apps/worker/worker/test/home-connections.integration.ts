/// <reference types="@cloudflare/vitest-pool-workers/types" />
import { reset, runInDurableObject, SELF } from "cloudflare:test";
import { env as bindings } from "cloudflare:workers";
import { afterEach, expect, it } from "vitest";
import { generateToken } from "../src/auth";
import { OAuthState } from "../src/oauth-state";
import type { Env } from "../src/types";
import { CHECKED_TWICE, PER_MINUTE, withinOneMinute } from "./page-limit";

const env = bindings as unknown as Required<Env>;
const origin = "https://worker.example";
const address = `${origin}/oauth/mcp`;
const CLIENT = "https://app.example/client.json";

afterEach(reset);

const send = (path: string, init: RequestInit = {}) => SELF.fetch(origin + path, { redirect: "manual", ...init });
const post = (path: string, token: string, body?: unknown, method = "POST", headers = {}) => send(path, {
  method, headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", ...headers },
  body: body === undefined ? undefined : JSON.stringify(body),
});
const admin = (path: string, body?: unknown, method = "POST") => post(`/api/${path}`, env.ADMIN_TOKEN, body, method);
const newHome = async (location_name: string) =>
  (await admin("locations/token", { location_name })).json<{ location_id: string; token: string }>();
const sql = (query: string, ...args: (string | number)[]) =>
  runInDurableObject(env.RELAY.get(env.RELAY.idFromName("singleton")), (_, state) => state.storage.sql.exec(query, ...args).toArray());

/** What a home is told, with the status where it is not 200. */
async function ask(token: string, what: Record<string, unknown>): Promise<any> {
  const answer = await post("/manage/connections", token, what);
  expect(answer.headers.get("Cache-Control")).toBe("no-store");
  const said = await answer.json<any>();
  return answer.status === 200 ? said : [answer.status, said.error];
}
const names = async (token: string) => (await ask(token, { do: "list" })).connections.map((one: any) => `${one.name}${one.yours ? "" : " (shared)"}`);
const idOf = async (token: string, name: string) => (await ask(token, { do: "list" })).connections.find((one: any) => one.name === name).id;

/** A bot signs in with a pairing code, as a person would do it. */
async function signIn(code: string): Promise<{ access_token: string }> {
  const answer = await (await approve(code)).finish();
  expect(answer.status).toBe(200);
  return answer.json();
}

/** A bot on the sign-in page: the code is checked and the person approves, and the bot still has to finish. */
async function approve(code: string, meanwhile = async () => {}): Promise<{ finish: () => Promise<Response>; status: number }> {
  const verifier = generateToken();
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));
  const code_challenge = btoa(String.fromCharCode(...digest)).replaceAll("+", "-").replaceAll("/", "_").slice(0, -1);
  const redirect_uri = "https://client.example/cb";
  const form = (path: string, fields: Record<string, string>, Cookie = "") =>
    send(path, { method: "POST", headers: { Cookie, Origin: origin }, body: new URLSearchParams(fields) });
  const first = await send("/authorize?" + new URLSearchParams({
    client_id: CLIENT, redirect_uri, response_type: "code", resource: address, scope: "mcp", state: "x", code_challenge_method: "S256", code_challenge,
  }));
  const cookie = first.headers.get("Set-Cookie")!.split(";")[0];
  const handle = (await first.text()).match(/name="handle" value="([^"]+)"/)![1];
  expect((await form("/authorize", { handle, decision: "check", code }, cookie)).status).toBe(200);
  await meanwhile();
  const approved = await form("/authorize", { handle, decision: "approve" }, cookie);
  const given = approved.status === 302 ? new URL(approved.headers.get("Location")!).searchParams.get("code") ?? "" : "";
  const finish = () => form("/token", { client_id: CLIENT, grant_type: "authorization_code", redirect_uri, code_verifier: verifier, code: given, resource: address });
  return { finish, status: approved.status };
}
const works = async (access: string) => (await post("/oauth/mcp", access, { jsonrpc: "2.0", id: 1, method: "ping" })).status;
const pairing = async (body: unknown) => (await (await admin("oauth/pairings", body)).json<{ code: string }>()).code;

it("lets a home add a bot, change it and shut it out", async () => {
  await admin("oauth/enable");
  const home = await newHome("Home");
  expect(await ask(home.token, { do: "list" })).toEqual({ address, master_key: true, connections: [] });

  const made = await ask(home.token, { do: "add", name: " Helper ", level: "look" });
  expect(made).toEqual({ address, id: expect.any(String), code: expect.any(String), expires_at: expect.any(Number) });
  expect(await ask(home.token, { do: "added", id: made.id })).toEqual({ state: "open", grant: null });
  const { access_token } = await signIn(made.code);
  expect(await ask(home.token, { do: "added", id: made.id })).toMatchObject({ state: "used", grant: { state: "active", signed_in: true } });
  expect(await works(access_token)).toBe(200);

  const [bot] = (await ask(home.token, { do: "list" })).connections;
  expect(bot).toEqual({ id: expect.any(String), kind: "bot", name: "Helper", publisher: "app.example", level: "look",
    added: expect.any(Number), used: expect.any(Number), yours: true });
  expect(await sql("SELECT locations FROM oauth_grants")).toEqual([{ locations: JSON.stringify([home.location_id]) }]);
  expect((await ask(home.token, { do: "level", id: bot.id, level: "change" })).connections).toMatchObject([{ level: "change" }]);
  expect((await ask(home.token, { do: "rename", id: bot.id, name: "Butler" })).connections).toMatchObject([{ name: "Butler", level: "change" }]);
  expect(await works(access_token)).toBe(200);
  expect(await ask(home.token, { do: "end", id: bot.id })).toEqual({ connections: [] });
  expect(await works(access_token)).toBe(401);
  expect(await ask(home.token, { do: "level", id: bot.id, level: "look" })).toEqual([410, "gone"]);
});

it("gives the only home a say in everything, and with another home only in what reaches it alone", async () => {
  await admin("oauth/enable");
  const home = await newHome("Home");
  await signIn(await pairing({ name: "Everywhere", level: "disrupt" }));
  await signIn(await pairing({ name: "Here", locations: ["Home"] }));
  await admin("agent-tokens", { name: "Script" });
  expect(await names(home.token)).toEqual(["Everywhere", "Here", "Script"]);

  const lake = await newHome("Lake");
  await signIn(await pairing({ name: "Both", locations: ["Home", "Lake"] }));
  await signIn(await pairing({ name: "There", locations: ["Lake"] }));
  expect(await names(home.token)).toEqual(["Everywhere (shared)", "Here", "Both (shared)", "Script (shared)"]);
  expect(await names(lake.token)).toEqual(["Everywhere (shared)", "Both (shared)", "There", "Script (shared)"]);
  const there = await idOf(lake.token, "There");
  for (const change of [{ do: "level", level: "disrupt" }, { do: "rename", name: "Mine" }, { do: "end" }]) {
    for (const name of ["Everywhere", "Both"]) {
      expect(await ask(home.token, { ...change, id: await idOf(home.token, name) })).toEqual([403, "shared"]);
    }
    expect(await ask(home.token, { ...change, id: there })).toEqual([410, "gone"]);
  }
  expect(await ask(home.token, { do: "end", id: await idOf(home.token, "Script") })).toEqual([403, "shared"]);
  // A code one home made is nothing to the other.
  const made = await ask(lake.token, { do: "add", name: "Boat", level: "look" });
  for (const what of ["added", "stop"]) expect(await ask(home.token, { do: what, id: made.id })).toEqual([410, "gone"]);

  // The other home is gone, so what it shared is this one's again. What reached only that home still reaches nothing.
  await admin(`locations/${lake.location_id}`, undefined, "DELETE");
  expect(await names(home.token)).toEqual(["Everywhere", "Here", "Both", "There", "Script"]);
  expect(await ask(home.token, { do: "end", id: await idOf(home.token, "Script") })).toMatchObject({ connections: expect.any(Array) });
  expect(await names(home.token)).toEqual(["Everywhere", "Here", "Both", "There"]);
});

it("stops a code, and makes none while bots cannot sign in", async () => {
  const home = await newHome("Home");
  expect(await ask(home.token, { do: "list" })).toMatchObject({ address: null });
  expect(await ask(home.token, { do: "add", name: "Helper", level: "look" })).toEqual([409, "sign_in_off"]);
  await admin("oauth/enable");
  const made = await ask(home.token, { do: "add", name: "Helper", level: "look" });
  expect(await ask(home.token, { do: "stop", id: made.id })).toEqual({ state: "void", grant: null });
  await admin("oauth/disable");
  expect(await ask(home.token, { do: "list" })).toMatchObject({ address: null });
});

it("answers only a home, with the token it has now", async () => {
  await admin("oauth/enable");
  const home = await newHome("Home");
  const key = await (await admin("agent-tokens", { name: "Script", level: "disrupt" })).json<{ token: string }>();
  const bot = await signIn(await pairing({ name: "Bot", level: "disrupt" }));
  for (const token of [env.ADMIN_TOKEN, env.AGENT_TOKEN, key.token, bot.access_token, "x", home.location_id]) {
    expect(await ask(token, { do: "list" })).toEqual([401, "unknown_home"]);
  }
  expect((await send("/manage/connections", { method: "POST" })).status).toBe(401);
  expect((await post("/manage/connections", home.token, { do: "list" }, "POST", { Origin: origin })).status).toBe(403);
  expect((await post("/manage/connections", home.token, undefined, "GET")).status).toBe(404);
  expect((await post("/manage/connections", home.token, { do: "list", more: "x".repeat(70_000) })).status).toBe(413);

  await sql("UPDATE locations SET pending_link='x'");
  expect(await ask(home.token, { do: "list" })).toEqual([409, "not_confirmed"]);
  await sql("UPDATE locations SET pending_link=NULL");
  const now = await newHome("Home");
  expect(await ask(home.token, { do: "list" })).toEqual([401, "unknown_home"]);
  expect(await names(now.token)).toEqual(["Bot", "Script"]);
});

it("ends what a home left open once its token is replaced, and nothing else", async () => {
  await admin("oauth/enable");
  const home = await newHome("Home");
  const code = async (token: string) => (await ask(token, { do: "add", name: "Helper", level: "look" })).code as string;
  const refused = (made: string) => expect(approve(made)).rejects.toThrow();
  const done = await signIn(await code(home.token));
  const [unused, checked, approved] = [await code(home.token), await code(home.token), await approve(await code(home.token))];
  const byAdmin = await pairing({ name: "By admin", locations: ["Home"] });
  let now = home;
  // Replaced while one is on the page, checked and not approved yet.
  const late = await approve(checked, async () => { now = await newHome("Home"); });
  expect(late.status).not.toBe(302);
  expect((await late.finish()).status).not.toBe(200);
  await refused(unused);
  expect((await approved.finish()).status).toBe(400);
  expect(await works(done.access_token)).toBe(200);
  expect(await works((await signIn(byAdmin)).access_token)).toBe(200);
  expect(await works((await signIn(await code(now.token))).access_token)).toBe(200);
  expect(await names(now.token)).toEqual(["Helper", "By admin", "Helper"]);

  // The same when the home is removed.
  const left = await code(now.token);
  await admin(`locations/${now.location_id}`, undefined, "DELETE");
  await refused(left);
});

it("stops a bot that was let in and has not got its credential yet", async () => {
  await admin("oauth/enable");
  const home = await newHome("Home");
  const real = OAuthState.prototype.command;
  for (const stop of ["stop", "stop_all"]) {
    const made = await ask(home.token, { do: "add", name: "Helper", level: "look" });
    const bot = await approve(made.code);
    // The exchange was admitted, and what the provider made is about to be put on record.
    OAuthState.prototype.command = function (input) {
      if (input.op === "accepted") {
        if (stop === "stop") this.endPairing(made.id);
        else this.endMadeBy(String(this["sql"].exec("SELECT relay_token_hash FROM locations").one().relay_token_hash));
      }
      return real.call(this, input);
    };
    try {
      expect((await bot.finish()).status).toBe(400);
    } finally {
      OAuthState.prototype.command = real;
    }
    expect(await ask(home.token, { do: "added", id: made.id })).toMatchObject({ grant: { state: "revoked", signed_in: false } });
    expect(await names(home.token)).toEqual([]);
  }
});

it("ends every code of one home at once, and no finished bot", async () => {
  await admin("oauth/enable");
  const [home, lake] = [await newHome("Home"), await newHome("Lake")];
  const add = (token: string, name: string) => ask(token, { do: "add", name, level: "look" });
  const [first, second, other] = [await add(home.token, "One"), await add(home.token, "Two"), await add(lake.token, "Boat")];
  const { access_token } = await signIn((await add(home.token, "Done")).code);
  expect(await ask(home.token, { do: "stop_all" })).toEqual({});
  for (const { id } of [first, second]) expect(await ask(home.token, { do: "added", id })).toEqual({ state: "void", grant: null });
  expect(await ask(lake.token, { do: "added", id: other.id })).toEqual({ state: "open", grant: null });
  expect(await works(access_token)).toBe(200);
});

it("tells a token nothing that was replaced while a bot was being shut out", async () => {
  await admin("oauth/enable");
  const home = await newHome("Home");
  await signIn(await pairing({ name: "Bot" }));
  const id = await idOf(home.token, "Bot");
  const real = OAuthState.prototype.reconcile;
  OAuthState.prototype.reconcile = async function (key) {
    await sql("UPDATE locations SET relay_token_hash='another'");
    return real.call(this, key);
  };
  try {
    expect(await ask(home.token, { do: "end", id })).toEqual([401, "unknown_home"]);
  } finally {
    OAuthState.prototype.reconcile = real;
  }
  expect(await sql("SELECT state FROM oauth_grants")).toEqual([{ state: "revoked" }]);
});

it("counts what one address asks, apart from the page and its connection", () => withinOneMinute(async (round) => {
  const home = await newHome("Home");
  const from = (address: string) => post("/manage/connections", home.token, { do: "list" }, "POST", { "CF-Connecting-IP": address });
  const answers: Response[] = [];
  for (let n = 0; n <= PER_MINUTE; n += 1) answers.push(await from(`198.51.100.${round}7`));
  expect(answers.map(({ status }) => status).lastIndexOf(200)).toBe(PER_MINUTE - 1);
  const last = answers.at(-1)!;
  expect([last.status, last.headers.get("Retry-After"), await last.json()]).toEqual([429, "60", { error: "wait" }]);
  expect((await from(`198.51.100.${round}8`)).status).toBe(200);
  const link = await send("/manage/link", { headers: { Upgrade: "websocket", Authorization: `Bearer ${home.token}`, "CF-Connecting-IP": `198.51.100.${round}7` } });
  expect(link.status).toBe(101);
  link.webSocket!.accept();
  link.webSocket!.close();
}), CHECKED_TWICE);

it("takes nothing it does not know, and says no token", async () => {
  await admin("oauth/enable");
  const home = await newHome("Home");
  await admin("agent-tokens", { name: "Script" });
  const id = await idOf(home.token, "Script");
  for (const what of [null, [], "list", {}, { do: "constructor" }, { do: "disable" }, { do: "list", id }, { do: "end" }, { do: "end", id: 1 },
    { do: "level", id, level: "all" }, { do: "level", id, level: "" }, { do: "level", id, level: "look" }, { do: "rename", id, name: "Other" },
    { do: "add", name: " ", level: "look" }, { do: "add", name: "x".repeat(129), level: "look" }, { do: "add", name: "a\nb", level: "look" },
    { do: "add", name: "Helper", level: "look", locations: "all" }]) {
    expect(await ask(home.token, what as Record<string, unknown>), JSON.stringify(what)).toEqual([400, "bad_request"]);
  }
  expect(await sql("SELECT count(*) n FROM oauth_pairings")).toEqual([{ n: 0 }]);
  const said = JSON.stringify(await ask(home.token, { do: "list" }));
  const [{ token_hash }] = await sql("SELECT token_hash FROM agent_tokens");
  for (const secret of [String(token_hash), env.AGENT_TOKEN, env.ADMIN_TOKEN, home.token]) expect(said).not.toContain(secret);
});
