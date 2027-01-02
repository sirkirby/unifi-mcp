import { Stopped } from "../lib/ask.mjs";
import { showError } from "../lib/display.mjs";
import { addBots } from "../connect/bots.mjs";
import { homeReady } from "../connect/home.mjs";
import { relayReady } from "../connect/relay.mjs";

/** The relay, then the home, then the bots. Each step can be picked up by running connect again. */
export async function run(flags) {
  if (flags["non-interactive"]) {
    showError("connect asks questions as it goes. For scripts, use install, oauth enable and oauth pair.");
    process.exit(1);
  }
  try {
    const config = await relayReady();
    if (await homeReady(config)) await addBots(config);
  } catch (err) {
    if (err instanceof Stopped) {
      console.log("\nStopped. Run 'unifi-mcp-worker connect' again to carry on.");
      return;
    }
    showError(err.message);
    process.exitCode = 1;
  }
}
