// src/commands/connect.mjs
import prompts from "prompts";
import chalk from "chalk";
import { loadConfig, publicOrigin, saveConfig } from "../lib/config.mjs";
import { checkRemoteOAuth, createHomeCode, deleteLocation, listLocations, oauthRequest } from "../lib/api.mjs";
import { BOTS } from "../lib/bots.mjs";
import { showError } from "../lib/display.mjs";
import { checkWranglerAuth, ensureWrangler } from "../lib/prerequisites.mjs";
import { deploy, deploymentOptions, login } from "../lib/wrangler.mjs";
import { configure as configureSignIn } from "./oauth.mjs";
import { run as install } from "./install.mjs";

export const IMAGE = "ghcr.io/sirkirby/unifi-mcp";
const HOUR_MS = 60 * 60 * 1000;
const POLL_MS = Number(process.env.UNIFI_MCP_WORKER_POLL_MS) || 3000;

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
  if (!config || config.setup_incomplete || config.pending_install) {
    console.log("\nYour bots reach your home through a small relay in your own Cloudflare account.");
    console.log("The free plan is enough. This sets it up.\n");
    if (!await confirm("Set up your relay now?")) throw new Stopped();
    await install({ connect: !config || config._for_connect === true });
    config = loadConfig();
    if (!config || config.setup_incomplete) throw new Error("The relay is not set up yet. Run connect again.");
  }
  if (!await knowsHomeCodes(config)) {
    if (!await confirm("Your relay needs an update for this. Update it now? Your connections keep working.")) throw new Stopped();
    await redeploy(config);
    for (let tries = 0; !await knowsHomeCodes(config); tries++) {
      if (tries === 10) throw new Error("The updated relay is not answering yet. Wait a minute, then run connect again.");
      await wait(POLL_MS);
    }
  }
  if (!config.oauth.enabled) {
    console.log("\nTurning on sign-in, so each bot needs a code from you before it can connect.");
    await configureSignIn(config, true, { quiet: true });
    config = loadConfig();
  }
  return config;
}

/** A name that is refused tells whether the route is there, and changes nothing. */
async function knowsHomeCodes(config) {
  return (await createHomeCode(publicOrigin(config), config.admin_token, "")).status !== "unsupported";
}

async function redeploy(config) {
  if (!await ensureWrangler()) throw new Error("Wrangler is required to update the relay.");
  if (!await checkWranglerAuth()) await login();
  await checkRemoteOAuth(config);
  await deploy(config.worker_name, deploymentOptions(config));
  config.last_upgraded = new Date().toISOString();
  saveConfig(config);
}

// -- 2. The home ----------------------------------------------------------------

async function homeReady(config) {
  const homes = await listLocations(publicOrigin(config), config.admin_token);
  const connected = homes.filter((home) => home.connected);
  if (connected.length) {
    console.log(`\nConnected: ${connected.map((home) => clean(home.location_name)).join(", ")}`);
    if (await confirm("Go straight to adding a bot? (No links another device)")) return true;
  }
  if (homes.length === 1 && !connected.length) {
    const [home] = homes;
    const waits = await ask({
      type: "select", message: `"${clean(home.location_name)}" is not connected right now.`,
      choices: [
        { title: "Wait for it (its setup is still going, or it is starting)", value: true },
        { title: "Get a new code to set up a device", value: false },
      ],
    });
    if (waits) {
      console.log("Waiting for your home to connect. Stop with Ctrl-C.");
      const url = publicOrigin(config);
      return confirmHome(config, home, await waitForHome(url, config.admin_token, home.location_name, home, Date.now() + HOUR_MS));
    }
  }
  return linkHome(config, homes);
}

