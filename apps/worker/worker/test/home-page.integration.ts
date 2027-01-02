/// <reference types="@cloudflare/vitest-pool-workers/types" />
import { evictDurableObject, reset, SELF } from "cloudflare:test";
import { env as bindings } from "cloudflare:workers";
import { afterEach, expect, it } from "vitest";
import { HOME_PAGE_LIMITS, networkOf } from "../src/home-page";
import type { Env } from "../src/types";
import { CHECKED_TWICE, PER_MINUTE, withinOneMinute } from "./page-limit";

const env = bindings as unknown as Required<Env>;
const origin = "https://worker.example";
const nobody = "00000000-0000-4000-8000-000000000000";

afterEach(reset);

const admin = (path: string, body?: unknown, method = "POST") => SELF.fetch(`${origin}/api/${path}`, {
  method,
  headers: { Authorization: `Bearer ${env.ADMIN_TOKEN}`, "Content-Type": "application/json" },
  body: body === undefined ? undefined : JSON.stringify(body),
});
async function newHome(location_name = "Home") {
  const made = await admin("locations/token", { location_name });
  return made.json<{ location_id: string; token: string }>();
}
const upgrade = (token: string, headers = {}) => SELF.fetch(`${origin}/manage/link`, {
  headers: { Upgrade: "websocket", Authorization: `Bearer ${token}`, ...headers },
});
type Question = { id: string; path: string; body: string; session: string };
/** A home that is connected and answers with what *reply* says. */
async function connect(token: string, reply: (asked: Question, ws: WebSocket) => unknown = () => ({ status: 200, body: {} })) {
  const ws = (await upgrade(token)).webSocket!;
  const asked: Question[] = [];
  const closed = new Promise<number>((resolve) => ws.addEventListener("close", (event) => resolve(event.code)));
  const home = new Promise<string>((resolve) => ws.addEventListener("message", (event) => {
    const said = JSON.parse(event.data as string);
    if (said.type === "home") return resolve(said.location_id);
    asked.push(said);
    const answer = reply(said, ws);
    if (answer) ws.send(JSON.stringify({ type: "answer", id: said.id, ...answer }));
  }));
  ws.accept();
  return { ws, asked, closed, home: await home };
}
const ask = (home: string, path = "/way-in", { body = "{}", method = "POST", ...headers }: Record<string, string> = {}) =>
  SELF.fetch(`${origin}/manage/${home}${path}`, {
    method,
    headers: { Origin: origin, "Content-Type": "application/json", "X-Session": "a session", "CF-Connecting-IP": "192.0.2.1", ...headers },
    body: method === "POST" ? body : undefined,
  });

it("serves the page, locked down, whether or not there is such a home", async () => {
  for (const [path, type] of [["/manage/", "text/html"], [`/manage/${nobody}`, "text/html"], ["/manage/page.js", "text/javascript"],
    ["/manage/page.css", "text/css"], ["/manage/icon.svg", "image/svg+xml"], ["/manage/icon.png", "image/png"], ["/manage/edition.js", "text/javascript"]]) {
    const answer = await SELF.fetch(origin + path);
    expect([answer.status, answer.headers.get("Content-Type")!.split(";")[0]]).toEqual([200, type]);
    expect(answer.headers.get("Content-Security-Policy")).toContain("default-src 'none'; script-src 'self'");
    expect(answer.headers.get("Strict-Transport-Security")).toBeTruthy();
    expect([...answer.headers.keys()].filter((name) => name.startsWith("access-control"))).toEqual([]);
    await answer.arrayBuffer();
  }
  const picture = new Uint8Array(await (await SELF.fetch(`${origin}/manage/icon.png`)).arrayBuffer());
  expect([...picture.slice(1, 4)]).toEqual([0x50, 0x4e, 0x47]);
  for (const path of ["/", "/manage"]) {
    const root = await SELF.fetch(origin + path, { redirect: "manual" });
    expect([root.status, root.headers.get("Location")]).toEqual([302, "/manage/"]);
  }
});

it("knows no other address", async () => {
  for (const path of ["/manage//", "/manage/x", "/manage/constructor", "/manage/index.html", `/manage/${nobody}/way-in`, `/manage/${nobody.replace("4", "A")}`]) {
    expect((await SELF.fetch(origin + path)).status, path).toBe(404);
  }
  expect((await SELF.fetch(origin, { method: "POST" })).status).toBe(404);
});

it("passes a question to its own home and the answer back", async () => {
  const [one, two] = [await newHome("One"), await newHome("Two")];
  const first = await connect(one.token, ({ body }) => ({ status: 422, body: { got: body } }));
  const second = await connect(two.token);
  expect([first.home, second.home]).toEqual([one.location_id, two.location_id]);

  const answer = await ask(one.location_id, "/call/settings", { body: '{"a":1}' });

  expect([answer.status, await answer.json()]).toEqual([422, { got: '{"a":1}' }]);
  expect(answer.headers.get("Cache-Control")).toBe("no-store");
  expect(first.asked).toEqual([{ type: "ask", id: expect.any(String), path: "/call/settings", body: '{"a":1}', session: "a session" }]);
  expect(second.asked).toEqual([]);
});

