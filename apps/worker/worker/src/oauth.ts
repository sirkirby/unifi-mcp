import {
  AuthorizationError, CimdFetchError, OAuthError, OAuthProvider, getOAuthApi, insufficientScope,
  type OAuthHelpers, type OAuthProviderOptions, type OAuthResourceContext,
} from "@cloudflare/workers-oauth-provider";
import { LEVEL_MEANING } from "./access";
import { hashToken, pairingHash } from "./auth";
import { checkTransport, corsHeaders } from "./cors";
import { forwardMcp } from "./index";
import { OAUTH_IDLE_SECONDS, OAUTH_METADATA, OAUTH_RESOURCE, type Env, type OAuthAction, type OAuthReview } from "./types";

function state(env: Env, command: OAuthAction) {
  return env.RELAY.get(env.RELAY.idFromName("singleton")).fetch("https://relay-do/_oauth/state", {
    method: "POST", body: JSON.stringify(command),
  });
}

async function rate(request: Request, env: Env, action: "authorize" | "check" | "register") {
  const ip = await hashToken(request.headers.get("CF-Connecting-IP") ?? "unknown");
  return state(env, { op: "rate", ip, action });
}

function options(env: Env, generation: number, admitted?: (key: string) => void): OAuthProviderOptions<Env> {
  const origin = env.OAUTH_PUBLIC_ORIGIN!;
  const resource = origin + OAUTH_RESOURCE;
  return {
    apiRoute: OAUTH_RESOURCE,
    authorizeEndpoint: origin + "/authorize",
    tokenEndpoint: origin + "/token",
    clientRegistrationEndpoint: origin + "/register",
    clientIdMetadataDocumentEnabled: true,
    resourceMetadata: { resource, authorization_servers: [origin] },
    scopesSupported: ["mcp"],
    requiredScopes: ["mcp"],
    accessTokenTTL: 3600,
    // A bot stays connected while it is used, and is cut off after this long without. Its owner can end it any time.
    refreshTokenTTL: OAUTH_IDLE_SECONDS,
    refreshTokenIdleTTL: OAUTH_IDLE_SECONDS,
    // Do not send provider diagnostics, URLs or form fields to logs.
    onError: () => undefined,
    defaultHandler: {
      fetch(request, bindings) {
        return authorize(request, env, (bindings as Env & { OAUTH_PROVIDER: OAuthHelpers }).OAUTH_PROVIDER, generation);
      },
    },
    apiHandler: {
      async fetch(request, _bindings, context) {
        const { props, auth } = context as OAuthResourceContext<{ key: string }>;
        if (!auth.scope.includes("mcp")) return insufficientScope(auth, ["mcp"]);
        if (auth.audience === resource && props?.key && props.key === auth.userId) {
          const response = await forwardMcp(request, env, { key: props.key });
          if (response.status !== 401) return response;
        }
        return new Response("Unauthorized", {
          status: 401, headers: { "WWW-Authenticate": `Bearer resource_metadata="${origin + OAUTH_METADATA}"` },
        });
      },
    },
    async tokenExchangeCallback({ userId, grantId, clientId, grantType, props }) {
      if (props?.key !== userId) throw new OAuthError("invalid_grant", { description: "Grant unavailable" });
      const refresh = grantType === "refresh_token";
      const decision = await state(env, { op: "exchange", key: userId, providerId: grantId, clientId, refresh });
      if (decision.status === 400) throw new OAuthError("invalid_grant", { description: "Grant unavailable" });
      if (!decision.ok) throw new OAuthError("temporarily_unavailable", { description: "Retry later", statusCode: 503 });
      admitted?.(userId);
    },
  };
}

export function providerHelpers(env: Env) {
  return getOAuthApi(options(env, 0), env);
}

