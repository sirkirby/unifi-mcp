import { describe, expect, it } from "vitest";
import { accessAnswer, levelFrom, levelNeeded, mayRun, requestedLevel, reviewedEffect, storedLevel } from "../src/access";
import type { AccessLevel, ToolInfo } from "../src/types";

const LEVELS: AccessLevel[] = ["look", "change", "disrupt"];

describe("a stored level", () => {
  it("keeps the numbers earlier versions wrote, and one they read as read-only", () => {
    expect(LEVELS.map(storedLevel)).toEqual([1, 2, 0]);
    expect(LEVELS.map((level) => levelFrom(storedLevel(level)))).toEqual(LEVELS);
  });

  it.each([3, -1, null, undefined, "0", "2", true, false])("reads %j, which it does not know, as look", (stored) => {
    expect(levelFrom(stored)).toBe("look");
  });
});

describe("a level in the admin API", () => {
  it("is answered with the field an older CLI reads", () => {
    expect(LEVELS.map(accessAnswer)).toEqual([
      { level: "look", read_only: true }, { level: "change", read_only: false }, { level: "disrupt", read_only: false },
    ]);
  });

  it.each([
    [{}, "change", null],
    [{ level: "look" }, "disrupt", "look"],
    [{ level: "disrupt" }, "change", "disrupt"],
    [{ read_only: true }, "change", "look"],
    [{ read_only: false }, null, "disrupt"],
    [{ read_only: false }, "look", "disrupt"],
    [{ read_only: false }, "change", "change"],
    [{ read_only: false }, "disrupt", "disrupt"],
  ] as const)("reads %j over %s as %s", (body, current, level) => {
    expect(requestedLevel(body, current)).toEqual({ level });
  });

  it.each([{ level: "look", read_only: true }, { level: "Look" }, { level: null }, { level: 1 }, { read_only: 0 }, { read_only: null }])(
    "refuses %j", (body) => expect(requestedLevel(body)).toHaveProperty("error"),
  );
});

describe("what a level runs", () => {
  const HINTS = [undefined, true, false];
  const ACTIONS = [undefined, "read", "create", "update", "delete", "odd"];
  const RISKS = [undefined, "none", "reachability", "erases_data", "odd"];
  const every = ["protect_x", "protect_trigger_chime", "protect_execute"].flatMap((name) => HINTS.flatMap((readOnlyHint) => HINTS.flatMap((destructiveHint) =>
    ACTIONS.flatMap((permission_action) => RISKS.map((risk) => (
      { name, description: "", annotations: { readOnlyHint, destructiveHint }, permission_action, risk } as ToolInfo
    ))))));

  it("is never less at a higher level, for any labels and any two places", () => {
    const some = every.filter((_, index) => index % 7 === 0);
    for (const places of [...every.map((one) => [one]), ...some.flatMap((one) => some.map((two) => [one, two]))]) {
      const [look, change, disrupt] = LEVELS.map((level) => mayRun(level, places));
      if ((look && !change) || !disrupt) expect.fail(JSON.stringify(places));
    }
  });

  it("is, for look, only what says it reads and declares nothing else", () => {
    for (const place of every) {
      const { annotations, permission_action: action, risk } = place;
      const reads = annotations!.readOnlyHint === true && (action === undefined || action === "read") && (risk === undefined || risk === "none");
      expect(mayRun("look", [place]), JSON.stringify(place)).toBe(reads);
    }
  });

  it("matches the run tool a client asks about to the level", () => {
    const runs = { read: "look", change: "change", disrupt: "disrupt" } as const;
    for (const place of every) expect(levelNeeded([[place]]), JSON.stringify(place)).toBe(runs[reviewedEffect([place])]);
  });

  it("names the least level that passes every check", () => {
    const some = every.filter((_, index) => index % 11 === 0);
    for (const checks of [...every.map((one) => [[one]]), ...some.flatMap((one) => some.flatMap((two) => [[[one, two]], [[one], [two]]]))]) {
      const passes = LEVELS.filter((level) => checks.every((places) => mayRun(level, places)));
      if (levelNeeded(checks) !== passes[0]) expect.fail(JSON.stringify(checks));
    }
  });

  it("is nothing where the tool is not registered, except for disrupt", () => {
    expect(LEVELS.map((level) => mayRun(level, []))).toEqual([false, false, true]);
  });
});
