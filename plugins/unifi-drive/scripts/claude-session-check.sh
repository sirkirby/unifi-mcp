#!/bin/sh
# Setup notice only: no earlier plugin version kept Drive settings in the project,
# so there is nothing to migrate. Never inspect or print a credential.
[ "$1" = drive ] || exit 0
if [ -n "${CLAUDE_PLUGIN_OPTION_HOST:-}" ]; then
  # Other NAS consoles in console files need this one named, with the identity setup
  # records; without both the server refuses to start. Names the directory only.
  consoles="${UNIFI_DRIVE_CONSOLES_DIR:-$HOME/.config/unifi-mcp/drive.d}"
  # The console directory as JSON string text: control characters dropped, backslash
  # and quote escaped. The path itself is only read, never changed.
  json_text() { printf '%s' "$1" | tr -d '\000-\037' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
  consoles_json=$(json_text "$consoles")
  for console_file in "$consoles"/*.env; do
    [ -e "$console_file" ] || continue
    if [ -z "${CLAUDE_PLUGIN_OPTION_CONSOLE_NAME:-}" ] || [ -z "${CLAUDE_PLUGIN_OPTION_CONSOLE_IDENTITY:-}" ]; then
      printf '{"systemMessage":"UniFi Drive plugin: other consoles are configured in %s, but this NAS has no name, so the UniFi Drive server will not start. Ask Claude to name it with the unifi-drive-setup skill, then run /reload-plugins.","hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"Console files exist in %s, but the unifi-drive plugin options give this NAS no name or no recorded identity, so the server refuses to start. Offer to name it with the unifi-drive-setup skill (scripts/set-env.sh --target claude UNIFI_DRIVE_CONSOLE_NAME=<name>), which records its identity; never set the identity by hand."}}\n' "$consoles_json" "$consoles_json"
    fi
    break
  done
  exit 0
fi
printf '%s\n' '{"systemMessage":"UniFi Drive plugin: no NAS host is set. If setup is needed, use the unifi-drive-setup skill and then /reload-plugins or start a new session.","hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"The UniFi Drive server connects to the NAS itself, a separate UniFi OS console from the gateway, with a local account on that NAS. Its host option is empty, so it starts in setup mode. Offer the unifi-drive-setup skill; never reuse the gateway host or shared console credentials, and never print a password. Use /mcp reconnect plugin:unifi-drive:unifi-drive only if the server is shown as failed."}}'
