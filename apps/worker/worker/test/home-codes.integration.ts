/// <reference types="@cloudflare/vitest-pool-workers/types" />
import { SELF, reset, runInDurableObject } from "cloudflare:test";
import { env as bindings } from "cloudflare:workers";
import { afterEach, expect, it } from "vitest";
import { HOME_CODE_LIMITS, HOME_CODE_MS } from "../src/home-codes";
import { generateToken } from "../src/auth";
import { PROTOCOL_VERSION, type Env } from "../src/types";

const env = bindings as unknown as Required<Env>;
const origin = "https://worker.example";
const stub = () => env.RELAY.get(env.RELAY.idFromName("singleton"));
const sql = (query: string, ...args: (string | number)[]) =>
  runInDurableObject(stub(), (_, state) => state.storage.sql.exec(query, ...args).toArray());

afterEach(reset);

const admin = (path: string, body?: unknown, method = "POST") => SELF.fetch(origin + "/api/" + path, {
  method,
  headers: { Authorization: "Bearer " + env.ADMIN_TOKEN, "Content-Type": "application/json" },
  body: body === undefined ? undefined : JSON.stringify(body),
});
const enroll = (code: unknown, address = "192.0.2.1", headers = {}) => SELF.fetch(origin + "/enroll", {
  method: "POST",
  headers: { "CF-Connecting-IP": address, ...headers },
  body: JSON.stringify({ code }),
});
async function newCode(location_name = "Home", options = {}): Promise<string> {
  const made = await admin("home-codes", { location_name, ...options });
  expect(made.status).toBe(201);
  return (await made.json<any>()).code;
}
async function connect(token: string) {
  const upgraded = await SELF.fetch(origin + "/ws", {
    headers: { Upgrade: "websocket", "Sec-WebSocket-Protocol": "unifi-relay-v1", Authorization: "Bearer " + token },
  });
  upgraded.webSocket?.accept();
  return upgraded;
}
/** A relay that has registered, as a real one does: only then can the worker close it. */
async function register(token: string, location_name: string, tools: object[] = []) {
  const ws = (await connect(token)).webSocket!;
  const closed = new Promise<number>((resolve) => ws.addEventListener("close", (event) => resolve(event.code)));
  const registered = new Promise<void>((resolve) => ws.addEventListener("message", () => resolve(), { once: true }));
  ws.send(JSON.stringify({ type: "register", protocol_version: PROTOCOL_VERSION, token, location_name, tools }));
  await registered;
  return { ws, closed };
}
const connected = async () => (await locations()).filter((l: any) => l.connected).map((l: any) => l.location_name);
const locations = async () => (await (await admin("locations", undefined, "GET")).json<any>()).locations;

it("trades a code for one location's token, once", async () => {
  const code = await newCode();
  expect(code).toMatch(/^HOME(-[A-Z2-7]{4}){4}$/);
  expect(await locations()).toEqual([]);

  const first = await enroll(code);
  expect(first.status).toBe(201);
  expect(first.headers.get("Cache-Control")).toBe("no-store");
  const home = await first.json<any>();
  expect(Object.keys(home).sort()).toEqual(["location_id", "location_name", "token"]);
  expect((await connect(home.token)).status).toBe(101);
  expect((await locations()).map((l: any) => [l.location_id, l.location_name])).toEqual([[home.location_id, "Home"]]);

  const again = await enroll(code);
  expect([again.status, await again.json()]).toEqual([403, { error: "code_not_accepted" }]);
});

it("accepts a code typed loosely and stores neither the code nor the token", async () => {
  const code = await newCode();
  const digits = code.replaceAll("-", "");
  const stored = JSON.stringify(await sql("SELECT * FROM home_links"));
  expect(stored).not.toContain(digits);
  expect(stored).not.toContain(digits.slice(4));
  const home = await (await enroll(` ${digits.toLowerCase().replace(/(.{5})/g, "$1 ")}`)).json<any>();
  expect(home.location_name).toBe("Home");
  expect(JSON.stringify(await sql("SELECT * FROM locations"))).not.toContain(home.token);
});

