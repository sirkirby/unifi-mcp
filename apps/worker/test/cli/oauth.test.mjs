import { it } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync, rmSync, cpSync, symlinkSync, existsSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../../", import.meta.url));
const origin = "https://relay.example.com";
const status = "GET /api/oauth/status";
const enable = "POST /api/oauth/enable";
const disable = "POST /api/oauth/disable";
const location = "POST /api/locations/token";

function fixture(t, { enabled = false, configured = true } = {}) {
  const dir = mkdtempSync(join(tmpdir(), "worker-cli-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  for (const name of ["bin", "src", "package.json", "worker/wrangler.toml"]) {
    cpSync(join(root, name), join(dir, name), { recursive: true });
  }
  symlinkSync(join(root, "node_modules"), join(dir, "node_modules"), "junction");
  const file = join(dir, "config.json");
  const id = randomUUID().replaceAll("-", "");
  const original = randomUUID();
  const code = randomUUID();
  const initial = { config_version: 2, worker_name: "relay", worker_url: origin, custom_domain: "relay.example.com",
    agent_token: randomUUID(), admin_token: original, locations: [], observability: false,
    oauth: { enabled, public_origin: origin, kv_namespace_id: enabled ? id : null } };
  const save = config => writeFileSync(file, JSON.stringify(config), { mode: 0o600 });
  if (configured) save(initial);
  function run(args, overrides = {}) {
    const eventsFile = join(dir, "events");
    writeFileSync(eventsFile, "");
    const result = spawnSync(process.execPath, ["--import", new URL("./mock-deployment.mjs", import.meta.url).href,
      "bin/cli.mjs", ...args.split(" "), "--non-interactive"], {
      cwd: dir, encoding: "utf8", timeout: 10000, env: {
        HOME: dir, UNIFI_MCP_WORKER_CONFIG_DIR: dir,
        TEST_SCENARIO: JSON.stringify({ id, origin, original, code, enabled, ...overrides }),
      },
    });
    const calls = readFileSync(eventsFile, "utf8").trim().split("\n").filter(Boolean).map(line => JSON.parse(line));
    return { calls, steps: calls.map(c => c.step), exit: result.status, stdout: result.stdout, stderr: result.stderr,
      config: existsSync(file) ? JSON.parse(readFileSync(file)) : null };
  }
  return { run, id, code, initial, save };
}

function bound(result, id) {
  const toml = result.calls.find(c => c.step === "deploy")?.toml || "";
  for (const value of [id, 'binding = "OAUTH_KV"', 'OAUTH_PUBLIC_ORIGIN = "' + origin + '"', "global_fetch_strictly_public"]) {
    assert.ok(toml.includes(value));
  }
}

for (const fail of ["deploy", enable]) {
  it("resumes enable after interruption at " + fail, t => {
    const { run, id } = fixture(t);
    const first = run("oauth enable", { fail });
    assert.equal(first.exit, 1);
    assert.equal(first.config.oauth.kv_namespace_id, id);
    assert.equal(first.calls.find(c => c.step === "deploy").oauth.kv_namespace_id, id);
    const retry = run("oauth enable");
    assert.equal(retry.exit, 0);
    assert.deepEqual(retry.steps, ["deploy", enable]);
    bound(retry, id);
    assert.equal(retry.config.oauth.enabled, true);
    assert.ok(retry.stdout.includes(origin + "/oauth/mcp") && retry.stdout.includes("oauth pair"));
  });
}

it("closes the deployment before removing the binding and reuses the namespace", t => {
  const { run, id } = fixture(t, { enabled: true });
  const refused = run("oauth disable", { fail: disable });
  assert.deepEqual(refused.steps, [disable]);
  assert.equal(refused.config.oauth.enabled, true);
  const interrupted = run("oauth disable", { fail: "deploy" });
  assert.deepEqual(interrupted.steps, [disable, "deploy"]);
  assert.equal(interrupted.config.oauth.enabled, false);
  assert.equal(interrupted.config.oauth.kv_namespace_id, id);
  assert.doesNotMatch(interrupted.calls[1].toml, /OAUTH_/);
  assert.equal(run("oauth disable").exit, 0);
  bound(run("oauth enable"), id);
});

it("prints a read-only pairing once without persisting it, and supports scoped writes", t => {
  const { run, code } = fixture(t, { enabled: true });
  const result = run("oauth pair");
  assert.equal(result.exit, 0);
  assert.equal(result.calls[0].body.read_only, true);
  assert.ok(result.calls[0].authorized && result.calls[0].origin === origin);
  assert.equal(result.stdout.split(code).length, 2);
  assert.ok(!JSON.stringify(result.config).includes(code) && !result.stderr.includes(code));
  for (const label of ["ChatGPT", "Claude", "expir", origin + "/oauth/mcp"]) assert.ok(result.stdout.includes(label));
  const write = run("oauth pair --allow-writes --locations home,office --name test");
  assert.deepEqual(write.calls[0].body, { name: "test", read_only: false, locations: ["home", "office"] });
  assert.equal(run("oauth pair --locations ,").exit, 1);
  assert.ok(!run("oauth pair", { httpError: 400 }).stderr.includes(code));
});

it("paginates grants with only public fields and passes the revoke positional", t => {
  const { run, code } = fixture(t, { enabled: true });
  const list = run("oauth grants");
  assert.deepEqual(list.steps, ["GET /api/oauth/grants", "GET /api/oauth/grants?cursor=next"]);
  for (const field of ["first", "second", "client.example", "home", "active", "1970", "read-only"]) assert.ok(list.stdout.includes(field));
  assert.ok(!list.stdout.includes(code));
  const key = randomUUID();
  assert.deepEqual(run("oauth revoke " + key).steps, ["DELETE /api/oauth/grants/" + key]);
  assert.equal(run("oauth revoke").exit, 1);
});

it("distinguishes deployed counts, disagreement and unreachable status", t => {
  const { run } = fixture(t);
  const state = run("oauth status", { enabled: true });
  assert.match(state.stdout, /local.*off/i);
  assert.match(state.stdout, /deployed.*on/i);
  assert.match(state.stdout, /disagree/i);
  assert.match(run("status", { enabled: true }).stdout, /active.?.?3/i);
  assert.match(run("status", { fail: status }).stdout, /OAuth.*unknown/i);
});

for (const cmd of ["upgrade", "observability --enable", "install --force", "install"]) {
  it(cmd + " preserves OAuth across deployment", t => {
    const { run, id, initial, save } = fixture(t, { enabled: true });
    if (cmd === "install") save({ ...initial, setup_incomplete: true, _resume_step: "deploy" });
    const result = run(cmd);
    assert.equal(result.exit, 0);
    bound(result, id);
    assert.equal(result.config.oauth.kv_namespace_id, id);
    if (cmd === "install --force") {
      assert.equal(result.steps[0], status);
      assert.equal(result.calls.find(c => c.step === location).old, true);
    }
  });
}

it("keeps the original identity until a forced install finishes, including resume", t => {
  const { run, id, initial } = fixture(t, { enabled: true });
  const interrupted = run("install --force", { fail: location });
  assert.equal(interrupted.exit, 1);
  assert.ok(interrupted.config.admin_token === initial.admin_token);
  assert.equal(interrupted.config.oauth.kv_namespace_id, id);
  const resumed = run("install");
  assert.equal(resumed.exit, 0);
  assert.deepEqual(resumed.steps, [location]);
  assert.equal(resumed.config.oauth.kv_namespace_id, id);
  assert.ok(resumed.config.admin_token !== initial.admin_token);
});

for (const cmd of ["upgrade", "install --force"]) {
  it(cmd + " refuses to guess remote OAuth state without local config", t => {
    const { run, initial } = fixture(t, { configured: false });
    const args = cmd + " --worker-name relay --worker-url " + origin + " --admin-token " + initial.admin_token;
    for (const scenario of [{ enabled: true }, { fail: status }, { httpError: 404 }]) {
      const result = run(args, scenario);
      assert.equal(result.exit, 1);
      assert.deepEqual(result.steps, [status]);
      assert.match(result.stderr, /OAuth/);
    }
    const off = run(args);
    assert.equal(off.exit, 0);
    assert.doesNotMatch(off.calls.find(c => c.step === "deploy").toml, /OAUTH_/);
  });
}

it("upgrades a legacy install without adding bindings", t => {
  const { save, run, initial } = fixture(t);
  const { oauth, ...legacy } = initial;
  save({ ...legacy, config_version: 1 });
  const result = run("upgrade");
  assert.equal(result.exit, 0);
  assert.doesNotMatch(result.calls.find(c => c.step === "deploy").toml, /OAUTH_/);
  assert.equal(result.config.config_version, 2);
});

it("destroys the worker first and keeps config until namespace deletion succeeds", t => {
  const { run, id } = fixture(t, { enabled: true });
  assert.ok(run("destroy", { fail: "delete" }).config);
  const interrupted = run("destroy", { fail: "namespace delete" });
  assert.equal(interrupted.exit, 1);
  assert.equal(interrupted.config.oauth.kv_namespace_id, id);
  const result = run("destroy");
  assert.deepEqual(result.steps, ["delete", "namespace delete"]);
  assert.ok(result.calls[1].args.includes(id));
  assert.equal(result.config, null);
});

it("keeps the namespace after a successful deploy interrupted before the enable call", t => {
  const { run, id } = fixture(t);
  const first = run("oauth enable", { stopAfterDeploy: true });
  assert.deepEqual(first.steps, ["namespace create", "deploy"]);
  assert.equal(first.config.oauth.kv_namespace_id, id);
  assert.equal(first.config.oauth.enabled, false);
  bound(run("upgrade"), id);
  const retry = run("oauth enable");
  assert.deepEqual(retry.steps, ["deploy", enable]);
  assert.equal(retry.config.oauth.enabled, true);
});

it("keeps the previous identity on unverified location responses and masks rotated secrets", t => {
  const { run, initial } = fixture(t, { enabled: true });
  const failed = run("install --force --observability", { invalidLocation: true });
  assert.equal(failed.exit, 1);
  assert.ok(failed.config.admin_token === initial.admin_token);
  const replacement = run("install");
  assert.equal(replacement.exit, 0);
  assert.equal(replacement.config.observability, true);
  for (const token of [replacement.config.admin_token, replacement.config.agent_token, replacement.config.locations[0].relay_token]) {
    assert.ok(!replacement.stdout.includes(token));
  }
});

it("refuses to replace an enabled deployment from a local config missing its namespace", t => {
  const { run } = fixture(t);
  const result = run("install --force", { enabled: true });
  assert.deepEqual(result.steps, [status]);
  assert.equal(result.exit, 1);
  assert.match(result.stderr, /namespace/);
});

it("rotates an agent token independently of OAuth", t => {
  const { run, initial } = fixture(t, { enabled: true });
  const result = run("rotate-tokens --token agent");
  assert.equal(result.exit, 0);
  assert.deepEqual(result.steps, ["AGENT_TOKEN"]);
  assert.deepEqual(result.config.oauth, initial.oauth);
});
