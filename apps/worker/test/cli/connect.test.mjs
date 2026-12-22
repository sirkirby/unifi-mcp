import { it } from "node:test";
import assert from "node:assert/strict";
import { cpSync, existsSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../../", import.meta.url));
const origin = "https://unifi-mcp-relay.example.workers.dev";
const homeCode = "HOME-ABCD-EFGH-IJKL-MNOP";
const botCode = "ZZZZ-YYYY-XXXX-WWWW";
const [GROK, CLAUDE] = [0, 1];
const ONLY_LOOK = true;

function connect(t, scenario, { installed = true, signIn = true } = {}) {
  const dir = mkdtempSync(join(tmpdir(), "worker-connect-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  for (const name of ["bin", "src", "package.json", "worker/wrangler.toml"]) cpSync(join(root, name), join(dir, name), { recursive: true });
  symlinkSync(join(root, "node_modules"), join(dir, "node_modules"), "junction");
  const file = join(dir, "config.json");
  if (installed) {
    writeFileSync(file, JSON.stringify({
      config_version: 2, worker_name: "unifi-mcp-relay", worker_url: origin, custom_domain: null, agent_token: "SENTINEL-agent",
      admin_token: "SENTINEL-admin", locations: [], observability: false,
      oauth: { enabled: signIn, public_origin: origin, kv_namespace_id: signIn ? "f".repeat(32) : null },
    }), { mode: 0o600 });
  }
  writeFileSync(join(dir, "events"), "");
  const result = spawnSync(process.execPath, ["--import", new URL("./mock-relay.mjs", import.meta.url).href, "bin/cli.mjs", "connect"], {
    cwd: dir, encoding: "utf8", timeout: 20000, env: {
      HOME: dir, UNIFI_MCP_WORKER_CONFIG_DIR: dir, UNIFI_MCP_WORKER_POLL_MS: "1",
      TEST_SCENARIO: JSON.stringify({
        origin, homeCode, botCode, id: "e".repeat(32), admin: installed ? "SENTINEL-admin" : null,
        locations: [], grants: [], signIn, ...scenario,
      }),
    },
  });
  const events = readFileSync(join(dir, "events"), "utf8").trim().split("\n").filter(Boolean).map((line) => JSON.parse(line));
  const config = existsSync(file) ? JSON.parse(readFileSync(file)) : null;
  // No token of the relay's is ever shown, whatever happened.
  for (const secret of ["SENTINEL", config?.admin_token, config?.agent_token].filter(Boolean)) {
    assert.ok(!(result.stdout + result.stderr).includes(secret), "a token was shown");
  }
  return { ...result, events, steps: events.map((e) => e.step), config, body: (step) => events.find((e) => e.step === step)?.body };
}
const home = (connected, location_name = "Cabin") => ({ location_id: "old", location_name, connected });

it("goes from nothing to a connected bot", (t) => {
  const run = connect(t, { answers: [true, "Home", true, GROK, ONLY_LOOK, false], arrives: 4, signsIn: 3 }, { installed: false, signIn: false });
  assert.equal(run.status, 0, run.stderr);
  assert.deepEqual(run.steps, ["deploy", "secret AGENT_TOKEN", "secret ADMIN_TOKEN", "POST /api/home-codes", "GET /api/oauth/status",
    "deploy", "POST /api/oauth/enable", "POST /api/home-codes", "POST /api/oauth/pairings"]);
  assert.deepEqual(run.events.filter((e) => e.step === "POST /api/home-codes").map((e) => e.body.location_name), ["", "Home"]);
  assert.ok(run.stdout.includes("docker run -d --name unifi-mcp --restart unless-stopped -v unifi-mcp:/config ghcr.io/sirkirby/unifi-mcp\n"));
  assert.ok(run.stdout.includes("docker exec -it unifi-mcp setup"));
  assert.ok(run.stdout.includes(`unifi-mcp-relay.example.workers.dev/#${homeCode}`));
  assert.ok(run.stdout.includes(`${origin}/oauth/mcp`) && run.stdout.includes(botCode));
  assert.deepEqual(run.body("POST /api/oauth/pairings"), { name: "Grok Bot", read_only: true });
  assert.match(run.stdout, /Grok Bot is connected and can only look/);
  assert.equal(run.config.oauth.enabled, true);
  assert.deepEqual(run.config.locations, []);
  assert.ok(!JSON.stringify(run.config).includes("_resume_step") && !run.config.setup_incomplete);
  for (const code of [homeCode, botCode]) assert.ok(!JSON.stringify(run.config).includes(code), "a code was saved");
});

it("changes nothing when the account has a relay this computer does not know", (t) => {
  const run = connect(t, { answers: [true], taken: true }, { installed: false });
  assert.equal(run.status, 1);
  assert.match(run.stderr, /Run connect on the computer that set it up/);
  assert.deepEqual([run.steps, run.config], [[], null]);
});

it("adds a bot straight away when a home is connected", (t) => {
  const run = connect(t, { answers: [true, CLAUDE, false, true, GROK, ONLY_LOOK, false], locations: [home(true)], signsIn: 2 });
  assert.deepEqual(run.steps, ["POST /api/home-codes", "POST /api/oauth/pairings", "POST /api/oauth/pairings"]);
  assert.deepEqual(run.body("POST /api/oauth/pairings"), { name: "Claude", read_only: false });
  assert.match(run.stdout, /Claude is connected\.\n[\s\S]*Grok Bot is connected and can only look/);
});

it("updates an older relay only when told to", (t) => {
  const yes = connect(t, { answers: [true, true, GROK, ONLY_LOOK, false], old: true, locations: [home(true)], signsIn: 2 });
  assert.equal(yes.steps.filter((step) => step === "deploy").length, 1);
  assert.match(yes.stdout, /Grok Bot is connected/);
  const no = connect(t, { answers: [false], old: true, locations: [home(true)] });
  assert.ok(!no.steps.includes("deploy"));
  assert.match(no.stdout, /Run 'unifi-mcp-worker connect' again/);
});

it("replaces a connected home only when told to, and waits for the old device to go", (t) => {
  const no = connect(t, { answers: [false, "Cabin", false], locations: [home(true)] });
  assert.ok(!no.events.some((e) => e.body?.replace), "nothing was replaced");

  const yes = connect(t, { answers: [false, "Cabin", true, true, GROK, ONLY_LOOK, false], locations: [home(true)], leaves: 5, arrives: 9, signsIn: 2 });
  assert.equal(yes.events.filter((e) => e.step === "POST /api/home-codes").at(-1).body.replace, true);
  assert.match(yes.stdout, /Grok Bot is connected/);

  const never = connect(t, { answers: [false, "Cabin", true], locations: [home(true)], leaves: -1, arrives: -1, expires: 60 });
  assert.match(never.stdout, /has not connected yet/, "the device that was there does not count");
  assert.ok(!never.steps.includes("POST /api/oauth/pairings"));
});

it("removes a home that turns out to be someone else's device", (t) => {
  const added = connect(t, { answers: ["Home", false], arrives: 3 });
  assert.ok(added.steps.includes("DELETE /api/locations/new"));
  assert.match(added.stdout, /another device used your code/);
  assert.ok(!added.steps.includes("POST /api/oauth/pairings"));

  const replaced = connect(t, { answers: [false, "Cabin", false], locations: [home(false)], arrives: 3 });
  assert.ok(!replaced.steps.some((step) => step.startsWith("DELETE")), "a home that was there before is not removed");
  assert.match(replaced.stdout, /another device is using this home/);
});

it("keeps waiting for a home whose setup is still going, without a new code", (t) => {
  const run = connect(t, { answers: [true, true, GROK, ONLY_LOOK, false], locations: [home(false)], waiting: "Cabin", arrives: 4, signsIn: 2 });
  assert.deepEqual(run.events.filter((e) => e.step === "POST /api/home-codes").map((e) => e.body.location_name), [""]);
  assert.match(run.stdout, /Grok Bot is connected/);
});

it("carries on when this computer loses its connection for a moment", (t) => {
  const run = connect(t, { answers: ["Home", true, GROK, ONLY_LOOK, false], arrives: 4, dropsOnce: true, signsIn: 2 });
  assert.match(run.stdout, /Grok Bot is connected/);
});

it("says so when a bot never signs in", (t) => {
  const run = connect(t, { answers: [true, GROK, ONLY_LOOK, false], locations: [home(true)], botExpires: -60_000 });
  assert.equal(run.status, 0);
  assert.match(run.stdout, /has not signed in, and the code has expired/);
});

it("stops cleanly at any question", (t) => {
  for (const answers of [["ctrl-c"], ["Home", "ctrl-c"], ["Home", true, "ctrl-c"]]) {
    const run = connect(t, { answers, arrives: 2 });
    assert.equal(run.status, 0, run.stderr);
    assert.match(run.stdout, /Stopped\. Run 'unifi-mcp-worker connect' again/);
  }
});

it("does not let a home's name move the cursor", (t) => {
  const run = connect(t, { answers: ["ctrl-c"], locations: [home(true, "x\u001b[2Jy")] });
  assert.ok(!run.stdout.includes("\u001b[2J"));
});

it("explains a saved admin token the relay does not accept", (t) => {
  const run = connect(t, { answers: [], admin: "another" });
  assert.equal(run.status, 1);
  assert.match(run.stderr, /did not accept the saved admin token/);
});
