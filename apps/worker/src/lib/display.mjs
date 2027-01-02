// src/lib/display.mjs
import chalk from "chalk";
import { getConfigFile, maskToken } from "./config.mjs";

/** A name can come from a home device or a bot: never let it move the cursor. */
export const clean = (value) => String(value).replace(/[\x00-\x1f\x7f-\x9f]/g, " ");

export function showInstallSuccess({ workerUrl, agentToken, adminToken, relayToken, locationName }) {
  console.log("");
  console.log(chalk.green.bold("  Worker deployed successfully!"));
  console.log("");
  console.log(`  Worker URL: ${chalk.cyan(workerUrl)}`);
  console.log("");
  console.log(`  ${chalk.yellow("AGENT_TOKEN")}: ${agentToken}`);
  console.log(`    ${chalk.dim("→ For bearer-token clients. For ChatGPT or Claude connectors, run unifi-mcp-worker oauth enable.")}`);
  console.log("");
  console.log(`  ${chalk.yellow("ADMIN_TOKEN")}: ${adminToken}`);
  console.log(`    ${chalk.dim("→ Save this — needed to manage locations")}`);
  console.log(`    ${chalk.dim("  Recoverable from ~/.unifi-mcp-worker/config.json")}`);
  console.log("");
  console.log(`  ${chalk.yellow("RELAY_TOKEN")}: ${relayToken}`);
  console.log(`    ${chalk.dim(`→ Configure in your relay sidecar for "${locationName}"`)}`);
  console.log("");
  console.log(chalk.bold("  Next steps:"));
  console.log(`  1. Configure your relay sidecar with:`);
  console.log(`     ${chalk.dim("UNIFI_RELAY_URL")}=${workerUrl}`);
  console.log(`     ${chalk.dim("UNIFI_RELAY_TOKEN")}=${relayToken}`);
  console.log(`     ${chalk.dim("UNIFI_RELAY_LOCATION_NAME")}=${locationName}`);
  console.log(`  2. Configure your AI agent with:`);
  console.log(`     ${chalk.dim("MCP URL")}: ${workerUrl}/mcp`);
  console.log(`     ${chalk.dim("Auth")}: Bearer ${agentToken}`);
  console.log("");
}

export function showStatus(config) {
  console.log("");
  console.log(chalk.bold("  UniFi MCP Worker Status"));
  console.log("");
  console.log(`  Worker:     ${config.worker_name} (${chalk.cyan(config.worker_url)})`);
  if (config.custom_domain) {
    console.log(`  Domain:     ${chalk.cyan(config.custom_domain)}`);
  }
  console.log(`  Locations:  ${config.locations?.length || 0}`);
  console.log("");

  if (config.locations?.length) {
    for (const loc of config.locations) {
      console.log(`    ${chalk.yellow(loc.location_name)} (${loc.location_id})`);
      console.log(`      Relay token: ${maskToken(loc.relay_token)}`);
    }
    console.log("");
  }

  console.log(`  Agent token: ${maskToken(config.agent_token)}`);
  console.log(`  Admin token: ${maskToken(config.admin_token)}`);
  console.log("");

  if (config.auto_update_repo) {
    console.log(`  Auto-update: ${chalk.green("enabled")} (${config.auto_update_repo})`);
  } else {
    console.log(`  Auto-update: ${chalk.dim("disabled")}`);
  }

  if (config.observability) {
    console.log(`  Observability: ${chalk.green("enabled")}`);
  } else {
    console.log(`  Observability: ${chalk.dim("disabled")}`);
  }

  if (config.last_upgraded) {
    console.log(`  Last upgraded: ${config.last_upgraded}`);
  }
  console.log("");
}

export function showAddLocationSuccess({ locationName, relayToken, workerUrl }) {
  console.log("");
  console.log(chalk.green.bold(`  Location "${locationName}" created!`));
  console.log("");
  console.log(`  ${chalk.yellow("RELAY_TOKEN")}: ${relayToken}`);
  console.log("");
  console.log(`  Configure a relay sidecar for this location with:`);
  console.log(`    ${chalk.dim("UNIFI_RELAY_URL")}=${workerUrl}`);
  console.log(`    ${chalk.dim("UNIFI_RELAY_TOKEN")}=${relayToken}`);
  console.log(`    ${chalk.dim("UNIFI_RELAY_LOCATION_NAME")}=${locationName}`);
  console.log("");
}

/**
 * Report a rotated secret without printing it: terminal scrollback, CI logs and
 * shell recordings keep stdout. The value is in the 0600 config file.
 */
export function showRotatedToken(name, configKey, token, nextStep) {
  console.log(chalk.green(`  New ${name}: ${maskToken(token)}`));
  console.log(chalk.dim(`  → Saved to ${getConfigFile()} (${configKey}). ${nextStep}\n`));
}

export function showError(message) {
  console.error(chalk.red(`  Error: ${message}`));
}

export function showOAuthStatus(status) {
  if (!status) {
    console.log("  Deployed OAuth: unknown (could not read /api/oauth/status)");
    return;
  }
  const counts = ["active", "pending", "revoked", "ended", "expired"]
    .map(state => state + " " + (status.counts?.[state] ?? "unknown")).join(", ");
  console.log(`  Deployed OAuth: ${status.enabled ? "on" : "off"} (binding ${status.configured ? "present" : "absent"})`);
  console.log("  Grants: " + counts);
}

/** What a connected bot may do after a change, and what the person may need to do in the bot itself. */
export function accessNow(name, level) {
  if (level === "look") return `${name} can only look now. That holds from its next request.`;
  const allowed = level === "change"
    ? "look and make ordinary changes your home device allows, from its next request.\nIt cannot do what may disrupt or delete something."
    : "do everything your home device allows, including what can disrupt or delete, from its next request.";
  return `${name} can now ${allowed}\n` +
    "If its new tools do not show up, refresh the connector in the bot's settings or start a new conversation.\n" +
    "The bot's own settings decide which of them it may use without asking you.";
}
