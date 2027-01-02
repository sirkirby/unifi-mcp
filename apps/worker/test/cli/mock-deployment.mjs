// Preloaded only in the isolated CLI child. No command or request reaches the network.
import childProcess from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { promisify } from "node:util";
import { appendFileSync, readFileSync, existsSync } from "node:fs";
import { join } from "node:path";
import { PassThrough } from "node:stream";

const dir = process.env.UNIFI_MCP_WORKER_CONFIG_DIR;
const scenario = JSON.parse(process.env.TEST_SCENARIO);
const live = {};
const configFile = join(dir, "config.json");
function record(step, details = {}) {
  const config = existsSync(configFile) && JSON.parse(readFileSync(configFile));
  appendFileSync(join(dir, "events"), JSON.stringify({ step, oauth: config?.oauth,
    old: config?.admin_token === scenario.original,
    promoted: !!live.ADMIN_TOKEN && config?.admin_token === live.ADMIN_TOKEN && config?.agent_token === live.AGENT_TOKEN,
    ...details }) + "\n");
  if (scenario.fail === step) throw new Error("simulated interruption");
}

const output = (stdout = "") => ({ stdout, stderr: "" });
childProcess.execFile = Object.assign(() => { throw new Error("unexpected command"); }, {
  [promisify.custom]: async (cmd, args, options) => {
    if (cmd === "npm" && args[0] === "view") return output(JSON.parse(readFileSync("package.json")).version);
    if (cmd === "npm" && ["ci", "install"].includes(args[0])) return output();
    if (cmd === "gh" && args[0] === "--version") return output("available");
    if (cmd === "gh" && args[0] === "repo") {
      record("repo delete");
      return output();
    }
    if (cmd !== "wrangler") throw new Error("unexpected executable");
    if (["--version", "whoami"].includes(args[0])) return output("available");
    if (args[0] === "versions" && args[1] === "list") {
      record("versions", { args });
      if (scenario.workerError) throw Object.assign(new Error("lookup failed"), { stderr: scenario.workerError });
      return output("[]");
    }
    if (args[0] === "deploy") {
      const path = args.includes("--config") ? args[args.indexOf("--config") + 1] : "wrangler.toml";
      const toml = readFileSync(join(options.cwd, path), "utf8");
      record("deploy", { toml });
      live.configured = toml.includes("OAUTH_KV");
      if (scenario.stopAfterDeploy) process.exit(2);
      return output(scenario.origin);
    }
    if (args[0] === "delete") {
      record("delete");
      if (scenario.workerDeleted) throw new Error("Worker does not exist [code: 10090]");
    } else if (args[0] === "kv") {
      record("namespace " + args[2], { args });
      if (args[2] === "list") return output(scenario.list ?? "[]");
      if (args[2] === "delete" && scenario.deleteError) {
        throw Object.assign(new Error("delete failed"), { stderr: scenario.deleteError });
      }
      return output('[[kv_namespaces]]\nbinding = "relay"\nid = "' + scenario.id + '"');
    } else throw new Error("unexpected wrangler command");
    return output();
  },
});
childProcess.spawn = (cmd, args) => {
  if (cmd !== "wrangler" || args[0] !== "secret") throw new Error("unexpected spawn");
  record(args[2]);
  const child = new PassThrough();
  child.stdin = new PassThrough();
  child.stderr = new PassThrough();
  child.stdin.on("data", chunk => { live[args[2]] = chunk.toString(); });
  queueMicrotask(() => child.emit("close", 0));
  return child;
};
syncBuiltinESMExports();
const timer = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...args) => timer(fn, [2000, 3000].includes(ms) ? 0 : ms, ...args);
globalThis.fetch = async (url, init) => {
  const { origin, pathname, search } = new URL(url);
  const step = (init.method || "GET") + " " + pathname + search;
  const body = pathname.endsWith("/pairings") ? JSON.parse(init.body) : undefined;
  record(step, { origin, body, authorized: init.headers.Authorization === "Bearer " + scenario.original });
  if (pathname.endsWith("/status") && scenario.statusError && !live.configured) return new Response(null, { status: scenario.statusError });
  if (scenario.httpError) return Response.json({ error: scenario.code }, { status: scenario.httpError });
  if (pathname.endsWith("/token") && scenario.invalidLocation) return Response.json({});
  if (pathname.endsWith("/token")) return Response.json({ location_id: "home", token: crypto.randomUUID() });
  if (pathname.endsWith("/pairings")) return Response.json({ level: body.level, read_only: body.read_only, code: scenario.code, expires_at: Date.now() + 600000 }, { status: 201 });
  if (pathname.endsWith("/grants")) return Response.json({
    grants: [{ key: crypto.randomUUID(), name: search ? "second" : "first", client_id: "client.example",
      read_only: true, locations: ["home"], state: "active", created_at: 1000, last_used_at: 2000, token: scenario.code }],
    cursor: search ? null : "next",
  });
  if (init.method === "DELETE") return new Response(null, { status: 204 });
  if (pathname.endsWith("/disable")) live.disabled = true;
  const enabled = pathname.endsWith("/enable") || (scenario.enabled && !live.disabled && pathname.endsWith("/status"));
  return Response.json({ enabled, configured: enabled || !!live.configured, generation: 1, counts: { active: 3, revoked: 2 } });
};
