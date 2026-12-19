import { expect, it, vi } from "vitest";
import { generateToken } from "../src/auth";
import type { Env } from "../src/types";
vi.mock("cloudflare:workers", () => ({ DurableObject: class {} }));
// The enablement check precedes provider construction. Node cannot load its Workers-only imports.
vi.mock("@cloudflare/workers-oauth-provider", () => ({}));
import worker from "../src/index";
import { RelayObject } from "../src/relay-object";

const origin = "https://worker.example";
const paths = ["/authorize", "/token", "/register", "/oauth/mcp",
  "/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource/oauth/mcp"];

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
  }), env, {} as ExecutionContext);
  return { send, fetch };
}

it.each([{}, { OAUTH_PUBLIC_ORIGIN: origin }, { OAUTH_KV: {} as KVNamespace }])(
  "keeps unconfigured OAuth invisible and refuses enable with guidance", async (config) => {
    const { send, fetch } = fixture(config);
    for (const path of paths) {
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

it("dispatches configured OAuth paths to the enablement check", async () => {
  const { send, fetch } = fixture({ OAUTH_KV: {} as KVNamespace, OAUTH_PUBLIC_ORIGIN: origin });
  fetch.mockImplementation(async () => new Response("Not Found", { status: 404 }));
  for (const path of paths) await send(path);
  expect(fetch).toHaveBeenCalledTimes(paths.length);
  for (const [url] of fetch.mock.calls) expect(String(url)).toBe("https://relay-do/_oauth/state");
});
