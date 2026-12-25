import { it } from "node:test";
import assert from "node:assert/strict";
import { cpSync, existsSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const { isLater } = await import("../../src/lib/version.mjs");
const root = fileURLToPath(new URL("../../", import.meta.url));
const origin = "https://unifi-mcp-relay.example.workers.dev";
const homeCode = "HOME-ABCD-EFGH-IJKL-MNOP";
const botCode = "ZZZZ-YYYY-XXXX-WWWW";
const [GROK, CLAUDE] = [0, 1];
const [ONLY_LOOK, ORDINARY, EVERYTHING] = ["look", "change", "disrupt"];

const ACCOUNTS = [{ id: "acc-1", name: "Mine" }, { id: "acc-2", name: "Work" }];

function connect(t, scenario, { installed = true, signIn = true, saved = {}, command = "connect" } = {}) {
  const dir = mkdtempSync(join(tmpdir(), "worker-connect-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  for (const name of ["bin", "src", "package.json", "worker/wrangler.toml"]) cpSync(join(root, name), join(dir, name), { recursive: true });
  symlinkSync(join(root, "node_modules"), join(dir, "node_modules"), "junction");
  const file = join(dir, "config.json");
  if (installed) {
    writeFileSync(file, JSON.stringify({
      config_version: 2, worker_name: "unifi-mcp-relay", worker_url: origin, custom_domain: null, agent_token: "SENTINEL-agent",
      admin_token: "SENTINEL-admin", locations: [], observability: false,
      oauth: { enabled: signIn, public_origin: origin, kv_namespace_id: signIn ? "f".repeat(32) : null }, ...saved,
    }), { mode: 0o600 });
  }
  writeFileSync(join(dir, "events"), "");
  const result = spawnSync(process.execPath, ["--import", new URL("./mock-relay.mjs", import.meta.url).href, "bin/cli.mjs", ...command.split(" ")], {
    cwd: dir, encoding: "utf8", timeout: 20000, env: {
      HOME: dir, UNIFI_MCP_WORKER_CONFIG_DIR: dir, UNIFI_MCP_WORKER_POLL_MS: "1", UNIFI_MCP_WORKER_WAIT_MS: "400",
      TEST_SCENARIO: JSON.stringify({
        origin, homeCode, botCode, id: "e".repeat(32), admin: installed ? "SENTINEL-admin" : null,
        accounts: ACCOUNTS.slice(0, 1), relayIn: ["acc-1", "acc-2"], storageIn: ["acc-1", "acc-2"], locations: [], signIn, ...scenario,
      }),
    },
  });
  const all = readFileSync(join(dir, "events"), "utf8").trim().split("\n").filter(Boolean).map((line) => JSON.parse(line));
  const events = all.filter((e) => e.step !== "looks in");
  const config = existsSync(file) ? JSON.parse(readFileSync(file)) : null;
  // No token of the relay's is ever shown, whatever happened, and no code is ever saved.
  for (const secret of ["SENTINEL", config?.admin_token, config?.agent_token].filter(Boolean)) {
    assert.ok(!(result.stdout + result.stderr).includes(secret), "a token was shown");
  }
  for (const code of [homeCode, botCode]) assert.ok(!JSON.stringify(config).includes(code), "a code was saved");
  return { ...result, events, steps: events.map((e) => e.step), config, body: (step) => events.findLast((e) => e.step === step)?.body };
}
const home = (connected, location_name = "Cabin") => ({ location_id: "old", location_name, connected });
const YES = true, NO = false;
const BOT = [GROK, ONLY_LOOK, NO];
const linked = { usedAt: 3, connectsAt: 5, signsInAt: 2 };

it("goes from nothing to a connected bot", (t) => {
  const run = connect(t, { answers: [YES, "Home", YES, ...BOT], relayIn: [], ...linked }, { installed: false, signIn: false });
  assert.equal(run.status, 0, run.stderr);
  assert.deepEqual(run.steps.filter((step) => step !== "GET /api/oauth/status"), ["deploy", "secret AGENT_TOKEN", "secret ADMIN_TOKEN", "deploy",
    "POST /api/oauth/enable", "POST /api/home-codes", "POST /api/home-codes/link-2/confirm", "POST /api/oauth/pairings"]);
  assert.ok(run.stdout.includes("docker run -d --name unifi-mcp --restart unless-stopped -p 8443:8443 -v unifi-mcp:/config ghcr.io/sirkirby/unifi-mcp\n"));
  assert.ok(run.stdout.includes("https://<device address>:8443\n"));
  assert.ok(run.stdout.includes(`unifi-mcp-relay.example.workers.dev/#${homeCode}`));
  assert.ok(run.stdout.includes(`${origin}/oauth/mcp`) && run.stdout.includes(botCode));
  assert.ok(run.stdout.includes(`starts with exactly ${origin}/\n`), "the slash ends the host name");
  assert.deepEqual(run.body("POST /api/oauth/pairings"), { name: "Grok Bot", read_only: true });
  assert.match(run.stdout, /Grok Bot is connected and can only look/);
  assert.equal(run.config.oauth.enabled, true);
  assert.equal(run.config.account_id, "acc-1");
  assert.deepEqual(run.config.locations.map((l) => [l.location_id, l.location_name, l.relay_token]), [["new", "Home", undefined]]);
  assert.ok(!JSON.stringify(run.config).includes("_resume_step") && !run.config.setup_incomplete && !run.config.pending_home);
});

it("waits while Cloudflare still answers with the version before", (t) => {
  const run = connect(t, { answers: [YES, "Home", YES, ...BOT], relayIn: [], ...linked, lag: 9 }, { installed: false, signIn: false });
  assert.match(run.stdout, /still switching to the new version/);
  assert.match(run.stdout, /Grok Bot is connected/, run.stderr);
  const never = connect(t, { answers: [YES], relayIn: [], lag: 999 }, { installed: false, signIn: false });
  assert.match(never.stderr, /run the same command again/);
  assert.equal(never.config.oauth.enabling, true, "the next run carries on");
});

it("rides out a relay that restarts between steps", (t) => {
  const run = connect(t, { answers: [YES, "Home", YES, ...BOT], relayIn: [], ...linked, restarts: 3 }, { installed: false, signIn: false });
  assert.match(run.stdout, /Grok Bot is connected/, run.stderr);
  const remove = (state) => connect(t, { answers: [], ...state }, {
    command: "remove-location --non-interactive --yes --location-name Cabin", saved: { locations: [{ location_name: "Cabin", location_id: "old" }] },
  });
  for (const state of [{ restarts: 2 }, { unknown: 2 }]) {
    const removed = remove(state);
    assert.match(removed.stdout, /Removed "Cabin"/, removed.stderr);
  }
  assert.match(remove({ unknown: 99 }).stderr, /not reachable yet/);
  assert.match(remove({ cannotRemove: true }).stderr, /cannot remove locations yet/);
});

it("changes nothing when the account has a relay this computer does not know", (t) => {
  const run = connect(t, { answers: [YES], taken: true }, { installed: false });
  assert.equal(run.status, 1);
  assert.match(run.stderr, /Run connect on the computer that set it up/);
  assert.deepEqual([run.steps, run.config], [[], null]);
});

it("does not pick up an ordinary install that stopped halfway", (t) => {
  for (const saved of [{ setup_incomplete: true, _resume_step: "secrets" }, { pending_install: { _resume_step: "location" } }]) {
    const run = connect(t, { answers: [] }, { saved });
    assert.equal(run.status, 1);
    assert.match(run.stderr, /Finish it with 'unifi-mcp-worker install'/);
    assert.deepEqual(run.steps, []);
  }
});

it("adds a bot straight away when a home is connected", (t) => {
  const run = connect(t, { answers: [YES, CLAUDE, EVERYTHING, YES, ...BOT], locations: [home(true)], signsInAt: 2 });
  assert.deepEqual(run.steps, ["POST /api/oauth/pairings", "POST /api/oauth/pairings"]);
  assert.deepEqual(run.events[0].body, { name: "Claude", read_only: false });
  assert.match(run.stdout, /Claude is connected\.\n[\s\S]*Grok Bot is connected and can only look/);
  assert.deepEqual(run.config.locations.map((l) => l.location_id), ["old"], "status and remove-location know the home");
});

it("updates an older relay only when told to, and in the account it was told", (t) => {
  const old = { old: true, locations: [home(true)], signsInAt: 2, accounts: ACCOUNTS };
  const yes = connect(t, { ...old, answers: [1, YES, YES, ...BOT] });
  assert.deepEqual(yes.events.filter((e) => e.step === "deploy").map((e) => e.account), ["acc-2"]);
  assert.equal(yes.config.account_id, "acc-2");
  assert.match(yes.stdout, /Grok Bot is connected/);

  const no = connect(t, { ...old, answers: [1, NO] });
  assert.ok(!no.steps.includes("deploy"));

  const saved = connect(t, { ...old, answers: [YES, YES, ...BOT] }, { saved: { account_id: "acc-2" } });
  assert.deepEqual(saved.events.filter((e) => e.step === "deploy").map((e) => e.account), ["acc-2"], "not asked again");

  const elsewhere = connect(t, { ...old, answers: [] }, { saved: { account_id: "acc-9" } });
  assert.match(elsewhere.stderr, /not in a Cloudflare account this sign-in can reach/);
  const unknown = connect(t, { ...old, accounts: null, answers: [] }, { saved: { account_id: "acc-2" } });
  assert.match(unknown.stderr, /nothing was deployed/);
  const neither = connect(t, { ...old, relayIn: [], answers: [] });
  assert.match(neither.stderr, /not in a Cloudflare account/);
  const unsure = connect(t, { ...old, relayIn: [], lookupFails: true, answers: [] });
  assert.match(unsure.stderr, /did not say whether/);
  for (const run of [elsewhere, unknown, neither, unsure]) assert.ok(!run.steps.includes("deploy"));
  const onlyOne = connect(t, { ...old, relayIn: ["acc-2"], answers: [YES, YES, ...BOT] });
  assert.deepEqual(onlyOne.events.filter((e) => e.step === "deploy").map((e) => e.account), ["acc-2"], "found, not asked");

  const slow = connect(t, { ...old, answers: [1, YES, YES, ...BOT], updating: 3 });
  assert.match(slow.stdout, /Grok Bot is connected/, "a relay that is still restarting is waited for");
});

it("keeps every later command in the relay's own account", (t) => {
  for (const command of ["upgrade --non-interactive", "oauth enable"]) {
    const run = connect(t, { answers: [], accounts: ACCOUNTS }, { command, saved: { account_id: "acc-2" } });
    assert.deepEqual(run.events.filter((e) => e.step === "deploy").map((e) => e.account), ["acc-2"], run.stderr);
  }
});

it("tells the relay's account from another with the same name by its storage", (t) => {
  const old = { old: true, locations: [home(true)], signsInAt: 2, accounts: ACCOUNTS };
  const run = connect(t, { ...old, storageIn: ["acc-2"], answers: [YES, YES, ...BOT] });
  assert.deepEqual(run.events.filter((e) => e.step === "deploy").map((e) => e.account), ["acc-2"]);
  const none = connect(t, { ...old, storageIn: [], answers: [] });
  assert.match(none.stderr, /not in a Cloudflare account/);
  assert.ok(!none.steps.includes("deploy"));
});

it("carries on a stopped setup in the account it started in", (t) => {
  const halfway = {
    setup_incomplete: true, _resume_step: "secrets", _for_connect: true, _location_name: "Home", account_id: "acc-2",
  };
  const run = connect(t, { answers: [YES, "Home", YES, ...BOT], accounts: ACCOUNTS, ...linked }, { signIn: false, saved: halfway });
  assert.match(run.stdout, /Grok Bot is connected/, run.stderr);
  const accounts = run.events.filter((e) => e.step === "deploy" || e.step.startsWith("secret")).map((e) => e.account);
  assert.deepEqual([...new Set(accounts)], ["acc-2"]);
  assert.equal(run.config.account_id, "acc-2");
});

it("asks before turning sign-in on for a relay that is already running", (t) => {
  const no = connect(t, { answers: [NO] }, { signIn: false });
  assert.deepEqual(no.steps, []);
  assert.equal(no.config.oauth.enabled, false);
  const yes = connect(t, { answers: [YES, YES, ...BOT], locations: [home(true)], signsInAt: 2 }, { signIn: false });
  assert.equal(yes.steps.filter((step) => step === "deploy").length, 1);
  assert.match(yes.stdout, /Grok Bot is connected/);
});

it("says when a second home would cut bots off from the first", (t) => {
  const unnamed = { ...home(true), consoles: [{ console: "Cabin", identity_recorded: false }, { console: "x", identity_recorded: true }] };
  const stopped = connect(t, { answers: [NO, "Lake", NO], locations: [unnamed], ...linked });
  assert.match(stopped.stdout, /Your bots would stop working with "Cabin"/);
  assert.ok(!stopped.steps.includes("POST /api/home-codes"), "no code was made");
  const anyway = connect(t, { answers: [NO, "Lake", YES, YES, ...BOT], locations: [unnamed], ...linked });
  assert.deepEqual(anyway.body("POST /api/home-codes"), { location_name: "Lake", replace: false });
  // Nothing to say when the first home has names, is being replaced, or the relay does not tell.
  for (const [first, answers] of [
    [{ ...unnamed, consoles: [{ console: "cabin", identity_recorded: true }] }, [NO, "Lake", YES, ...BOT]],
    [unnamed, [NO, "Cabin", YES, YES, ...BOT]],
    [home(true), [NO, "Lake", YES, ...BOT]],
  ]) {
    const run = connect(t, { answers, locations: [first], ...linked });
    assert.ok(!run.stdout.includes("would stop working"));
    assert.ok(run.steps.includes("POST /api/home-codes"), run.stdout);
  }
});

it("replaces a home only when told to, connected or not", (t) => {
  for (const connected of [true, false]) {
    const no = connect(t, { answers: [NO, "Cabin", NO], locations: [home(connected)] });
    assert.ok(!no.events.some((e) => e.body?.replace), "nothing was replaced");
    const yes = connect(t, { answers: [NO, "Cabin", YES, YES, ...BOT], locations: [home(connected)], ...linked });
    assert.equal(yes.body("POST /api/home-codes").replace, true);
    assert.match(yes.stdout, /Grok Bot is connected/);
  }
});

it("does not take the old device for the new one", (t) => {
  const run = connect(t, { answers: [NO, "Cabin", YES], locations: [home(true)] });
  assert.match(run.stdout, /has not connected yet/);
  assert.ok(!run.steps.includes("POST /api/oauth/pairings"));
  assert.equal(run.config.pending_home.id, "link-2", "the next run picks it up");
});

it("finds the home by the code it used, whatever the device calls itself", (t) => {
  const run = connect(t, { answers: ["Home", YES, ...BOT], ...linked, callsItself: "Garage" });
  assert.match(run.stdout, /Grok Bot is connected/);
  assert.equal(run.config.locations[0].location_name, "Garage");
});

it("refuses a device that is not yours", (t) => {
  for (const [answers, locations] of [[["Home", NO], []], [[NO, "Cabin", YES, NO], [home(false)]]]) {
    const run = connect(t, { answers, locations, ...linked });
    assert.ok(run.steps.includes("POST /api/home-codes/link-2/reject"));
    assert.ok(!run.steps.some((step) => step.endsWith("/confirm") || step.endsWith("/pairings")));
    assert.match(run.stdout, /never reached your bots/);
    assert.equal(run.config.pending_home, undefined);
  }
});

it("trusts a device only on an explicit yes", () => {
  const source = readFileSync(join(root, "src/connect/home.mjs"), "utf8");
  assert.match(source, /Does its page say "Connected"\?`, false\)/, "Enter alone must not let a device through");
});

it("asks about a held home first, even on a computer that never saw the code", (t) => {
  const held = (id, name) => ({ location_id: id, location_name: name, connected: true, awaiting_confirmation: "link-" + id });
  const [a, b] = [held("a", "Cabin"), held("b", "Home")];
  const picked = connect(t, { locations: [a, b], answers: [b, YES, ...BOT], signsInAt: 2 });
  assert.deepEqual(picked.steps, ["POST /api/home-codes/link-b/confirm", "POST /api/oauth/pairings"]);
  const refused = connect(t, { locations: [a], answers: [a, NO] });
  assert.deepEqual(refused.steps, ["POST /api/home-codes/link-a/reject"]);
  const later = connect(t, { locations: [a, home(true, "Home")], answers: [null, YES, ...BOT], signsInAt: 2 });
  assert.deepEqual(later.steps, ["POST /api/oauth/pairings"], "left alone, and still held");
  assert.doesNotMatch(later.stdout, /Connected: .*Cabin/);

  const own = connect(t, { locations: [a, b], answers: [YES, ...BOT], signsInAt: 2 }, { saved: { pending_home: { id: "link-b", location_name: "Home" } } });
  assert.equal(own.steps[0], "POST /api/home-codes/link-b/confirm", "its own code comes before another home's");
});

it("says so when the home was changed before it was confirmed", (t) => {
  for (const answer of [YES, NO]) {
    const run = connect(t, { answers: ["Home", answer], ...linked, changedMeanwhile: true });
    assert.match(run.stdout, /changed another way in the meantime/);
    assert.doesNotMatch(run.stdout, /has been disconnected/, "never said when it did not happen");
    assert.ok(!run.steps.includes("POST /api/oauth/pairings"));
  }
});

const pending = { saved: { pending_home: { id: "link-1", location_name: "Home" } } };
it("keeps waiting for a code that is still good, or ends it before making a new one", (t) => {
  const link = { id: "link-1" };
  const waits = connect(t, { link, answers: [YES, YES, ...BOT], ...linked }, pending);
  assert.ok(!waits.steps.includes("POST /api/home-codes"));
  assert.match(waits.stdout, /Grok Bot is connected/);
  const fresh = connect(t, { link, answers: [NO, "Home", YES, ...BOT], ...linked }, pending);
  assert.deepEqual(fresh.steps.slice(0, 2), ["POST /api/home-codes/link-1/reject", "POST /api/home-codes"]);
  const gone = connect(t, { answers: ["Home", YES, ...BOT], ...linked }, pending);
  assert.match(gone.stdout, /Grok Bot is connected/, "a code the relay no longer knows is dropped");
});

it("says why a code stopped working", (t) => {
  for (const [codeEnds, words] of [["expired", /not used in time/], ["void", /changed another way/]]) {
    const run = connect(t, { answers: ["Home"], codeEnds });
    assert.match(run.stdout, words);
    assert.equal(run.config.pending_home, undefined);
  }
});

it("rides out a lost connection, and reports anything lasting", (t) => {
  const run = connect(t, { answers: ["Home", YES, ...BOT], ...linked, away: [1, 2, 4] });
  assert.match(run.stdout, /Grok Bot is connected/);
  for (const answers of [["Home"], [YES, GROK, ONLY_LOOK]]) {
    const broken = connect(t, { answers, breaksAt: 2, locations: answers.length > 1 ? [home(true)] : [] });
    assert.equal(broken.status, 1);
    assert.match(broken.stderr, /HTTP 403/);
    assert.ok(!broken.stderr.includes(homeCode), "an answer is never put in an error");
  }
});

it("says so when a bot never signs in", (t) => {
  for (const ends of [{ botExpires: -59_900 }, { pairingEnds: "expired" }, { pairingEnds: "void" }, { pairingEnds: "gone", botExpires: -1 }]) {
    const run = connect(t, { answers: [YES, CLAUDE, ONLY_LOOK, NO], locations: [home(true)], ...ends });
    assert.equal(run.status, 0, run.stderr);
    assert.match(run.stdout, /has not signed in, and the code no longer works/);
  }
  const waited = { locations: [home(true)], botExpires: -59_900 };
  const approved = connect(t, { ...waited, answers: [YES, CLAUDE, EVERYTHING, NO], signsInAt: 1, grantStays: "pending" });
  assert.ok(approved.steps.includes("POST /api/oauth/pairings/pairing-1/end"), "approved late: closed before it is called a failure");
  assert.match(approved.stdout, /has not signed in/);
  const justInTime = connect(t, { ...waited, answers: [YES, CLAUDE, EVERYTHING, NO], finishesLate: true });
  assert.match(justInTime.stdout, /Claude is connected/);
  assert.doesNotMatch(justInTime.stdout, /has not signed in/);
  const unsure = connect(t, { ...waited, answers: [YES, CLAUDE, EVERYTHING, NO], unreachableAtEnd: true });
  assert.match(unsure.stdout, /Could not tell whether Claude finished signing in/);
  assert.doesNotMatch(unsure.stdout, /has not signed in/);
  const early = connect(t, { answers: [YES, CLAUDE, ONLY_LOOK], locations: [home(true)], pairingEnds: "gone" });
  assert.equal(early.status, 1, "a code that vanishes before its time is a fault, not an expiry");
});

it("stops cleanly at any question", (t) => {
  for (const answers of [["ctrl-c"], ["Home", "ctrl-c"], ["Home", YES, "ctrl-c"]]) {
    const run = connect(t, { answers, ...linked });
    assert.equal(run.status, 0, run.stderr);
    assert.match(run.stdout, /Stopped\. Run 'unifi-mcp-worker connect' again/);
  }
});

it("does not let a home's name move the cursor", (t) => {
  for (const connected of [true, false]) {
    const run = connect(t, { answers: ["ctrl-c"], locations: [home(connected, "x\u001b[2Jy")] });
    assert.ok(!(run.stdout + JSON.stringify(run.config)).includes("\u001b[2J"));
  }
});

it("explains a saved admin token the relay does not accept", (t) => {
  const run = connect(t, { answers: [], admin: "another" });
  assert.equal(run.status, 1);
  assert.match(run.stderr, /did not accept the saved admin token/);
});

const bots = [
  { key: "aaaa", name: "Old", state: "revoked", read_only: true, created_at: 1 },
  { key: "bbbb", name: "Grok\u001b[2J Bot", state: "active", read_only: true, created_at: 1 },
];

it("changes what a connected bot may do without a new sign-in", (t) => {
  const change = (answers, more = {}) => connect(t, { answers: [YES, ...answers], locations: [home(true)], grants: bots, ...more });
  const run = change(["change", 0, EVERYTHING, NO]);
  assert.equal(run.status, 0, run.stderr);
  assert.deepEqual(run.steps.filter((step) => step !== "GET /api/oauth/status"), ["PATCH /api/oauth/grants/bbbb"]);
  assert.deepEqual(run.body("PATCH /api/oauth/grants/bbbb"), { level: "disrupt" });
  assert.match(run.stdout, /can now do everything your home device allows, including what can disrupt or delete/);
  assert.ok(!run.stdout.includes("\u001b[2J Bot"), "a name cannot move the cursor");

  const ordinary = change(["change", 0, ORDINARY, NO]);
  assert.deepEqual(ordinary.body("PATCH /api/oauth/grants/bbbb"), { level: "change" });
  assert.match(ordinary.stdout, /can now look and make ordinary changes your home device allows[\s\S]*cannot do what may disrupt or delete/);

  const same = change(["change", 0, ONLY_LOOK, NO]);
  assert.deepEqual(same.body("PATCH /api/oauth/grants/bbbb"), { read_only: true }, "it may have changed elsewhere since it was listed");
  assert.match(same.stdout, /can only look now/);

  for (const level of [ORDINARY, EVERYTHING]) {
    const ignored = change(["change", 0, level], { ignoresChange: true });
    assert.equal(ignored.status, 1);
    assert.match(ignored.stderr, /did not confirm/);
    assert.doesNotMatch(ignored.stdout, /can now/);
  }
});

it("reaches the bots while no home is connected", (t) => {
  const run = connect(t, { answers: [YES, "change", 0, ONLY_LOOK, NO], locations: [home(false)], grants: bots });
  assert.match(run.stdout, /Not connected now: Cabin/);
  assert.deepEqual(run.body("PATCH /api/oauth/grants/bbbb"), { read_only: true });
});

it("asks for one number to know whether the relay can do what it needs", (t) => {
  // The relay and this version agree on it by hand, in two languages.
  const read = (file) => readFileSync(join(root, file), "utf8");
  const [, needs] = read("src/lib/api.mjs").match(/NEEDS_ADMIN_API = (\d+)/);
  const [, offers] = read("worker/src/types.ts").match(/ADMIN_API = (\d+)/);
  assert.equal(needs, offers);
  const old = connect(t, { answers: [], old: true, grants: bots }, { command: "oauth access bbbb look" });
  assert.equal(old.status, 1);
  assert.match(old.stderr, /too old for this.*upgrade/s);
});

it("never puts this version on a newer relay", (t) => {
  const newer = { version: "999.0.0", locations: [home(true)], signsInAt: 2 };
  const off = connect(t, { ...newer, answers: [YES, YES, ...BOT] }, { signIn: false });
  assert.equal(off.status, 1);
  assert.match(off.stderr, /newer version \(999\.0\.0\) than this command.*@latest/s);
  assert.ok(!off.steps.includes("deploy"));
  for (const command of ["upgrade --non-interactive", "oauth enable", "observability --enable --yes"]) {
    const run = connect(t, { ...newer, answers: [] }, { command });
    assert.equal(run.status, 1, command);
    assert.match(run.stderr, /newer version/, command);
    assert.ok(!run.steps.includes("deploy"), command);
  }
  const away = connect(t, { ...newer, statusAway: true, answers: [] }, { command: "upgrade --non-interactive" });
  assert.equal(away.status, 1, "a relay that cannot be asked is not replaced");
  assert.ok(!away.steps.includes("deploy"));
  const cutOff = connect(t, { ...newer, answers: [] }, { command: "oauth disable" });
  assert.deepEqual(cutOff.steps.filter((step) => !step.startsWith("GET")), ["POST /api/oauth/disable"], "bots are cut off all the same");
  assert.match(connect(t, { ...newer, answers: [YES, ...BOT] }).stdout, /Grok Bot is connected/, "it can still be used");
});

it("tells which of two releases came later", () => {
  for (const [a, b] of [["1.15.0", "1.14.9"], ["2.0.0", "1.99.99"], ["1.15.10", "1.15.9"], ["1.15.0", "1.15.0-rc.2"], ["1.15.0-rc.10", "1.15.0-rc.2"],
    ["1.15.0-rc.1", "1.14.9"]]) {
    assert.ok(isLater(a, b) && !isLater(b, a), `${a} after ${b}`);
  }
  for (const [a, b] of [["1.15.0", "1.15.0"], [undefined, "1.15.0"], ["x", "1.15.0"]]) assert.ok(!isLater(a, b));
});

it("waits for a relay Cloudflare does not know everywhere yet", (t) => {
  const run = connect(t, { answers: ["Home", YES, ...BOT], ...linked, unknown: 2, edgeAnswers: 2 });
  assert.equal(run.status, 0, run.stderr);
  assert.match(run.stdout, /Grok Bot is connected/);
});

it("changes a connection by its key from the command line", (t) => {
  const run = (command, more = {}) => connect(t, { answers: [], grants: bots, ...more }, { command });
  const look = run("oauth access bbbb look");
  assert.equal(look.status, 0, look.stderr);
  assert.deepEqual(look.body("PATCH /api/oauth/grants/bbbb"), { read_only: true });
  assert.match(look.stdout, /can only look now/);
  for (const level of [ORDINARY, EVERYTHING]) {
    for (const command of [`oauth access bbbb ${level}`, `oauth access bbbb --level ${level}`]) {
      assert.deepEqual(run(command).body("PATCH /api/oauth/grants/bbbb"), { level }, command);
    }
  }
  for (const wrong of ["oauth access", "oauth access bbbb", "oauth access bbbb all", "oauth access ../x look", "oauth access bbbb look more", "oauth revoke bbbb look",
    "oauth access bbbb look --level change", "oauth access bbbb --level all", "oauth grants --level look", "oauth pair --level all",
    "oauth pair --level change --allow-writes"]) {
    const refused = run(wrong);
    assert.equal(refused.status, 1, wrong);
    assert.deepEqual(refused.steps, [], wrong);
  }
  assert.match(run("oauth access aaaa look").stderr, /no active connection with that key/);
});

it("adds a bot that may make ordinary changes, and shows no code unless the relay says so too", (t) => {
  const adding = { answers: [YES, CLAUDE, ORDINARY, NO], locations: [home(true)], signsInAt: 2 };
  const run = connect(t, adding);
  assert.deepEqual(run.body("POST /api/oauth/pairings"), { name: "Claude", level: "change" });
  assert.match(run.stdout, /Claude is connected and can look and make ordinary changes/);
  const ignored = connect(t, { ...adding, ignoresChange: true });
  assert.equal(ignored.status, 1);
  assert.match(ignored.stderr, /did not confirm/);
  assert.ok(!ignored.stdout.includes(botCode));
});

it("keeps to what a relay with two choices can do", (t) => {
  const run = (command) => connect(t, { answers: [], grants: bots, twoChoices: true }, { command });
  assert.match(run("oauth access bbbb look").stdout, /can only look now/);
  assert.match(run("oauth pair").stdout, new RegExp(botCode));
  assert.match(run("oauth pair --allow-writes").stdout, new RegExp(botCode));
  for (const command of ["oauth access bbbb change", "oauth access bbbb disrupt", "oauth pair --level change"]) {
    const refused = run(command);
    assert.equal(refused.status, 1, command);
    assert.match(refused.stderr, /too old for this.*upgrade/s, command);
  }
  // connect brings the relay up to date before it offers anything.
  const updates = connect(t, { answers: [YES, YES, CLAUDE, ORDINARY, NO], locations: [home(true)], old: true, signsInAt: 2 });
  assert.equal(updates.status, 0, updates.stderr);
  assert.ok(updates.steps.indexOf("deploy") < updates.steps.indexOf("POST /api/oauth/pairings"));
});
