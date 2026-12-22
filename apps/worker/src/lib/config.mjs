import { chmodSync, existsSync, mkdirSync, renameSync, readFileSync, writeFileSync, unlinkSync } from "node:fs";
import { join } from "node:path";
import { homedir } from "node:os";

const CONFIG_DIR = process.env.UNIFI_MCP_WORKER_CONFIG_DIR || join(homedir(), ".unifi-mcp-worker");
const CONFIG_FILE = join(CONFIG_DIR, "config.json");
const INTENT_FILE = join(CONFIG_DIR, "deploying.json");
const CURRENT_CONFIG_VERSION = 2;

export function publicOrigin(config) {
  const value = config.custom_domain ? `https://${config.custom_domain}` : config.worker_url;
  const url = URL.canParse(value) && new URL(value);
  if (!url || url.protocol !== "https:" || url.username || url.password || url.href !== url.origin + "/") {
    throw new Error("Expected the deployment's HTTPS origin without a path or credentials.");
  }
  return url.origin;
}

function normalize(data) {
  const oauth = { enabled: false, kv_namespace_id: null, ...data.oauth, public_origin: publicOrigin(data) };
  return { ...data, config_version: CURRENT_CONFIG_VERSION, oauth };
}

export function loadConfig() {
  if (!existsSync(CONFIG_FILE)) return null;
  const raw = readFileSync(CONFIG_FILE, "utf8");
  return normalize(JSON.parse(raw));
}

export function saveConfig(data) {
  const config = normalize(data);
  mkdirSync(CONFIG_DIR, { recursive: true, mode: 0o700 });
  chmodSync(CONFIG_DIR, 0o700);
  // Keep the previous identity recoverable even if saving a checkpoint is interrupted.
  const temp = join(CONFIG_DIR, `config-${crypto.randomUUID()}.tmp`);
  try {
    writeFileSync(temp, JSON.stringify(config, null, 2) + "\n", { mode: 0o600, flag: "wx" });
    renameSync(temp, CONFIG_FILE);
  } finally {
    if (existsSync(temp)) unlinkSync(temp);
  }
}

/**
 * What is about to be deployed for the first time, saved before Cloudflare is
 * asked. If the answer is lost, the Worker found there next time is this one.
 */
export function saveIntent(intent) {
  mkdirSync(CONFIG_DIR, { recursive: true, mode: 0o700 });
  writeFileSync(INTENT_FILE, JSON.stringify(intent) + "\n", { mode: 0o600 });
}

export function loadIntent() {
  try {
    return JSON.parse(readFileSync(INTENT_FILE, "utf8"));
  } catch {
    return null;
  }
}

export function clearIntent() {
  if (existsSync(INTENT_FILE)) unlinkSync(INTENT_FILE);
}

export function deleteConfig() {
  if (existsSync(CONFIG_FILE)) {
    unlinkSync(CONFIG_FILE);
  }
}

export function maskToken(token) {
  if (!token) return "****";
  const last4 = token.slice(-4);
  return `****-${last4}`;
}

export function getConfigDir() {
  return CONFIG_DIR;
}

export function getConfigFile() {
  return CONFIG_FILE;
}
