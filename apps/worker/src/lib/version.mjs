import { readFileSync } from "node:fs";

/** This package's version. The Worker is deployed with the same one, and reports it. */
export const VERSION = JSON.parse(readFileSync(new URL("../../package.json", import.meta.url), "utf8")).version;

/** Whether release *a* came after *b*. A relay from before it could say is never the later one. */
export function isLater(a, b) {
  const [x, y] = [a, b].map((version) => /^\d+\.\d+\.\d+/.exec(version ?? "")?.[0].split(".").map(Number));
  if (!x || !y) return false;
  const at = x.findIndex((part, index) => part !== y[index]);
  return at >= 0 && x[at] > y[at];
}
