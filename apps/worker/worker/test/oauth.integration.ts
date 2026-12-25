/// <reference types="@cloudflare/vitest-pool-workers/types" />
import { SELF, createExecutionContext, reset, runDurableObjectAlarm, runInDurableObject } from "cloudflare:test";
import { env as bindings } from "cloudflare:workers";
import { afterEach, describe, expect, it, vi } from "vitest";
import { version } from "../../package.json";
import worker from "../src/index";
import { OAuthState } from "../src/oauth-state";
import { approvalPage } from "../src/oauth";
import { generateToken, hashToken } from "../src/auth";
import { OAUTH_IDLE_SECONDS, OAUTH_RETENTION_MS, OAUTH_TRANSACTION_MS, type Env } from "../src/types";

const env = bindings as unknown as Required<Env>;
const origin = "https://worker.example";
const resource = origin + "/oauth/mcp";
const prm = "/.well-known/oauth-protected-resource/oauth/mcp";
const metadata = "/.well-known/oauth-authorization-server";
const redirect = "https://client.example/cb";
const stub = () => env.RELAY.get(env.RELAY.idFromName("singleton"));
const sql = (query: string, ...args: (string | number)[]) =>
  runInDurableObject(stub(), (_, state) => state.storage.sql.exec(query, ...args).toArray());

afterEach(reset);

function send(path: string, init: RequestInit = {}) {
  return SELF.fetch(origin + path, { redirect: "manual", ...init });
}

