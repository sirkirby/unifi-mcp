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
  [promisify.custom]: async (cmd, args, options) => {
    if (cmd === "npm" && ["ci", "install"].includes(args[0])) return output();
    if (cmd !== "wrangler") throw new Error("unexpected executable " + cmd);
    const account = options?.env?.CLOUDFLARE_ACCOUNT_ID;
    if (args[0] === "whoami" && args[1] === "--json" && !s.accounts) throw new Error("unknown argument");
    if (args[0] === "whoami" && args[1] === "--json") return output(JSON.stringify({ accounts: s.accounts }));
    if (["--version", "whoami"].includes(args[0])) return output("available");
    if (args[0] === "versions") {
      event("looks in", { account });
      if (s.taken || s.relayIn?.includes(account)) return output("[]");
      if (s.lookupFails) throw Object.assign(new Error("lookup failed"), { stderr: "timeout" });
      throw Object.assign(new Error("lookup failed"), {
        stderr: `A request to the Cloudflare API (/accounts/a/workers/scripts/${args[3]}/versions) failed. [code: 10007]`,
      });
    }
    if (args[0] === "deploy") {
      event("deploy", { account });
      // Cloudflare can go on answering with the version before for a while.
      s.lagging = s.lag ?? 0;
      s.attached = (options.cwd && readFileSync(join(options.cwd, args[args.indexOf("--config") + 1]), "utf8").includes("OAUTH_KV"));
      if (!s.lagging) s.old = false;
      return output(s.origin);
    }
    if (args[0] === "kv") return output(args[2] === "list" ? JSON.stringify((s.storageIn ?? []).includes(account) ? [{ title: "relay", id: "f".repeat(32) }] : []) : `[[kv_namespaces]]\nbinding = "relay"\nid = "${s.id}"`);
    throw new Error("unexpected wrangler command " + args[0]);
  },
});
childProcess.spawn = (cmd, args, options) => {
  event("secret " + args[2], { account: options.env.CLOUDFLARE_ACCOUNT_ID });
  if (s.stopsAtSecrets) process.exit(3);
  const child = Object.assign(new PassThrough(), { stdin: new PassThrough(), stderr: new PassThrough() });
  child.stdin.on("data", (chunk) => { if (args[2] === "ADMIN_TOKEN") s.admin = chunk.toString(); });
  queueMicrotask(() => child.emit("close", 0));
  return child;
};
syncBuiltinESMExports();
const timer = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...args) => timer(fn, Math.min(ms, 1), ...args);

// A relay from before there were three levels takes and answers only read_only.
const takes = (body) => !(s.twoChoices && "level" in body);
const answer = ({ level, read_only = level === "look" }) =>
  s.twoChoices ? { read_only } : { level: level ?? (read_only ? "look" : "disrupt"), read_only };