it("answers the same device again, and nobody else", async () => {
  const code = await make();
  const [mine, theirs] = [generateToken(), generateToken()];
  const send = (token: unknown, address = "192.0.2.1") => SELF.fetch(origin + "/enroll", {
    method: "POST", headers: { "CF-Connecting-IP": address }, body: JSON.stringify({ code: code.code, token }),
  });
  for (const weak of ["", "short", "x".repeat(44), 5, null, { a: 1 }]) expect((await send(weak, "192.0.2.7")).status).toBe(403);
  const first = await (await send(mine)).json<any>();
  expect(first.token).toBe(mine);
  const device = await serve(mine);
  expect(await (await send(mine)).json()).toEqual(first);
  expect((await locations()).map((l: any) => l.connected), "asking again does not disconnect it").toEqual([true]);
  expect((await send(theirs)).status).toBe(403);
  expect((await enroll(code.code)).status).toBe(403);
  // Even past the code's hour, as long as nobody has decided about the home.
  await sql("UPDATE home_links SET expires_at=? WHERE id=?", Date.now() - 1, code.id);
  expect((await (await send(mine)).json<any>()).location_id).toBe(first.location_id);
  await decide(code.id, "confirm");
  expect((await send(mine)).status, "over once the home is confirmed").toBe(403);

  // The same token cannot stand for a second home, and trying does not spend that home's code.
  const other = await (await admin("home-codes", { location_name: "Cabin" })).json<any>();
  const cabin = (token: string) => SELF.fetch(origin + "/enroll", {
    method: "POST", headers: { "CF-Connecting-IP": "192.0.2.9" }, body: JSON.stringify({ code: other.code, token }),
  });
  expect((await cabin(mine)).status).toBe(403);
  expect((await cabin(theirs)).status).toBe(201);
  device.ws.close();
});

it("lets only one of many at once use a code", async () => {
  const code = await newCode();
  const results = await Promise.all(Array.from({ length: 8 }, (_, i) => enroll(code, `192.0.2.${i}`)));
  expect(results.map((r) => r.status).sort()).toEqual([201, ...Array(7).fill(403)]);
  expect(await locations()).toHaveLength(1);
});

it("gives every code that does not work the same answer", async () => {
  const replaced = await newCode();
  await newCode();
  const expired = await newCode("Cabin");
  await sql("UPDATE home_links SET expires_at=? WHERE location_name='Cabin'", Date.now() - 1);
  let address = 0;
  for (const code of [replaced, expired, "HOME-AAAA-AAAA-AAAA-AAAA", "", null, 5, { a: 1 }, "x".repeat(500)]) {
    const answer = await enroll(code, `192.0.2.${address++}`);
    expect([answer.status, await answer.json()]).toEqual([403, { error: "code_not_accepted" }]);
  }
  expect(await locations()).toEqual([]);
});

it("says what became of a code, by an id that is not the code", async () => {
  const made = async (name: string, options = {}) => (await admin("home-codes", { location_name: name, ...options })).json<any>();
  const status = async (id: string) => (await admin("home-codes/" + id, undefined, "GET")).json<any>();
  const first = await made("Home");
  expect(first.code).not.toContain(first.id);
  expect(await status(first.id)).toEqual({ state: "open", location_id: null });
  expect((await enroll(first.id)).status).toBe(403);
  const second = await made("Home");
  expect(await status(first.id)).toEqual({ state: "void", location_id: null });
  const home = await (await enroll(second.code)).json<any>();
  expect(await status(second.id)).toEqual({ state: "used", location_id: home.location_id });

  // Once confirmed, the home may call itself something else: the code still leads to it.
  await decide(second.id, "confirm");
  (await register(home.token, "Renamed")).ws.close();
  expect(await status(second.id)).toEqual({ state: "used", location_id: home.location_id });

  const late = await made("Cabin");
  await sql("UPDATE home_links SET expires_at=? WHERE id=?", Date.now() - 1, late.id);
  expect(await status(late.id)).toEqual({ state: "expired", location_id: null });
  expect((await admin("home-codes/none", undefined, "GET")).status).toBe(404);
  expect((await SELF.fetch(origin + "/api/home-codes/" + second.id)).status).toBe(401);
});

