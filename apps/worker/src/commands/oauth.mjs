import { loadConfig, saveConfig } from "../lib/config.mjs";
import { checkWranglerAuth, ensureWrangler } from "../lib/prerequisites.mjs";
import { ensureNamespace, deploy, deploymentOptions, login } from "../lib/wrangler.mjs";
import { LEVELS, isLevel, levelOf, scopeOf } from "../lib/access.mjs";
import { checkRemoteOAuth, createPairing, listGrants, oauthRequest, oauthStatus, setAccess, patiently, untilDeployed } from "../lib/api.mjs";
import { accessNow, clean, showError, showOAuthStatus } from "../lib/display.mjs";

export async function configure(config, enable, { quiet = false } = {}) {
  const { oauth, worker_name: name } = config;
  if (!enable) {
    // Revoke before even starting Wrangler. A failed redeploy must leave access closed.
    const status = await oauthRequest(config, "disable", "POST");
    if (status?.enabled !== false) throw new Error("The Worker did not confirm OAuth disable.");
    oauth.enabled = false;
    delete oauth.enabling;
    saveConfig(config);
    console.log("OAuth disabled. All grants revoked and outstanding pairings voided.");
  }
  if (!await ensureWrangler()) throw new Error("Wrangler is required to deploy.");
  if (!await checkWranglerAuth()) await login();
  await checkRemoteOAuth(config);
  if (enable) {
    oauth.kv_namespace_id ??= await ensureNamespace(name);
    // Preserve bindings on any intervening redeploy, including a lost enable response.
    oauth.enabling = true;
    saveConfig(config);
  }
  await deploy(name, deploymentOptions(config));
  if (enable) {
    // Turning it on needs the storage that this deployment attached.
    await untilDeployed(async () => (await oauthStatus(config)).configured !== false);
    const status = await patiently(() => oauthRequest(config, "enable", "POST"));
    if (status?.enabled !== true) throw new Error("The Worker did not confirm OAuth enable.");
    oauth.enabled = true;
    delete oauth.enabling;
    saveConfig(config);
    if (quiet) return;
    console.log(`Connector URL: ${oauth.public_origin}/oauth/mcp`);
    console.log("Next, run 'unifi-mcp-worker oauth pair'.");
  }
}

async function pair(config, flags) {
  const locations = flags.locations?.split(",").map(name => name.trim());
  if (locations?.includes("")) throw new Error("Supply comma-separated location names or IDs.");
  if (flags["allow-writes"] && flags.level) throw new Error("Use --level or --allow-writes, not both.");
  const level = flags.level ?? (flags["allow-writes"] ? "disrupt" : "look");
  const response = await createPairing(config, level, { name: flags.name, locations });
  const expiry = new Date(response.expires_at).toISOString();
  console.log(`One-time pairing code (expires ${expiry}): ${response.code}`);
  console.log(`Connector URL: ${config.oauth.public_origin}/oauth/mcp`);
  console.log("In ChatGPT add a custom MCP server with OAuth. In Claude add a custom connector.");
  console.log("Use the connector URL. Enter the code only on your Worker’s sign-in page.");
  console.log("Check the client, redirect host and permissions before approving.");
}

const KEY = /^[a-f0-9-]+$/;

async function grants(config) {
  let none = true;
  for await (const grant of listGrants(config)) {
    none = false;
    const locations = grant.locations?.map(clean).join(", ") ?? "all locations";
    const used = grant.last_used_at == null ? "never" : new Date(grant.last_used_at).toISOString();
    console.log(`${clean(grant.key)}  ${clean(grant.name ?? "(unlabelled)")}  ${clean(grant.state)}`);
    console.log(`  Client: ${clean(grant.client_id)}  Scope: ${scopeOf(grant)}, ${locations}`);
    console.log(`  Created: ${new Date(grant.created_at).toISOString()}  Last used: ${used}`);
  }
  if (none) console.log("No OAuth grants.");
}

async function access(config, key, level) {
  if (!key || !KEY.test(key) || !isLevel(level)) {
    throw new Error(`Use 'oauth access <key> ${LEVELS.join("|")}', with a key from 'oauth grants'.`);
  }
  const now = await setAccess(config, key, level);
  console.log(accessNow(clean(now.name ?? "That connection"), levelOf(now)));
}

export async function run(flags) {
  const [action, key, choice, extra] = flags.positionals;
  try {
    const config = loadConfig();
    if (!config) throw new Error("No deployment config. Restore it or run 'unifi-mcp-worker install'.");
    if (extra !== undefined || (choice !== undefined && action !== "access") ||
      (key !== undefined && !["revoke", "access"].includes(action))) throw new Error("Unexpected argument.");
    if (flags.level !== undefined) {
      if (!["pair", "access"].includes(action)) throw new Error("--level goes with 'oauth pair' and 'oauth access'.");
      if (choice !== undefined) throw new Error("Give the level once, as a word or with --level.");
      if (!isLevel(flags.level)) throw new Error(`--level is one of ${LEVELS.join(", ")}.`);
    }
    switch (action) {
      case "enable":
      case "disable":
        return await configure(config, action === "enable");
      case "pair":
        return await pair(config, flags);
      case "grants":
        return await grants(config);
      case "access":
        return await access(config, key, choice ?? flags.level);
      case "revoke":
        if (!key || !KEY.test(key)) throw new Error("Use 'oauth revoke <key>' with a key from 'oauth grants'.");
        await oauthRequest(config, "grants/" + key, "DELETE");
        console.log("Grant revoked.");
        return;
      case "status": {
        const { enabled, public_origin, enabling, kv_namespace_id } = config.oauth;
        console.log(`  Local OAuth: ${enabled ? "on" : "off"}${enabling ? " (enable incomplete)" : ""}`);
        console.log(`  Origin: ${public_origin}  KV namespace: ${kv_namespace_id ?? "none"}`);
        const remote = await oauthStatus(config).catch(() => null);
        showOAuthStatus(remote);
        if (remote && (remote.enabled !== enabled || remote.configured !== enabled)) {
          console.log("  Local and deployed OAuth settings disagree. Re-run the intended enable or disable command.");
        }
        return;
      }
      default:
        throw new Error("Use 'oauth enable|disable|status|pair|grants|access <key> look|change|disrupt|revoke <key>'.");
    }
  } catch (err) {
    showError(err.message);
    process.exitCode = 1;
  }
}
