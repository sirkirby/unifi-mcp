import { readFileSync } from "node:fs";

/** This package's version. The Worker is deployed with the same one, and reports it. */
export const VERSION = JSON.parse(readFileSync(new URL("../../package.json", import.meta.url), "utf8")).version;

/** Whether release *a* came after *b*, pre-releases included. A relay from before it could say is never the later one. */
export function isLater(a, b) {
  const [x, y] = [a, b].map((version) => /^(\d+)\.(\d+)\.(\d+)(?:-([\w.-]+))?/.exec(version ?? ""));
  if (!x || !y) return false;
  for (const part of [1, 2, 3]) if (x[part] !== y[part]) return Number(x[part]) > Number(y[part]);
  // The release comes after everything that led up to it.
  if (!x[4] || !y[4]) return !x[4] && Boolean(y[4]);
  return x[4].localeCompare(y[4], "en", { numeric: true }) > 0;
}