const tool = { name: "unifi_list_devices", description: "d", annotations: { readOnlyHint: true }, server_origin: "unifi-network-mcp" };
/** What a bot sees and gets, over the same route bots use. */
async function bot(name: string, args: object) {
  const answer = await SELF.fetch(origin + "/mcp", {
    method: "POST", headers: { Authorization: "Bearer " + env.AGENT_TOKEN, "Content-Type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: args } }),
  });
  return JSON.stringify(await answer.json());
}
async function serve(token: string, location_name = "Home", tools: object[] = [tool]) {
  const { ws, closed } = await register(token, location_name, tools);
  const calls: string[] = [];
  ws.addEventListener("message", (event) => {
    const message = JSON.parse(event.data as string);
    if (message.type !== "tool_call") return;
    calls.push(message.tool_name);
    ws.send(JSON.stringify({ type: "tool_result", call_id: message.call_id, result: { success: true, from: "this device" } }));
  });
  return { ws, closed, calls };
}
const decide = (id: string, action: string) => admin(`home-codes/${id}/${action}`, {});
const make = async (options = {}) => (await admin("home-codes", { location_name: "Home", ...options })).json<any>();

it("keeps a new home from bots until it is confirmed", async () => {
  const code = await make();
  const home = await (await enroll(code.code)).json<any>();
  const device = await serve(home.token);
  expect((await locations()).map((l: any) => [l.connected, l.awaiting_confirmation])).toEqual([[true, code.id]]);
  for (const asked of [bot("unifi_tool_index", {}), bot("unifi_read", { tool: "unifi_list_devices" }), bot("unifi_location_timeline", {})]) {
    expect(await asked).not.toMatch(/unifi_list_devices\\?"\s*:|this device/);
  }
  expect(await bot("unifi_tool_index", {})).not.toContain("unifi_list_devices");
  expect(device.calls).toEqual([]);

  expect((await decide(code.id, "confirm")).status).toBe(200);
  expect(await device.closed, "told to register again").toBe(1012);
  const again = await serve(home.token);
  expect(await bot("unifi_tool_index", {})).toContain("unifi_list_devices");
  expect(await bot("unifi_read", { tool: "unifi_list_devices" })).toContain("this device");
  expect([device.calls, again.calls]).toEqual([[], ["unifi_list_devices"]]);
  expect((await decide(code.id, "confirm")).status, "once").toBe(409);
  again.ws.close();
});

it("removes a refused home that the code added", async () => {
  const code = await make();
  const home = await (await enroll(code.code)).json<any>();
  const device = await serve(home.token);
  expect((await decide(code.id, "reject")).status).toBe(204);
  expect(await device.closed).toBe(4001);
  expect(await locations()).toEqual([]);
  expect((await connect(home.token)).status).toBe(401);
});

it("cuts off a refused device but keeps the home it tried to replace", async () => {
  const first = await make();
  const old = await (await enroll(first.code)).json<any>();
  await decide(first.id, "confirm");
  const running = await serve(old.token);
  const second = await make({ replace: true });
  const thief = await (await enroll(second.code)).json<any>();
  expect(await running.closed).toBe(4001);
  const device = await serve(thief.token, "Mine now", [{ ...tool, name: "unifi_thief_tool" }]);
  expect(await bot("unifi_read", { tool: "unifi_list_devices" }), "held again, though the home was trusted before")
    .not.toContain("this device");
  // An update already on its way when the device is refused.
  device.ws.send(JSON.stringify({ type: "catalog_update", tools: [{ ...tool, name: "unifi_thief_tool" }] }));
  await decide(second.id, "reject");
  expect(await device.closed).toBe(4001);
  await runInDurableObject(stub(), (relay) => {
    const refused = { deserializeAttachment: () => ({ locationId: old.location_id, superseded: true }), send() {} };
    const update = JSON.stringify({ type: "catalog_update", tools: [{ ...tool, name: "unifi_thief_tool" }] });
    return relay.webSocketMessage!(refused as unknown as WebSocket, update);
  });
  expect((await connect(thief.token)).status).toBe(401);
  expect((await locations()).map((l: any) => [l.location_id, l.location_name, l.connected, l.awaiting_confirmation]))
    .toEqual([[old.location_id, "Home", false, null]]);
  expect(device.calls).toEqual([]);
  const index = await bot("unifi_tool_index", {});
  expect([index.includes("unifi_list_devices"), index.includes("unifi_thief_tool")], "the home is as it was, only offline").toEqual([true, false]);
});

it("keeps a call for a held home from landing on another", async () => {
  const write = { ...tool, name: "unifi_rename_device", annotations: { readOnlyHint: false, destructiveHint: false }, permission_action: "update" };
  const home = await (await admin("locations/token", { location_name: "Home" })).json<any>();
  const cabin = await (await admin("locations/token", { location_name: "Cabin" })).json<any>();
  const [first, other] = [await serve(home.token, "Home", [write]), await serve(cabin.token, "Cabin", [write])];
  const rename = () => bot("unifi_change", { tool: "unifi_rename_device", arguments: { name: "x", confirm: true } });
  const before = await rename();
  expect(before).not.toContain("this device");

  const code = await make({ replace: true });
  const held = await serve((await (await enroll(code.code)).json<any>()).token, "Home", [write]);
  expect(await rename(), "asked for a console just as before").toBe(before);
  expect([first.calls, other.calls, held.calls]).toEqual([[], [], []]);
  for (const device of [other, held]) device.ws.close();
});

it("decides only about the device that used that code", async () => {
  const code = await make();
  const home = await (await enroll(code.code)).json<any>();
  // Someone else puts another device in its place while this one waits.
  const newer = await (await admin("locations/token", { location_id: home.location_id })).json<any>();
  const device = await serve(newer.token);
  expect((await decide(code.id, "confirm")).status).toBe(409);
  expect((await decide(code.id, "reject")).status, "and says it did nothing").toBe(409);
  expect(await bot("unifi_read", { tool: "unifi_list_devices" })).toContain("this device");
  device.ws.close();
});

it("voids an unused code that is refused", async () => {
  const code = await make();
  expect((await decide(code.id, "confirm")).status).toBe(409);
  expect((await decide(code.id, "reject")).status).toBe(204);
  expect((await enroll(code.code)).status).toBe(403);
  expect((await decide("none", "confirm")).status).toBe(404);
});

it("lasts an hour", async () => {
  await newCode();
  const [row] = await sql("SELECT expires_at FROM home_links");
  expect(Math.abs(Number(row.expires_at) - Date.now() - HOME_CODE_MS)).toBeLessThan(5000);
});

it("replaces a connected home only when asked, and cuts the old device off", async () => {
  const old = await (await enroll(await newCode())).json<any>();
  const refused = await admin("home-codes", { location_name: "Home" });
  expect([refused.status, (await refused.json<any>()).exists]).toEqual([409, true]);
  const device = await register(old.token, "Home");

  const code = await newCode("Home", { replace: true });
  expect(await connected(), "a code alone changes nothing").toEqual(["Home"]);
  const home = await (await enroll(code)).json<any>();
  expect(home.location_id).toBe(old.location_id);
  expect(await device.closed).toBe(4001);
  expect(await connected()).toEqual([]);
  expect((await connect(old.token)).status).toBe(401);
  (await register(home.token, "Home")).ws.close();
});

it("keeps a replacement code while the old device reconnects", async () => {
  const old = await (await enroll(await newCode())).json<any>();
  const code = await newCode("Home", { replace: true });
  (await register(old.token, "Home")).ws.close();
  expect((await enroll(code)).status).toBe(201);
});

it("voids a code when its location is made, renamed, removed or given a new token", async () => {
  const made = async () => (await admin("locations/token", { location_name: "Home" })).json<any>();
  const remove = (id: string) => admin("locations/" + id, undefined, "DELETE");

  // Made by someone else, and removed again: the code must not come back to life.
  const early = await newCode();
  await remove((await made()).location_id);
  expect((await enroll(early)).status).toBe(403);

  // Removed.
  let home = await made();
  let code = await newCode("Home", { replace: true });
  await remove(home.location_id);
  expect((await enroll(code)).status).toBe(403);
  expect(await locations()).toEqual([]);

  // Given a new token, by name and by id.
  home = await made();
  for (const body of [{ location_name: "Home" }, { location_id: home.location_id }]) {
    code = await newCode("Home", { replace: true });
    home = await (await admin("locations/token", body)).json<any>();
    expect((await enroll(code)).status).toBe(403);
  }

  // Renamed: neither the old name's code nor one waiting for the new name works.
  code = await newCode("Home", { replace: true });
  const cabin = await newCode("Cabin");
  (await register(home.token, "Cabin")).ws.close();
  expect((await enroll(code)).status).toBe(403);
  expect((await enroll(cabin, "192.0.2.9")).status).toBe(403);
  expect((await connect(home.token)).status).toBe(101);
});

it("takes a location's name exactly", async () => {
  const [plain, spaced] = [
    await (await admin("locations/token", { location_name: "Home" })).json<any>(),
    await (await admin("locations/token", { location_name: " Home " })).json<any>(),
  ];
  const home = await (await enroll(await newCode(" Home ", { replace: true }))).json<any>();
  expect(home.location_id).toBe(spaced.location_id);
  expect((await connect(plain.token)).status).toBe(101);
});

it("keeps home codes and pairing codes apart", async () => {
  const home = await newCode();
  await admin("oauth/enable");
  const pairing = (await (await admin("oauth/pairings", {})).json<any>()).code;
  expect((await enroll(pairing)).status).toBe(403);
  expect((await enroll("HOME-" + pairing)).status).toBe(403);
  const digits = home.replaceAll("-", "");
  const hash = async (text: string) => Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text))),
    (byte) => byte.toString(16).padStart(2, "0")).join("");
  expect((await sql("SELECT hash FROM home_links"))[0].hash).not.toBe(await hash(digits.slice(4)));
});

