// The bots: adding one with a pairing code, and changing what a connected one may do.
import chalk from "chalk";
import { listGrants, oauthRequest, patiently, setAccess, unlessBusy } from "../lib/api.mjs";
import { ask, confirm } from "../lib/ask.mjs";
import { BOTS } from "../lib/bots.mjs";
import { publicOrigin } from "../lib/config.mjs";
import { accessNow, clean } from "../lib/display.mjs";
import { POLL_MS, wait } from "../lib/wait.mjs";

export async function addBots(config) {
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
  const readOnly = await mayDo(nameOf(grant), grant.read_only);
  // Sent even when it matches what was listed: that may have changed on another computer since.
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