it("takes questions from its own page only, and nothing too long", async () => {
  const { token, location_id } = await newHome();
  const { asked } = await connect(token);
  for (const [headers, status] of [
    [{ Origin: "https://other.example" }, 403], [{ Origin: "null" }, 403], [{ "Content-Type": "text/plain" }, 415],
    [{ body: "x".repeat(HOME_PAGE_LIMITS.body + 1) }, 413], [{ method: "PUT" }, 404], [{ method: "OPTIONS" }, 404],
  ] as [Record<string, string>, number][]) {
    const answer = await ask(location_id, "/way-in", headers);
    expect(answer.status, JSON.stringify(headers).slice(0, 60)).toBe(status);
    expect(answer.headers.get("Access-Control-Allow-Origin")).toBeNull();
  }
  expect(asked).toEqual([]);
});

it("never sends a home more than it reads", async () => {
  const { token, location_id } = await newHome();
  const { asked } = await connect(token);
  // Each of these is six characters in JSON, and an emoji four bytes.
  for (const body of ["\u0001".repeat(HOME_PAGE_LIMITS.body), "\u0001".repeat(HOME_PAGE_LIMITS.body / 2)]) expect((await ask(location_id, "/x", { body })).status).toBe(413);
  expect((await ask(location_id, "/x", { "X-Session": "x".repeat(HOME_PAGE_LIMITS.session + 1) })).status).toBe(413);
  for (const body of ['"'.repeat(HOME_PAGE_LIMITS.body), "\u{1f600}".repeat(HOME_PAGE_LIMITS.body / 4)]) expect((await ask(location_id, "/x", { body })).status).toBe(200);
  expect(asked).toHaveLength(2);
  for (const sent of asked) expect(new TextEncoder().encode(JSON.stringify(sent)).length).toBeLessThan(256 * 1024);
});

it("says goodbye to a home that hangs up", async () => {
  const { ws, closed } = await connect((await newHome()).token);
  ws.close(1000, "done");
  expect(await closed).toBe(1000);
});

it("connects only a home that has a good token, and never a browser or a bot", async () => {
  const { token } = await newHome();
  expect((await upgrade(token, { Origin: origin })).status).toBe(403);
  for (const wrong of ["guess", env.ADMIN_TOKEN, env.AGENT_TOKEN]) expect((await upgrade(wrong)).status).toBe(401);
  expect((await SELF.fetch(`${origin}/manage/link`, { headers: { Authorization: `Bearer ${token}` } })).status).toBe(426);
});

it("does not connect a home that nobody has confirmed", async () => {
  const code = (await (await admin("home-codes", { location_name: "New" })).json<any>());
  const home = await (await SELF.fetch(`${origin}/enroll`, { method: "POST", body: JSON.stringify({ code: code.code }) })).json<any>();
  expect((await upgrade(home.token)).status).toBe(409);
  expect((await admin(`home-codes/${code.id}/confirm`)).ok).toBe(true);
  expect((await upgrade(home.token)).status).toBe(101);
});

it("lets go of a home at once when its token is replaced or it is removed", async () => {
  for (const end of ["replaced", "removed"]) {
    const { token, location_id } = await newHome(end);
    const { asked, closed } = await connect(token);
    expect((await ask(location_id)).status).toBe(200);
    const done = end === "replaced" ? await admin("locations/token", { location_name: end, replace: true, rotate: true }) : await admin(`locations/${location_id}`, undefined, "DELETE");
    expect(done.ok).toBe(true);
    expect((await ask(location_id)).status).toBe(503);
    expect(await closed).toBe(4001);
    expect(asked).toHaveLength(1);
  }
});

it("answers the same for a home that is away as for one that does not exist", async () => {
  const { location_id } = await newHome();
  const [away, none] = [await ask(location_id), await ask(nobody)];
  expect([away.status, await away.text()]).toEqual([none.status, await none.text()]);
  expect(away.status).toBe(503);
});

it("takes the newest connection of a home, and says so to whoever waits on the older one", async () => {
  const { token, location_id } = await newHome();
  let heard = () => {};
  const arrived = new Promise<void>((resolve) => { heard = resolve; });
  const old = await connect(token, () => { heard(); return null; });
  const waiting = ask(location_id);
  await arrived;
  await connect(token, () => ({ status: 200, body: { from: "new" } }));
  expect([(await waiting).status, await old.closed]).toEqual([503, 4000]);
  expect(await (await ask(location_id)).json()).toEqual({ from: "new" });
});

