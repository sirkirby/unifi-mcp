import { it } from "node:test";
import assert from "node:assert/strict";
import { LEVELS, accessInList, accessQuestion, levelOf, scopeOf } from "../../src/lib/access.mjs";

it("offers three choices with the current one chosen", () => {
  for (const [index, level] of LEVELS.entries()) {
    const question = accessQuestion("Claude", level);
    assert.equal(question.initial, index);
    assert.equal(question.choices[question.initial].value, level);
  }
  assert.deepEqual(accessQuestion("Claude", "look").choices.map(({ title }) => title), [
    "Only look", "Look and make ordinary changes", "Everything your home device allows, including what can disrupt or delete",
  ]);
});

it("reads what the relay says, also from before there were three", () => {
  for (const level of LEVELS) assert.equal(levelOf({ level, read_only: level === "look" }), level);
  assert.equal(levelOf({ read_only: true }), "look");
  assert.equal(levelOf({ read_only: false }), "disrupt");
  assert.equal(levelOf({ level: "later", read_only: false }), "disrupt", "never shown as less than it may be");
});

it("tells the levels apart in lists", () => {
  for (const words of [accessInList, scopeOf]) assert.equal(new Set(LEVELS.map((level) => words({ level }))).size, 3);
  for (const level of LEVELS) assert.ok(scopeOf({ level }).startsWith(level), "the word oauth access takes");
});
