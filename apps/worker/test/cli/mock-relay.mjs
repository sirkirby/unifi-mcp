// Preloaded only in the isolated CLI child: a relay and Wrangler that live in memory. Nothing reaches the network.
import childProcess from "node:child_process";
import { appendFileSync, readFileSync } from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { join } from "node:path";
import { PassThrough } from "node:stream";
import { promisify } from "node:util";
import prompts from "prompts";

const s = JSON.parse(process.env.TEST_SCENARIO);
const event = (step, details = {}) =>
  appendFileSync(join(process.env.UNIFI_MCP_WORKER_CONFIG_DIR, "events"), JSON.stringify({ step, ...details }) + "\n");
prompts.inject(s.answers.map((answer) => (answer === "ctrl-c" ? new Error("cancelled") : answer)));

const output = (stdout = "") => ({ stdout, stderr: "" });
childProcess.execFile = Object.assign(() => { throw new Error("unexpected command"); }, {
  [promisify.custom]: async (cmd, args) => {
    if (cmd === "npm" && ["ci", "install"].includes(args[0])) return output();
    if (cmd !== "wrangler") throw new Error("unexpected executable " + cmd);
    if (["--version", "whoami"].includes(args[0])) return output("available");
    if (args[0] === "versions") {
      if (s.taken) return output("[]");
      throw Object.assign(new Error("lookup failed"), {
        stderr: `A request to the Cloudflare API (/accounts/a/workers/scripts/${args[3]}/versions) failed. [code: 10007]`,
      });
    }
    if (args[0] === "deploy") {
      event("deploy");
      s.old = false;
      return output(s.origin);
    }
    if (args[0] === "kv") return output(args[2] === "list" ? "[]" : `[[kv_namespaces]]\nbinding = "relay"\nid = "${s.id}"`);
    throw new Error("unexpected wrangler command " + args[0]);
  },
});
childProcess.spawn = (cmd, args) => {
  event("secret " + args[2]);
  const child = Object.assign(new PassThrough(), { stdin: new PassThrough(), stderr: new PassThrough() });
  child.stdin.on("data", (chunk) => { if (args[2] === "ADMIN_TOKEN") s.admin = chunk.toString(); });
  queueMicrotask(() => child.emit("close", 0));
  return child;
};
syncBuiltinESMExports();
const timer = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...args) => timer(fn, Math.min(ms, 1), ...args);

let polls = 0;
globalThis.fetch = async (url, init = {}) => {
  const { origin, pathname } = new URL(url);
  const step = (init.method || "GET") + " " + pathname;
  const body = init.body ? JSON.parse(init.body) : undefined;
  if (origin !== s.origin) throw new Error("request to another host: " + origin);
  if (init.headers.Authorization !== "Bearer " + s.admin) return Response.json({}, { status: 401 });
  if (step !== "GET /api/locations" && step !== "GET /api/oauth/grants") event(step, { body });
  if (step === "POST /api/home-codes") {
    if (s.old) return new Response("Not found", { status: 404 });
    if (!body.location_name) return Response.json({}, { status: 400 });
    if (s.locations.some((l) => l.location_name === body.location_name) && !body.replace) return Response.json({}, { status: 409 });
    polls = 0;
    s.waiting = body.location_name;
    return Response.json({ code: s.homeCode, expires_at: Date.now() + (s.expires ?? 3_600_000) }, { status: 201 });
  }
  if (step === "GET /api/locations") {
    if (s.waiting && s.arrives !== undefined) {
      polls += 1;
      if (polls === 2 && s.dropsOnce) throw new TypeError("fetch failed");
      const known = s.locations.find((l) => l.location_name === s.waiting);
      if (known && polls === s.leaves) known.connected = false;
      if (polls === s.arrives) {
        if (known) known.connected = true;
        else s.locations.push({ location_id: "new", location_name: s.waiting, connected: true });
      }
    }
    return Response.json({ locations: s.locations });
  }
  if (step.startsWith("DELETE /api/locations/")) return new Response(null, { status: 204 });
  if (step === "GET /api/oauth/status") return Response.json({ enabled: s.signIn });
  if (step === "POST /api/oauth/enable") {
    s.signIn = true;
    return Response.json({ enabled: true });
  }
  if (step === "POST /api/oauth/pairings") {
    polls = 0;
    s.pairing = body;
    return Response.json({ code: s.botCode, expires_at: Date.now() + (s.botExpires ?? 600_000) }, { status: 201 });
  }
  if (step === "GET /api/oauth/grants") {
    if (s.pairing && ++polls === s.signsIn) s.grants.push({ key: "b" + s.grants.length, state: "active", ...s.pairing });
    return Response.json({ grants: s.grants });
  }
  throw new Error("unexpected request " + step);
};
