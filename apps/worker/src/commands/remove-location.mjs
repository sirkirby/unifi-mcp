// src/commands/remove-location.mjs
import prompts from "prompts";
import { loadConfig, saveConfig } from "../lib/config.mjs";
import { deleteLocation, patiently } from "../lib/api.mjs";
import { showError } from "../lib/display.mjs";

export async function run(flags) {
  const config = loadConfig();
  if (!config?.locations?.length) {
    showError("No locations configured.");
    process.exit(1);
  }

  let location;
  if (flags["location-name"]) {
    location = config.locations.find((l) => l.location_name === flags["location-name"]);
  } else if (flags["non-interactive"]) {
    showError("--location-name is required in non-interactive mode.");
    process.exit(1);
  } else {
    const { index } = await prompts({
      type: "select",
      name: "index",
      message: "Which location do you want to remove?",
      choices: config.locations.map((l, value) => ({ title: l.location_name, value })),
    });
    if (index === undefined) return;
    location = config.locations[index];
  }
  if (!location) {
    showError(`Location "${flags["location-name"]}" not found.`);
    process.exit(1);
  }

  if (!flags.yes) {
    if (flags["non-interactive"]) {
      showError("Pass --yes to confirm removing the location.");
      process.exit(1);
    }
    const { confirmed } = await prompts({
      type: "confirm",
      name: "confirmed",
      message: `Remove "${location.location_name}"? Its relay is disconnected and its token stops working.`,
      initial: false,
    });
    if (!confirmed) return;
  }

  try {
    const existed = await patiently(() => deleteLocation(config.worker_url, config.admin_token, location.location_id));
    config.locations = config.locations.filter((l) => l !== location);
    saveConfig(config);
    console.log(existed ? `Removed "${location.location_name}".` : `"${location.location_name}" was already gone from the Worker.`);
  } catch (err) {
    showError(`Could not remove the location: ${err.message}`);
    process.exit(1);
  }
}
