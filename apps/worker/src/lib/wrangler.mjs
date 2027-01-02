// src/lib/wrangler.mjs
import { execFile, spawn } from "node:child_process";
import { promisify, stripVTControlCharacters } from "node:util";
import { readFileSync, writeFileSync, rmSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { assertWorkerName, resolveCommand } from "./command.mjs";
import { loadConfig } from "./config.mjs";

const execFileAsync = promisify(execFile);

// Another Cloudflare account can hold a Worker with the same name. Once a
// deployment's account is known, every Wrangler command runs in that one.
function environment() {
  const account = loadConfig()?.account_id;
  return account ? { ...process.env, CLOUDFLARE_ACCOUNT_ID: account } : process.env;
}

function run(cmd, args, options) {
  const resolved = resolveCommand(cmd, args);
  return execFileAsync(resolved.file, resolved.args, { env: environment(), ...options, ...resolved.options });
}

function start(cmd, args, options) {
  const resolved = resolveCommand(cmd, args);
  return spawn(resolved.file, resolved.args, { env: environment(), ...options, ...resolved.options });
}

function getWorkerDir() {
  const cliDir = dirname(fileURLToPath(import.meta.url));
  return join(cliDir, "..", "..", "worker");
}

export function deploymentOptions(config) {
  return {
    customDomain: config.custom_domain,
    observability: config.observability,
    oauth: config.oauth,
  };
}

// Wrangler's isWorkerNotFoundError recognizes these two API codes.
// Only accept them for this script's versions lookup.
function isWorkerMissing(err, workerName) {
  const diagnostic = stripVTControlCharacters(err.stderr ?? "");
  return diagnostic.includes(`/workers/scripts/${workerName}/versions`) && /\[code: (10007|10090)\]/.test(diagnostic);
}

export async function assertWorkerAbsent(workerName) {
  assertWorkerName(workerName);
  try {
    await run("wrangler", ["versions", "list", "--name", workerName, "--json"], {
      cwd: getWorkerDir(), timeout: 30_000,
    });
  } catch (err) {
    if (isWorkerMissing(err, workerName)) return;
  }
  throw new Error("Cannot confirm the Worker is absent. Please restore the config or use 'install --force' with --worker-url and --admin-token.");
}

function validNamespaceId(id) {
  return typeof id === "string" && /^[a-f0-9]{32}$/i.test(id);
}

function namespaceId(id) {
  if (!validNamespaceId(id)) {
    throw new Error("Missing or invalid OAuth KV namespace ID. Restore the deployment config before redeploying.");
  }
  return id;
}

async function listNamespaces(env = environment()) {
  const { stdout } = await run("wrangler", ["kv", "namespace", "list"], {
    cwd: getWorkerDir(), timeout: 30_000, env,
  });
  let rows;
  try {
    rows = JSON.parse(stdout);
  } catch {
    throw new Error("Cannot parse Wrangler's KV namespace list.");
  }
  if (!Array.isArray(rows) || rows.some(row => typeof row?.title !== "string" || !row.title || !validNamespaceId(row.id))) {
    throw new Error("Invalid KV namespace list from Wrangler.");
  }
  return rows;
}

export async function ensureNamespace(workerName) {
  assertWorkerName(workerName);
  const title = workerName + "-oauth";
  // A previous create may have succeeded before its response or local save was lost.
  const existing = (await listNamespaces()).find(row => row.title === title);
  if (existing) return existing.id;

  const { stdout } = await run("wrangler", ["kv", "namespace", "create", title], {
    cwd: getWorkerDir(), timeout: 30_000,
  });
  // Wrangler prints the binding snippet in the project's config format.
  return namespaceId(stdout.match(/(?:^|[,{\s])"?id"?\s*[:=]\s*"([a-f0-9]{32})"/i)?.[1]);
}

export async function deleteNamespace(id) {
  namespaceId(id);
  try {
    await run("wrangler", ["kv", "namespace", "delete", "--namespace-id", id, "--skip-confirmation"], {
      cwd: getWorkerDir(), timeout: 30_000,
    });
  } catch (err) {
    // Confirm a missing-namespace diagnostic against the account's full list
    // before forgetting the ID. Other errors must remain retryable.
    const diagnostic = stripVTControlCharacters(err.stderr ?? "");
    if (!/namespace (?:not found|does not exist)|could not find (?:the )?(?:KV )?namespace/i.test(diagnostic)) throw err;
    if ((await listNamespaces()).some(row => row.id.toLowerCase() === id.toLowerCase())) throw err;
  }
}

/**
 * Pure function: takes base wrangler.toml content and options,
 * returns the modified TOML string for deploy.
 */
export function buildWranglerToml(originalToml, { customDomain, observability, oauth } = {}) {
  let toml = originalToml;

  if (oauth?.enabled || oauth?.enabling) {
    const id = namespaceId(oauth.kv_namespace_id);
    const origin = oauth.public_origin;
    if (!URL.canParse(origin) || new URL(origin).origin !== origin || !origin.startsWith("https://")) {
      throw new Error("OAuth requires a canonical public HTTPS origin.");
    }
    const vars = `[vars]\nOAUTH_PUBLIC_ORIGIN = ${JSON.stringify(origin)}`;
    const header = /^\[vars\]$/m;
    toml = header.test(toml) ? toml.replace(header, () => vars) : toml.trimEnd() + "\n\n" + vars;
    toml = toml.trimEnd() + `\n\n[[kv_namespaces]]\nbinding = "OAUTH_KV"\nid = "${id}"\n`;
  }

  if (customDomain) {
    // Remove any existing [[routes]] blocks, then append the new one
    toml = toml.replace(/\n*\[\[routes\]\]\n[^\[]*/g, "");
    const routeBlock = `\n[[routes]]\npattern = ${JSON.stringify(customDomain)}\ncustom_domain = true\n`;
    toml = toml.trimEnd() + "\n" + routeBlock;
  }

  if (observability) {
    // Strip the [observability] block this function emits (canonical format only)
    toml = toml.replace(/\n*\[observability\]\n(\[observability\.\w+\]\n)?[^\[]*/g, "");
    const obsBlock = `\n[observability]\n[observability.logs]\nenabled = true\ninvocation_logs = true\n`;
    toml = toml.trimEnd() + "\n" + obsBlock;
  }

  return toml;
}

export async function deploy(workerName, options) {
  const { customDomain } = options;
  assertWorkerName(workerName);
  const workerDir = getWorkerDir();
  const wranglerToml = join(workerDir, "wrangler.toml");

  // Install worker dependencies (including devDependencies — wrangler and
  // @cloudflare/workers-types are devDeps needed for the build step)
  await run("npm", ["ci", "--include=dev"], {
    cwd: workerDir,
    timeout: 120_000,
  });

  // A per-deploy file leaves the packaged base untouched even on interruption.
  const filename = `wrangler-${crypto.randomUUID()}.toml`;
  const path = join(workerDir, filename);
  const toml = buildWranglerToml(readFileSync(wranglerToml, "utf8"), options);
  writeFileSync(path, toml, { flag: "wx" });
  try {
    const args = ["deploy", "--name", workerName, "--config", filename];
    const { stdout, stderr } = await run("wrangler", args, {
      cwd: workerDir,
      timeout: 120_000,
    });
    // Parse the worker URL from wrangler output
    const output = stdout + stderr;
    const urlMatch = output.match(/https:\/\/[\w.-]+\.workers\.dev/);
    const workerUrl = customDomain
      ? `https://${customDomain}`
      : urlMatch ? urlMatch[0] : null;
    return { stdout, stderr, workerUrl };
  } finally {
    rmSync(path, { force: true });
  }
}

export async function putSecret(workerName, secretName, secretValue) {
  assertWorkerName(workerName);
  const workerDir = getWorkerDir();
  return new Promise((resolve, reject) => {
    const child = start("wrangler", ["secret", "put", secretName, "--name", workerName], {
      cwd: workerDir,
      stdio: ["pipe", "pipe", "pipe"],
    });
    child.stdin.write(secretValue);
    child.stdin.end();
    let stderr = "";
    child.stderr.on("data", (chunk) => { stderr += chunk; });
    child.on("close", (code) => {
      if (code === 0) resolve();
      else reject(new Error(`wrangler secret put ${secretName} failed (code ${code}): ${stderr}`));
    });
    child.on("error", reject);
  });
}

export async function deleteWorker(workerName) {
  assertWorkerName(workerName);
  const workerDir = getWorkerDir();
  await run("wrangler", ["delete", "--name", workerName, "--force"], {
    cwd: workerDir,
    timeout: 30_000,
  });
}

/** Whether an account holds a Worker by this name. Throws when Cloudflare does not say either way. */
export async function hasWorker(accountId, workerName) {
  assertWorkerName(workerName);
  try {
    await run("wrangler", ["versions", "list", "--name", workerName, "--json"], {
      cwd: getWorkerDir(), timeout: 30_000, env: { ...process.env, CLOUDFLARE_ACCOUNT_ID: accountId },
    });
    return true;
  } catch (err) {
    if (isWorkerMissing(err, workerName)) return false;
    throw new Error("Cloudflare did not say whether that account has your relay, so nothing was deployed. Try again in a minute.");
  }
}

/** Whether an account holds this KV namespace. */
export async function hasNamespace(accountId, id) {
  const rows = await listNamespaces({ ...process.env, CLOUDFLARE_ACCOUNT_ID: accountId });
  return rows.some((row) => row.id === id);
}

/** The Cloudflare accounts this sign-in can deploy to, or null when Wrangler does not say. */
export async function listAccounts() {
  try {
    const { stdout } = await run("wrangler", ["whoami", "--json"], { timeout: 30_000 });
    const { accounts } = JSON.parse(stdout);
    return Array.isArray(accounts) && accounts.length ? accounts.map(({ id, name }) => ({ id, name })) : null;
  } catch {
    return null;
  }
}

export async function login() {
  return new Promise((resolve, reject) => {
    const child = start("wrangler", ["login"], { stdio: "inherit" });
    child.on("close", (code) => {
      if (code === 0) resolve();
      else reject(new Error(`wrangler login exited with code ${code}`));
    });
  });
}
