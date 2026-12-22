// src/commands/install.mjs
import prompts from "prompts";
import { clearIntent, loadConfig, loadIntent, saveConfig, saveIntent, publicOrigin } from "../lib/config.mjs";
import { generateToken } from "../lib/tokens.mjs";
import { ensureWrangler, checkWranglerAuth } from "../lib/prerequisites.mjs";
import { assertWorkerAbsent, deploy, deploymentOptions, putSecret, login } from "../lib/wrangler.mjs";
import { checkRemoteOAuth, createLocationToken } from "../lib/api.mjs";
import { showInstallSuccess, showRotatedToken, showError } from "../lib/display.mjs";

export async function run(flags) {
  const existing = loadConfig();
  const resuming = existing?.pending_install ?? (existing?.setup_incomplete ? existing : null);
  if (existing && !resuming && !flags.force) {
    showError("A deployment already exists. Run 'unifi-mcp-worker status' to see it.");
    showError("Use 'unifi-mcp-worker install --force' to reinstall or 'unifi-mcp-worker destroy' to start fresh.");
    process.exit(1);
  }
  const replacing = existing && !existing.setup_incomplete;
  const reinstall = replacing || flags.force || resuming?._reinstall;
  if (replacing && flags["worker-name"] && flags["worker-name"] !== existing.worker_name) {
    showError("Use a separate UNIFI_MCP_WORKER_CONFIG_DIR for another Worker or destroy the existing deployment first.");
    process.exit(1);
  }

  const wranglerOk = await ensureWrangler();
  if (!wranglerOk) process.exit(1);

  const authed = await checkWranglerAuth();
  if (!authed) {
    console.log("You need to log in to Cloudflare.");
    await login();
  }

  const resumeFrom = resuming?._resume_step ?? "deploy";
  let workerName, locationName, customDomain, observability;
  // connect links a home with a one-time code, so it needs no location or token yet.
  const forConnect = flags.connect === true;

  if (existing) {
    workerName = existing.worker_name;
    customDomain = existing.custom_domain;
    locationName = resuming?._location_name || flags["location-name"] || "Home Lab";
    observability = resuming?.observability ?? (existing.observability || !!flags.observability);
    if (resuming) console.log(`Resuming install for "${workerName}" from ${resumeFrom} step...`);
  } else if (forConnect) {
    [workerName, locationName, observability] = ["unifi-mcp-relay", "Home", false];
  } else if (flags["non-interactive"] || (flags.force && flags["worker-name"])) {
    workerName = flags["worker-name"] || "unifi-mcp-relay";
    locationName = flags["location-name"] || "Home Lab";
    observability = flags.observability || false;
  } else {
    const answers = await prompts([
      {
        type: "text",
        name: "workerName",
        message: "Worker name",
        initial: "unifi-mcp-relay",
      },
      {
        type: "text",
        name: "baseDomain",
        message: "Base domain (leave blank for default *.workers.dev)",
        initial: "",
      },
      {
        type: "text",
        name: "locationName",
        message: "Location name for your first relay",
        initial: "Home Lab",
      },
      {
        type: "confirm",
        name: "observability",
        message: "Enable observability? (logs stored 7 days in Cloudflare dashboard)",
        initial: false,
      },
    ]);
    workerName = answers.workerName;
    customDomain = answers.baseDomain ? `${answers.workerName}.${answers.baseDomain}` : null;
    locationName = answers.locationName;
    observability = answers.observability;
  }

  if (!workerName || !locationName) {
    showError("Worker name and location name are required.");
    process.exit(1);
  }

  // Once both secrets have been applied, rotations and recovery use the
  // same top-level credentials as every other command.
  const credentials = resumeFrom === "location" ? existing : resuming;
  const agentToken = credentials?.agent_token ?? generateToken();
  const adminToken = credentials?.admin_token ?? generateToken();
  const tokens = { agent_token: agentToken, admin_token: adminToken };
  function checkpoint(step) {
    const pending = { _resume_step: step, _location_name: locationName, _reinstall: reinstall, observability };
    if (forConnect) pending._for_connect = true;
    if (!replacing) {
      saveConfig({ ...deployment, ...tokens, ...pending, setup_incomplete: true });
    } else if (step === "secrets") {
      saveConfig({ ...existing, pending_install: { ...pending, ...tokens } });
    } else {
      saveConfig({ ...existing, ...tokens, pending_install: pending });
    }
  }

  const deployment = { ...existing, worker_name: workerName, custom_domain: customDomain || null, observability };
  if (flags.accountId) deployment.account_id = flags.accountId;
  try {
    if (resumeFrom === "deploy") {
      if (flags.force || existing) {
        const target = await checkRemoteOAuth(existing, flags, workerName);
        deployment.custom_domain = target.custom_domain;
      } else {
        // Only an account that is known can tell this Worker from one of the same name elsewhere.
        const intent = { worker_name: workerName, account_id: flags.accountId };
        const before = loadIntent();
        const ours = intent.account_id && before?.worker_name === workerName && before.account_id === intent.account_id;
        if (!ours) await assertWorkerAbsent(workerName).catch((err) => {
          if (!forConnect) throw err;
          throw new Error(`Your Cloudflare account may already have a relay named "${workerName}", and this computer does not have ` +
            "its settings. Run connect on the computer that set it up, or copy the .unifi-mcp-worker folder from that computer's " +
            "home folder to this one. Nothing was changed.");
        });
        if (intent.account_id) saveIntent(intent);
      }
      console.log(`\nDeploying worker "${workerName}"...`);
      const result = await deploy(workerName, deploymentOptions(deployment));
      if (!result.workerUrl) throw new Error("Wrangler did not report a Worker URL.");
      if (existing && publicOrigin({ worker_url: result.workerUrl }) !== existing.oauth.public_origin) {
        throw new Error("Deployment URL changed. Verify the Cloudflare account and saved Worker URL.");
      }
      deployment.worker_url = result.workerUrl;
      console.log(`Deployed to ${deployment.worker_url}`);
      checkpoint("secrets");
      clearIntent();
    }

    if (resumeFrom === "deploy" || resumeFrom === "secrets") {
      console.log("Setting AGENT_TOKEN...");
      await putSecret(workerName, "AGENT_TOKEN", agentToken);
      console.log("Setting ADMIN_TOKEN...");
      await putSecret(workerName, "ADMIN_TOKEN", adminToken);
      checkpoint("location");
    }

    if (forConnect) {
      const { setup_incomplete, _resume_step, _location_name, _reinstall, _for_connect, ...complete } = deployment;
      const now = new Date().toISOString();
      saveConfig({
        ...complete, ...tokens, locations: deployment.locations ?? [], auto_update_repo: null, created_at: now, last_upgraded: now,
      });
      console.log("Your relay is ready.");
      return;
    }

    console.log(`Creating location "${locationName}"...`);
    await new Promise((r) => setTimeout(r, 3000));
    const workerUrl = publicOrigin(deployment);
    const loc = await createLocationToken(workerUrl, adminToken, locationName);
    if (!loc.locationId || !loc.relayToken) throw new Error("The Worker did not confirm location creation.");

    const { pending_install, setup_incomplete, _resume_step, _location_name, _reinstall, ...complete } = deployment;
    const now = new Date().toISOString();
    saveConfig({
      ...complete, ...tokens,
      locations: [
        ...(deployment.locations ?? []).filter(row => row.location_id !== loc.locationId),
        { location_name: locationName, relay_token: loc.relayToken, location_id: loc.locationId, created_at: now },
      ],
      auto_update_repo: deployment.auto_update_repo ?? null,
      created_at: deployment.created_at ?? now, last_upgraded: now,
    });
    if (reinstall) {
      console.log(`Reinstalled ${workerUrl}. OAuth grants are unchanged.`);
      showRotatedToken("AGENT_TOKEN", "agent_token", agentToken, "Update bearer-token clients.");
      showRotatedToken("ADMIN_TOKEN", "admin_token", adminToken, "Update other admin clients.");
      showRotatedToken("RELAY_TOKEN", "locations", loc.relayToken, `Update the relay for "${locationName}".`);
    } else {
      showInstallSuccess({ workerUrl, agentToken, adminToken, relayToken: loc.relayToken, locationName });
    }
  } catch (err) {
    showError(`Install failed: ${err.message}`);
    const saved = loadConfig();
    if (saved?.setup_incomplete || saved?.pending_install) {
      console.error(`Partial state saved. Re-run 'unifi-mcp-worker ${forConnect ? "connect" : "install"}' to resume.`);
    }
    process.exit(1);
  }
}