it("tells a home that comes back whether anyone else was connected as it in between", async () => {
  const { token, location_id } = await newHome();
  const come = async (last?: string) => {
    const ws = (await upgrade(token, last === undefined ? {} : { "X-Last-Turn": last })).webSocket!;
    const hello = new Promise<{ turn: string; same: boolean }>((resolve) => ws.addEventListener("message", (event) => resolve(JSON.parse(event.data as string)), { once: true }));
    ws.accept();
    return hello;
  };
  const first = await come();
  expect([first.same, (await come("")).same]).toEqual([false, false]);
  const mine = await come(first.turn);
  expect(mine.same).toBe(false);
  // It is still known after the object rested, or started again.
  await evictDurableObject(env.HOME_PAGE.get(env.HOME_PAGE.idFromName(location_id)));
  const again = await come(mine.turn);
  expect([again.same, new Set([first.turn, mine.turn, again.turn]).size]).toEqual([true, 3]);
  // Each turn is good once. Someone who comes without one, as an older home does, also ends it.
  expect((await come(mine.turn)).same).toBe(false);
  const last = await come();
  await come();
  expect((await come(last.turn)).same).toBe(false);
  // A connection counts, whether or not its greeting ever arrived.
  const before = await come();
  await upgrade(token, { "X-Last-Turn": before.turn });
  expect((await come(before.turn)).same).toBe(false);
});

it("does not pass on an answer it cannot use", async () => {
  const { token, location_id } = await newHome();
  const answers = [{ status: 200, body: "text" }, { status: 204, body: {} }, { status: 302, body: {} }, { status: "200", body: {} }, {}];
  await connect(token, (_, ws) => {
    for (const nonsense of ["{", "null", "[]", '{"id":"x"}']) ws.send(nonsense);
    return answers.shift();
  });
  for (let n = 0; n < 5; n += 1) expect((await ask(location_id)).status).toBe(502);
});

it("keeps the connection while it rests", async () => {
  const { token, location_id } = await newHome();
  await connect(token);
  await evictDurableObject(env.HOME_PAGE.get(env.HOME_PAGE.idFromName(location_id)));
  expect((await ask(location_id)).status).toBe(200);
});

it("holds only so many questions at once, and so many from one address", async () => {
  const { token, location_id } = await newHome();
  const { asked, ws } = await connect(token, () => null);
  const from = (n: number) => ask(location_id, "/way-in", { "CF-Connecting-IP": `192.0.2.${n}` });
  const one = Array.from({ length: HOME_PAGE_LIMITS.waitingFromOne }, () => from(1));
  await expect.poll(() => asked.length).toBe(HOME_PAGE_LIMITS.waitingFromOne);
  expect((await from(1)).status).toBe(429);
  const others = Array.from({ length: HOME_PAGE_LIMITS.waiting - one.length }, (_, n) => from(10 + n));
  await expect.poll(() => asked.length).toBe(HOME_PAGE_LIMITS.waiting);
  expect((await from(99)).status).toBe(429);
  for (const { id } of asked) ws.send(JSON.stringify({ id, status: 200, body: {} }));
  expect((await Promise.all([...one, ...others])).every(({ status }) => status === 200)).toBe(true);
});

it("counts all addresses of one IPv6 network as one", () => {
  const same = ["2001:db8:1:2::1", "2001:0DB8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2:3::"].map(networkOf);
  expect(new Set(same)).toEqual(new Set(["2001:db8:1:2"]));
  expect(["2001:db8:1:3::1", "::1", "192.0.2.1", "unknown"].map(networkOf)).toEqual(["2001:db8:1:3", "0:0:0:0", "192.0.2.1", "unknown"]);
});

it("counts what one address sends", () => withinOneMinute(async (round) => {
  const { token, location_id } = await newHome();
  await connect(token);
  const states: number[] = [];
  const [busy, other] = [{ "CF-Connecting-IP": `198.51.100.${round}1` }, { "CF-Connecting-IP": `198.51.100.${round}2` }];
  for (let n = 0; n <= PER_MINUTE; n += 1) states.push((await ask(location_id, "/way-in", busy)).status);
  expect(states.lastIndexOf(200)).toBe(PER_MINUTE - 1);
  expect(states.at(-1)).toBe(429);
  // Resting forgets nothing, and another home is no way around it. The home itself still gets in from there.
  await evictDurableObject(env.HOME_PAGE.get(env.HOME_PAGE.idFromName(location_id)));
  expect((await ask(location_id, "/way-in", busy)).status).toBe(429);
  expect((await ask(location_id, "/way-in", other)).status).toBe(200);
  expect((await upgrade(token, busy)).status).toBe(101);
}), CHECKED_TWICE);

it("counts before it asks a home, so made-up homes cost nothing", () => withinOneMinute(async (round) => {
  const from = { "CF-Connecting-IP": `198.51.100.${round}3` };
  const states: number[] = [];
  for (let n = 0; n <= PER_MINUTE; n += 1) states.push((await ask(crypto.randomUUID(), "/way-in", from)).status);
  expect([states.lastIndexOf(503), states.at(-1)]).toEqual([PER_MINUTE - 1, 429]);
}), CHECKED_TWICE);
