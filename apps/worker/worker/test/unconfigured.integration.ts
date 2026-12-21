/// <reference types="@cloudflare/vitest-pool-workers/types" />
import { SELF } from "cloudflare:test";
import { env as bindings } from "cloudflare:workers";
import { expect, it } from "vitest";
import type { Env } from "../src/types";

it("keeps the existing MCP, relay, admin and health routes with no OAuth bindings", async () => {
  const env = bindings as unknown as Env;
  expect(env.OAUTH_KV).toBeUndefined();
  expect(env.OAUTH_PUBLIC_ORIGIN).toBeUndefined();
  const send = (path: string, init: RequestInit = {}) => SELF.fetch("https://worker.example" + path, init);
  const auth = (token: string) => ({ Authorization: "Bearer " + token });
  expect((await send("/oauth/mcp")).status).toBe(404);
  expect(await (await send("/health")).json()).toEqual({ status: "ok" });
  expect((await send("/mcp")).status).toBe(405);
  const denied = await send("/mcp", { method: "POST" });
  expect(denied.status).toBe(401);
  expect(denied.headers.has("WWW-Authenticate")).toBe(false);
  const res = await send("/mcp", {
    method: "POST", headers: auth(env.AGENT_TOKEN),
    body: JSON.stringify({ jsonrpc: "2.0", method: "initialize", id: 1, params: { protocolVersion: "2025-03-26" } }),
  });
  expect(await res.json()).toMatchObject({ result: { protocolVersion: "2025-03-26" } });
  expect((await send("/api/locations", { headers: auth(env.AGENT_TOKEN) })).status).toBe(401);
  const minted = await send("/api/locations/token", {
    method: "POST", headers: auth(env.ADMIN_TOKEN), body: JSON.stringify({ location_name: "home" }),
  });
  expect(minted.status).toBe(201);
  const { token } = await minted.json<{ token: string }>();
  const connect = (value: string) => send("/ws", { headers: { Upgrade: "websocket", ...auth(value) } });
  expect((await connect(env.AGENT_TOKEN)).status).toBe(401);
  const accepted = await connect(token);
  expect(accepted.status).toBe(101);
  accepted.webSocket!.accept();
  accepted.webSocket!.close();
});
