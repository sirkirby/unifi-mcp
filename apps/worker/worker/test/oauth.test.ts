import { expect, it, vi } from "vitest";
import { generateToken } from "../src/auth";
import type { Env } from "../src/types";
vi.mock("cloudflare:workers", () => ({ DurableObject: class {} }));
import worker from "../src/index";
import { RelayObject } from "../src/relay-object";

const origin = "https://worker.example";
function fixture(config: Partial<Env> = {}) {
  const relay = Object.create(RelayObject.prototype);
  const fetch = vi.fn((request: Request) => relay.fetch(request));
  const env = {
    RELAY: { idFromName: () => "singleton", get: () => ({ fetch }) },
    ADMIN_TOKEN: generateToken(), AGENT_TOKEN: generateToken(), ...config,
  } as unknown as Env;
  Object.assign(relay, {
    env, stateRebuilt: true, ctx: { storage: { sql: { exec: () => ({ toArray: () => [] }) } } },
  });
  const send = (path: string, headers = {}) => worker.fetch(new Request(origin + path, {
    method: "POST", headers: { Authorization: "Bearer " + env.ADMIN_TOKEN, ...headers },
  }), env);
  return { send, fetch };
}

it.each([{}, { OAUTH_PUBLIC_ORIGIN: origin }, { OAUTH_KV: {} as KVNamespace }])(
  "keeps unconfigured OAuth invisible and refuses enable with guidance", async (config) => {
    const { send, fetch } = fixture(config);
    for (const path of ["/authorize", "/token", "/register", "/oauth/mcp", "/.well-known/oauth-authorization-server"]) {
      expect((await send(path)).status).toBe(404);
    }
    expect(fetch).not.toHaveBeenCalled();
    const res = await send("/api/oauth/enable");
    expect(res.status).toBe(400);
    expect(await res.text()).toContain("OAUTH_PUBLIC_ORIGIN");
  },
);

it("never forwards external requests onto internal OAuth paths, even with admin auth or an upgrade", async () => {
  const { send, fetch } = fixture();
  const headers = { "X-OAuth-Grant": generateToken() };
  for (const path of ["/_oauth/mcp", "/_oauth/state", "/api/../_oauth/mcp", "/ws/../_oauth/mcp"]) {
    expect((await send(path, headers)).status).toBe(404);
  }
  expect(fetch).not.toHaveBeenCalled();
  expect((await send("/api/_oauth/mcp", headers)).status).toBe(404);
  expect((await send("/ws?path=/_oauth/mcp", { ...headers, Upgrade: "websocket" })).status).toBe(401);
  expect(fetch.mock.calls.map(([req]) => new URL(req.url).pathname)).toEqual(["/api/_oauth/mcp", "/ws"]);
});