export async function dispatchOAuth(request: Request, env: Env, ctx: ExecutionContext) {
  const consent = new URL(request.url).pathname === "/authorize";
  let response: Response;
  try {
    const enabled = await state(env, { op: "enabled" });
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: consent ? {} : corsHeaders(request, env, enabled.ok) });
    }
    if (enabled.status === 404) return new Response("Not Found", { status: 404, headers: consent ? {} : corsHeaders(request, env) });
    if (!enabled.ok) throw new Error("OAuth state unavailable");
    const { generation } = await enabled.json<{ generation: number }>();
    response = await dispatch(request, env, ctx, generation);
  } catch {
    response = new Response("OAuth temporarily unavailable", { status: 503 });
  }
  // Replace every provider CORS header, including headers on errors and redirects.
  const headers = new Headers(response.headers);
  for (const name of [...headers.keys()]) {
    if (name.toLowerCase().startsWith("access-control-")) headers.delete(name);
  }
  if (!consent) {
    for (const [name, value] of Object.entries(corsHeaders(request, env, true))) headers.set(name, value);
  }
  headers.set("Cache-Control", "no-store");
  // no-referrer also serializes a form POST's Origin as "null". Send
  // only the origin on the two form pages, never the authorization URL.
  headers.set("Referrer-Policy", consent && response.status === 200 ? "strict-origin" : "no-referrer");
  if (consent && response.status >= 400) {
    const message = response.status === 429 ? "Too many attempts. Try again later."
      : response.status >= 500 ? "Authorization is temporarily unavailable. Try again later."
      : "Invalid or expired authorization. Start again.";
    return consentHtml("<p>" + message + "</p>", headers, response.status);
  }
  return new Response(response.body, { status: response.status, headers });
}

async function dispatch(request: Request, env: Env, ctx: ExecutionContext, generation: number) {
  const path = new URL(request.url).pathname;
  if (path === "/authorize") {
    // A browser navigates here from a third party, then posts back to this origin.
    if (request.method === "POST") {
      if (request.headers.get("Origin") !== env.OAUTH_PUBLIC_ORIGIN) return new Response(null, { status: 403 });
    } else if (request.method !== "GET") {
      return new Response(null, { status: 405, headers: { Allow: "GET, POST, OPTIONS" } });
    }
  } else {
    const refused = checkTransport(request, env, path.startsWith("/.well-known/") ? ["GET", "HEAD"] : ["POST"]);
    if (refused) return refused;
  }
  if (path === "/register" || path === "/authorize") {
    const limit = await rate(request, env, path === "/register" ? "register" : "authorize");
    if (!limit.ok) return limit;
  }

  let hash: string | undefined;
  if (path === "/token" && request.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase() ===
      "application/x-www-form-urlencoded") {
    const form = await request.clone().formData().catch(() => null);
    const token = form?.get("refresh_token");
    if (form?.get("grant_type") === "refresh_token" && typeof token === "string") {
      hash = await hashToken(token);
      const check = await state(env, { op: "retry", hash });
      if (!check.ok) return check;
    }
  }

  // Keep the verified grant key request-local. Neither a form field nor a
  // token prefix is authoritative, and an admitted exchange can still fail.
  let acceptedKey: string | undefined;
  const provider = new OAuthProvider(options(env, generation, key => { acceptedKey = key; }));
  const response = await provider.fetch(request, { ...env }, ctx);
  if (response.status === 200 && acceptedKey) {
    const { refresh_token } = await response.clone().json<{ refresh_token: string }>();
    if (!refresh_token) throw new Error("Missing refresh token");
    const recorded = await state(env, {
      op: "accepted", key: acceptedKey, issued: await hashToken(refresh_token), parent: hash ?? null,
    });
    if (!recorded.ok) return recorded;
  } else if (hash && response.status === 400) {
    const failure = await response.clone().json<{ error: string }>();
    if (failure.error === "invalid_grant") await state(env, { op: "rejected", hash });
  }
  return response;
}

const escape = (value: string) => value.replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const invalid = () => new Response("Invalid or expired authorization. Start again.", { status: 400 });

function consentHtml(body: string, headers: Headers, status = 200) {
  headers.set("Content-Type", "text/html; charset=utf-8");
  headers.set("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; base-uri 'none'");
  headers.set("X-Frame-Options", "DENY");
  return new Response(`<!doctype html><meta charset="utf-8"><title>Authorize UniFi MCP</title>
    <h1>Authorize UniFi MCP</h1>${body}`, { status, headers });
}

/** The page that asks for approval. During an upgrade the state can still come from the version before levels: never ask for an unnamed one. */
export function approvalPage(handle: string, review: OAuthReview) {
  if (!(review.level in LEVEL_MEANING)) return new Response("The relay is updating. Start again in a minute.", { status: 503 });
  return page(handle, new Headers(), review);
}

