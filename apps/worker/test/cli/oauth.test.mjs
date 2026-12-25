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
    assert.deepEqual(retry.steps, [status, "deploy", status, enable]);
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
  assert.deepEqual(interrupted.steps, [disable, status, "deploy"]);
  assert.equal(interrupted.config.oauth.enabled, false);
  assert.equal(interrupted.config.oauth.kv_namespace_id, id);
  assert.doesNotMatch(interrupted.calls[2].toml, /OAUTH_/);
  assert.equal(run("oauth disable").exit, 0);
  const reenabled = run("oauth enable", { enabled: false });
  assert.deepEqual(reenabled.steps, [status, "deploy", status, enable]);
  bound(reenabled, id);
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
  assert.deepEqual(run("oauth pair --level disrupt").calls[0].body, { read_only: false });
  assert.deepEqual(run("oauth pair --level change").calls[0].body, { level: "change" });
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
      assert.equal(result.calls.find(c => c.step === "ADMIN_TOKEN").old, true);
      assert.equal(result.calls.find(c => c.step === location).promoted, true);
    }
  });
}

it("promotes both secrets before requesting a location and resumes with the current credentials", t => {
  const { run, id, initial } = fixture(t, { enabled: true });
  const interrupted = run("install --force", { fail: location });
  assert.equal(interrupted.exit, 1);
  assert.ok(interrupted.config.admin_token !== initial.admin_token);
  assert.equal(interrupted.calls.at(-1).promoted, true);
  assert.equal("admin_token" in interrupted.config.pending_install, false);
  assert.equal("agent_token" in interrupted.config.pending_install, false);
  assert.equal(interrupted.config.oauth.kv_namespace_id, id);
  const current = interrupted.config.admin_token;
  const revoke = run("oauth revoke " + randomUUID(), { original: current });
  assert.equal(revoke.calls[0].authorized, true);
  const rotated = run("rotate-tokens --token admin").config.admin_token;
  const resumed = run("install", { original: rotated });
  assert.equal(resumed.exit, 0);
  assert.deepEqual(resumed.steps, [location]);
  assert.equal(resumed.config.oauth.kv_namespace_id, id);
  assert.equal(resumed.calls[0].authorized, true);
  assert.ok(resumed.config.admin_token === rotated);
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
  assert.deepEqual(first.steps, [status, "namespace list", "namespace create", "deploy"]);
  assert.equal(first.config.oauth.kv_namespace_id, id);
  assert.equal(first.config.oauth.enabled, false);
  bound(run("upgrade"), id);
  const retry = run("oauth enable");
  assert.deepEqual(retry.steps, [status, "deploy", status, enable]);
  assert.equal(retry.config.oauth.enabled, true);
});

