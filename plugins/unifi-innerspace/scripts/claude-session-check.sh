#!/bin/sh
# Console-login setup notice only; never print an option, a project setting or a credential.
[ "$1" = innerspace ] || exit 0
if [ -n "${CLAUDE_PLUGIN_OPTION_HOST:-}" ]; then
  # Other consoles in console files need this one named, with the identity setup
  # records; without both the server refuses to start. Names the directory only.
  consoles="${UNIFI_INNERSPACE_CONSOLES_DIR:-$HOME/.config/unifi-mcp/innerspace.d}"
  # The console directory as JSON string text: control characters dropped, backslash
  # and quote escaped. The path itself is only read, never changed.
  json_text() { printf '%s' "$1" | tr -d '\000-\037' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
  consoles_json=$(json_text "$consoles")
  for console_file in "$consoles"/*.env; do
    [ -e "$console_file" ] || continue
    if [ -z "${CLAUDE_PLUGIN_OPTION_CONSOLE_NAME:-}" ] || [ -z "${CLAUDE_PLUGIN_OPTION_CONSOLE_IDENTITY:-}" ]; then
      printf '{"systemMessage":"UniFi InnerSpace plugin: other consoles are configured in %s, but this console has no name, so the InnerSpace server will not start. Ask Claude to name it with the unifi-innerspace-setup skill, then run /reload-plugins.","hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"Console files exist in %s, but the unifi-innerspace plugin options give this console no name or no recorded identity, so the server refuses to start. Offer to name it with the unifi-innerspace-setup skill (scripts/set-env.sh --target claude UNIFI_INNERSPACE_CONSOLE_NAME=<name>), which records its identity; never set the identity by hand."}}\n' "$consoles_json" "$consoles_json"
    fi
    break
  done
  exit 0
fi
printf '%s\n' '{"systemMessage":"UniFi InnerSpace needs its console host and login. If setup is needed, use the unifi-innerspace-setup skill and then /reload-plugins or start a new session.","hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"The InnerSpace plugin has no console host saved, so its server starts in setup mode, unless the environment that starts Claude Code sets the shared UNIFI_HOST: the server then falls back to it, and to the shared login keys, key by key. InnerSpace uses the console login session only, never an API key. Offer the unifi-innerspace-setup skill, which pins the console certificate before any password is entered; never ask for or print a password. Use /mcp reconnect plugin:unifi-innerspace:unifi-innerspace only if the server is shown as failed."}}'
