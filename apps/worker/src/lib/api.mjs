import { isLevel, levelOf } from "./access.mjs";
import { publicOrigin } from "./config.mjs";
import { clean } from "./display.mjs";
import { VERSION, isLater } from "./version.mjs";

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
  if (res.status === 404) {
    // A Worker that has the route says which 404 this is, and one without it says only "Not found".
    const body = (await res.text().catch(() => "")).trim();
    if (body.includes("Location not found")) return false;
    if (body === "Not found") throw new Error("This Worker cannot remove locations yet. Run 'unifi-mcp-worker upgrade' first.");
    throw notThereYet();
  }
  throw Object.assign(new Error(`Admin API returned ${res.status}`), { status: res.status });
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
  return fromRelay(res);
}

const notThereYet = () =>
  Object.assign(new Error("The relay is not reachable yet. Wait a minute, then run the same command again."), { status: 503 });

/** *res*, if the relay itself gave it. Cloudflare does not know one everywhere the moment it is deployed, and says 404 for it. */
async function fromRelay(res) {
  if (res.status === 404 && (await res.clone().text()).startsWith("error code:")) throw notThereYet();
  return res;
}

// Never put an answer in an error: it can hold a code.
const failed = (res) => Object.assign(new Error(`The relay answered HTTP ${res.status}.`), { status: res.status });

/** What this version needs the relay's admin API to be. Raise it together with ADMIN_API in the Worker. */
export const NEEDS_ADMIN_API = 2;

async function locationList(config) {
  const res = await adminRequest(config, "locations");
  if (!res.ok) throw failed(res);
  return res.json();
}

/** Every location with whether its home is connected. */
export const listLocations = async (config) => (await locationList(config)).locations;

/** Whether the deployed relay's admin API is at least this version. One from before it could say so is not. */
const hasAdminApi = async (config, version) => (await locationList(config)).admin_api >= version;

/** Whether the deployed relay can do everything this version asks of it. */
export const isCurrent = (config) => hasAdminApi(config, NEEDS_ADMIN_API);

/**
 * Ask for a one-time home code. `status` is `created` (with `id`, `code` and `expires_at`), `exists` when
 * the name is taken and `replace` was not asked for, or `invalid`.
 */
export async function createHomeCode(config, locationName, replace = false) {
  const res = await adminRequest(config, "home-codes", { location_name: locationName, replace });
  if (res.status === 409) return { status: "exists" };
  if (res.status === 400) return { status: "invalid" };
  if (res.status !== 201) throw failed(res);
  const { id, code, expires_at } = await res.json();
  return { status: "created", id, code, expires_at };
}

/**
 * What became of a home code: `open`, `used` (with the home's `location_id`), `void` or `expired`; `unknown`
 * once the relay has let it go.
 */
