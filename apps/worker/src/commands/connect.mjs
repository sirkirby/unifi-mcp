// src/commands/connect.mjs
import prompts from "prompts";
import chalk from "chalk";
import { loadConfig, publicOrigin, saveConfig } from "../lib/config.mjs";
import {
  checkRemoteOAuth, createHomeCode, createLocationToken, deleteLocation, homeCodeStatus, isTransient, listLocations, oauthRequest,
} from "../lib/api.mjs";
import { BOTS } from "../lib/bots.mjs";
import { showError } from "../lib/display.mjs";
import { checkWranglerAuth, ensureWrangler } from "../lib/prerequisites.mjs";
import { deploy, deploymentOptions, listAccounts, login } from "../lib/wrangler.mjs";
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
    const account = await chooseAccount(config, "Which Cloudflare account should it go in?");
    await install({ connect: true, accountId: account?.id });
    config = loadConfig();
    if (!config || config.setup_incomplete) throw new Error("The relay is not set up yet. Run connect again.");
    saveAccount(config, account);
    await configureSignIn(config, true, { quiet: true });
    return loadConfig();
  }

  const updated = await knowsHomeCodes(config);
  if (updated && config.oauth.enabled) return config;
  console.log(updated
    ? "\nBots sign in to your relay with a code from you. That is turned off."
    : "\nYour relay needs an update for this. Your connections keep working.");
  if (!config.oauth.enabled && !updated) console.log("The update also turns on sign-in, so each bot needs a code from you.");
  await signedIn();
  const account = await chooseAccount(config, "Which Cloudflare account is your relay in?");
  const where = account ? `the Cloudflare account "${clean(account.name)}"` : "the Cloudflare account you are signed in to";
  if (!await confirm(`Update "${config.worker_name}" in ${where}?`)) throw new Stopped();
  if (config.oauth.enabled) await redeploy(config);
  else await configureSignIn(config, true, { quiet: true });
  config = loadConfig();
  saveAccount(config, account);
  for (let tries = 0; !await knowsHomeCodes(config); tries++) {
    if (tries === 10) throw new Error("The updated relay is not answering yet. Wait a minute, then run connect again.");
    await wait(POLL_MS);
  }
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
async function chooseAccount(config, question) {
  const accounts = await listAccounts();
  if (!accounts) return null;
  const wanted = config?.account_id ?? process.env.CLOUDFLARE_ACCOUNT_ID;
  let account = accounts.find((row) => row.id === wanted);
  if (wanted && !account) {
    throw new Error("Your relay is in a Cloudflare account this sign-in cannot reach. Run 'wrangler login' with the right one, then try again.");
  }
  account ??= accounts.length === 1 ? accounts[0]
    : accounts[await ask({ type: "select", message: question, choices: accounts.map(({ name }, value) => ({ title: clean(name), value })) })];
  // Wrangler deploys where this says.
  process.env.CLOUDFLARE_ACCOUNT_ID = account.id;
  return account;
}

function saveAccount(config, account) {
  if (account) saveConfig(Object.assign(config, { account_id: account.id }));
}

/** An empty name is refused by a relay that has home codes, and changes nothing. */
async function knowsHomeCodes(config) {
  return (await createHomeCode(config, "")).status !== "unsupported";
}

async function redeploy(config) {
  await checkRemoteOAuth(config);
  await deploy(config.worker_name, deploymentOptions(config));
  config.last_upgraded = new Date().toISOString();
  saveConfig(config);
}

// -- 2. The home ----------------------------------------------------------------

