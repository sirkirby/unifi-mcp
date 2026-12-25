import { it } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { BOTS } from "../../src/lib/bots.mjs";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const page = read("../../../../docs/connect-your-bot.md");

it("the Connect Your Bot page gives the steps connect shows", () => {
  const plain = page.replaceAll("`", "").replace(/ +/g, " ");
  for (const bot of BOTS) {
    bot.steps("https://<your-relay>/oauth/mcp").forEach((step, index) => {
      const line = `${index + 1}. ${step.replace(/ +/g, " ")}`;
      assert.ok(plain.includes(line), `${bot.title}: ${line}`);
    });
  }
});

it("the page gives the home device command connect shows", () => {
  const source = read("../../src/connect/home.mjs");
  const image = source.match(/IMAGE = "([^"]+)"/)[1];
  const run = source.match(/ {2}(docker run [^`]+)`/)[1].replace("${IMAGE}", image);
  assert.ok(page.includes(`\n${run}\n`), run);
});
