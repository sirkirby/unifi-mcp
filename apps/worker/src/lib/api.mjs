import { publicOrigin } from "./config.mjs";

// With an id the Worker replaces that location's token whatever the location is
// called now. A Worker from before ids were accepted goes by the name.
export function buildLocationTokenRequest(workerUrl, adminToken, locationName, locationId) {
  return {
    url: `${workerUrl.replace(/\/$/, "")}/api/locations/token`,
    method: "POST",
    headers: {
      Authorization: `Bearer ${adminToken}`,
      "Content-Type": "application/json",
    },
    body: { location_name: locationName, ...(locationId ? { location_id: locationId } : {}) },
  };
}

export function parseLocationTokenResponse(data) {
  return {
    relayToken: data.token || data.relay_token,
    locationId: data.location_id,
    locationName: data.location_name,
  };
}

export async function deleteLocation(workerUrl, adminToken, locationId) {
  const res = await fetch(`${workerUrl.replace(/\/$/, "")}/api/locations/${encodeURIComponent(locationId)}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${adminToken}` },
    signal: AbortSignal.timeout(15_000),
  });
  if (res.status === 204) return true;
  // A Worker that has the route says which 404 this is.
  if (res.status === 404 && (await res.text().catch(() => "")).includes("Location not found")) return false;
  if (res.status === 404) throw new Error("This Worker cannot remove locations yet. Run 'unifi-mcp-worker upgrade' first.");
  throw new Error(`Admin API returned ${res.status}`);
}

async function adminRequest(config, path, body) {
  const res = await fetch(`${publicOrigin(config)}/api/${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: { Authorization: `Bearer ${config.admin_token}`, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    redirect: "error",
    signal: AbortSignal.timeout(15_000),
  });
  if (res.status === 401) {
    throw Object.assign(new Error("The relay did not accept the saved admin token."), { status: 401 });
  }
  return res;
}

// Never put an answer in an error: it can hold a code.
const failed = (res) => Object.assign(new Error(`The relay answered HTTP ${res.status}.`), { status: res.status });

/** Every location with whether its home is connected. */
export async function listLocations(config) {
  const res = await adminRequest(config, "locations");
  if (!res.ok) throw failed(res);
  return (await res.json()).locations;
}

/**
 * Ask for a one-time home code. `status` is `created` (with `id`, `code` and `expires_at`), `exists` when
 * the name is taken and `replace` was not asked for, `unsupported` on an older Worker, or `invalid`.
 */
export async function createHomeCode(config, locationName, replace = false) {
  const res = await adminRequest(config, "home-codes", { location_name: locationName, replace });
  if (res.status === 404) return { status: "unsupported" };
  if (res.status === 409) return { status: "exists" };
  if (res.status === 400) return { status: "invalid" };
  if (res.status !== 201) throw failed(res);
  const { id, code, expires_at } = await res.json();
  return { status: "created", id, code, expires_at };
}

/**
 * What became of a home code: `open`, `used` (with the home's `location_id`), `void` or `expired`; `unknown`
 * once the relay has let it go, and `unsupported` from a relay that cannot follow codes yet.
 */
export async function homeCodeStatus(config, id) {
  const res = await adminRequest(config, `home-codes/${encodeURIComponent(id)}`);
  if (res.status === 404) {
    const known = (await res.text()).includes("Home code not found");
    return { state: known ? "unknown" : "unsupported", location_id: null };
  }
  if (!res.ok) throw failed(res);
  return res.json();
}

/** Let bots reach the home that used this code. False when that home was changed since. */
export async function confirmHomeCode(config, id) {
  const res = await adminRequest(config, `home-codes/${encodeURIComponent(id)}/confirm`, {});
  if (res.status === 409 || res.status === 404) return false;
  if (!res.ok) throw failed(res);
  return true;
}

/** Void an unused code, or cut off the home that used it. False when that home was confirmed or changed since. */
export async function rejectHomeCode(config, id) {
  const res = await adminRequest(config, `home-codes/${encodeURIComponent(id)}/reject`, {});
  if (res.status === 409) return false;
  if (!res.ok && res.status !== 404) throw failed(res);
  return true;
}

/** Whether trying again can help: no answer at all, or a relay that is busy or restarting. */
export function isTransient(err) {
  if (err.status !== undefined) return err.status === 429 || err.status >= 500;
  return err.name === "TimeoutError" || (err instanceof TypeError && err.message === "fetch failed");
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

export async function createLocationToken(workerUrl, adminToken, locationName, locationId) {
  const req = buildLocationTokenRequest(workerUrl, adminToken, locationName, locationId);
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
