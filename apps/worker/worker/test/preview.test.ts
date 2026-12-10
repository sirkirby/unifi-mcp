// test/preview.test.ts
//
// The binding of a worker preview token: one spelling per request, and every
// part of where and by whom it runs.

import { describe, expect, it } from "vitest";
import { canonicalJson, isWorkerPreviewToken, openServerToken, previewDigest, sealServerToken } from "../src/preview";

const home = {
  locationId: "loc-a",
  server: "unifi-network-mcp",
  console: "home",
  identity: "controller:0a",
  defaultSite: "default",
};

describe("previewDigest", () => {
  it("ignores key order, confirm, preview_token and console", async () => {
    const a = await previewDigest("t", { b: 1, a: { y: [1, 2], x: null }, confirm: false }, home, "static");
    const b = await previewDigest(
      "t",
      { a: { x: null, y: [1, 2] }, b: 1, confirm: true, preview_token: "wpt_x", console: "home" },
      home,
      "static",
    );
    expect(a).toBe(b);
    expect(a).toMatch(/^[0-9a-f]{64}$/);
  });

  it.each([
    ["the tool", ["u", { a: 1 }, home, "static"]],
    ["an argument", ["t", { a: 2 }, home, "static"]],
    ["the location", ["t", { a: 1 }, { ...home, locationId: "loc-b" }, "static"]],
    ["the server", ["t", { a: 1 }, { ...home, server: "unifi-network-mcp#2" }, "static"]],
    ["the console", ["t", { a: 1 }, { ...home, console: "barn" }, "static"]],
    ["the console's identity", ["t", { a: 1 }, { ...home, identity: "controller:0b" }, "static"]],
    ["the default site", ["t", { a: 1 }, { ...home, defaultSite: "branch" }, "static"]],
    ["the caller", ["t", { a: 1 }, home, "agent:x"]],
  ])("changes with %s", async (_label, args) => {
    const base = await previewDigest("t", { a: 1 }, home, "static");
    expect(await previewDigest(...(args as Parameters<typeof previewDigest>))).not.toBe(base);
  });

  it("hashes a top-level __proto__ argument like any other", async () => {
    // JSON.parse makes "__proto__" an own key, as a caller's arguments arrive.
    const withProto = JSON.parse('{"a": 1, "__proto__": {"b": 2}}');
    const otherProto = JSON.parse('{"a": 1, "__proto__": {"b": 3}}');

    const base = await previewDigest("t", { a: 1 }, home, "static");
    const first = await previewDigest("t", withProto, home, "static");

    expect(first).not.toBe(base);
    expect(await previewDigest("t", otherProto, home, "static")).not.toBe(first);
  });
});

describe("sealServerToken", () => {
  it("opens only with the worker token it was sealed under", async () => {
    const sealed = await sealServerToken("wpt_one", "server-secret");

    expect(sealed).not.toContain("server-secret");
    expect(await openServerToken("wpt_one", sealed)).toBe("server-secret");
    expect(await openServerToken("wpt_two", sealed)).toBeNull();
    expect(await openServerToken("wpt_one", "not-sealed")).toBeNull();
  });
});

describe("canonicalJson", () => {
  it("sorts keys at every depth and keeps array order", () => {
    expect(canonicalJson({ b: [2, { d: 1, c: 0 }], a: "x" })).toBe('{"a":"x","b":[2,{"c":0,"d":1}]}');
  });
});

describe("isWorkerPreviewToken", () => {
  it("knows the worker's tokens by their prefix only", () => {
    expect(isWorkerPreviewToken("wpt_abc")).toBe(true);
    expect(isWorkerPreviewToken("wpt_")).toBe(false);
    expect(isWorkerPreviewToken("server-token")).toBe(false);
    expect(isWorkerPreviewToken(undefined)).toBe(false);
  });
});
