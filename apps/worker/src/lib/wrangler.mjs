// src/lib/wrangler.mjs
import { execFile, spawn } from "node:child_process";
import { promisify } from "node:util";
import { readFileSync, writeFileSync, rmSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { assertWorkerName, resolveCommand } from "./command.mjs";

const execFileAsync = promisify(execFile);

function run(cmd, args, options) {
  const resolved = resolveCommand(cmd, args);
  return execFileAsync(resolved.file, resolved.args, { ...options, ...resolved.options });
}

function start(cmd, args, options) {
  const resolved = resolveCommand(cmd, args);
  return spawn(resolved.file, resolved.args, { ...options, ...resolved.options });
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

function namespaceId(id) {
  if (typeof id !== "string" || !/^[a-f0-9]{32}$/i.test(id)) {
    throw new Error("Missing or invalid OAuth KV namespace ID. Restore the deployment config before redeploying.");
  }
  return id;
}

export async function createNamespace(workerName) {
  assertWorkerName(workerName);
  const { stdout } = await run("wrangler", ["kv", "namespace", "create", workerName + "-oauth"], {
    cwd: getWorkerDir(), timeout: 30_000,
  });
  // Wrangler prints the binding snippet in the project's config format.
  return namespaceId(stdout.match(/(?:^|[,{\s])"?id"?\s*[:=]\s*"([a-f0-9]{32})"/i)?.[1]);
}

export async function deleteNamespace(id) {
  await run("wrangler", ["kv", "namespace", "delete", "--namespace-id", namespaceId(id), "--skip-confirmation"], {
    cwd: getWorkerDir(), timeout: 30_000,
  });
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

export async function login() {
  return new Promise((resolve, reject) => {
    const child = start("wrangler", ["login"], { stdio: "inherit" });
    child.on("close", (code) => {
      if (code === 0) resolve();
      else reject(new Error(`wrangler login exited with code ${code}`));
    });
  });
}