it("keeps live credentials on unverified location responses and masks rotated secrets", t => {
  const { run, initial } = fixture(t, { enabled: true });
  const failed = run("install --force --observability", { invalidLocation: true });
  assert.equal(failed.exit, 1);
  assert.ok(failed.config.admin_token !== initial.admin_token);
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

const lookup = "A request to the Cloudflare API (/accounts/test/workers/scripts/relay/versions?deployable=true) failed.";

it("refuses a fresh install when the named Worker exists, even with no deployable versions", t => {
  const { run } = fixture(t, { configured: false });
  const result = run("install --worker-name relay");
  assert.deepEqual(result.steps, ["versions"]);
  assert.equal(result.exit, 1);
  assert.match(result.stderr, /restore.*config.*install --force.*--worker-url.*--admin-token/i);
  assert.equal(result.config, null);
});

it("requires a confirmed missing Worker for a fresh install", t => {
  const { run } = fixture(t, { configured: false });
  const result = run("install --worker-name relay", {
    origin: "https://relay.account.workers.dev",
    workerError: lookup + "\nThe specified script does not exist. [code: 10007]",
  });
  assert.equal(result.exit, 0);
  assert.deepEqual(result.steps, ["versions", "deploy", "AGENT_TOKEN", "ADMIN_TOKEN", location]);
  assert.ok(result.calls[0].args.join(" ").includes("--name relay"));
  assert.equal(result.config.oauth.enabled, false);
});

it("stops fresh install on inconclusive or unrelated Wrangler errors", t => {
  const { run } = fixture(t, { configured: false });
  for (const workerError of ["timeout", lookup + " Authentication error [code: 10000]", "unrelated [code: 10007]"]) {
    const result = run("install --worker-name relay", { workerError });
    assert.equal(result.exit, 1);
    assert.deepEqual(result.steps, ["versions"]);
  }
});

for (const cmd of ["upgrade", "observability --enable", "oauth enable"]) {
  it(cmd + " stops on a restored v1 config when deployed OAuth is active", t => {
    const { run, save, initial } = fixture(t);
    const { oauth, ...legacy } = initial;
    save({ ...legacy, config_version: 1 });
    const result = run(cmd, { enabled: true });
    assert.equal(result.exit, 1);
    assert.deepEqual(result.steps, [status]);
    assert.match(result.stderr, /namespace/);
  });

  it(cmd + " accepts a pre-OAuth 404 from the saved deployment", t => {
    const { run } = fixture(t);
    const result = run(cmd, { statusError: 404 });
    assert.equal(result.exit, 0);
    assert.equal(result.steps[0], status);
    assert.ok(result.steps.includes("deploy"));
  });

  it(cmd + " stops on failed remote verification before changing any resources", t => {
    const { run } = fixture(t);
    for (const scenario of [{ statusError: 401 }, { statusError: 503 }, { fail: status }]) {
      const result = run(cmd, scenario);
      // A busy relay is asked again, a refusal is not, and neither changes anything.
      assert.deepEqual(result.steps, Array(scenario.statusError === 503 ? 6 : 1).fill(status));
      assert.equal(result.exit, 1);
      assert.match(result.stderr, /Cannot verify deployed OAuth state/);
    }
  });
}

it("does not repeat a completed namespace deletion if repository cleanup fails", t => {
  const { run, save, initial } = fixture(t, { enabled: true });
  save({ ...initial, auto_update_repo: "test/updates" });
  const interrupted = run("destroy", { fail: "repo delete" });
  assert.equal(interrupted.exit, 1);
  assert.equal(interrupted.config.oauth.kv_namespace_id, null);
  assert.equal(interrupted.calls.at(-1).oauth.kv_namespace_id, null);
  const retry = run("destroy", { workerDeleted: true });
  assert.deepEqual(retry.steps, ["delete", "repo delete"]);
  assert.equal(retry.exit, 0);
  assert.equal(retry.config, null);
});

it("accepts an already missing namespace only on verified absence", t => {
  const { run, id } = fixture(t, { enabled: true });
  const deleteError = "KV namespace not found.";
  const stillPresent = run("destroy", { deleteError, list: JSON.stringify([{ title: "relay-oauth", id }]) });
  assert.equal(stillPresent.exit, 1);
  assert.equal(stillPresent.config.oauth.kv_namespace_id, id);
  const denied = run("destroy", { deleteError: "Authentication error [code: 10000]" });
  assert.equal(denied.exit, 1);
  assert.equal(denied.config.oauth.kv_namespace_id, id);
  const malformed = run("destroy", { deleteError, list: JSON.stringify([{ title: "relay-oauth", id: 123 }]) });
  assert.equal(malformed.exit, 1);
  assert.equal(malformed.config.oauth.kv_namespace_id, id);
  const absent = run("destroy", { deleteError });
  assert.equal(absent.exit, 0);
  assert.equal(absent.config, null);
});

it("recovers an exact namespace title after a lost create response and saves before deployment", t => {
  const { run, id } = fixture(t);
  const list = JSON.stringify([
    { title: "relay-oauth-backup", id: randomUUID().replaceAll("-", "") },
    { title: "relay-oauth", id },
  ]);
  const result = run("oauth enable", { list, fail: "deploy" });
  assert.deepEqual(result.steps, [status, "namespace list", "deploy"]);
  assert.equal(result.config.oauth.kv_namespace_id, id);
  assert.equal(result.calls.at(-1).oauth.kv_namespace_id, id);
  bound(result, id);
});

it("creates a namespace only when a valid listing has no exact title match", t => {
  const { run, id } = fixture(t);
  const malformed = run("oauth enable", { list: "not JSON" });
  assert.deepEqual(malformed.steps, [status, "namespace list"]);
  assert.equal(malformed.exit, 1);
  const list = JSON.stringify([{ title: "other-oauth", id: randomUUID().replaceAll("-", "") }]);
  const created = run("oauth enable", { list });
  assert.deepEqual(created.steps, [status, "namespace list", "namespace create", "deploy", status, enable]);
  assert.ok(created.calls[2].args.includes("relay-oauth"));
  assert.equal(created.config.oauth.kv_namespace_id, id);
});