function admin(path: string, method = "GET", body?: unknown) {
  return send("/api/" + path, {
    method, headers: { Authorization: "Bearer " + env.ADMIN_TOKEN, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

async function json(response: Promise<Response>, status = 200) {
  const res = await response;
  expect(res.status).toBe(status);
  return res.json<any>();
}

const enable = () => json(admin("oauth/enable", "POST"));
const grants = async () => (await json(admin("oauth/grants"))).grants;
const pair = async (options = {}) => (await json(admin("oauth/pairings", "POST", options), 201)).code as string;
const register = (overrides = {}, headers = {}) => send("/register", {
  method: "POST", headers: { "Content-Type": "application/json", ...headers },
  body: JSON.stringify({ client_name: "<test>", redirect_uris: [redirect], token_endpoint_auth_method: "none", ...overrides }),
});

function form(path: string, fields: Record<string, string>, cookie = "") {
  return send(path, { method: "POST", headers: { Cookie: cookie, Origin: origin }, body: new URLSearchParams(fields) });
}

async function client(clientId?: string, redirectUri = redirect) {
  const client_id = clientId ?? (await json(register({ redirect_uris: [redirectUri] }), 201)).client_id;
  const code_verifier = generateToken();
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(code_verifier));
  const code_challenge = btoa(String.fromCharCode(...new Uint8Array(bytes))).replaceAll("+", "-").replaceAll("/", "_").slice(0, -1);
  const authPath = (overrides = {}) => "/authorize?" + new URLSearchParams({
    client_id, redirect_uri: redirectUri, response_type: "code", resource, scope: "mcp", state: "example",
    code_challenge_method: "S256", code_challenge, ...overrides,
  });
  const auth = (overrides = {}) => send(authPath(overrides));
  async function begin() {
    const first = await auth();
    expect(first.status).toBe(200);
    const cookie = first.headers.get("Set-Cookie")!.split(";")[0];
    const handle = (await first.text()).match(/name="handle" value="([^"]+)"/)![1];
    const submit = (decision: string, extra = {}, browser = cookie) =>
      form("/authorize", { handle, decision, ...extra }, browser);
    const check = (code: string, browser = cookie) => submit("check", { code }, browser);
    return { check, submit, cookie, handle };
  }
  async function approve(scope = {}) {
    const page = await begin();
    expect((await page.check(await pair(scope))).status).toBe(200);
    const res = await page.submit("approve");
    expect(res.status).toBe(302);
    const params = new URL(res.headers.get("Location")!).searchParams;
    expect(params.get("iss")).toBe(origin);
    expect(params.get("state")).toBe("example");
    return params.get("code")!;
  }
  const token = (fields: Record<string, string>) => form("/token", { client_id, ...fields });
  const exchange = (code: string, extra = {}) => token({
    grant_type: "authorization_code", redirect_uri: redirectUri, code_verifier, code, resource, ...extra,
  });
  const refresh = (refresh_token: string) => token({ grant_type: "refresh_token", refresh_token });
  const login = async (scope = {}) => json(exchange(await approve(scope)));
  return { auth, authPath, begin, approve, exchange, login, token, refresh };
}

function mcp(token: string, method = "ping", params = {}, headers = {}, path = "/oauth/mcp") {
  return send(path, {
    method: "POST", headers: { Authorization: "Bearer " + token, "Content-Type": "application/json", ...headers },
    body: JSON.stringify({ jsonrpc: "2.0", id: method.startsWith("notifications/") ? undefined : 1, method, params }),
  });
}

it("preserves an unexchanged grant through listing and an alarm, then admits the exchange", async () => {
  await enable();
  const c = await client();
  const code = await c.approve();
  expect(await grants()).toMatchObject([{ state: "pending" }]);
  expect(await runDurableObjectAlarm(stub())).toBe(true);
  await json(c.exchange(code));
  expect(await grants()).toMatchObject([{ state: "active" }]);
  expect(await sql("SELECT count(*) AS n FROM oauth_grants WHERE provider_id IS NOT NULL")).toEqual([{ n: 1 }]);
});

describe("OAuth boundaries", () => {
  it("starts closed, publishes canonical metadata only when enabled and owns CORS", async () => {
    const paths = [metadata, prm, "/token", "/register", "/authorize", "/oauth/mcp"];
    for (const path of paths) expect((await send(path)).status).toBe(404);
    expect(await json(admin("oauth/status"))).toMatchObject({ enabled: false, generation: 0 });
    expect((await send("/api/oauth/enable", { method: "POST" })).status).toBe(401);
    await enable();
    expect(await json(send(metadata))).toMatchObject({
      issuer: origin, token_endpoint: origin + "/token", authorization_endpoint: origin + "/authorize",
      registration_endpoint: origin + "/register", scopes_supported: ["mcp"],
      token_endpoint_auth_methods_supported: expect.arrayContaining(["none"]),
      client_id_metadata_document_supported: true, authorization_response_iss_parameter_supported: true,
      code_challenge_methods_supported: ["S256"],
    });
    expect(await json(send(prm))).toMatchObject({ resource, authorization_servers: [origin], scopes_supported: ["mcp"] });
    for (const path of paths) {
      expect((await send(path + "/child")).status).toBe(404);
      if (path === "/authorize") continue;
      const headers = { Origin: "https://other.example" };
      const refused = await send(path, { headers });
      expect(refused.status).toBe(403);
      expect(refused.headers.has("Access-Control-Allow-Origin")).toBe(false);
      const preflight = await send(path, { method: "OPTIONS", headers: { Origin: origin } });
      expect(preflight.status).toBe(204);
      expect(preflight.headers.get("Access-Control-Expose-Headers")).toContain("WWW-Authenticate");
    }
    expect((await SELF.fetch("https://other.example" + metadata)).status).toBe(404);
    for (const path of [metadata, "/token", "/register", "/oauth/mcp"]) {
      const res = await send(path, { method: path === metadata ? "GET" : "POST", headers: { Origin: origin } });
      expect(res.headers.get("Access-Control-Allow-Origin")).toBe(origin);
      expect(res.headers.get("Access-Control-Expose-Headers")).toContain("WWW-Authenticate");
    }
    const probe = await send("/oauth/mcp");
    expect(probe.status).toBe(405);
    expect(probe.headers.get("Allow")).toBe("POST, OPTIONS");
  });

  it("separates bearers, enforces protocol versions, and leaves public and admin routes intact", async () => {
    await enable();
    const { access_token } = await (await client()).login();
    for (const bearer of [env.AGENT_TOKEN, env.ADMIN_TOKEN, generateToken()]) {
      const res = await mcp(bearer);
      expect(res.status).toBe(401);
      expect(res.headers.get("WWW-Authenticate")).toContain('resource_metadata="' + origin + prm + '"');
    }
    const legacy = await mcp(access_token, "initialize", {}, {}, "/mcp");
    expect(legacy.status).toBe(401);
    expect(legacy.headers.has("WWW-Authenticate")).toBe(false);
    await json(mcp(env.AGENT_TOKEN, "initialize", {}, {}, "/mcp"));
    expect((await send("/ws", { headers: { Upgrade: "websocket", Authorization: "Bearer " + access_token } })).status).toBe(401);
    expect((await send("/api/locations", { headers: { Authorization: "Bearer " + access_token } })).status).toBe(401);
    expect(await json(send("/health"))).toEqual({ status: "ok" });
    expect((await mcp(access_token, "initialize", {}, { "MCP-Protocol-Version": "invalid" })).status).toBe(400);
    for (const version of ["2025-03-26", "2025-06-18", "2025-11-25", "other"]) {
      const out = await json(mcp(access_token, "initialize", { protocolVersion: version }));
      expect(out.result.protocolVersion).toBe(version === "other" ? "2025-11-25" : version);
    }
    expect((await mcp(access_token, "notifications/initialized")).status).toBe(202);
    expect((await grants())[0].last_used_at).toBeGreaterThan(0);
  });

  it("refuses tokens for other resources and challenges insufficient scope", async () => {
    await enable();
    const c = await client();
    const code = await c.approve();
    expect((await c.exchange(code, { resource: origin + "/other" })).status).toBe(400);
    const { access_token } = await json(c.exchange(code));
    // Model another issuer configuration sharing KV with this resource.
    const key = (await env.OAUTH_KV.list({ prefix: "token:" })).keys[0].name;
    const record = (await env.OAUTH_KV.get<any>(key, "json"))!;
    await env.OAUTH_KV.put(key, JSON.stringify({ ...record, scope: [] }));
    const challenge = await mcp(access_token);
    expect(challenge.status).toBe(403);
    expect(challenge.headers.get("WWW-Authenticate")).toContain("insufficient_scope");
    await env.OAUTH_KV.put(key, JSON.stringify({ ...record, audience: [origin + "/other"] }));
    expect((await mcp(access_token)).status).toBe(401);
    expect((await grants())[0].last_used_at).toBeNull();
  });
});

describe("pairing and consent", () => {
  it.each(["https://connector.example", undefined])(
    "isolates browser navigation and form submissions from the API allowlist %s", async allowed => {
      await enable();
      const c = await client();
      const browser = (path: string, init: RequestInit) => worker.fetch(
        new Request(origin + path, { redirect: "manual", ...init }),
        { ...env, CORS_ALLOWED_ORIGINS: allowed }, createExecutionContext(),
      );
      const navigation = await browser(c.authPath(), { headers: { Origin: "https://elsewhere.example" } });
      expect(navigation.status).toBe(200);
      const cookie = navigation.headers.get("Set-Cookie")!.split(";")[0];
      const handle = (await navigation.text()).match(/name="handle" value="([^"]+)"/)![1];
      const post = (decision: string, from: string | null, extra = {}) => browser("/authorize", {
        method: "POST", headers: { Cookie: cookie, ...(from === null ? {} : { Origin: from }) },
        body: new URLSearchParams({ handle, decision, ...extra }),
      });
      const code = await pair();
      const foreign = await post("check", "https://connector.example", { code });
      expect(foreign.status).toBe(403);
      expect((await post("check", null, { code })).status).toBe(403);
      const checked = await post("check", origin, { code });
      expect(checked.status).toBe(200);
      expect((await post("approve", "https://connector.example")).status).toBe(403);
      const approved = await post("approve", origin);
      expect(approved.status).toBe(302);
      for (const form of [navigation, checked]) {
        expect(form.headers.get("Referrer-Policy")).toBe("strict-origin");
      }
      expect(approved.headers.get("Referrer-Policy")).toBe("no-referrer");
      const options = await browser("/authorize", { method: "OPTIONS", headers: { Origin: "https://connector.example" } });
      expect(options.status).toBe(204);
      for (const res of [navigation, foreign, checked, approved, options]) {
        expect([...res.headers.keys()].filter(k => k.toLowerCase().startsWith("access-control-"))).toEqual([]);
      }
      const api = await browser(metadata, { headers: { Origin: origin } });
      expect(api.status).toBe(allowed ? 403 : 200);
      expect(api.headers.get("Access-Control-Allow-Origin")).toBe(allowed ? null : origin);
    },
  );

  it("refuses a changed client id between pairing and approval", async () => {
    await enable();
    const c = await client();
    const other = await json(register(), 201);
    const page = await c.begin();
    expect((await page.check(await pair())).status).toBe(200);
    const changed = await page.submit("approve", { client_id: other.client_id });
    expect(changed.status).toBe(400);
    expect(changed.headers.has("Location")).toBe(false);
    expect(await grants()).toEqual([]);
  });

  it("rejects duplicate binding cookies but allows unrelated consent tabs", async () => {
    await enable();
    const c = await client();
    const one = await c.begin();
    const two = await c.begin();
    const code = await pair();
    expect((await one.check(code, one.cookie + "; " + one.cookie)).status).toBe(400);
    expect((await one.check(code, two.cookie + "; " + one.cookie)).status).toBe(200);
  });

  it("renders browser errors with the consent page protections", async () => {
    await enable();
    const page = await (await client()).begin();
    const res = await page.check(generateToken());
    expect(res.status).toBe(400);
    expect(res.headers.get("Content-Type")).toContain("text/html");
    expect(res.headers.get("Content-Security-Policy")).toContain("frame-ancestors 'none'");
    expect(res.headers.get("X-Frame-Options")).toBe("DENY");
    expect((await res.text()).startsWith("<!doctype html>")).toBe(true);
    expect(res.headers.has("Access-Control-Allow-Origin")).toBe(false);
  });

  it("does not queue cleanup for an empty principal", async () => {
    await enable();
    await runInDurableObject(stub(), (_, state) => {
      expect(new OAuthState(state.storage, env).scope("")).toBeNull();
      expect(state.storage.sql.exec("SELECT key FROM oauth_cleanup").toArray()).toEqual([]);
    });
  });

  it("uses CIMD, verifies the client domain and exchanges a code", async () => {
    await enable();
    const c = await client("https://app.example/client.json");
    const page = await c.begin();
    const html = await (await page.check(await pair())).text();
    expect(html).toContain("<strong>app.example</strong>");
    expect(html).toContain("client.example");
    const approved = await page.submit("approve");
    await json(c.exchange(new URL(approved.headers.get("Location")!).searchParams.get("code")!));
  });

  it("escapes DCR data, binds both steps to one browser, warns for loopback and supports denial", async () => {
    await enable();
    const c = await client(undefined, "http://127.0.0.1:8765/cb");
    const code = await pair();
    const page = await c.begin();
    expect((await page.check(code, "")).status).toBe(400);
    const check = await page.check(code);
    expect(check.headers.get("Content-Security-Policy")).toContain("frame-ancestors 'none'");
    const html = await check.text();
    expect(html).not.toContain(code);
    expect(html).not.toContain("<test>");
    for (const value of ["self-asserted", "127.0.0.1", "local app", "Only look"]) expect(html).toContain(value);
    expect((await page.submit("approve", {}, "")).status).toBe(400);
    const denied = await page.submit("deny");
    expect(new URL(denied.headers.get("Location")!).searchParams.get("error")).toBe("access_denied");
    expect((await page.submit("approve")).status).toBe(400);
    expect(await grants()).toEqual([]);
  });

  it("rejects wrong, agent, expired and reused codes, including competing confirmations", async () => {
    await enable();
    const c = await client();
    const scoped = await json(admin("agent-tokens", "POST", { name: "token" }), 201);
    const a = await c.begin();
    const b = await c.begin();
    const expired = await pair();
    await sql("UPDATE oauth_pairings SET expires_at = 0");
    for (const value of [generateToken(), env.AGENT_TOKEN, scoped.token, expired]) {
      expect((await a.check(value)).status).toBe(400);
    }
    const code = await pair({ read_only: false, name: "test" });
    expect(code).toMatch(/^[A-Z2-7]{4}(-[A-Z2-7]{4}){3,}$/);
    expect((await a.check(code)).status).toBe(200);
    expect(await (await b.check(code)).text()).toContain("Everything your home device allows, including what can disrupt or delete");
    const results = await Promise.all([a.submit("approve"), b.submit("approve")]);
    expect(results.map(r => r.status).sort()).toEqual([302, 400]);
    expect((await (await c.begin()).check(code)).status).toBe(400);
    expect(await grants()).toMatchObject([{ name: "test", read_only: false }]);
  });

  it("requires exact redirects and S256 including confidential clients", async () => {
    await enable();
    for (const method of ["none", "client_secret_basic"]) {
      const id = (await json(register({ token_endpoint_auth_method: method }), 201)).client_id;
      const c = await client(id);
      const mismatch = await c.auth({ redirect_uri: redirect + "/other" });
      expect(mismatch.status).toBe(400);
      expect(mismatch.headers.has("Location")).toBe(false);
      for (const params of [{ code_challenge_method: "plain" }, { code_challenge: "", code_challenge_method: "" }]) {
        const response = await c.auth(params);
        expect([302, 400]).toContain(response.status);
        if (response.status === 302) expect(response.headers.get("Location")).toContain("error=");
      }
    }
  });

  it("does not charge IP-limited requests against the deployment registration limit", async () => {
    await enable();
    for (let i = 0; i < 100; i++) {
      const res = await register({}, { "CF-Connecting-IP": "192.0.2.1" });
      expect(res.status).toBe(i < 10 ? 201 : 429);
      await res.text();
    }
    expect((await register({}, { "CF-Connecting-IP": "192.0.2.2" })).status).toBe(201);
    expect(await sql("SELECT hits FROM oauth_limits WHERE action='register' AND bucket='global'")).toEqual([{ hits: 11 }]);
  });

  it.each(["authorize", "register", "check"])("limits %s per IP and across the deployment", async (kind) => {
    await enable();
    const c = await client();
    const page = await c.begin();
    const attempt = () => kind === "authorize" ? c.auth() : kind === "register" ? register() : page.check(generateToken());
    await attempt();
    for (const bucket of ["ip", "global"]) {
      await sql("UPDATE oauth_limits SET hits=CASE WHEN bucket=? THEN 10000 ELSE 0 END WHERE action=?", bucket, kind);
      expect((await attempt()).status).toBe(429);
    }
  });
});

describe("grant lifecycle", () => {
  it("revokes within the retry window once the successor was redeemed", async () => {
    await enable();
    const c = await client();
    const first = await c.login();
    const second = await json(c.refresh(first.refresh_token));
    // Even if the provider still sees the earlier state, the object's
    // redemption history must independently refuse the ancestor.
    const kv = env.OAUTH_KV;
    const key = (await kv.list({ prefix: "grant:" })).keys[0].name;
    const delayed = (await kv.get(key))!;
    const third = await json(c.refresh(second.refresh_token));
    await kv.put(key, delayed);
    expect(await json(c.refresh(first.refresh_token), 400)).toMatchObject({ error: "invalid_grant" });
    expect((await grants())[0].state).toBe("revoked");
    expect((await mcp(third.access_token)).status).toBe(401);
    expect((await c.refresh(third.refresh_token)).status).toBe(400);
  });

  it("revokes both branches when the provider rejects an issued sibling", async () => {
    await enable();
    const c = await client();
    const first = await c.login();
    const second = await json(c.refresh(first.refresh_token));
    const sibling = await json(c.refresh(first.refresh_token));
    expect(await json(c.refresh(second.refresh_token), 400)).toMatchObject({ error: "invalid_grant" });
    expect((await grants())[0].state).toBe("revoked");
    expect((await mcp(sibling.access_token)).status).toBe(401);
    expect((await c.refresh(sibling.refresh_token)).status).toBe(400);
  });

  it("keeps a genuine lost-response retry usable, including its replacement", async () => {
    await enable();
    const c = await client();
    const first = await c.login();
    const lost = await json(c.refresh(first.refresh_token));
    const retry = await json(c.refresh(first.refresh_token));
    expect(retry.refresh_token !== lost.refresh_token).toBe(true);
    const next = await json(c.refresh(retry.refresh_token));
    await json(mcp(next.access_token, "initialize"));
    expect((await grants())[0].state).toBe("active");
  });

  it("ignores invalid_grant for garbage and unissued tokens with the correct grant prefix", async () => {
    await enable();
    const c = await client();
    const first = await c.login();
    const second = await json(c.refresh(first.refresh_token));
    const bogus = first.refresh_token.slice(0, first.refresh_token.lastIndexOf(":") + 1) + generateToken();
    for (const value of [generateToken(), bogus]) {
      expect(await json(c.refresh(value), 400)).toMatchObject({ error: "invalid_grant" });
    }
    await sql("UPDATE oauth_refresh SET accepted_at=accepted_at-61000");
    expect((await c.refresh(bogus)).status).toBe(400);
    expect((await grants())[0].state).toBe("active");
    await json(c.refresh(second.refresh_token));
  });

  it("records both concurrent replacements and only one first redemption", async () => {
    await enable();
    const c = await client();
    const initial = (await c.login()).refresh_token;
    const concurrent = await Promise.all([json(c.refresh(initial)), json(c.refresh(initial))]);
    expect(concurrent[0].refresh_token !== concurrent[1].refresh_token).toBe(true);
    expect(await sql("SELECT count(*) n FROM oauth_refresh")).toEqual([{ n: 1 }]);
    const parent = await hashToken(initial);
    expect(await sql("SELECT count(*) n FROM oauth_issued WHERE hash=? AND parent_hash IS NULL", parent)).toEqual([{ n: 1 }]);
    for (const response of concurrent) {
      expect(await sql("SELECT count(*) n FROM oauth_issued WHERE hash=? AND parent_hash=?",
        await hashToken(response.refresh_token), parent)).toEqual([{ n: 1 }]);
    }
    expect((await grants())[0].state).toBe("active");
  });

  it("ends the grant on late reuse while the previous token is still valid at the provider", async () => {
    await enable();
    const c = await client();
    const first = await c.login();
    await json(c.refresh(first.refresh_token));
    await sql("UPDATE oauth_refresh SET accepted_at = accepted_at - 61000");
    expect((await c.refresh(first.refresh_token)).status).toBe(400);
    expect((await grants())[0].state).toBe("revoked");
  });

  it("renews a connection each time it is used, one made before that too, and ends one left unused", async () => {
    await enable();
    const c = await client();
    const session = await c.login();
    const kv = env.OAUTH_KV;
    const [{ name }] = (await kv.list({ prefix: "grant:" })).keys;
    const now = () => Math.floor(Date.now() / 1000);
    const endsAt = async (value?: number) => {
      const record = JSON.parse((await kv.get(name))!);
      if (value !== undefined) await kv.put(name, JSON.stringify({ ...record, expiresAt: value }));
      return record.expiresAt as number;
    };
    // Five days left of a fixed 30, as a connection from before has.
    await endsAt(now() + 5 * 86400);
    const next = await json(c.refresh(session.refresh_token));
    expect(await endsAt() - now()).toBeGreaterThan(OAUTH_IDLE_SECONDS - 60);
    expect((await mcp(next.access_token)).status).toBe(200);
    await endsAt(now() - 1);
    expect((await c.refresh(next.refresh_token)).status).toBe(400);
  });

  it("notices a token exchanged long ago, however long the connection has lived", async () => {
    await enable();
    const c = await client();
    const first = await c.login();
    const stolen = await json(c.refresh(first.refresh_token));
    await sql("UPDATE oauth_refresh SET accepted_at=accepted_at-?", OAUTH_RETENTION_MS + 1);
    await runDurableObjectAlarm(stub());
    expect((await c.refresh(first.refresh_token)).status).toBe(400);
    expect((await mcp(stolen.access_token)).status).toBe(401);
    expect((await grants())[0].state).toBe("revoked");
  });

  it("says which release it is, so an older one never replaces it", async () => {
    expect((await json(admin("oauth/status"))).version).toBe(version);
    expect(version).toMatch(/^\d+\.\d+\.\d+/);
  });

  it("changes what an active connection may do from its next call, and nothing else", async () => {
    await enable();
    const c = await client();
    const session = await c.login({ name: "bot" });
    const [{ key }] = await grants();
    const tools = async () => (await json(mcp(session.access_token, "tools/list"))).result.tools.map((t: any) => t.name);
    const change = (body: unknown, id = key) => admin("oauth/grants/" + id, "PATCH", body);
    expect(await tools()).not.toContain("unifi_change");

    expect(await json(change({ read_only: false }))).toEqual({ key, name: "bot", level: "disrupt", read_only: false });
    expect(await tools()).toContain("unifi_change");
    const refreshed = await json(c.refresh(session.refresh_token));
    expect((await json(mcp(refreshed.access_token, "tools/list"))).result.tools.map((t: any) => t.name)).toContain("unifi_change");
    await json(change({ read_only: true }));
    expect(await tools()).not.toContain("unifi_change");

    for (const body of [{}, { read_only: 1 }, { read_only: false, locations: null }, { state: "active" }, [], "x", null]) {
      expect((await change(body)).status).toBe(400);
    }
    expect((await send("/api/oauth/grants/" + key, { method: "PATCH", body: '{"read_only":false}',
      headers: { Authorization: "Bearer " + session.access_token } })).status).toBe(401);
    expect((await change({ read_only: false }, crypto.randomUUID())).status).toBe(404);
    expect((await grants())[0]).toMatchObject({ read_only: true, state: "active" });

    await admin("oauth/grants/" + key, "DELETE");
    expect((await change({ read_only: false })).status).toBe(404);
    expect((await grants())[0]).toMatchObject({ read_only: true, state: "revoked" });
  });

  it("takes a level for a connection, and an old CLI saving it again does not raise it", async () => {
    await enable();
    const c = await client();
    const session = await c.login({ name: "bot" });
    const [{ key }] = await grants();
    const change = (body: unknown) => admin("oauth/grants/" + key, "PATCH", body);
    const tools = async () => (await json(mcp(session.access_token, "tools/list"))).result.tools.map((t: any) => t.name);
    const all = ["unifi_tool_index", "unifi_read", "unifi_change", "unifi_disrupt", "unifi_location_timeline"];
    const ordinary = { key, name: "bot", level: "change", read_only: false };

    expect(await json(change({ level: "change" }))).toEqual(ordinary);
    expect(await tools()).toEqual(all.filter(name => name !== "unifi_disrupt"));
    expect(await sql("SELECT read_only FROM oauth_grants")).toEqual([{ read_only: 2 }]);
    expect(await json(change({ read_only: false }))).toEqual(ordinary);
    expect((await grants())[0]).toMatchObject({ level: "change", read_only: false });

    for (const body of [{ level: "change", read_only: false }, { level: "look", read_only: true }, { level: "all" }, { level: null }, { level: 2 }]) {
      expect((await change(body)).status, JSON.stringify(body)).toBe(400);
    }
    expect((await grants())[0].level).toBe("change");

    expect(await json(change({ level: "disrupt" }))).toMatchObject({ level: "disrupt", read_only: false });
    expect(await tools()).toEqual(all);
    expect(await json(change({ read_only: true }))).toMatchObject({ level: "look", read_only: true });
    expect(await json(change({ read_only: false }))).toMatchObject({ level: "disrupt" });
  });

  it("reads a stored level it does not know as one that only looks", async () => {
    await enable();
    const session = await (await client()).login({ level: "disrupt" });
    await sql("UPDATE oauth_grants SET read_only=3");
    expect((await grants())[0]).toMatchObject({ level: "look", read_only: true });
    const names = (await json(mcp(session.access_token, "tools/list"))).result.tools.map((t: any) => t.name);
    expect(names).toEqual(["unifi_tool_index", "unifi_read", "unifi_location_timeline"]);
  });

  it.each([
    [{}, "look", "Only look"],
    [{ read_only: true }, "look", "Only look"],
    [{ level: "look" }, "look", "Only look"],
    [{ level: "change" }, "change", "Look and make ordinary changes"],
    [{ level: "disrupt" }, "disrupt", "Everything your home device allows"],
    [{ read_only: false }, "disrupt", "Everything your home device allows"],
  ])("carries %j from the pairing to the approval page and the connection", async (asked, level, shown) => {
    await enable();
    const c = await client();
    const pairing = await json(admin("oauth/pairings", "POST", asked), 201);
    expect(pairing).toMatchObject({ level, read_only: level === "look" });
    const page = await c.begin();
    expect(await (await page.check(pairing.code)).text()).toContain("<strong>" + shown);
    await page.submit("approve");
    expect((await json(admin("oauth/pairings/" + pairing.pairing_id))).grant).toMatchObject({ level, read_only: level === "look" });
    expect((await grants())[0]).toMatchObject({ level, read_only: level === "look" });
  });

  it("does not ask for approval of a review from before levels", async () => {
    const details = { clientId: "c", clientName: "C", redirectHost: "example.com", redirectIsLoopback: false };
    const old = approvalPage("h", { details, readOnly: true, locations: null } as any);
    expect(old.status).toBe(503);
    expect(await old.text()).not.toMatch(/Approve|undefined/);
    const now = approvalPage("h", { details, level: "look", locations: null } as any);
    expect(now.status).toBe(200);
    expect(await now.text()).toMatch(/Only look[^]*Approve/);
  });

  it("refuses a pairing that names its access twice or in words it does not know", async () => {
    await enable();
    for (const body of [{ level: "change", read_only: false }, { level: "write" }, { level: true }, { read_only: "false" }]) {
      expect((await admin("oauth/pairings", "POST", body)).status, JSON.stringify(body)).toBe(400);
    }
    expect(await sql("SELECT count(*) n FROM oauth_pairings")).toEqual([{ n: 0 }]);
  });

  it("leaves a connection that is still being approved as its owner reviewed it", async () => {
    await enable();
    await (await client()).approve();
    const [{ key }] = await grants();
    expect((await admin("oauth/grants/" + key, "PATCH", { read_only: false })).status).toBe(404);
    expect((await grants())[0]).toMatchObject({ state: "pending", read_only: true });
  });

  it("keeps revocation authoritative even when KV still serves the grant and its tokens", async () => {
    await enable();
    const c = await client();
    const session = await c.login();
    const code = await c.approve();
    const rows = await grants();
    const kv = env.OAUTH_KV;
    const saved = await Promise.all((await kv.list()).keys.map(async ({ name }) => [name, (await kv.get(name))!] as const));
    for (const row of rows) expect((await admin("oauth/grants/" + row.key, "DELETE")).status).toBe(204);
    for (const [name, value] of saved) await kv.put(name, value);
    expect((await mcp(session.access_token)).status).toBe(401);
    expect((await c.refresh(session.refresh_token)).status).toBe(400);
    expect((await c.exchange(code)).status).toBe(400);
    expect((await grants()).map((g: any) => g.state)).toEqual(["revoked", "revoked"]);
    expect((await kv.list({ prefix: "grant:" })).keys.length).toBe(0);
  });

  it("reconciles client revocation and replay, expires pending codes and prunes after 90 days", async () => {
    await enable();
    const c = await client();
    const first = await c.login();
    expect((await c.token({ token: first.refresh_token, token_type_hint: "refresh_token" })).status).toBe(200);
    expect((await grants())[0].state).toBe("active");
    expect((await mcp(first.access_token)).status).toBe(401);
    const code = await c.approve();
    await json(c.exchange(code));
    expect((await c.exchange(code)).status).toBe(400);
    expect((await grants()).map((g: any) => g.state)).toEqual(["active", "active"]);
    await sql("UPDATE oauth_grants SET activated_at=activated_at-?, missing_since=missing_since-?",
      OAUTH_TRANSACTION_MS, OAUTH_TRANSACTION_MS);
    await c.approve();
    await sql("UPDATE oauth_grants SET created_at=created_at-601000 WHERE state='pending'");
    await runDurableObjectAlarm(stub());
    expect((await grants()).map((g: any) => g.state).sort()).toEqual(["ended", "ended", "expired"]);
    await sql("UPDATE oauth_grants SET terminal_at=terminal_at-7776000001");
    await runDurableObjectAlarm(stub());
    expect(await grants()).toEqual([]);
  });

  it("disable closes in-flight consent, exchange and existing grants across re-enable", async () => {
    expect((await enable()).generation).toBe(1);
    const c = await client();
    const active = await c.login();
    const pending = await c.approve();
    const page = await c.begin();
    const code = await pair();
    await page.check(code);
    for (let i = 0; i < 2; i++) await json(admin("oauth/disable", "POST"));
    expect((await page.submit("approve")).status).toBe(404);
    expect((await c.exchange(pending)).status).toBe(404);
    for (const path of [metadata, prm, "/authorize", "/register", "/token", "/oauth/mcp"]) {
      expect((await send(path)).status).toBe(404);
    }
    expect((await enable()).generation).toBe(2);
    expect((await page.submit("approve")).status).toBe(400);
    expect((await (await c.begin()).check(code)).status).toBe(400);
    expect((await c.exchange(pending)).status).toBe(400);
    expect((await c.refresh(active.refresh_token)).status).toBe(400);
    expect((await mcp(active.access_token)).status).toBe(401);
    expect((await grants()).map((g: any) => g.state)).toEqual(["revoked", "revoked"]);
  });

  it("paginates without exposing secrets and keeps grants independent of agent-token changes", async () => {
    await enable();
    const c = await client();
    const active = await c.login({ name: "first" });
    await c.approve({ name: "second" });
    const before = await grants();
    const page = await json(admin("oauth/grants?limit=1"));
    const rest = await json(admin("oauth/grants?limit=1&cursor=" + page.cursor));
    expect([...page.grants, ...rest.grants]).toEqual(before);
    expect(Object.keys(page.grants[0]).sort()).toEqual(
      ["key", "name", "client_id", "level", "read_only", "locations", "created_at", "last_used_at", "state", "terminal_at", "pairing_id"].sort(),
    );
    // Which connection came from which pairing, without the code.
    const third = await json(admin("oauth/pairings", "POST", { name: "first" }), 201);
    expect(before.map((g: any) => g.pairing_id)).not.toContain(third.pairing_id);
    const waiting = await c.begin();
    await waiting.check(third.code);
    await waiting.submit("approve");
    const status = () => json(admin("oauth/pairings/" + third.pairing_id));
    const added = (await grants()).filter((g: any) => g.pairing_id === third.pairing_id);
    expect(await status()).toEqual({ state: "used", grant: { key: added[0].key, state: "pending", level: "look", read_only: true, signed_in: false } });
    const signedIn = (await grants()).find((g: any) => g.state === "active");
    expect((await json(admin("oauth/pairings/" + signedIn.pairing_id))).grant).toMatchObject({ state: "active", signed_in: true });
    const open = await json(admin("oauth/pairings", "POST", {}), 201);
    expect(await json(admin("oauth/pairings/" + open.pairing_id))).toEqual({ state: "open", grant: null });
    expect((await admin("oauth/pairings/abc")).status).toBe(404);
    // Ending closes what nobody finished, and never a bot that has signed in.
    const end = (id: string) => json(admin(`oauth/pairings/${id}/end`, "POST", {}));
    expect(await end(open.pairing_id)).toEqual({ state: "void", grant: null });
    expect((await (await c.begin()).check(open.code)).status).toBe(400);
    expect((await end(signedIn.pairing_id)).grant).toMatchObject({ state: "active", signed_in: true });
    const fourth = await json(admin("oauth/pairings", "POST", {}), 201);
    const late = await c.begin();
    await late.check(fourth.code);
    const code = new URL((await late.submit("approve")).headers.get("Location")!).searchParams.get("code")!;
    const ended = await end(fourth.pairing_id);
    expect(ended).toMatchObject({ state: "used", grant: { state: "revoked", signed_in: false } });
    expect((await c.exchange(code)).status, "too late to finish").toBe(400);
    await admin("oauth/grants/" + ended.grant.key, "DELETE");
    expect(added.map((g: any) => [g.name, g.read_only])).toEqual([["first", true]]);
    expect(JSON.stringify(added)).not.toContain(third.code);
    await admin("oauth/grants/" + added[0].key, "DELETE");
    await json(admin("oauth/grants"));
    const kept = await grants();
    const old = await json(admin("agent-tokens", "POST", { name: "first" }), 201);
    await json(admin("agent-tokens", "POST", { name: "first", read_only: false }), 201);
    expect((await admin("agent-tokens", "POST", { name: "first", level: null, read_only: false })).status).toBe(400);
    expect((await mcp(old.token, "initialize", {}, {}, "/mcp")).status).toBe(401);
    expect((await admin("agent-tokens/first", "DELETE")).status).toBe(204);
    await json(admin("agent-tokens", "POST", { name: "first" }), 201);
    expect(await grants()).toEqual(kept);
    await json(mcp(active.access_token, "initialize"));
  });
});

// Real relay socket. Answer unexpected dispatches too so a regression fails on
// the recorded messages instead of hanging until a relay timeout.
async function attach(name: string, consoles = [name]) {
  const { token, location_id } = await json(admin("locations/token", "POST", { location_name: name }), 201);
  const res = await send("/ws", { headers: { Upgrade: "websocket", Authorization: "Bearer " + token } });
  const ws = res.webSocket!;
  ws.accept();
  const calls: string[] = [];
  const ready = new Promise<void>((resolve, reject) => {
    ws.addEventListener("message", event => {
      const msg = JSON.parse(String(event.data));
      if (msg.type === "registered") return resolve();
      if (msg.type === "error") return reject(new Error("Registration failed"));
      calls.push(msg.type);
      ws.send(JSON.stringify({
        type: "tool_result", call_id: msg.call_id,
        result: { success: true, requires_confirmation: true, preview: {}, contents: [] },
      }));
    });
  });
  const server = "unifi-network-mcp";
  ws.send(JSON.stringify({
    type: "register", token, protocol_version: 1, location_name: name,
    capabilities: ["console_targeting_v1", "resources_v1"],
    servers: [{
      server, consoles: consoles.map(console => ({
        console, identity: "mac:02:00:00:00:00:0" + (console === "home" ? "1" : "2"),
      })),
      resources: [
        { uri: "network://" + name, name, template: false },
        { uri: "network://" + name + "/{device}", name: name + " device", template: true },
      ],
    }],
    tools: ["read", "write", "unifi_get_incident_evidence", name + "_read"].map(tool => ({
      name: tool, description: tool, server_origin: server, annotations: { readOnlyHint: tool !== "write" },
      permission_action: tool === "write" ? "update" : "read", risk: tool === "write" ? "none" : null,
      input_schema: { type: "object", properties: { confirm: { type: "boolean" } } },
    })),
  }));
  await ready;
  return { calls, location_id, token, ws };
}

async function call(token: string, name: string, args: object) {
  const out = await json(mcp(token, "tools/call", { name, arguments: args }));
  return JSON.parse(out.result.content[0].text);
}

function setMode(registration: string) {
  return runInDurableObject(stub(), instance => {
    const relay = instance as unknown as { env: Env };
    relay.env = { ...relay.env, TOOL_REGISTRATION_MODE: registration };
  });
}

it("lists eager reads with both consoles when a grant sees one multi-console location", async () => {
  await enable();
  const home = await attach("home", ["home", "barn"]);
  const c = await client();
  const { access_token } = await c.login();
  try {
    await setMode("eager");
    const tools = (await json(mcp(access_token, "tools/list"))).result.tools;
    const names = tools.map((tool: { name: string }) => tool.name);
    expect(names).not.toContain("write");
    for (const name of ["read", "unifi_get_incident_evidence", "unifi_location_timeline"]) {
      const schema = tools[names.indexOf(name)].inputSchema;
      expect(schema.required).toContain("console");
      expect(schema.properties.console.anyOf[0].enum).toEqual(["barn", "home", "*"]);
    }
    expect(home.calls).toEqual([]);
  } finally {
    await setMode(env.TOOL_REGISTRATION_MODE);
    home.ws.close();
  }
});

it.each(["single", "restricted", "multi"])("enforces %s grant scope before relay dispatch", async mode => {
  await enable();
  const c = await client();
  const home = await attach("home");
  const away = mode === "single" ? undefined : await attach("away");
  const restricted = mode === "restricted";
  const { access_token: bearer } = await c.login(restricted ? { locations: ["home"], read_only: false } : {});
  const target = restricted ? "away" : "home";
  const args = { console: target, confirm: false };
  const write = { tool: "write", arguments: args };
  expect((await call(bearer, "write", args)).success).toBe(false);
  expect((await call(bearer, "write", { ...args, confirm: true })).success).toBe(false);
  for (const through of ["unifi_execute", "unifi_read", "unifi_change", "unifi_disrupt"]) {
    expect((await call(bearer, through, write)).success).toBe(false);
  }
  const batch = await call(bearer, "unifi_read", { calls: [write] });
  expect(batch.data.results[0].result.success).toBe(false);
  if (restricted) {
    expect((await call(bearer, "read", { __location: away!.location_id })).success).toBe(false);
    expect(JSON.stringify(await call(bearer, "unifi_tool_index", {}))).not.toContain("away");
  }
  const meta = ["unifi_tool_index", "unifi_read", "unifi_location_timeline", ...(restricted ? ["unifi_change", "unifi_disrupt"] : [])];
  try {
    for (const registration of ["lazy", "eager"]) {
      await setMode(registration);
      const tools = (await json(mcp(bearer, "tools/list"))).result.tools;
      // Several visible locations force lazy discovery, even in eager mode.
      const expected = registration === "lazy" || mode === "multi" ? meta :
        [...meta, "home_read", "read", "unifi_get_incident_evidence", ...(restricted ? ["write"] : [])];
      expect(tools.map((t: { name: string }) => t.name).sort()).toEqual([...expected].sort());
      if (restricted) expect(JSON.stringify(tools)).not.toContain("away");
    }
  } finally {
    await setMode(env.TOOL_REGISTRATION_MODE);
  }
  const resources = (await json(mcp(bearer, "resources/list"))).result.resources;
  const templates = (await json(mcp(bearer, "resources/templates/list"))).result.resourceTemplates;
  expect(resources.map((r: { uri: string }) => r.uri).sort()).toEqual(mode === "multi"
    ? ["network://consoles/away/away", "network://consoles/home/home"] : ["network://home"]);
  expect(templates.map((t: { uriTemplate: string }) => t.uriTemplate).sort()).toEqual(mode === "multi"
    ? ["network://consoles/{console}/away", "network://consoles/{console}/away/{device}",
       "network://consoles/{console}/home", "network://consoles/{console}/home/{device}"]
    : ["network://home/{device}"]);
  const uri = "network://consoles/" + (restricted ? "away/away" : "unknown/home");
  expect((await json(mcp(bearer, "resources/read", { uri }))).error.code).toBe(restricted ? -32002 : -32602);
  const window = { start: "2026-01-01T00:00:00Z", end: "2026-01-01T00:01:00Z", products: ["network"] };
  const timeline = await call(bearer, "unifi_location_timeline", {
    ...window, ...(mode === "multi" ? {} : { console: restricted ? "away" : "unknown" }),
  });
  expect(timeline).toMatchObject({ success: false, refused: mode === "multi" ? "target_required" : "unknown_console" });
  expect(home.calls).toEqual([]);
  expect(away?.calls ?? []).toEqual([]);
  await call(bearer, "read", { console: "home" });
  expect(home.calls).toEqual(["tool_call"]);
  if (mode === "multi") {
    const one = await c.login({ read_only: false });
    const two = await c.login({ read_only: false });
    const preview = await call(one.access_token, "write", args);
    expect(typeof preview.preview_token).toBe("string");
    const confirm = { ...args, confirm: true, preview_token: preview.preview_token };
    expect(await call(two.access_token, "write", confirm)).toMatchObject({ success: false, refused: "preview_required" });
    expect(home.calls.length).toBe(2);
    // A refusal spends the preview, even for a different principal.
    confirm.preview_token = (await call(one.access_token, "write", args)).preview_token;
    expect((await call(one.access_token, "write", confirm)).success).toBe(true);
    expect(home.calls.length).toBe(4);
  }
  // Positive control: incident evidence is a read, including for read-only grants.
  const before = home.calls.length;
  await call(bearer, "unifi_location_timeline", { ...window, console: "home" });
  expect(home.calls.length).toBe(before + 1);
  expect(away?.calls ?? []).toEqual([]);
  home.ws.close();
  away?.ws.close();
});

it.each(["approval", "exchange"])("disable during %s suppresses the in-flight response", async phase => {
  await enable();
  const c = await client();
  const page = await c.begin();
  await page.check(await pair());
  const submit = () => page.submit("approve");
  const code = phase === "exchange" ? new URL((await submit()).headers.get("Location")!).searchParams.get("code")! : "";
  let intercepted = false;
  const original = Object.getPrototypeOf(env.OAUTH_KV).put;
  // Pause the provider at the actual KV write, after the local transaction or
  // exchange admission. The admin request runs through the public Worker.
  const spy = vi.spyOn(Object.getPrototypeOf(env.OAUTH_KV), "put").mockImplementation(
    async function(this: KVNamespace, ...args: unknown[]) {
      if (!intercepted && String(args[0]).startsWith("grant:")) {
        intercepted = true;
        const rows = await sql("SELECT state FROM oauth_grants");
        expect(rows).toEqual([{ state: phase === "approval" ? "pending" : "active" }]);
        await json(admin("oauth/disable", "POST"));
      }
      return original.apply(this, args);
    },
  );
  let res: Response;
  try {
    res = await (phase === "approval" ? submit() : c.exchange(code));
  } finally {
    spy.mockRestore();
  }
  expect(intercepted).toBe(true);
  expect(res.status).toBe(404);
  expect(res.headers.has("Location")).toBe(false);
  await enable();
  expect(await grants()).toMatchObject([{ state: "revoked" }]);
  expect((await env.OAUTH_KV.list({ prefix: "grant:" })).keys.length).toBe(0);
});

it("cleans an orphan identified by a verified resource request", async () => {
  await enable();
  const session = await (await client()).login();
  await sql("DELETE FROM oauth_grants");
  expect((await mcp(session.access_token)).status).toBe(401);
  await runDurableObjectAlarm(stub());
  expect((await env.OAUTH_KV.list({ prefix: "grant:" })).keys.length).toBe(0);
});

it("does not expose a grant or consume a pairing on a failed validation", async () => {
  await enable();
  const c = await client();
  const code = await pair();
  const first = await c.begin();
  expect((await first.check(code)).status).toBe(200);
  expect(await grants()).toEqual([]);
  await sql("UPDATE oauth_pairings SET expires_at=0");
  expect((await first.submit("approve")).status).toBe(400);
  expect(await grants()).toEqual([]);
});

it("keeps a disabled deployment indistinguishable from an unknown route including preflight", async () => {
  for (const method of ["OPTIONS", "POST"]) {
    const init = { method, headers: { Origin: origin } };
    const other = await send("/unknown", init);
    const off = await send("/oauth/mcp", init);
    expect(off.status).toBe(other.status);
    expect(await off.text()).toBe(await other.text());
    expect([...off.headers]).toEqual([...other.headers]);
  }
  await enable();
  const challenge = await send("/oauth/mcp", { method: "POST" });
  expect(challenge.status).toBe(401);
  expect(challenge.headers.get("WWW-Authenticate")).toContain('resource_metadata="' + origin + prm + '"');
});

it("refuses ambiguous pairing options and reports counts without exposing credentials", async () => {
  await enable();
  for (const options of [{ location: "home" }, { locations: [] }, { locations: ["absent"] }, { read_only: 0 }]) {
    expect((await admin("oauth/pairings", "POST", options)).status).toBe(400);
  }
  const code = await pair();
  const status = await json(admin("oauth/status"));
  expect(status).toMatchObject({ generation: 1, enabled: true, counts: { pairings: 1, pending: 0, active: 0 } });
  expect(JSON.stringify(status).includes(code)).toBe(false);
  const rows = await sql("SELECT * FROM oauth_pairings");
  expect(JSON.stringify(rows).includes(code)).toBe(false);
  expect(rows[0].hash).toMatch(/^[0-9a-f]{64}$/);
  expect(Number(rows[0].expires_at) - Date.now()).toBeGreaterThan(590000);
});

// Hide only grant enumeration. The provider can still verify issued tokens.
function hideProviderGrants() {
  const proto = Object.getPrototypeOf(env.OAUTH_KV);
  const original = proto.list;
  return vi.spyOn(proto, "list").mockImplementation(async function(this: KVNamespace, ...args: unknown[]) {
    if ((args[0] as KVNamespaceListOptions).prefix?.startsWith("grant:")) return { keys: [], list_complete: true };
    return original.apply(this, args);
  });
}

describe("eventually consistent provider listings", () => {
  afterEach(() => vi.restoreAllMocks());

  it("upgrades existing grant tables repeatedly without losing active records", async () => {
    await enable();
    const session = await (await client()).login();
    await runInDurableObject(stub(), (_, state) => {
      const db = state.storage.sql;
      for (const [table, column] of [
        ["oauth_grants", "activated_at"], ["oauth_grants", "missing_since"], ["oauth_cleanup", "empty_since"],
      ]) {
        if (db.exec(`PRAGMA table_info(${table})`).toArray().some(row => row.name === column)) {
          db.exec(`ALTER TABLE ${table} DROP COLUMN ${column}`);
        }
      }
      const oauth = new OAuthState(state.storage, env);
      oauth.initialize();
      oauth.initialize();
      expect(db.exec("SELECT activated_at FROM oauth_grants").one().activated_at).toBeGreaterThan(0);
      expect(db.exec("SELECT missing_since FROM oauth_grants").one().missing_since).toBeNull();
      expect(db.exec("SELECT empty_since FROM oauth_cleanup").one().empty_since).toBeNull();
    });
    await json(mcp(session.access_token, "initialize"));
  });

  it("keeps a working grant usable after a miss and clears the marker when found", async () => {
    await enable();
    const session = await (await client()).login();
    const hidden = hideProviderGrants();
    expect((await grants())[0].state).toBe("active");
    await json(mcp(session.access_token, "initialize"));
    expect((await sql("SELECT missing_since FROM oauth_grants"))[0].missing_since).toBeGreaterThan(0);
    hidden.mockRestore();
    expect((await grants())[0].state).toBe("active");
    expect((await sql("SELECT missing_since FROM oauth_grants"))[0].missing_since).toBeNull();
    // A new miss, even much later in the grant lifetime, starts over.
    await sql("UPDATE oauth_grants SET activated_at=activated_at-?", OAUTH_TRANSACTION_MS);
    hideProviderGrants();
    expect((await grants())[0].state).toBe("active");
  });

  it("clears the missing marker when a refresh succeeds", async () => {
    await enable();
    const c = await client();
    const session = await c.login();
    const hidden = hideProviderGrants();
    expect((await grants())[0].state).toBe("active");
    expect((await sql("SELECT missing_since FROM oauth_grants"))[0].missing_since).toBeGreaterThan(0);
    hidden.mockRestore();
    expect((await c.refresh(session.refresh_token)).status).toBe(200);
    expect((await sql("SELECT missing_since FROM oauth_grants"))[0].missing_since).toBeNull();
  });

  it("ends a grant only after consecutive misses spanning the grace period", async () => {
    await enable();
    const session = await (await client()).login();
    hideProviderGrants();
    expect((await grants())[0].state).toBe("active");
    await sql("UPDATE oauth_grants SET activated_at=activated_at-?", OAUTH_TRANSACTION_MS);
    expect((await grants())[0].state).toBe("active");
    await sql("UPDATE oauth_grants SET missing_since=missing_since-?", OAUTH_TRANSACTION_MS);
    expect(await runDurableObjectAlarm(stub())).toBe(true);
    expect((await sql("SELECT state FROM oauth_grants"))[0].state).toBe("ended");
    expect((await mcp(session.access_token)).status).toBe(401);
  });

  it("also requires a full grace period since activation, independent of approval", async () => {
    await enable();
    await (await client()).login();
    hideProviderGrants();
    expect((await grants())[0].state).toBe("active");
    await sql("UPDATE oauth_grants SET created_at=created_at-?, missing_since=missing_since-?",
      OAUTH_TRANSACTION_MS, OAUTH_TRANSACTION_MS);
    expect((await grants())[0].state).toBe("active");
  });

  it.each(["terminal", "orphan"])("retains %s cleanup until absence persists across sweeps", async kind => {
    await enable();
    const c = await client();
    await c.approve();
    const [{ key }] = await grants();
    const hidden = hideProviderGrants();
    if (kind === "terminal") {
      // Age the pending code so expiry and the first empty observation occur together.
      await sql("UPDATE oauth_grants SET created_at=created_at-?", OAUTH_TRANSACTION_MS);
      await grants();
      await sql("UPDATE oauth_grants SET terminal_at=terminal_at-?", OAUTH_TRANSACTION_MS);
    } else {
      await sql("DELETE FROM oauth_grants");
    }
    await grants();
    expect(await sql("SELECT key FROM oauth_cleanup")).toEqual([{ key }]);
    // A late write must still be found and revoked. Seeing it resets the clock.
    hidden.mockRestore();
    await grants();
    expect((await env.OAUTH_KV.list({ prefix: "grant:" })).keys.length).toBe(0);
    expect(await sql("SELECT empty_since FROM oauth_cleanup")).toEqual([{ empty_since: null }]);
    await grants();
    expect(await sql("SELECT key FROM oauth_cleanup")).toEqual([{ key }]);
    await sql("UPDATE oauth_cleanup SET empty_since=empty_since-?", OAUTH_TRANSACTION_MS);
    await runDurableObjectAlarm(stub());
    expect(await sql("SELECT key FROM oauth_cleanup")).toEqual([]);
  });
});

it("cleans a known grant even if KV enumeration is temporarily stale", async () => {
  await enable();
  await (await client()).login();
  const [{ key }] = await grants();
  const spy = hideProviderGrants();
  try {
    expect((await admin("oauth/grants/" + key, "DELETE")).status).toBe(204);
  } finally {
    spy.mockRestore();
  }
  expect((await env.OAUTH_KV.list({ prefix: "grant:" })).keys.length).toBe(0);
});

it("expires and prunes locally even if the provider binding has been removed", async () => {
  await enable();
  await (await client()).approve();
  await sql("UPDATE oauth_grants SET created_at=created_at-601000");
  await runInDurableObject(stub(), async (_, state) => {
    const unbound = new OAuthState(state.storage, { ...env, OAUTH_KV: undefined });
    await unbound.alarm();
    expect(state.storage.sql.exec("SELECT state FROM oauth_grants").one().state).toBe("expired");
    state.storage.sql.exec("UPDATE oauth_grants SET terminal_at=terminal_at-7776000001");
    await unbound.alarm();
    expect(state.storage.sql.exec("SELECT key FROM oauth_cleanup").toArray()).toEqual([]);
  });
});

it("does not count a provider failure after refresh admission", async () => {
  await enable();
  const c = await client();
  const first = await c.login();
  const proto = Object.getPrototypeOf(env.OAUTH_KV);
  const original = proto.put;
  const spy = vi.spyOn(proto, "put").mockImplementation(async function(this: KVNamespace, ...args: unknown[]) {
    if (String(args[0]).startsWith("token:")) throw new Error("Simulated KV failure");
    return original.apply(this, args);
  });
  try {
    expect((await c.refresh(first.refresh_token)).status).toBe(503);
  } finally {
    spy.mockRestore();
  }
  expect(await sql("SELECT count(*) n FROM oauth_refresh")).toEqual([{ n: 0 }]);
  await json(c.refresh(first.refresh_token));
  expect(await sql("SELECT count(*) n FROM oauth_refresh")).toEqual([{ n: 1 }]);
});

it("shows the registered location on review, ignores submitted scope, and trusts only verified grant props", async () => {
  await enable();
  const c = await client();
  const home = await attach("home");
  const page = await c.begin();
  const code = await pair({ locations: ["home"] });
  const html = await (await page.check(code)).text();
  expect(html.includes("home")).toBe(true);
  const approval = await page.submit("approve", { read_only: "false", locations: "*" });
  const limited = await json(c.exchange(new URL(approval.headers.get("Location")!).searchParams.get("code")!));
  await c.login({ name: "writer", read_only: false });
  const writer = (await grants()).find((g: any) => g.name === "writer");
  const request = { name: "write", arguments: { confirm: true } };
  const out = await json(mcp(limited.access_token, "tools/call", request, { "X-OAuth-Grant": writer.key }));
  expect(JSON.parse(out.result.content[0].text).success).toBe(false);
  expect(home.calls).toEqual([]);
  home.ws.close();
});

it("preserves pending and active records across a static bearer rotation", async () => {
  await enable();
  const c = await client();
  const active = await c.login();
  await c.approve();
  const before = await grants();
  const replacement = generateToken();
  const rotate = (token: string) => runInDurableObject(stub(), instance => {
    const relay = instance as unknown as { env: Env };
    relay.env = { ...relay.env, AGENT_TOKEN: token };
  });
  try {
    await rotate(replacement);
    expect((await mcp(env.AGENT_TOKEN, "initialize", {}, {}, "/mcp")).status).toBe(401);
    await json(mcp(replacement, "initialize", {}, {}, "/mcp"));
    expect(await grants()).toEqual(before);
    await json(mcp(active.access_token, "initialize"));
  } finally {
    await rotate(env.AGENT_TOKEN);
  }
});

describe("relay token replacement", () => {
  const connect = async (token: string) => {
    const res = await send("/ws", { headers: { Upgrade: "websocket", Authorization: "Bearer " + token } });
    res.webSocket?.accept();
    return res;
  };
  const closed = (ws: WebSocket) => new Promise<number>(resolve => ws.addEventListener("close", event => resolve(event.code)));
  const listed = async () => (await json(admin("locations"))).locations as Array<Record<string, unknown>>;

  it("disconnects whoever holds the old token, even after it renamed the location", async () => {
    const old = await attach("rotate-home");
    const { token: current } = await json(admin("locations/token", "POST", { location_name: "rotate-home" }), 201);
    const takeover = await connect(current);
    const registered = new Promise<void>(resolve => takeover.webSocket!.addEventListener("message", () => resolve()));
    takeover.webSocket!.send(JSON.stringify({
      type: "register", token: current, protocol_version: 1, location_name: "renamed", capabilities: [], servers: [], tools: [],
    }));
    await registered;
    const gone = closed(takeover.webSocket!);

    const rotated = await json(admin("locations/token", "POST", { location_name: "rotate-home", location_id: old.location_id }), 201);

    expect(rotated.location_id).toBe(old.location_id);
    expect(await gone).toBe(4001);
    expect((await connect(current)).status).toBe(401);
    expect((await listed()).filter(row => row.location_id === old.location_id)).toMatchObject([{ connected: false }]);
    expect((await connect(rotated.token)).status).toBe(101);
  });

  it("closes the live connection when a token is replaced by name", async () => {
    const live = await attach("rotate-by-name");
    const gone = closed(live.ws);
    await json(admin("locations/token", "POST", { location_name: "rotate-by-name" }), 201);
    expect(await gone).toBe(4001);
  });

  it("refuses to rotate a location that does not exist", async () => {
    expect((await admin("locations/token", "POST", { location_id: crypto.randomUUID() })).status).toBe(404);
  });

  it("removes a location with its connection, catalog and token", async () => {
    const live = await attach("leaving");
    const gone = closed(live.ws);
    expect((await admin("locations/" + live.location_id, "DELETE")).status).toBe(204);
    expect(await gone).toBe(4001);
    expect((await connect(live.token)).status).toBe(401);
    expect((await listed()).some(row => row.location_id === live.location_id)).toBe(false);
    expect((await admin("locations/" + live.location_id, "DELETE")).status).toBe(404);
    expect((await send("/api/locations/" + live.location_id, { method: "DELETE" })).status).toBe(401);
  });

  it("keeps a location's name when a relay asks for one another location has", async () => {
    await attach("first-name");
    const { token, location_id } = await json(admin("locations/token", "POST", { location_name: "second-name" }), 201);
    const ws = (await connect(token)).webSocket!;
    const reply = new Promise<Record<string, unknown>>(resolve => ws.addEventListener("message", event => resolve(JSON.parse(String(event.data)))));
    ws.send(JSON.stringify({ type: "register", token, protocol_version: 1, location_name: "first-name", capabilities: [], servers: [], tools: [] }));
    expect(await reply).toMatchObject({ type: "registered", location_id, location_name: "second-name" });
  });
});
