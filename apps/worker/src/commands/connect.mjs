// src/commands/connect.mjs
import prompts from "prompts";
import chalk from "chalk";
import { loadConfig, publicOrigin, saveConfig } from "../lib/config.mjs";
import {
  checkRemoteOAuth, confirmHomeCode, createHomeCode, changesAccess, homeCodeStatus, isTransient, listGrants, listLocations, oauthRequest, patiently,
  rejectHomeCode, setAccess, untilDeployed,
} from "../lib/api.mjs";
import { BOTS } from "../lib/bots.mjs";
import { accessNow, showError } from "../lib/display.mjs";
import { checkWranglerAuth, ensureWrangler } from "../lib/prerequisites.mjs";
import { deploy, deploymentOptions, hasNamespace, hasWorker, listAccounts, login } from "../lib/wrangler.mjs";
import { configure as configureSignIn } from "./oauth.mjs";
import { run as install } from "./install.mjs";

export const IMAGE = "ghcr.io/sirkirby/unifi-mcp";
const POLL_MS = Number(process.env.UNIFI_MCP_WORKER_POLL_MS) || 3000;
const WAIT_MS = Number(process.env.UNIFI_MCP_WORKER_WAIT_MS) || 60 * 60 * 1000;

/** The person pressed Ctrl-C or Escape. Every step can be picked up by running connect again. */
class Stopped extends Error {}

async function ask(question) {
  const answer = await prompts({ name: "value", ...question }, { onCancel: () => { throw new Stopped(); } });
  return answer.value;
}
const confirm = (message, initial = true) => ask({ type: "confirm", message, initial });
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
// A name can come from the home device: never let it move the cursor.
const clean = (value) => String(value).replace(/[\x00-\x1f\x7f-\x9f]/g, " ");

export async function run(flags) {
  if (flags["non-interactive"]) {
    showError("connect asks questions as it goes. For scripts, use install, oauth enable and oauth pair.");
    process.exit(1);
  }
  try {
    const config = await relayReady();
    if (await homeReady(config)) await addBots(config);
  } catch (err) {
    if (err instanceof Stopped) {
      console.log("\nStopped. Run 'unifi-mcp-worker connect' again to carry on.");
      return;
    }
    showError(err.message);
    process.exitCode = 1;
  }
}

// -- 1. The relay in the person's own Cloudflare account ------------------------

async function relayReady() {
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

  const updated = await patiently(() => followsCodes(config));
  if (updated && config.oauth.enabled) return config;
  console.log(updated
    ? "\nBots sign in to your relay with a code from you. That is turned off."
    : "\nYour relay needs an update for this. Your connections keep working.");
  if (!config.oauth.enabled && !updated) console.log("The update also turns on sign-in, so each bot needs a code from you.");
  return updateRelay(config, () => followsCodes(config));
}

