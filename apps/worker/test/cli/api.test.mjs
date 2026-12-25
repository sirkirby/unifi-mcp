import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { buildLocationTokenRequest, createPairing, parseLocationTokenResponse, setAccess } from "../../src/lib/api.mjs";

describe("api", () => {
  it("builds location token request correctly", () => {
    const req = buildLocationTokenRequest("https://relay.workers.dev", "admin-token-123", "Home Lab");
    assert.equal(req.url, "https://relay.workers.dev/api/locations/token");
    assert.equal(req.method, "POST");
    assert.equal(req.headers.Authorization, "Bearer admin-token-123");
    assert.deepEqual(req.body, { location_name: "Home Lab" });
  });

  it("strips trailing slash from worker URL", () => {
    const req = buildLocationTokenRequest("https://relay.workers.dev/", "token", "Lab");
    assert.equal(req.url, "https://relay.workers.dev/api/locations/token");
  });

  it("parses location token response with token field (worker format)", () => {
    const result = parseLocationTokenResponse({
      token: "tok-abc-123",
      location_id: "loc_xyz",
    });
    assert.equal(result.relayToken, "tok-abc-123");
    assert.equal(result.locationId, "loc_xyz");
  });

  it("parses location token response with relay_token field (spec format)", () => {
    const result = parseLocationTokenResponse({
      relay_token: "tok-abc-123",
      location_id: "loc_xyz",
    });
    assert.equal(result.relayToken, "tok-abc-123");
    assert.equal(result.locationId, "loc_xyz");
  });
});

describe("what the relay confirms", () => {
  const config = { admin_token: "x", oauth: { public_origin: "https://relay.example" } };
  const answers = (t, body) => t.mock.method(globalThis, "fetch", async () => Response.json(body));

  it("counts only an answer that says what the bot may do", async (t) => {
    answers(t, { key: "k", code: "c" });
    for (const level of ["look", "change", "disrupt"]) {
      await assert.rejects(setAccess(config, "k", level), /did not confirm/);
      await assert.rejects(createPairing(config, level), /did not confirm/);
    }
  });

  it("takes read_only from a relay that knows only that", async (t) => {
    answers(t, { code: "c", read_only: false });
    assert.equal((await createPairing(config, "disrupt")).code, "c");
    await assert.rejects(createPairing(config, "look"), /did not confirm/);
  });

  it("blames the key, not the relay, when a relay that can hold a bot to looking has no such connection", async (t) => {
    const relay = (admin_api) => t.mock.method(globalThis, "fetch", async (_url, init) =>
      init?.method === "PATCH" ? new Response("{}", { status: 404 }) : Response.json({ locations: [], admin_api }));
    const config = { admin_token: "x", worker_url: "https://relay.example", oauth: { public_origin: "https://relay.example" } };
    relay(1);
    await assert.rejects(setAccess(config, "k", "look"), /no active connection with that key/);
    await assert.rejects(setAccess(config, "k", "change"), /upgrade/i);
    relay(undefined);
    await assert.rejects(setAccess(config, "k", "look"), /upgrade/i);
  });
});
