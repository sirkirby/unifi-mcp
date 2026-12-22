import { it } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const cli = fileURLToPath(new URL("../../bin/cli.mjs", import.meta.url));

// The CLI accepts only an HTTPS deployment, so its fetches to one are sent to a local server instead.
const ORIGIN = "https://relay.example.com";
const redirect = (port) => "data:text/javascript," + encodeURIComponent(
  `const real = fetch; globalThis.fetch = (url, init) => real(String(url).replace("${ORIGIN}", "http://127.0.0.1:${port}"), init);`,
);

async function run(t, args, reply) {
  const dir = mkdtempSync(join(tmpdir(), "worker-cli-"));
  const requests = [];
  const server = createServer(async (req, res) => {
    let body = "";
    for await (const chunk of req) body += chunk;
    requests.push({ route: `${req.method} ${req.url}`, auth: req.headers.authorization, body: body && JSON.parse(body) });
    const [status, data] = reply;
    res.writeHead(status, { "Content-Type": "application/json" }).end(data ? JSON.stringify(data) : undefined);
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  t.after(() => { server.close(); rmSync(dir, { recursive: true, force: true }); });
  const file = join(dir, "config.json");
  writeFileSync(file, JSON.stringify({
    config_version: 2, worker_name: "relay", worker_url: ORIGIN,
    agent_token: "agent-test", admin_token: "admin-test", oauth: { enabled: false },
    locations: [
      { location_name: "Home", location_id: "loc-home", relay_token: "old-home" },
      { location_name: "Office", location_id: "loc-office", relay_token: "old-office" },
    ],
  }), { mode: 0o600 });
  const child = spawn(process.execPath, ["--import", redirect(server.address().port), cli, ...args, "--non-interactive"], {
    env: { ...process.env, UNIFI_MCP_WORKER_CONFIG_DIR: dir },
  });
  let output = "";
  for (const stream of [child.stdout, child.stderr]) stream.on("data", (data) => { output += data; });
  const code = await new Promise((resolve) => child.on("close", resolve));
  return { code, output, requests, locations: JSON.parse(readFileSync(file)).locations };
}

it("replaces a relay token by location id and keeps the name the Worker reports", async (t) => {
  const result = await run(t, ["rotate-tokens", "--token", "relay", "--location-name", "Home"],
    [201, { token: "new-home", location_id: "loc-home", location_name: "Renamed" }]);
  assert.equal(result.code, 0, result.output);
  assert.deepEqual(result.requests[0], {
    route: "POST /api/locations/token", auth: "Bearer admin-test", body: { location_name: "Home", location_id: "loc-home" },
  });
  assert.deepEqual(result.locations[0], { location_name: "Renamed", location_id: "loc-home", relay_token: "new-home" });
  assert.equal(result.locations[1].relay_token, "old-office");
  assert.ok(!result.output.includes("new-home"));
});

it("removes only the named location", async (t) => {
  const result = await run(t, ["remove-location", "--location-name", "Home", "--yes"], [204]);
  assert.equal(result.code, 0, result.output);
  assert.equal(result.requests[0].route, "DELETE /api/locations/loc-home");
  assert.deepEqual(result.locations.map((l) => l.location_name), ["Office"]);
});

it("clears a location the Worker no longer has", async (t) => {
  const result = await run(t, ["remove-location", "--location-name", "Home", "--yes"], [404, { error: "Location not found" }]);
  assert.equal(result.code, 0, result.output);
  assert.equal(result.locations.length, 1);
});

for (const [why, reply] of [["an older Worker without the route", [404, { error: "Not found" }]], ["a refused admin token", [401]]]) {
  it(`keeps the location when removal fails: ${why}`, async (t) => {
    const result = await run(t, ["remove-location", "--location-name", "Home", "--yes"], reply);
    assert.equal(result.code, 1);
    assert.equal(result.requests[0].route, "DELETE /api/locations/loc-home");
    assert.equal(result.locations.length, 2);
  });
}

it("does not remove a location without confirmation", async (t) => {
  const result = await run(t, ["remove-location", "--location-name", "Home"], [204]);
  assert.equal(result.code, 1);
  assert.deepEqual(result.requests, []);
  assert.equal(result.locations.length, 2);
});