/** Put this version on the relay, in the account it is already in, and wait until *answers* says it is there. */
async function updateRelay(config, answers) {
  await signedIn();
  const account = await chooseAccount(config, "Which Cloudflare account is your relay in?");
  // Without that storage only the name says so, and the person has to be the one who knows.
  const proven = Boolean(config.account_id || config.oauth.kv_namespace_id);
  if (!await confirm(`Update "${config.worker_name}" in the Cloudflare account "${clean(account.name)}"?`, proven)) throw new Stopped();
  if (config.oauth.enabled) await redeploy(config);
  else await configureSignIn(config, true, { quiet: true });
  config = loadConfig();
  saveAccount(config, account);
  await untilDeployed(answers);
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

/** Whether the relay can say what became of a code. Asking about one that never was changes nothing. */
async function followsCodes(config) {
  return (await homeCodeStatus(config, "none")).state !== "unsupported";
}

async function redeploy(config) {
  await checkRemoteOAuth(config);
  await deploy(config.worker_name, deploymentOptions(config));
  config.last_upgraded = new Date().toISOString();
  saveConfig(config);
}

// -- 2. The home ----------------------------------------------------------------

async function homeReady(config) {
  let homes = await patiently(() => listLocations(config));
  // The relay keeps a newly linked home from bots until someone has checked the device, so that comes first.
  const held = await whichHeld(homes.filter((home) => home.awaiting_confirmation), config.pending_home?.id);
  const code = held
    ? { id: held.awaiting_confirmation, location_name: held.location_name }
    : config.pending_home && (await patiently(() => homeCodeStatus(config, config.pending_home.id))).state === "open" && config.pending_home;
  if (code) {
    if (held?.connected) return confirmHome(config, code.id, held);
    if (await ask({
      type: "select",
      message: held ? `"${clean(code.location_name)}" used your home code but is not connected.`
        : `The home code for "${clean(code.location_name)}" has not been used yet.`,
      choices: [
        { title: "Wait for it (setup on the device is still going)", value: true },
        { title: "Get a new code", value: false },
      ],
    })) return waitForHome(config, code.id);
    // The old code must be dead before there is another, or a device could still turn up with it.
    if (!await rejectHomeCode(config, code.id)) return changedSince(config);
    homes = await patiently(() => listLocations(config));
  }
  forgetCode(config);
  const connected = homes.filter((home) => home.connected && !home.awaiting_confirmation);
  if (connected.length) {
    connected.forEach((home) => remember(config, home));
    console.log(`\nConnected: ${connected.map((home) => clean(home.location_name)).join(", ")}`);
    if (await confirm("Go straight to your bots? (No links another device)")) return true;
  }
  return linkHome(config, homes);
}

/** The home this computer's own code led to. Any other is the person's to pick, never assumed. */
async function whichHeld(waiting, ownId) {
  const own = waiting.find((home) => home.awaiting_confirmation === ownId);
  if (own || !waiting.length) return own;
  console.log("\nThese homes used a code and are kept from your bots until you have checked the device.");
  return ask({
    type: "select", message: "Which one do you want to check?",
    choices: [
      ...waiting.map((home) => ({ title: clean(home.location_name), value: home })),
      { title: "None of these now", value: null },
    ],
  });
}

async function linkHome(config, homes) {
  // A name comes from the home device, so it is only offered when it is safe to show as it is.
  const offline = homes.filter((home) => !home.connected && clean(home.location_name) === home.location_name);
  const name = await ask({
    type: "text", message: "What should we call this home?",
    initial: homes.length === 1 && offline.length === 1 ? offline[0].location_name : "Home",
    validate: (value) => (value.trim() && value.length <= 128 ? true : "Give it a name of up to 128 characters"),
  });
  const before = homes.find((home) => home.location_name === name);
  // Whether it is connected can change before the code is used, so this is asked either way.
  if (before && !await confirm(before.connected
    ? `"${clean(name)}" is connected now. Link a new device in its place? The one there now is disconnected.`
    : `"${clean(name)}" was set up before. Link a new device in its place? The old one stops working.`, !before.connected)) {
    throw new Stopped();
  }
  if (!before && !await besideUnnamed(homes, name)) throw new Stopped();
  // Making another code ends the one before it, so a lost answer can be asked for again.
  const made = await patiently(() => createHomeCode(config, name, Boolean(before)));
  if (made.status === "exists") throw new Error("That home was added a moment ago. Run connect again.");
  if (made.status !== "created") throw new Error("The relay did not accept that name. Run connect again with another one.");
  if (!made.id) throw new Error("The relay did not say how to follow that code. Run 'unifi-mcp-worker upgrade', then connect again.");
  config.pending_home = { id: made.id, location_name: name };
  saveConfig(config);

  const until = new Date(made.expires_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  console.log(chalk.bold("\nOn the device that stays on at home (a Raspberry Pi, NAS or mini PC with Docker), run:\n"));
  console.log(chalk.cyan(`  docker run -d --name unifi-mcp --restart unless-stopped -v unifi-mcp:/config ${IMAGE}`));
  console.log(chalk.cyan("  docker exec -it unifi-mcp setup"));
  console.log("\nWhen it asks for your home code, paste this whole line:\n");
  console.log(chalk.yellow.bold(`  ${new URL(publicOrigin(config)).host}/#${made.code}`));
  console.log(`\nIt works once, until ${until}. Give it only to that device.`);
  return waitForHome(config, made.id);
}

/**
 * One home works without names for its consoles. Beside a second one the relay refuses it to every bot,
 * so the person hears that before there is a code, not from a bot that stopped working.
 */
async function besideUnnamed(homes, name) {
  const unnamed = homes.filter((home) => !home.awaiting_confirmation && home.consoles?.some((row) => !row.identity_recorded))
    .map((home) => `"${clean(home.location_name)}"`);
  if (!unnamed.length) return true;
  const [list, were, its] = [unnamed.join(" and "), ...(unnamed.length > 1 ? ["were", "their"] : ["was", "its"])];
  console.log(chalk.yellow(`\nYour bots would stop working with ${list}.`));
  console.log(`Your relay tells homes apart by the names of their consoles, and ${list} ${were} set up without them.`);
  console.log(`To put this device in place of an older one, stop here, run connect again and give it the same name.`);
  console.log(`To keep both, name ${its} consoles first: https://github.com/sirkirby/unifi-mcp/blob/main/apps/worker/README.md#homes-without-console-names\n`);
  return confirm(`Add "${clean(name)}" anyway?`, false);
}

/** The relay says which home used the code, so an older device or another home is never mistaken for it. */
async function waitForHome(config, id) {
  console.log("Waiting for your home to connect. You can stop with Ctrl-C and run connect again later.");
  let used = false;
  for (const end = Date.now() + WAIT_MS; Date.now() < end; await wait(POLL_MS)) {
    const link = await unlessBusy(() => homeCodeStatus(config, id));
    if (!link || link.state === "open") continue;
    if (link.state !== "used") {
      forgetCode(config);
      console.log(link.state === "expired" ? "\nThe code was not used in time. Run connect again for a new one."
        : "\nThe code stopped working because this home was changed another way. Run connect again for a new one.");
      return false;
    }
    if (!used) console.log("Your code was used. Waiting for the device to start...");
    used = true;
    const homes = await unlessBusy(() => listLocations(config));
    if (!homes) continue;
    const home = homes.find((row) => row.location_id === link.location_id);
    if (home?.awaiting_confirmation !== id) return changedSince(config);
    if (home.connected) return confirmHome(config, id, home);
  }
  console.log("\nYour home has not connected yet. If setup is still going, let it finish, then run connect again.");
  return false;
}

async function confirmHome(config, id, home) {
  // Anyone who saw the code could have used it first, so the person checks the device itself.
  if (await confirm(`"${clean(home.location_name)}" connected. Does your device say "Connected"?`, false)) {
    if (!await confirmHomeCode(config, id)) return changedSince(config);
    remember(config, home);
    forgetCode(config);
    return true;
  }
  if (!await rejectHomeCode(config, id)) return changedSince(config);
  forgetCode(config);
  console.log("Then another device used your code. It never reached your bots, and it has been disconnected. Run connect again for a new code.");
  return false;
}

function changedSince(config) {
  forgetCode(config);
  console.log("\nThis home was confirmed or changed another way in the meantime. Run connect again to see how it stands.");
  return false;
}

function forgetCode(config) {
  if (!config.pending_home) return;
  delete config.pending_home;
  saveConfig(config);
}

/** Keep the homes this computer knows, so 'status' and 'remove-location' cover them. Holds no token. */
function remember(config, { location_id, location_name }) {
  const known = config.locations.find((row) => row.location_id === location_id);
  if (known) known.location_name = clean(location_name);
  else config.locations.push({ location_name: clean(location_name), location_id, created_at: new Date().toISOString() });
  saveConfig(config);
}

/** Nothing while the relay or this computer's connection is away for a moment. Anything lasting is an error. */
async function unlessBusy(request) {
  try {
    return await request();
  } catch (err) {
    if (isTransient(err)) return null;
    throw err;
  }
}

// -- 3. The bots ----------------------------------------------------------------

async function addBots(config) {
  do {
    const connected = await activeBots(config);
    const choice = await ask({
      type: "select", message: "Which bot do you want to add?",
      choices: [
        ...BOTS.map(({ title }, value) => ({ title, value })),
        ...(connected.length ? [{ title: "None: change what a connected bot may do", value: CHANGE }] : []),
      ],
    });
    if (choice === CHANGE) await changeBot(config, connected);
    else await addBot(config, BOTS[choice]);
  } while (await confirm("Add or change another bot?", false));
  console.log("\nDone. See or remove connections any time with 'unifi-mcp-worker oauth grants' and 'oauth revoke <key>'.");
}

const CHANGE = "change";

async function activeBots(config) {
  return patiently(async () => {
    const active = [];
    for await (const grant of listGrants(config)) if (grant.state === "active") active.push(grant);
    return active;
  });
}

const mayDo = (name, readOnly) => ask({
  type: "select", message: `What may ${clean(name)} do?`, initial: readOnly ? 0 : 1,
  choices: [
    { title: "Only look (you can change this later)", value: true },
    { title: "Look, and make the changes your home device allows", value: false },
  ],
});

/** The bot stays signed in: only what the relay lets that connection do is different. */
async function changeBot(config, connected) {
  const nameOf = (grant) => clean(grant.name ?? "Unnamed bot");
  const grant = connected[await ask({
    type: "select", message: "Which one?",
    choices: connected.map((row, value) => ({
      title: `${nameOf(row)} (${row.read_only ? "only looks" : "can make changes"}, added ${new Date(row.created_at).toLocaleDateString()})`, value,
    })),
  })];
  if (!await patiently(() => changesAccess(config, grant.key))) {
    console.log("\nYour relay needs an update for this. Your connections keep working.");
    await updateRelay(config, () => changesAccess(config, grant.key));
  }
  const readOnly = await mayDo(nameOf(grant), grant.read_only);
  if (readOnly === grant.read_only) return console.log(`\nNothing changed for ${nameOf(grant)}.\n`);
  await patiently(() => setAccess(config, grant.key, readOnly));
  console.log(`\n${accessNow(nameOf(grant), readOnly)}\n`);
}

async function addBot(config, bot) {
  const name = bot.id === "other" ? await ask({
    type: "text", message: "Its name", initial: "My bot",
    validate: (value) => (value.trim() && value.length <= 128 ? true : "Give it a name of up to 128 characters"),
  }) : bot.title.split(" (")[0];
  const looks = await mayDo(name, true);
  const relay = publicOrigin(config);
  const pairing = await patiently(() => oauthRequest(config, "pairings", "POST", { name, read_only: looks }));

  console.log(chalk.bold(`\nAdd it to ${clean(name)}:\n`));
  bot.steps(chalk.cyan(`${relay}/oauth/mcp`)).forEach((step, index) => console.log(`  ${index + 1}. ${step}`));
  const next = bot.steps("").length + 1;
  console.log(`  ${next}. Your browser opens your relay's sign-in page. Check that its address starts with exactly ${relay}/`);
  console.log(`  ${next + 1}. Paste this code there, choose Review access, check it, then Approve:\n`);
  console.log(chalk.yellow.bold(`       ${pairing.code}`));
  console.log("\nThe code works once, for 10 minutes. Paste it only on that page, never into a chat. Waiting...");

  while (Date.now() < pairing.expires_at + 60_000) {
    await wait(POLL_MS);
    const { state, grant } = await pairingStatus(config, pairing) ?? {};
    if (!grant && (state === "expired" || state === "void")) break;
    if (hasSignedIn(grant)) return announce(name, grant);
  }
  await endPairing(config, pairing, name);
}

const hasSignedIn = (grant) => grant?.state === "active" && grant.signed_in;

function announce(name, grant) {
  console.log(chalk.green(`\n${clean(name)} is connected${grant.read_only ? " and can only look" : ""}.`));
  console.log('Try asking it: "Using UniFi, are any of my devices offline?"\n');
}

/** The wait is over. The relay closes whatever nobody finished, and what it says then is all that is claimed. */
async function endPairing(config, pairing, name) {
  const last = await pairingStatus(config, pairing, "end");
  if (hasSignedIn(last?.grant)) return announce(name, last.grant);
  if (last && last.state !== "open" && last.grant?.state !== "active") {
    console.log(`\n${clean(name)} has not signed in, and the code no longer works. Choose it again for a new code.`);
  } else {
    console.log(`\nCould not tell whether ${clean(name)} finished signing in. Check with 'unifi-mcp-worker oauth grants', and use ` +
      "'oauth revoke <key>' if you do not want it.");
  }
}

/** What became of a pairing code, after ending it if asked. The relay forgets an unused one some time after it expires. */
async function pairingStatus(config, pairing, action) {
  const path = `pairings/${pairing.pairing_id}`;
  return unlessBusy(() => (action ? oauthRequest(config, `${path}/${action}`, "POST", {}) : oauthRequest(config, path)).catch((err) => {
    if (err.status === 404 && Date.now() >= pairing.expires_at) return { state: "expired", grant: null };
    throw err;
  }));
}
