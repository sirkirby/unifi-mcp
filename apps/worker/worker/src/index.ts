// src/index.ts
import type { Env } from "./types";
import { MCP_PROTOCOL_VERSION_HEADER, OAUTH_RESOURCE, OAUTH_METADATA } from "./types";
import { hashToken, oauthOrigin, extractBearerToken, validateBearerToken } from "./auth";
import { corsHeaders, checkTransport } from "./cors";
import { isForHomePage, openHomePage } from "./home-page";

// Re-export the Durable Object class (required by wrangler)
export { RelayObject } from "./relay-object";
export { HomePage } from "./home-page";

function jsonResponse(data: unknown, request: Request, env: Env, status = 200): Response {
  return Response.json(data, { status, headers: corsHeaders(request, env) });
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);

    const oauth = [OAUTH_METADATA, "/.well-known/oauth-authorization-server", "/authorize", "/token",
      "/register", OAUTH_RESOURCE].includes(url.pathname) && oauthOrigin(env) === url.origin;

    if (oauth) {
      const { dispatchOAuth } = await import("./oauth");
      return dispatchOAuth(request, env, ctx);
    }

    // Even without bindings, never opt the browser sign-in path into API CORS.
    if (url.pathname === "/authorize") {
      return request.method === "OPTIONS" ? new Response(null, { status: 204 }) : new Response("Not Found", { status: 404 });
    }

    // A home container trading its one-time code for a token. Never a browser:
    // no CORS headers, and any request that names an origin is refused.
    if (url.pathname === "/enroll") {
      return enroll(request, env);
    }

    // A home's control page: its own origin only, so never with CORS headers.
    if (isForHomePage(request, url)) return openHomePage(request, env, url);

    // CORS preflight
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders(request, env) });
    }

    // Health check (no auth)
    if (url.pathname === "/health") {
      return jsonResponse({ status: "ok" }, request, env);
    }

    // MCP endpoint (cloud agents). The DO validates the bearer: the static
    // AGENT_TOKEN, or a scoped agent token it stores as a SHA-256 hash.
    if (url.pathname === "/mcp") {
      const refusal = checkTransport(request, env, ["POST"]);
      if (refusal) return refusal;

      const token = extractBearerToken(request);
      if (!token) {
        return new Response("Unauthorized", { status: 401 });
      }

      const doResponse = await forwardMcp(request, env, { token });

      if (doResponse.status === 401) {
        return new Response("Unauthorized", { status: 401 });
      }

      if (doResponse.status === 202) {
        return new Response(null, { status: 202, headers: corsHeaders(request, env) });
      }

      const result = await doResponse.json();
      return jsonResponse(result, request, env, doResponse.status);
    }

    // WebSocket upgrade (relay clients — token validated inside DO)
    if (url.pathname === "/ws" && request.headers.get("Upgrade") === "websocket") {
      const doId = env.RELAY.idFromName("singleton");
      const doStub = env.RELAY.get(doId);
      return doStub.fetch(request);
    }

    // Admin API (authenticated with ADMIN_TOKEN)
    if (url.pathname.startsWith("/api/")) {
      if (!validateBearerToken(request, env.ADMIN_TOKEN)) {
        return new Response("Unauthorized", { status: 401 });
      }
      const doId = env.RELAY.idFromName("singleton");
      const doStub = env.RELAY.get(doId);
      const doResponse = await doStub.fetch(request);
      // Add CORS headers to DO response
      const responseBody = await doResponse.text();
      // A 204 (agent token revoked) must not carry a body, even an empty one.
      return new Response(doResponse.status === 204 ? null : responseBody, {
        status: doResponse.status,
        headers: { ...Object.fromEntries(doResponse.headers), ...corsHeaders(request, env) },
      });
    }

    return new Response("Not Found", { status: 404, headers: corsHeaders(request, env) });
  },
};

const MAX_ENROLL_BYTES = 1024;

async function enroll(request: Request, env: Env): Promise<Response> {
  if (request.headers.has("Origin")) return new Response("Forbidden", { status: 403 });
  if (request.method !== "POST") return new Response("Method Not Allowed", { status: 405, headers: { Allow: "POST" } });
  // A code is short: read no more than that, and count the attempt whatever the body holds.
  let body = "";
  let size = 0;
  const decoder = new TextDecoder();
  for await (const chunk of request.body ?? []) {
    size += chunk.byteLength;
    if (size > MAX_ENROLL_BYTES) {
      body = "";
      break;
    }
    body += decoder.decode(chunk, { stream: true });
  }
  return env.RELAY.get(env.RELAY.idFromName("singleton")).fetch(new Request("https://relay-do/enroll", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Client-Address": await hashToken(request.headers.get("CF-Connecting-IP") ?? "unknown"),
    },
    body,
  }));
}

/** Construct a fresh internal request. Never pass through client grant headers. */
export async function forwardMcp(request: Request, env: Env, auth: { token: string } | { key: string }) {
  const headers = new Headers({ "Content-Type": "application/json" });
  if ("token" in auth) headers.set("Authorization", "Bearer " + auth.token);
  else headers.set("X-OAuth-Grant", auth.key);
  const version = request.headers.get(MCP_PROTOCOL_VERSION_HEADER);
  if (version !== null) headers.set(MCP_PROTOCOL_VERSION_HEADER, version);
  const path = "token" in auth ? "/mcp" : "/_oauth/mcp";
  return env.RELAY.get(env.RELAY.idFromName("singleton")).fetch(
    new Request("https://relay-do" + path, { method: "POST", headers, body: await request.text() }),
  );
}