function page(handle: string, headers: Headers, review?: OAuthReview) {
  let body = `<label>One-time pairing code <input name="code" autocomplete="off" required></label>
    <button name="decision" value="check">Review access</button>`;
  if (review) {
    const { clientName, clientDomain, clientId, redirectHost, redirectIsLoopback } = review.details;
    body = `<h2>${escape(clientName)}</h2>
      <p>${clientDomain ? `Published by <strong>${escape(clientDomain)}</strong>` : "Client name is self-asserted"}.</p>
      <p>Client ID <code>${escape(clientId)}</code></p>
      <p>Redirect to <strong>${escape(redirectHost)}</strong></p>
      ${redirectIsLoopback ? "<p>Access goes to a local app. Continue only if you started sign-in there.</p>" : ""}
      <p>MCP access (mcp) · <strong>${LEVEL_MEANING[review.level]}</strong></p>
      <p>Locations · ${review.locations ? review.locations.map(escape).join(", ") : "All locations"}</p>
      <button name="decision" value="approve">Approve</button>
      <button name="decision" value="deny">Deny</button>`;
  }
  return consentHtml(`<form action="/authorize" method="post">
    <input type="hidden" name="handle" value="${escape(handle)}">${body}</form>`, headers);
}

async function authorize(request: Request, env: Env, api: OAuthHelpers, generation: number): Promise<Response> {
  try {
    if (request.method === "GET") {
      const auth = await api.parseAuthRequest(request);
      // The provider permits confidential clients to omit PKCE.
      if (auth.codeChallengeMethod !== "S256" || !/^[A-Za-z0-9_-]{43}$/.test(auth.codeChallenge ?? "")) return invalid();
      const { clientName, clientId, clientDomain, redirectHost, redirectIsLoopback } = await api.describeConsent(auth);
      const { handle, headers } = await api.beginConsent(auth);
      // Bind step one to the exact transaction cookie without consuming the
      // provider handle. Only hashes and facts needed for display reach SQLite.
      const cookie = headers.get("Set-Cookie")!.split(";")[0];
      const started = await state(env, {
        op: "begin", generation, handle: await hashToken(handle), browser: await hashToken(cookie),
        details: { clientName, clientId, clientDomain, redirectHost, redirectIsLoopback },
      });
      return started.ok ? page(handle, headers) : started;
    }

    const form = await request.formData().catch(() => null);
    const handle = form?.get("handle");
    const decision = form?.get("decision");
    if (typeof handle !== "string" || !handle) return invalid();
    // The client is fixed by the validated request. The form carries only
    // the transaction handle, the decision and (during review) the code.
    if (form?.has("client_id") || new URL(request.url).searchParams.has("client_id")) return invalid();
    const digest = await hashToken(handle);
    if (decision === "check") {
      const limit = await rate(request, env, "check");
      if (!limit.ok) return limit;
      const code = form?.get("code");
      if (typeof code !== "string" || code.length > 64) return invalid();
      // Match transactionCookieName in workers-oauth-provider 1.5.0.
      const prefix = "__Host-oauth-consent-" + digest.slice(0, 16) + "=";
      const cookies = (request.headers.get("Cookie") ?? "").split(";").map(c => c.trim()).filter(c => c.startsWith(prefix));
      if (cookies.length !== 1) return invalid();
      const browser = await hashToken(cookies[0]);
      const checked = await state(env, { op: "check", handle: digest, browser, hash: await pairingHash(code) });
      if (!checked.ok) return checked;
      return approvalPage(handle, await checked.json<OAuthReview>());
    }
    if (decision === "deny") {
      const denied = await api.denyConsent(request, handle);
      await state(env, { op: "deny", handle: digest });
      return new Response(null, { status: 302, headers: denied.headers });
    }
    if (decision !== "approve") return invalid();
    const approved = await api.approveConsent(request, handle, { scope: ["mcp"] });
    const result = await state(env, { op: "approve", handle: digest, clientId: approved.request.clientId });
    if (!result.ok) return result;
    const { key } = await result.json<{ key: string }>();
    const { redirectTo } = await api.completeAuthorization({
      request: approved.request, scope: approved.request.scope, userId: key, props: { key }, metadata: {},
    });
    // Disable or revoke may have won while the provider was writing KV.
    const issued = await state(env, { op: "codeIssued", key });
    if (!issued.ok) return issued;
    approved.headers.set("Location", redirectTo);
    return new Response(null, { status: 302, headers: approved.headers });
  } catch (err) {
    if (err instanceof AuthorizationError && err.redirectTo) return Response.redirect(err.redirectTo, 302);
    if (err instanceof AuthorizationError || err instanceof CimdFetchError) return invalid();
    throw err;
  }
}