// The clock of this pretend world: one tick for every look the command takes.
let ticks = 0;
const due = (at) => at !== undefined && ticks >= at;
globalThis.fetch = async (url, init = {}) => {
  const { origin, pathname } = new URL(url);
  const step = (init.method || "GET") + " " + pathname;
  const body = init.body ? JSON.parse(init.body) : undefined;
  if (origin !== s.origin) throw new Error("request to another host: " + origin);
  if (init.headers.Authorization !== "Bearer " + s.admin) return Response.json({}, { status: 401 });
  const looking = (step.startsWith("GET /api/home-codes/") && !step.endsWith("/none")) || step.startsWith("GET /api/oauth/pairings/");
  if (looking) ticks += 1;
  if (looking && s.away?.includes(ticks)) throw new TypeError("fetch failed");
  if (!looking && s.restarts > 0) {
    s.restarts -= 1;
    return new Response("", { status: 500 });
  }
  if (looking && s.breaksAt === ticks) return Response.json({ secret: s.homeCode }, { status: 403 });
  if (!looking && !["GET /api/locations", "GET /api/oauth/grants"].includes(step) && !step.endsWith("/none")) event(step, { body });

  if (step === "POST /api/home-codes") {
    if (s.edgeAnswers > 0 && s.edgeAnswers--) return new Response("error code: 1042\n", { status: 404 });
    if (!body.location_name) return Response.json({}, { status: 400 });
    const known = s.locations.find((l) => l.location_name === body.location_name);
    if (known && !body.replace) return Response.json({}, { status: 409 });
    ticks = 0;
    s.link = { id: "link-2", home: known?.location_id };
    return Response.json({ id: s.link.id, code: s.homeCode, expires_at: Date.now() + 3_600_000 }, { status: 201 });
  }
  const held = () => s.locations.find((l) => l.awaiting_confirmation);
  if (step.endsWith("/confirm") || step.endsWith("/reject")) {
    const home = s.locations.find((l) => pathname.includes("/" + l.awaiting_confirmation + "/")) ?? held();
    if (s.changedMeanwhile) return Response.json({}, { status: 409 });
    if (step.endsWith("/confirm")) {
      home.awaiting_confirmation = null;
      return Response.json({ confirmed: true });
    }
    s.link = undefined;
    if (home) s.locations = s.locations.filter((l) => l !== home);
    return new Response(null, { status: 204 });
  }
  if (step.startsWith("GET /api/home-codes/")) {
    if (!s.link || !pathname.endsWith("/" + s.link.id)) return Response.json({ error: "Home code not found" }, { status: 404 });
    if (s.codeEnds) return Response.json({ state: s.codeEnds, location_id: null });
    if (!due(s.usedAt)) return Response.json({ state: "open", location_id: null });
    if (!s.link.used) {
      // The relay cuts the old device off, or adds the home; the device may call itself something else.
      s.link.used = s.link.home ?? "new";
      const known = s.locations.find((l) => l.location_id === s.link.used);
      if (known) Object.assign(known, { connected: false, awaiting_confirmation: s.link.id });
      else {
        s.locations.push({ location_id: "new", location_name: s.callsItself ?? "Home", connected: false, awaiting_confirmation: s.link.id });
      }
    }
    if (due(s.connectsAt)) s.locations.find((l) => l.location_id === s.link.used).connected = true;
    return Response.json({ state: "used", location_id: s.link.used });
  }
  if (step === "GET /api/locations") {
    if (s.updating && s.updating--) return new Response("", { status: 503 });
    if (s.unknown > 0 && s.unknown--) return new Response("error code: 1042\n", { status: 404 });
    if (s.lagging && !--s.lagging) s.old = false;
    return Response.json({ locations: s.locations, ...(s.old ? {} : { admin_api: s.twoChoices ? 1 : 2 }) });
  }
  if (step.startsWith("DELETE /api/locations/")) {
    if (s.unknown > 0) {
      s.unknown -= 1;
      return new Response("error code: 1042\n", { status: 404 });
    }
    return s.cannotRemove ? new Response("Not found", { status: 404 }) : new Response(null, { status: 204 });
  }
  if (s.statusAway) return new Response("error code: 1042\n", { status: 404 });
  if (step === "GET /api/oauth/status") {
    if (s.lagging && !--s.lagging) s.old = false;
    return Response.json({ enabled: s.signIn, configured: s.signIn || (Boolean(s.attached) && !s.lagging), version: s.old ? undefined : s.version });
  }
  if (step === "POST /api/oauth/enable") {
    if (!s.attached || s.lagging) return Response.json({ error: "Configure OAUTH_KV first." }, { status: 400 });
    s.signIn = true;
    return Response.json({ enabled: true });
  }
  if (step === "GET /api/oauth/grants") return Response.json({ grants: s.grants ?? [], cursor: null });
  if (step.startsWith("PATCH /api/oauth/grants/")) {
    const grant = (s.grants ?? []).find((g) => pathname.endsWith("/" + g.key) && g.state === "active");
    if (s.old) return new Response("Not Found", { status: 404 });
    if (!grant) return new Response("Not Found", { status: 404 });
    if (!takes(body)) return Response.json({}, { status: 400 });
    return Response.json({ key: grant.key, name: grant.name, ...answer(s.ignoresChange ? grant : body) });
  }
  if (step === "POST /api/oauth/disable") {
    s.signIn = false;
    return Response.json({ enabled: false });
  }
  if (step === "POST /api/oauth/pairings") {
    if (!takes(body)) return Response.json({}, { status: 400 });
    ticks = 0;
    s.pairing = { pairing_id: "pairing-1", ...body };
    return Response.json({ ...answer(s.ignoresChange ? {} : body), code: s.botCode, pairing_id: s.pairing.pairing_id, expires_at: Date.now() + (s.botExpires ?? 600_000) }, { status: 201 });
  }
  if (/^(GET|POST) \/api\/oauth\/pairings\//.test(step)) {
    if (!pathname.includes("/" + s.pairing?.pairing_id)) return new Response("Not Found", { status: 404 });
    if (s.pairingEnds === "gone") return new Response("Not Found", { status: 404 });
    if (s.pairingEnds) return Response.json({ state: s.pairingEnds, grant: null });
    if (pathname.endsWith("/end")) {
      if (s.unreachableAtEnd) throw new TypeError("fetch failed");
      if (s.finishesLate) return Response.json({ state: "used", grant: { key: "a", state: "active", read_only: false, signed_in: true } });
      return Response.json({ state: s.grantStays ? "used" : "void", grant: s.grantStays ? { key: "a", state: "revoked", signed_in: false } : null });
    }
    const grant = due(s.signsInAt) ? { key: "a", state: s.grantStays ?? "active", ...answer(s.pairing), signed_in: !s.grantStays } : null;
    return Response.json({ state: grant ? "used" : "open", grant });
  }
  throw new Error("unexpected request " + step);
};