export async function homeCodeStatus(config, id) {
  const res = await adminRequest(config, `home-codes/${encodeURIComponent(id)}`);
  if (res.status === 404) {
    if (!(await res.text()).includes("Home code not found")) throw notThereYet();
    return { state: "unknown", location_id: null };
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

/**
 * Try again while the relay is restarting or this computer's connection is away.
 * Only for requests that are safe to repeat. Confirming and rejecting a home code
 * are not: asked twice, the relay reports the second as changed by someone else.
 */
export async function patiently(request, tries = 6) {
  for (let left = tries; ; left--) {
    try {
      return await request();
    } catch (err) {
      if (!isTransient(err) || left <= 1) throw err;
      await new Promise((resolve) => setTimeout(resolve, 2_000));
    }
  }
}

/**
 * Wait until the relay answers with what was just deployed. Cloudflare can keep
 * an object on its old settings for up to five minutes, or until it rests, so the
 * later looks are far enough apart to let it.
 */
export async function untilDeployed(isNew) {
  for (const seconds of [0, 2, 4, 8, ...Array(18).fill(20)]) {
    await new Promise((resolve) => setTimeout(resolve, seconds * 1_000));
    const ready = await isNew().catch((err) => {
      if (isTransient(err)) return false;
      throw err;
    });
    if (ready) return;
    if (seconds === 8) console.log("Cloudflare is still switching to the new version. This can take up to five minutes...");
  }
  throw new Error("The relay is not answering with the new version yet. Wait a few minutes, then run the same command again.");
}

/** Nothing while the relay or this computer's connection is away for a moment. Anything lasting is an error. */
export async function unlessBusy(request) {
  try {
    return await request();
  } catch (err) {
    if (isTransient(err)) return null;
    throw err;
  }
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
  const res = await fromRelay(await fetch(origin + "/api/oauth/" + path, {
    method, redirect: "error", signal: AbortSignal.timeout(15_000),
    headers: { Authorization: "Bearer " + config.admin_token, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  }));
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

/** Every bot connection the relay remembers, ended ones too. */
export async function* listGrants(config) {
  let cursor;
  do {
    const page = await oauthRequest(config, cursor ? "grants?cursor=" + encodeURIComponent(cursor) : "grants");
    yield* page.grants;
    if (page.cursor && page.cursor <= (cursor ?? "")) throw new Error("Invalid OAuth grant cursor.");
    cursor = page.cursor;
  } while (cursor);
}

const TOO_OLD = "Your relay is too old for this. Run 'unifi-mcp-worker upgrade', then try again.";

/** Only what the relay says it did counts as done. */
function confirmed(answer, level) {
  const says = isLevel(answer?.level) || typeof answer?.read_only === "boolean";
  if (!says || levelOf(answer) !== level) throw new Error("The relay did not confirm what the bot may do.");
  return answer;
}

/** A one-time code for a new connection at *level*. */
export async function createPairing(config, level, { name, locations } = {}) {
  // For a new connection read_only says the other two just as well, and every relay knows it.
  const access = level === "change" ? { level } : { read_only: level === "look" };
  const pairing = await oauthRequest(config, "pairings", "POST", { name, ...access, locations }).catch(async (err) => {
    if (level === "change" && err.status === 400 && !await isCurrent(config)) throw new Error(TOO_OLD);
    throw err;
  });
  return confirmed(pairing, level);
}

/** Change what a connected bot may do. It keeps its sign-in, and the relay applies this from its next call. */
export async function setAccess(config, key, level) {
  // Every relay knows read_only: true, so a bot can be held to looking without an upgrade first.
  const access = level === "look" ? { read_only: true } : { level };
  const now = await oauthRequest(config, "grants/" + key, "PATCH", access).catch(async (err) => {
    if (err.status !== 404 && err.status !== 400) throw err;
    // Changing a connected bot came with the first version, the levels above looking with a later one.
    if (!await hasAdminApi(config, level === "look" ? 1 : NEEDS_ADMIN_API)) throw new Error(TOO_OLD);
    if (err.status === 400) throw err;
    throw new Error("The relay has no active connection with that key. Check 'unifi-mcp-worker oauth grants'.");
  });
  return confirmed(now, level);
}

export async function oauthStatus(config) {
  const status = await oauthRequest(config, "status");
  if (typeof status?.enabled !== "boolean") throw new Error("Invalid OAuth status response.");
  return status;
}

// Only an installation's saved origin can identify a pre-OAuth deployment
// by a missing status route. Config-free replacements require a positive answer.
/** Asked before every deployment: it must not lose the sign-in that is there, or replace a later version. */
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
  const status = await patiently(() => oauthStatus(target)).catch(err => {
    if (config && err.status === 404) return { enabled: false };
    throw new Error("Cannot verify deployed OAuth state. Check the Worker URL and admin token or restore the deployment config.");
  });
  if (isLater(status.version, VERSION)) {
    throw new Error(`Your relay runs a newer version (${clean(status.version)}) than this command (${VERSION}). Use the latest one: 'npx unifi-mcp-worker@latest'.`);
  }
  if (status.enabled && !(config?.oauth.kv_namespace_id && (config.oauth.enabled || config.oauth.enabling))) {
    throw new Error("Deployed OAuth is enabled. Restore the original config with its OAuth KV namespace before redeploying.");
  }
  return target;
}