async function homeReady(config) {
  if (config.pending_home) {
    // A code was shown before. Nothing it led to is trusted until the person has checked their device.
    const { state } = await homeCodeStatus(config, config.pending_home.id);
    if (state === "used" || (state === "open" && await ask({
      type: "select", message: `The home code for "${clean(config.pending_home.location_name)}" has not been used yet.`,
      choices: [
        { title: "Wait for it (setup on the device is still going)", value: true },
        { title: "Get a new code", value: false },
      ],
    }))) return waitForHome(config);
    forgetCode(config);
  }
  const homes = await listLocations(config);
  const connected = homes.filter((home) => home.connected);
  if (connected.length) {
    connected.forEach((home) => remember(config, home));
    console.log(`\nConnected: ${connected.map((home) => clean(home.location_name)).join(", ")}`);
    if (await confirm("Go straight to adding a bot? (No links another device)")) return true;
  }
  return linkHome(config, homes);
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
  const made = await createHomeCode(config, name, Boolean(before));
  if (made.status === "exists") throw new Error("That home was added a moment ago. Run connect again.");
  if (made.status !== "created") throw new Error("The relay did not accept that name. Run connect again with another one.");
  config.pending_home = { id: made.id, location_name: name, replaces: before?.location_id ?? null };
  saveConfig(config);

  const until = new Date(made.expires_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  console.log(chalk.bold("\nOn the device that stays on at home (a Raspberry Pi, NAS or mini PC with Docker), run:\n"));
  console.log(chalk.cyan(`  docker run -d --name unifi-mcp --restart unless-stopped -v unifi-mcp:/config ${IMAGE}`));
  console.log(chalk.cyan("  docker exec -it unifi-mcp setup"));
  console.log("\nWhen it asks for your home code, paste this whole line:\n");
  console.log(chalk.yellow.bold(`  ${new URL(publicOrigin(config)).host}/#${made.code}`));
  console.log(`\nIt works once, until ${until}. Give it only to that device.`);
  return waitForHome(config);
}

/** The relay says which home used the code, so an older device or another home is never mistaken for it. */
async function waitForHome(config) {
  const pending = config.pending_home;
  console.log("Waiting for your home to connect. You can stop with Ctrl-C and run connect again later.");
  let used = false;
  for (const end = Date.now() + WAIT_MS; Date.now() < end; await wait(POLL_MS)) {
    const link = await unlessBusy(() => homeCodeStatus(config, pending.id));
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
    if (!home) {
      forgetCode(config);
      console.log("\nThat home was removed. Run connect again.");
      return false;
    }
    if (home.connected) return confirmHome(config, home);
  }
  console.log("\nYour home has not connected yet. If setup is still going, let it finish, then run connect again.");
  return false;
}

async function confirmHome(config, home) {
  const { replaces } = config.pending_home;
  // Anyone who saw the code could have used it first, so the person checks the device itself.
  if (await confirm(`"${clean(home.location_name)}" connected. Does your device say "Connected"?`)) {
    delete config.pending_home;
    remember(config, home);
    saveConfig(config);
    return true;
  }
  if (replaces) {
    // A new token nobody is given: the device is cut off, and bots limited to this home stay as they are.
    await createLocationToken(publicOrigin(config), config.admin_token, home.location_name, home.location_id);
  } else {
    await deleteLocation(publicOrigin(config), config.admin_token, home.location_id);
  }
  forgetCode(config);
  console.log("Then another device used your code. It has been disconnected. Run connect again for a new code.");
  return false;
}

function forgetCode(config) {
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
    const bot = BOTS[await ask({
      type: "select", message: "Which bot do you want to add?",
      choices: BOTS.map(({ title }, value) => ({ title, value })),
    })];
    await addBot(config, bot);
  } while (await confirm("Add another bot?", false));
  console.log("\nDone. See or remove connections any time with 'unifi-mcp-worker oauth grants' and 'oauth revoke <key>'.");
}

async function addBot(config, bot) {
  const name = bot.id === "other" ? await ask({ type: "text", message: "Its name", initial: "My bot" }) : bot.title.split(" (")[0];
  const looks = await ask({
    type: "select", message: `What may ${clean(name)} do?`,
    choices: [
      { title: "Only look (you can add a second connection later)", value: true },
      { title: "Look, and make the changes your home device allows", value: false },
    ],
  });
  const connector = `${config.oauth.public_origin}/oauth/mcp`;
  const pairing = await oauthRequest(config, "pairings", "POST", { name, read_only: looks });

  console.log(chalk.bold(`\nAdd it to ${clean(name)}:\n`));
  bot.steps(chalk.cyan(connector)).forEach((step, index) => console.log(`  ${index + 1}. ${step}`));
  const next = bot.steps("").length + 1;
  console.log(`  ${next}. Your browser opens your relay's sign-in page. Check that its address starts with exactly ${config.oauth.public_origin}/`);
  console.log(`  ${next + 1}. Paste this code there, choose Review access, check it, then Approve:\n`);
  console.log(chalk.yellow.bold(`       ${pairing.code}`));
  console.log("\nThe code works once, for 10 minutes. Paste it only on that page, never into a chat. Waiting...");

  while (Date.now() < pairing.expires_at + 60_000) {
    await wait(POLL_MS);
    const all = await unlessBusy(() => grants(config));
    const grant = all?.find((row) => row.pairing_id === pairing.pairing_id && row.state === "active");
    if (grant) {
      console.log(chalk.green(`\n${clean(name)} is connected${grant.read_only ? " and can only look" : ""}.`));
      console.log('Try asking it: "Using UniFi, are any of my devices offline?"\n');
      return;
    }
  }
  console.log(`\n${clean(name)} has not signed in, and the code has expired. Choose it again for a new code.`);
}

async function grants(config) {
  const all = [];
  let cursor;
  do {
    const page = await oauthRequest(config, cursor ? "grants?cursor=" + encodeURIComponent(cursor) : "grants");
    all.push(...page.grants);
    if (page.cursor && page.cursor <= (cursor ?? "")) throw new Error("Invalid OAuth grant cursor.");
    cursor = page.cursor;
  } while (cursor);
  return all;
}
