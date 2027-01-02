// The home: linking a device to the relay with a one-time code.
import chalk from "chalk";
import {
  confirmHomeCode, createHomeCode, homeCodeStatus, listLocations, patiently, rejectHomeCode, unlessBusy,
} from "../lib/api.mjs";
import { Stopped, ask, confirm } from "../lib/ask.mjs";
import { publicOrigin, saveConfig } from "../lib/config.mjs";
import { clean } from "../lib/display.mjs";
import { POLL_MS, WAIT_MS, wait } from "../lib/wait.mjs";

const IMAGE = "ghcr.io/sirkirby/unifi-mcp";

/** Whether to go on to the bots: a home is connected and confirmed. */
export async function homeReady(config) {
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
        { title: "Wait for it (the device is still being set up)", value: true },
        { title: "Get a new code", value: false },
      ],
    })) return waitForHome(config, code.id);
    // The old code must be dead before there is another, or a device could still turn up with it.
    if (!await rejectHomeCode(config, code.id)) return changedSince(config);
    homes = await patiently(() => listLocations(config));
  }
  forgetCode(config);
  const known = homes.filter((home) => !home.awaiting_confirmation);
  if (known.length) {
    const connected = known.filter((home) => home.connected);
    connected.forEach((home) => remember(config, home));
    const list = (rows) => rows.map((home) => clean(home.location_name)).join(", ");
    console.log(connected.length ? `\nConnected: ${list(connected)}` : `\nNot connected now: ${list(known)}`);
    if (await confirm("Go straight to your bots? (No links another device)", connected.length > 0)) return true;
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
  console.log(chalk.cyan(`  docker run -d --name unifi-mcp --restart unless-stopped -p 8443:8443 -v unifi-mcp:/config ${IMAGE}`));
  console.log("\nThen open this in your browser, with that device's address in it, and follow the page:\n");
  console.log(chalk.cyan("  https://<device address>:8443"));
  console.log("\nYour browser warns you the first time, because the device signs its own certificate.");
  console.log("When the page asks for your home code, paste this whole line:\n");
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
  if (await confirm(`"${clean(home.location_name)}" connected. Does its page say "Connected"?`, false)) {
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