async function linkHome(config, homes) {
  const url = publicOrigin(config);
  const offline = homes.filter((home) => !home.connected);
  const name = await ask({
    type: "text", message: "What should we call this home?",
    initial: homes.length === 1 && offline.length === 1 ? homes[0].location_name : "Home",
    validate: (value) => (value.trim() && value.length <= 128 ? true : "Give it a name of up to 128 characters"),
  });
  const before = homes.find((home) => home.location_name === name);
  if (before?.connected) {
    if (!await confirm(`"${clean(name)}" is connected now. Replace the device that runs it?`, false)) throw new Stopped();
  }
  const made = await createHomeCode(url, config.admin_token, name, Boolean(before));
  if (made.status === "exists") throw new Error("That home was added a moment ago. Run connect again.");
  if (made.status !== "created") throw new Error(`The relay did not make a home code: ${made.error}`);

  const until = new Date(made.expires_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  console.log(chalk.bold("\nOn the device that stays on at home (a Raspberry Pi, NAS or mini PC with Docker), run:\n"));
  console.log(chalk.cyan(`  docker run -d --name unifi-mcp --restart unless-stopped -v unifi-mcp:/config ${IMAGE}`));
  console.log(chalk.cyan("  docker exec -it unifi-mcp setup"));
  console.log("\nWhen it asks for your home code, paste this whole line:\n");
  console.log(chalk.yellow.bold(`  ${new URL(url).host}/#${made.code}`));
  console.log(`\nIt works once, until ${until}. Give it only to that device.`);
  console.log("Waiting for your home to connect. You can leave this open, or stop with Ctrl-C and run connect again later.");

  return confirmHome(config, before, await waitForHome(url, config.admin_token, name, before, made.expires_at));
}

async function confirmHome(config, before, home) {
  if (!home) {
    console.log("\nYour home has not connected yet. If setup is still going, let it finish, then run connect again.");
    return false;
  }
  // Anyone who saw the code could have used it first, so the person checks the device itself.
  if (await confirm(`"${clean(home.location_name)}" connected. Does your device say "Connected"?`)) return true;
  if (before) {
    console.log("Then another device is using this home. Run connect again now and replace it: that disconnects it.");
  } else {
    await deleteLocation(publicOrigin(config), config.admin_token, home.location_id);
    console.log("Then another device used your code. It has been disconnected and removed. Run connect again for a new code.");
  }
  return false;
}

async function waitForHome(url, adminToken, name, before, expiresAt) {
  // A home that is being replaced is connected already: wait for the old device to go first.
  let away = !before?.connected;
  while (Date.now() < expiresAt) {
    await wait(POLL_MS);
    const homes = await listLocations(url, adminToken).catch(() => null);
    if (!homes) continue; // This computer lost its connection for a moment.
    const home = homes.find((row) => (before ? row.location_id === before.location_id : row.location_name === name));
    if (!home?.connected) away = true;
    else if (away) return home;
  }
  return null;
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
  const known = new Set((await grants(config)).map((grant) => grant.key));
  const connector = `${config.oauth.public_origin}/oauth/mcp`;
  const pairing = await oauthRequest(config, "pairings", "POST", { name, read_only: looks });

  console.log(chalk.bold(`\nAdd it to ${clean(name)}:\n`));
  bot.steps(chalk.cyan(connector)).forEach((step, index) => console.log(`  ${index + 1}. ${step}`));
  const next = bot.steps("").length + 1;
  console.log(`  ${next}. Your browser opens your relay's sign-in page. Check that the address starts with ${config.oauth.public_origin}`);
  console.log(`  ${next + 1}. Paste this code there, choose Review access, check it, then Approve:\n`);
  console.log(chalk.yellow.bold(`       ${pairing.code}`));
  console.log("\nThe code works once, for 10 minutes. Paste it only on that page, never into a chat. Waiting...");

  while (Date.now() < pairing.expires_at + 60_000) {
    await wait(POLL_MS);
    const now = await grants(config).catch(() => []);
    if (now.some((grant) => !known.has(grant.key) && grant.state === "active" && grant.name === name)) {
      console.log(chalk.green(`\n${clean(name)} is connected${looks ? " and can only look" : ""}.`));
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