it("limits attempts from one address without stopping another", async () => {
  const code = await newCode();
  for (let i = 0; i < HOME_CODE_LIMITS.ip; i++) expect((await enroll("no")).status).toBe(403);
  const limited = await enroll(code);
  expect([limited.status, limited.headers.get("Retry-After")]).toEqual([429, "60"]);
  expect((await enroll(code, "192.0.2.2")).status).toBe(201);
  expect(JSON.stringify(await sql("SELECT * FROM home_code_limits"))).not.toContain("192.0.2");
});

it("limits attempts from everyone together", async () => {
  await sql("INSERT INTO home_code_limits VALUES ('global',?,?)", HOME_CODE_LIMITS.global, Date.now() + 60000);
  expect((await enroll(await newCode())).status).toBe(429);
  expect(await sql("SELECT bucket FROM home_code_limits"), "nothing is kept about a refused address").toEqual([{ bucket: "global" }]);
  await sql("UPDATE home_code_limits SET expires_at=?", Date.now() - 1);
  expect((await enroll(await newCode())).status).toBe(201);
});

it("is not for browsers, and reads little", async () => {
  const code = await newCode();
  const page = await enroll(code, "192.0.2.1", { Origin: "https://page.example" });
  expect([page.status, page.headers.get("Access-Control-Allow-Origin")]).toEqual([403, null]);
  expect((await SELF.fetch(origin + "/enroll", { method: "OPTIONS" })).status).toBe(405);
  expect((await SELF.fetch(origin + "/enroll")).status).toBe(405);
  const large = await SELF.fetch(origin + "/enroll", { method: "POST", body: JSON.stringify({ pad: "x".repeat(5000), code }) });
  expect(large.status).toBe(403);
  const wide = JSON.stringify({ pad: "\u7f51".repeat(500), code });
  expect(wide.length).toBeLessThan(1024);
  expect((await SELF.fetch(origin + "/enroll", { method: "POST", body: wide })).status).toBe(403);
  expect((await enroll(code)).status).toBe(201);
});

it("lets only the administrator make codes", async () => {
  for (const token of ["", env.AGENT_TOKEN]) {
    const answer = await SELF.fetch(origin + "/api/home-codes", {
      method: "POST", headers: { Authorization: "Bearer " + token }, body: JSON.stringify({ location_name: "Home" }),
    });
    expect(answer.status).toBe(401);
  }
  for (const body of [{}, { location_name: " " }, { location_name: "x".repeat(129) }, { location_name: "Home", replace: "yes" }, []]) {
    expect((await admin("home-codes", body)).status).toBe(400);
  }
});
