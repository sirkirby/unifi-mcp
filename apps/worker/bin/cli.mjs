#!/usr/bin/env node

import { parseArgs } from "node:util";
import {
  getNodeVersion,
  isNodeVersionSupported,
  MIN_NODE_MAJOR,
} from "../src/lib/prerequisites.mjs";

if (!isNodeVersionSupported()) {
  console.error(
    `Node.js ${MIN_NODE_MAJOR}+ is required. Found Node.js ${getNodeVersion()}.`,
  );
  process.exit(1);
}

const COMMANDS = {
  connect: () => import("../src/commands/connect.mjs"),
  oauth: () => import("../src/commands/oauth.mjs"),
  install: () => import("../src/commands/install.mjs"),
  upgrade: () => import("../src/commands/upgrade.mjs"),
  "add-location": () => import("../src/commands/add-location.mjs"),
  "remove-location": () => import("../src/commands/remove-location.mjs"),
  "rotate-tokens": () => import("../src/commands/rotate-tokens.mjs"),
  status: () => import("../src/commands/status.mjs"),
  destroy: () => import("../src/commands/destroy.mjs"),
  observability: () => import("../src/commands/observability.mjs"),
};

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    version: { type: "boolean", short: "v" },
    help: { type: "boolean", short: "h" },
    "non-interactive": { type: "boolean" },
    yes: { type: "boolean", short: "y" },
    "worker-name": { type: "string" },
    "location-name": { type: "string" },
    "worker-url": { type: "string" },
    "admin-token": { type: "string" },
    name: { type: "string" },
    level: { type: "string" },
    "allow-writes": { type: "boolean" },
    locations: { type: "string" },
    token: { type: "string" },
    force: { type: "boolean", short: "f" },
    enable: { type: "boolean" },
    disable: { type: "boolean" },
    observability: { type: "boolean" },
  },
});

if (values.version) {
  const { VERSION } = await import("../src/lib/version.mjs");
  console.log(VERSION);
  process.exit(0);
}

const command = positionals[0];

if (values.help || !command) {
  console.log(`
Usage: unifi-mcp-worker <command> [options]

Commands:
  connect         Connect your UniFi home to a bot, step by step (start here)
  install         Deploy the Cloudflare Worker and generate tokens
  upgrade         Redeploy the latest worker code
  add-location    Add a new location (generates a relay token)
  remove-location Remove a location and disconnect its relay
  rotate-tokens   Rotate agent, admin, or relay tokens
  status          Show deployment info and token summary
  destroy         Remove the worker and clean up
  oauth enable    Deploy OAuth and show the connector URL
  oauth disable   Revoke every grant, void pairings and remove the binding
  oauth status    Compare local settings and deployed OAuth state
  oauth pair [--name <label>] [--level <level>] [--locations a,b]
                  Issue a single-use code (only looks unless you give a level)
  oauth grants    List grants and their keys
  oauth access <key> <level>
                  Change what a connected bot may do, without signing in again
  oauth revoke <key>  Revoke one grant
  observability   Show or toggle Workers Logs observability

Options:
  --version, -v          Show CLI version
  --help, -h             Show this help
  --non-interactive      Disable interactive prompts (requires flags for all values)
  --yes, -y              Skip confirmation prompts
  --worker-name <name>   Worker name (default: unifi-mcp-relay)
  --location-name <name> Location name (default: Home Lab)
  --worker-url <url>     Worker URL (required with --admin-token for config-free upgrade or forced install)
  --admin-token <token>  Admin token override
  --token <type>         Token to rotate: agent, admin, relay, all
  --level <level>        What a bot may do, for oauth pair and oauth access:
                         look     only look
                         change   look and make ordinary changes
                         disrupt  everything your home device allows, including
                                  what can disrupt or delete
  --allow-writes         For oauth pair, the same as --level disrupt
  --force, -f            Reinstall after checking deployed OAuth state
  --enable               Enable observability (for observability command)
  --disable              Disable observability (for observability command)
  --observability        Enable observability during install
`);
  process.exit(0);
}

if (!COMMANDS[command]) {
  console.error(`Unknown command: ${command}`);
  console.error(`Run 'unifi-mcp-worker --help' for available commands.`);
  process.exit(1);
}

const mod = await COMMANDS[command]();
await mod.run({ ...values, positionals: positionals.slice(1) });
