import { publicOrigin } from "./config.mjs";

export function buildLocationTokenRequest(workerUrl, adminToken, locationName) {
  return {
    url: `${workerUrl.replace(/\/$/, "")}/api/locations/token`,
    method: "POST",
    headers: {
      Authorization: `Bearer ${adminToken}`,
      "Content-Type": "application/json",
    },
    body: { location_name: locationName },
  };
}

export function parseLocationTokenResponse(data) {
  return {
    relayToken: data.token || data.relay_token,
    locationId: data.location_id,
  };
}

export async function healthCheck(workerUrl) {
  const url = `${workerUrl.replace(/\/$/, "")}/health`;
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(10_000) });
    return { ok: res.ok, status: res.status };
  } catch (err) {
    return { ok: false, status: null, error: err.message };
  }
}

export async function createLocationToken(workerUrl, adminToken, locationName) {
  const req = buildLocationTokenRequest(workerUrl, adminToken, locationName);
  const res = await fetch(req.url, {
    method: req.method,
    headers: req.headers,
    body: JSON.stringify(req.body),
    signal: AbortSignal.timeout(15_000),
  });

  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`Admin API returned ${res.status}: ${text}`);
  }

  const data = await res.json();
  return parseLocationTokenResponse(data);
}

export async function oauthRequest(config, path, method = "GET", body) {
  const origin = config.oauth.public_origin;
  if (!config.admin_token) throw new Error("OAuth administration requires the deployment's admin token.");
  const res = await fetch(origin + "/api/oauth/" + path, {
    method, redirect: "error", signal: AbortSignal.timeout(15_000),
    headers: { Authorization: "Bearer " + config.admin_token, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const hint = res.status === 409 ? " Run 'unifi-mcp-worker oauth enable' first."
      : res.status === 401 ? " Check the admin token."
      : res.status === 404 ? " Check the deployment URL and Worker version."
      : res.status === 400 && path === "pairings" ? " Check the pairing name and locations." : "";
    throw Object.assign(new Error(`OAuth admin request failed (HTTP ${res.status}).${hint}`), { status: res.status });
  }
  if (res.status === 204) return;
  // Do not include a response body (which could contain a pairing code) in errors.
  return res.json().catch(() => { throw new Error("Invalid OAuth admin response."); });
}

export async function oauthStatus(config) {
  const status = await oauthRequest(config, "status");
  if (typeof status?.enabled !== "boolean") throw new Error("Invalid OAuth status response.");
  return status;
}

// Only an installation's saved origin can identify a pre-OAuth deployment
// by a missing status route. Config-free replacements require a positive answer.
export async function checkRemoteOAuth(config, flags, workerName) {
  let target = config;
  if (!target) {
    if (!flags["worker-url"] || !flags["admin-token"]) {
      throw new Error("Restore the config or supply --worker-url and --admin-token to check deployed OAuth before replacing the Worker.");
    }
    const origin = publicOrigin({ worker_url: flags["worker-url"] });
    const host = new URL(origin).hostname;
    if (host.endsWith(".workers.dev") && host.split(".")[0] !== workerName) {
      throw new Error("The OAuth status URL must identify the Worker being deployed.");
    }
    target = {
      custom_domain: host.endsWith(".workers.dev") ? null : host,
      oauth: { public_origin: origin, enabled: false },
      admin_token: flags["admin-token"],
    };
  }
  const status = await oauthStatus(target).catch(err => {
    if (config && err.status === 404) return { enabled: false };
    throw new Error("Cannot verify deployed OAuth state. Check the Worker URL and admin token or restore the deployment config.");
  });
  if (status.enabled && !(config?.oauth.kv_namespace_id && (config.oauth.enabled || config.oauth.enabling))) {
    throw new Error("Deployed OAuth is enabled. Restore the original config with its OAuth KV namespace before redeploying.");
  }
  return target;
}
