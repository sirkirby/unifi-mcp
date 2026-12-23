// The relay in the person's own Cloudflare account.
import { NEEDS_ADMIN_API, adminApi, checkRemoteOAuth, isCurrent, patiently, untilDeployed } from "../lib/api.mjs";
import { Stopped, ask, confirm } from "../lib/ask.mjs";
import { loadConfig, saveConfig } from "../lib/config.mjs";
import { clean } from "../lib/display.mjs";
import { checkWranglerAuth, ensureWrangler } from "../lib/prerequisites.mjs";
import { deploy, deploymentOptions, hasNamespace, hasWorker, listAccounts, login } from "../lib/wrangler.mjs";
import { run as install } from "../commands/install.mjs";
import { configure as configureSignIn } from "../commands/oauth.mjs";

/** The relay's settings, once it runs this version and bots can sign in to it. */
export async function relayReady() {
  let config = loadConfig();
  const unfinished = config && (config.setup_incomplete || config.pending_install);
  if (unfinished && !config._for_connect) {
    // It would print this deployment's tokens, and a forced one replaces them.
    throw new Error("An earlier 'install' did not finish. Finish it with 'unifi-mcp-worker install', then run connect again.");
  }
  if (!config || unfinished) {
    console.log("\nYour bots reach your home through a small relay in your own Cloudflare account.");
    console.log("The free plan is enough. This sets it up and turns on sign-in, so each bot needs a code from you.\n");
    if (!await confirm("Set up your relay now?")) throw new Stopped();
    await signedIn();
    const account = await chooseAccount(config, "Which Cloudflare account should it go in?", { fresh: true });
    await install({ connect: true, accountId: account.id });
    config = loadConfig();
    if (!config || config.setup_incomplete) throw new Error("The relay is not set up yet. Run connect again.");
    saveAccount(config, account);
    await configureSignIn(config, true, { quiet: true });
    return loadConfig();
  }

  const relay = await patiently(() => adminApi(config));
  const updated = relay >= NEEDS_ADMIN_API;
  if (updated && config.oauth.enabled) return config;
  // From here on this version would be deployed, and it must never replace a later one.
  if (relay > NEEDS_ADMIN_API) {
    throw new Error("Your relay is newer than this command. Run 'npx unifi-mcp-worker@latest connect' instead.");
  }
  console.log(updated
    ? "\nBots sign in to your relay with a code from you. That is turned off."
    : "\nYour relay needs an update for this. Your connections keep working.");
  if (!config.oauth.enabled && !updated) console.log("The update also turns on sign-in, so each bot needs a code from you.");
  await signedIn();
  const account = await chooseAccount(config, "Which Cloudflare account is your relay in?");
  // Without that storage only the name says so, and the person has to be the one who knows.
  const proven = Boolean(config.account_id || config.oauth.kv_namespace_id);
  if (!await confirm(`Update "${config.worker_name}" in the Cloudflare account "${clean(account.name)}"?`, proven)) throw new Stopped();
  if (config.oauth.enabled) await redeploy(config);
  else await configureSignIn(config, true, { quiet: true });
  config = loadConfig();
  saveAccount(config, account);
  await untilDeployed(() => isCurrent(config));
  return config;
}

async function signedIn() {
  if (!await ensureWrangler()) throw new Error("Wrangler is required to set up the relay.");
  if (!await checkWranglerAuth()) {
    console.log("You need to sign in to Cloudflare. Your browser opens for that.");
    await login();
  }
}

/** The account to deploy to. Another one can hold a Worker with the same name, so it is never left to chance. */
async function chooseAccount(config, question, { fresh = false } = {}) {
  let accounts = await listAccounts();
  if (!accounts) {
    throw new Error("Could not read your Cloudflare accounts, so nothing was deployed. Update Wrangler with 'npm install -g wrangler', then try again.");
  }
  // A setup that stopped halfway carries on in the account it started in.
  const wanted = config?.account_id ?? process.env.CLOUDFLARE_ACCOUNT_ID;
  if (wanted) accounts = accounts.filter((row) => row.id === wanted);
  if (!fresh) {
    // Only an account that has this relay will do: elsewhere this would make a second one.
    const having = [];
    for (const row of accounts) if (await holdsRelay(row, config)) having.push(row);
    accounts = having;
  }
  if (!accounts.length) {
    throw new Error("Your relay is not in a Cloudflare account this sign-in can reach. Run 'wrangler login' with the right one, then try again.");
  }
  const account = accounts.length === 1 ? accounts[0]
    : accounts[await ask({ type: "select", message: question, choices: accounts.map(({ name }, value) => ({ title: clean(name), value })) })];
  // Wrangler deploys where this says.
  process.env.CLOUDFLARE_ACCOUNT_ID = account.id;
  return account;
}

/** A name can be used in several accounts. The storage made for this relay's sign-in is in one. */
async function holdsRelay(account, config) {
  if (!await hasWorker(account.id, config.worker_name)) return false;
  const storage = config.oauth.kv_namespace_id;
  return !storage || hasNamespace(account.id, storage);
}

function saveAccount(config, account) {
  saveConfig(Object.assign(config, { account_id: account.id }));
}

async function redeploy(config) {
  await checkRemoteOAuth(config);
  await deploy(config.worker_name, deploymentOptions(config));
  config.last_upgraded = new Date().toISOString();
  saveConfig(config);
}
