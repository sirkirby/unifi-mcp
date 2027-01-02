# Changelog

User-visible changes to the UniFi MCP plugins (`unifi-network`, `unifi-protect`,
`unifi-access`, `unifi-sitemanager`, `unifi-drive`, `unifi-innerspace` and `unifi-intelligence`), newest first. Each plugin has its own
version. A release that only moves a plugin's server pin links to that server's
release notes. Every server, the API, the relay and the worker publish their own
notes on [GitHub Releases](https://github.com/sirkirby/unifi-mcp/releases).

Read the [plugin upgrade guide](docs/plugin-upgrade.md) before updating an
existing install.

<!-- New entries go below this line, newest first; the release writeback inserts here. -->

## 2027-01-02 — unifi-network 1.36.2, unifi-protect 1.24.2, unifi-access 1.15.0

- Pins `unifi-network-mcp` [0.67.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.67.2), `unifi-protect-mcp` [0.27.2](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.27.2) and `unifi-access-mcp` [0.18.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.18.0).


## 2027-01-02 — unifi-access 1.14.3

- The skill no longer suggests adding or revoking cards, PINs and wallet passes through the server. Those two tools never worked and will be removed. Do it in UniFi Access instead.


## 2027-01-02 — unifi-network 1.36.1, unifi-protect 1.24.1, unifi-access 1.14.2, unifi-drive 1.9.2

- Pins `unifi-network-mcp` [0.67.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.67.1), `unifi-protect-mcp` [0.27.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.27.1), `unifi-access-mcp` [0.17.2](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.17.2) and `unifi-drive-mcp` [0.8.2](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.8.2).


## 2027-01-02 — unifi-access 1.14.1, unifi-innerspace 1.7.1, unifi-drive 1.9.1

- Pins `unifi-access-mcp` [0.17.1](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.17.1), `unifi-innerspace-mcp` [0.7.1](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.7.1) and `unifi-drive-mcp` [0.8.1](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.8.1).


## 2027-01-02 — unifi-network 1.36.0, unifi-protect 1.24.0

- Pins `unifi-network-mcp` [0.67.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.67.0) and `unifi-protect-mcp` [0.27.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.27.0).


## 2027-01-02 — unifi-network 1.35.2

- The Network skill no longer says that most applications are missing from the traffic
  identification list. Network 11 lists over 2,000 of them, streaming and social media
  included, and a search by name now covers the whole list.


## 2027-01-02 — unifi-network 1.35.1

- Pins `unifi-network-mcp` [0.66.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.66.1).


## 2027-01-02 — unifi-network 1.35.0

- Pins `unifi-network-mcp` [0.66.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.66.0).


## 2027-01-01 — unifi-network 1.34.0, unifi-protect 1.23.0, unifi-access 1.14.0, unifi-sitemanager 1.5.0, unifi-innerspace 1.7.0, unifi-drive 1.9.0

- Setup can use a login you keep in 1Password. Give the plugin a service account's
  token, and setup lists what is in the vault and lets you pick the login. The server
  reads it from there when it connects, so no password or key is copied. Setup sees
  item, field and user names, never a password or key.
- New Claude Code options: the 1Password token, the place of the password and API key
  in 1Password, and "Connect on first use", which runs a password command when a tool
  first needs it instead of when every session starts.


## 2027-01-01 — unifi-network 1.33.0, unifi-protect 1.22.0, unifi-access 1.13.0, unifi-sitemanager 1.4.0, unifi-innerspace 1.6.0, unifi-drive 1.8.0

- Pins `unifi-network-mcp` [0.65.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.65.0), `unifi-protect-mcp` [0.26.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.26.0), `unifi-access-mcp` [0.17.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.17.0), `unifi-sitemanager-mcp` [0.5.0](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.5.0), `unifi-innerspace-mcp` [0.7.0](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.7.0) and `unifi-drive-mcp` [0.8.0](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.8.0).


## 2026-12-31 — unifi-network 1.32.3

- Pins `unifi-network-mcp` [0.64.3](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.64.3).


## 2026-12-30 — unifi-network 1.32.2

- Pins `unifi-network-mcp` [0.64.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.64.2).


## 2026-12-26 — unifi-network 1.32.1, unifi-protect 1.21.1, unifi-access 1.12.1, unifi-sitemanager 1.3.1, unifi-innerspace 1.5.1, unifi-drive 1.7.1

- Pins `unifi-network-mcp` [0.64.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.64.1), `unifi-protect-mcp` [0.25.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.25.1), `unifi-access-mcp` [0.16.1](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.16.1), `unifi-sitemanager-mcp` [0.4.1](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.4.1), `unifi-innerspace-mcp` [0.6.1](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.6.1) and `unifi-drive-mcp` [0.7.1](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.7.1).


## 2026-12-25 — unifi-network 1.32.0, unifi-protect 1.21.0, unifi-access 1.12.0, unifi-sitemanager 1.3.0, unifi-innerspace 1.5.0, unifi-drive 1.7.0

- Pins `unifi-network-mcp` [0.64.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.64.0), `unifi-protect-mcp` [0.25.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.25.0), `unifi-access-mcp` [0.16.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.16.0), `unifi-sitemanager-mcp` [0.4.0](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.4.0), `unifi-innerspace-mcp` [0.6.0](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.6.0) and `unifi-drive-mcp` [0.7.0](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.7.0).


## 2026-12-24 — unifi-network 1.31.1, unifi-protect 1.20.0

- Pins `unifi-network-mcp` [0.63.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.63.1) and `unifi-protect-mcp` [0.24.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.24.0).


## 2026-12-24 — unifi-protect 1.19.3

- The skills name the right event types for door and window sensors, `sensorOpened` and `sensorClosed`. The two they named before match nothing.

## 2026-12-24 — unifi-network 1.31.0, unifi-protect 1.19.2

- Pins `unifi-network-mcp` [0.63.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.63.0) and `unifi-protect-mcp` [0.23.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.23.1).


## 2026-12-23 — unifi-protect 1.19.1

- Ask for a camera snapshot or an event's picture and your assistant can now see it. The skill says how to ask for one.

## 2026-12-23 — unifi-protect 1.19.0

- Pins `unifi-protect-mcp` [0.23.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.23.0).


## 2026-12-23 — unifi-network 1.30.3

- Pins `unifi-network-mcp` [0.62.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.62.2).


## 2026-12-22 — unifi-network 1.30.2, unifi-protect 1.18.2, unifi-access 1.11.2, unifi-sitemanager 1.2.2, unifi-innerspace 1.4.2, unifi-drive 1.6.2

- Pins `unifi-network-mcp` [0.62.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.62.1), `unifi-protect-mcp` [0.22.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.22.1), `unifi-access-mcp` [0.15.1](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.15.1), `unifi-sitemanager-mcp` [0.3.1](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.3.1), `unifi-innerspace-mcp` [0.5.1](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.5.1) and `unifi-drive-mcp` [0.6.1](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.6.1).


## 2026-12-22 — unifi-network 1.30.1, unifi-protect 1.18.1, unifi-access 1.11.1, unifi-sitemanager 1.2.1, unifi-innerspace 1.4.1, unifi-drive 1.6.1, unifi-intelligence 1.0.3

- Each server now lists separate tools for looking things up (`*_read`), changing
  things (`*_change`) and anything disruptive (`*_disrupt`), so you can always
  allow lookups and still be asked before a reboot. The skills use them.
- Your client asks about the new tools the first time, even if you always allowed
  `*_execute` or `*_batch`. Those no longer appear in the tool list but still
  work, for at least 90 days. With more than one console set up, the servers
  this release installs refuse the old names, so use the new ones. See the
  [upgrade guide](docs/plugin-upgrade.md#separate-read-change-and-disrupt-tools).
- Several lookups together now return their results in one answer, with no job
  to check on.
- Security Patrol, Visitor Audit and Incident Investigation still call each
  lookup by its own name, so you see what is read.


## 2026-12-22 — unifi-network 1.30.0, unifi-protect 1.18.0, unifi-access 1.11.0, unifi-sitemanager 1.2.0, unifi-innerspace 1.4.0, unifi-drive 1.6.0

- Pins `unifi-network-mcp` [0.62.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.62.0), `unifi-protect-mcp` [0.22.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.22.0), `unifi-access-mcp` [0.15.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.15.0), `unifi-sitemanager-mcp` [0.3.0](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.3.0), `unifi-innerspace-mcp` [0.5.0](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.5.0) and `unifi-drive-mcp` [0.6.0](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.6.0).


## 2026-12-22 — unifi-network 1.29.0, unifi-protect 1.17.0, unifi-access 1.10.0, unifi-drive 1.5.0

- Pins `unifi-network-mcp` [0.61.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.61.0), `unifi-protect-mcp` [0.21.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.21.0), `unifi-access-mcp` [0.14.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.14.0) and `unifi-drive-mcp` [0.5.0](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.5.0).


## 2026-12-22 — unifi-network 1.28.2, unifi-protect 1.16.1

- Pins `unifi-network-mcp` [0.60.4](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.60.4) and `unifi-protect-mcp` [0.20.2](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.20.2).


## 2026-12-21 — unifi-network 1.28.1, unifi-access 1.9.2

- Pins `unifi-network-mcp` [0.60.3](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.60.3) and `unifi-access-mcp` [0.13.1](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.13.1).


## 2026-12-21 — unifi-network 1.28.0, unifi-protect 1.16.0

- Claude Code gets the **Allow data-erasing changes** option that Codex and OpenClaw setup already had. For Network it allows deleting a backup, forgetting a client, and backup retention changes that prune stored backups; for Protect it allows turning off face recognition, plate recognition and object indexing. It is off by default; turn it on in `/plugin` or through setup. The matching update or delete option must be on too.
- **If you start Claude Code with `UNIFI_POLICY_NETWORK_DESTRUCTIVE` or `UNIFI_POLICY_PROTECT_DESTRUCTIVE` set in your shell,** the new option replaces that value and starts off. Turn the option on after updating.
- The Network tool reference names `unifi_create_firewall_policy` in full; it had dropped the prefix.

## 2026-12-20 — unifi-network 1.27.3, unifi-protect 1.15.2, unifi-access 1.9.1, unifi-drive 1.4.4, unifi-innerspace 1.3.1, unifi-sitemanager 1.1.13, unifi-intelligence 1.0.2

- The Network, Protect, Access, Drive and InnerSpace skills explain servers set up with more than one console: every tool then takes `console`, a read can name several consoles or `"*"`, and a write names one console and needs the preview token from its own preview, so a batch cannot run it. They also cover the opt-in preview tokens.
- The Network skill describes write permissions as they work: the server allows a write unless a gate denies it, and plugin setup saves create, update and delete as off. It adds the per-port merge rule for switch port overrides (`removed_override_keys`, `unconfirmed_links`), the refusal of uplink changes unless the new port profile matches what the port runs now, and which writes are read back.
- The firewall-manager skill and references block an application with an OON policy and look its ID up with `unifi_list_dpi_categories` or `unifi_list_dpi_applications`; content filters block DNS categories and take no DPI IDs. The firewall-auditor fix templates name real tools, and its history records the firewall engine. The network-health-check skill reads batch results with `unifi_batch_status` and uses the device `status` labels, `upgradable`, and the real alarm, event and health fields.
- The Protect skill lists every write gate, says `protect_ptz_move` pans and tilts, adds `high_quality` live snapshots and the 600x timelapse, and says liveview create and delete only preview. The security digest reads batch results with `protect_batch_status`.
- The Access skill lists the event topics (`unlocks`, `access_denial` and the rest) and the controller's websocket event names, and adds device config to the devices gate.
- The Drive skill covers `drive_create_shared_drive` and counts five writes. The InnerSpace skill says setting a plan's scale is gated as a delete.
- The security-patrol and visitor-audit skills read door events with `topic="unlocks"` and a separate `topic="access_denial"` read; without a topic Access returns only admin events. The intelligence skills explain naming consoles when more than one is in view.
- Setup: the Network and Protect setup skills explain the destructive gate for erasing tools and AI policy turn-offs, Protect setup lists the alarm webhook and full-HD snapshots among the API key features, Drive setup covers shared-drive creation, Access setup says the API port is Codex and OpenClaw only and shared by every console, and Site Manager setup says a plugin upgrade starts in the next Codex session or the next OpenClaw turn.

## 2026-12-20 — unifi-network 1.27.2

- Pins `unifi-network-mcp` [0.60.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.60.2).


## 2026-12-20 — unifi-network 1.27.1

- Pins `unifi-network-mcp` [0.60.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.60.1).


## 2026-12-20 — unifi-protect 1.15.1

- Pins `unifi-protect-mcp` [0.20.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.20.1).


## 2026-12-19 — unifi-sitemanager 1.1.12

- Pins `unifi-sitemanager-mcp` [0.2.4](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.2.4).


## 2026-12-19 — unifi-protect 1.15.0

- The Protect skill and tool reference explain historical snapshots: `protect_get_snapshot` with a `timestamp` returns the recorded frame nearest that time. It needs `include_image=true` and the media-read permission, and comes back at full resolution whatever `width` and `height` say. An empty result means nothing was recorded then or the account lacks media permission. Wording by @beezly.

## 2026-12-19 — unifi-protect 1.14.0

- Pins `unifi-protect-mcp` [0.20.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.20.0).


## 2026-12-18 — unifi-network 1.27.0

- The firewall-manager skill now snapshots the firewall on the server with `unifi_save_firewall_snapshot` before a change, and checks the change with `unifi_compare_firewall_snapshots`, which returns only what changed. It no longer writes snapshot files to disk.

## 2026-12-18 — unifi-network 1.26.0

- Pins `unifi-network-mcp` [0.60.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.60.0).


## 2026-12-18 — unifi-sitemanager 1.1.11

- Pins `unifi-sitemanager-mcp` [0.2.3](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.2.3).

## 2026-12-18 — unifi-sitemanager 1.1.10

- Site Manager setup now tells you to create the API key with Site Manager ticked and UniFi Applications unticked. A key made with the page's defaults can also read Network and Protect on consoles you own through Ubiquiti's cloud, which the server never uses. If your current key has UniFi Applications, create a new one without it and revoke the old one.


## 2026-12-17 — unifi-network 1.25.0

- Pins `unifi-network-mcp` [0.59.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.59.0).


## 2026-12-13 — unifi-network 1.24.0, unifi-protect 1.13.0, unifi-access 1.9.0, unifi-innerspace 1.3.0

- Pins `unifi-network-mcp` [0.58.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.58.0), `unifi-protect-mcp` [0.19.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.19.0), `unifi-access-mcp` [0.13.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.13.0) and `unifi-innerspace-mcp` [0.4.0](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.4.0).


## 2026-12-11 — unifi-network 1.23.6, unifi-protect 1.12.3, unifi-access 1.8.3, unifi-innerspace 1.2.3, unifi-drive 1.4.3

- Pins `unifi-network-mcp` [0.57.4](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.57.4), `unifi-protect-mcp` [0.18.2](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.18.2), `unifi-access-mcp` [0.12.2](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.12.2), `unifi-innerspace-mcp` [0.3.3](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.3.3) and `unifi-drive-mcp` [0.4.3](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.4.3).


## 2026-12-11 — unifi-network 1.23.5, unifi-protect 1.12.2, unifi-access 1.8.2, unifi-drive 1.4.2, unifi-innerspace 1.2.2

- Network, Protect, Access, Drive and InnerSpace setup skills now say what naming this server's only console does: the server checks that console's recorded identity before every login and refuses to log in if the address later reaches a different console. If you replaced the console on purpose, set the same name again to re-pin it.

## 2026-12-11 — unifi-network 1.23.4, unifi-protect 1.12.1, unifi-access 1.8.1, unifi-innerspace 1.2.1, unifi-drive 1.4.1

- Pins `unifi-network-mcp` [0.57.3](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.57.3), `unifi-protect-mcp` [0.18.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.18.1), `unifi-access-mcp` [0.12.1](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.12.1), `unifi-innerspace-mcp` [0.3.2](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.3.2) and `unifi-drive-mcp` [0.4.2](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.4.2).


## 2026-12-10 — unifi-protect 1.12.0, unifi-access 1.8.0, unifi-drive 1.4.0, unifi-innerspace 1.2.0, unifi-network 1.23.3, unifi-sitemanager 1.1.9

- Protect, Access, Drive and InnerSpace: setup can now name this console and add more consoles to one server, as Network does. Name this console first (setup records its identity), then add each other console with `--console-add <name>`; `--console-list` and `--console-remove <name>` manage them. Nothing changes until you add one. Naming a lone console is enough for a gateway such as the cloud worker to reach it by name.
- Each console file takes only what that product's server uses: Drive and InnerSpace take a password but no API key or site; Access also takes the pin for its API key port (`UNIFI_API_SSL_FINGERPRINT`). Setup refuses anything else, and refuses a certificate pin that is not a SHA-256 fingerprint.
- Protect, Access, Drive and InnerSpace: Claude Code gains the console name and identity options, and a new session warns when other consoles are set up but this one has no name yet. The Protect and Access support skills pass the console a problem concerns.
- Every console product: setting this console's name again, even to the same name, reads its identity afresh, which is how a replaced console is re-pinned. The session-start notice stays valid JSON whatever the console directory's path holds.
- Network and Site Manager: setup shares the updated script. Network's setup skill now says that naming a lone console for a gateway changes nothing else. Nothing else changes for them.

## 2026-12-10 — unifi-network 1.23.2, unifi-innerspace 1.1.1, unifi-drive 1.3.1

- Pins `unifi-network-mcp` [0.57.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.57.2), `unifi-innerspace-mcp` [0.3.1](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.3.1) and `unifi-drive-mcp` [0.4.1](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.4.1).


## 2026-12-10 — unifi-protect 1.11.0, unifi-access 1.7.0

- Pins `unifi-protect-mcp` [0.18.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.18.0) and `unifi-access-mcp` [0.12.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.12.0).


## 2026-12-10 — unifi-network 1.23.1, unifi-innerspace 1.1.0, unifi-drive 1.3.0

- Pins `unifi-network-mcp` [0.57.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.57.1), `unifi-innerspace-mcp` [0.3.0](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.3.0) and `unifi-drive-mcp` [0.4.0](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.4.0).


## 2026-12-10 — unifi-network 1.23.0, unifi-protect 1.10.6, unifi-access 1.6.5, unifi-sitemanager 1.1.8, unifi-innerspace 1.0.6, unifi-drive 1.2.5

- Network: a console added with `--console-add` can set its own `UNIFI_CONTROLLER_TYPE` (`auto`, `proxy` or `direct`), for a server that reaches both a UniFi OS console and a self-hosted controller. Setup refuses any other value, since the server would not start with it.
- Network: the support skill passes the console a problem concerns to `unifi_get_support_bundle`, and checks every console only when asked.
- All other plugins: setup shares the updated script. Nothing changes for them.

## 2026-12-10 — unifi-network 1.22.0

- Pins `unifi-network-mcp` [0.57.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.57.0).


## 2026-12-10 — unifi-network 1.21.0, unifi-protect 1.10.5, unifi-access 1.6.4, unifi-sitemanager 1.1.7, unifi-innerspace 1.0.5, unifi-drive 1.2.4

- Network: setup can now add more consoles to one server. Name this console first (setup records its identity), then add each other console with `--console-add <name>`; `--console-list` and `--console-remove <name>` manage them. Each console's file holds only its connection settings, credentials and recorded identity. Once a second console exists, every tool call names its console and every change previews first. Nothing changes until you add one.
- Network: a new session warns when other consoles are set up but this one has no name or recorded identity yet.
- All plugins: setup shares the updated script. It refuses to name a console for servers that only reach one, and nothing else changes for them.

## 2026-12-10 — unifi-network 1.20.0

- Pins `unifi-network-mcp` [0.56.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.56.0).


## 2026-12-10 — unifi-protect 1.10.4

- Pins `unifi-protect-mcp` [0.17.3](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.17.3).


## 2026-12-09 — unifi-network 1.19.3, unifi-protect 1.10.3, unifi-access 1.6.3, unifi-innerspace 1.0.4, unifi-drive 1.2.3

- Pins `unifi-network-mcp` [0.55.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.55.2), `unifi-protect-mcp` [0.17.2](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.17.2), `unifi-access-mcp` [0.11.2](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.11.2), `unifi-innerspace-mcp` [0.2.4](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.2.4) and `unifi-drive-mcp` [0.3.3](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.3.3).


## 2026-12-09 — unifi-network 1.19.2, unifi-protect 1.10.2, unifi-access 1.6.2, unifi-sitemanager 1.1.6, unifi-innerspace 1.0.3, unifi-drive 1.2.2

- Pins `unifi-network-mcp` [0.55.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.55.1), `unifi-protect-mcp` [0.17.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.17.1), `unifi-access-mcp` [0.11.1](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.11.1), `unifi-sitemanager-mcp` [0.2.2](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.2.2), `unifi-innerspace-mcp` [0.2.3](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.2.3) and `unifi-drive-mcp` [0.3.2](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.3.2).


## 2026-12-09 — unifi-network 1.19.1, unifi-protect 1.10.1, unifi-access 1.6.1

- Network: the skill explains the new safety rules. Deleting a backup and forgetting a client need the destructive switch (`UNIFI_POLICY_NETWORK_SYSTEM_DESTRUCTIVE` or `UNIFI_POLICY_NETWORK_CLIENTS_DESTRUCTIVE`). Changes that can cut a device off always need their own preview first, even in bypass mode, and can't run in a batch. The skill also lists the changes the server refuses outright, such as disabling the gateway or blocking your own access.
- Protect: the skill explains that turning off face recognition, plate recognition or object indexing needs `UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE`, and that `protect_delete_recording` deletes nothing.
- Access: the skill explains which device settings `access_update_device_config` refuses to change.

## 2026-12-09 — unifi-network 1.19.0, unifi-protect 1.10.0, unifi-access 1.6.0, unifi-innerspace 1.0.2, unifi-drive 1.2.1

- Pins `unifi-network-mcp` [0.55.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.55.0), `unifi-protect-mcp` [0.17.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.17.0), `unifi-access-mcp` [0.11.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.11.0), `unifi-innerspace-mcp` [0.2.2](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.2.2) and `unifi-drive-mcp` [0.3.1](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.3.1).


## 2026-12-08 — unifi-network 1.18.0, unifi-protect 1.9.0, unifi-access 1.5.7, unifi-drive 1.2.0

- Pins `unifi-network-mcp` [0.54.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.54.0), `unifi-protect-mcp` [0.16.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.16.0), `unifi-access-mcp` [0.10.3](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.10.3) and `unifi-drive-mcp` [0.3.0](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.3.0).


## 2026-12-08 — unifi-protect 1.8.6

- `unifi-protect`: the tool reference has an AI section, ready for the AI device, AI settings and AI policy tools in the next server release.

## 2026-12-08 — unifi-network 1.17.4, unifi-protect 1.8.5, unifi-access 1.5.6, unifi-sitemanager 1.1.5, unifi-drive 1.1.3, unifi-innerspace 1.0.1

- `unifi-drive`: a first Codex or OpenClaw setup now saves the create, update and delete write gates as `false` and the permission mode as `confirm` unless the run sets them, matching Claude Code and InnerSpace. Existing `drive.env` files are unchanged; see the [plugin upgrade guide](docs/plugin-upgrade.md) if you ran a login-only Drive setup before this release.
- Setup now checks `UNIFI_VERIFY_SSL` and `UNIFI_*_VERIFY_SSL`: it accepts the values the servers accept (`true`, `1`, `yes`, `false`, `0`, `no`, in any case and with surrounding spaces) and saves them as `true` or `false`, and it refuses anything else (such as a typo, `on` or `off`) without changing your settings, instead of saving a value that silently turns certificate verification off.
- Claude Code setup refuses a setting it has no option for, such as an operation-gate budget or the read-only switch, without calling it a per-category policy override. Nothing is changed, as before.
- OpenClaw setup no longer says an open session keeps an unconfigured server after a rerun that changes settings: the session keeps the server it started with, unconfigured or on its earlier settings.
- `unifi-network`: the tool reference has a Matter & Thread section, ready for the read-only Matter and Thread tools in the next server release.

## 2026-12-02 — unifi-innerspace 1.0.0

- New plugin for the InnerSpace server: read floor plans, placed devices and walls on a UniFi console, read plan images as MCP resources, and edit a plan's layout with a preview before every change. It pins `unifi-innerspace-mcp` [0.2.1](https://github.com/sirkirby/unifi-mcp/releases/tag/innerspace/v0.2.1).
- Setup takes the console login only: host, username and one password source, plus port, TLS and registration settings and the write gates. It refuses any API key and the shared `UNIFI_*` login keys, the setup skill pins the console certificate before a password is entered, and every write stays off until you allow it.

## 2026-12-02 — unifi-network 1.17.3, unifi-protect 1.8.4, unifi-access 1.5.5, unifi-sitemanager 1.1.4, unifi-drive 1.1.2

- Setup treats InnerSpace settings found in an older project settings file as another plugin's settings. They are never copied into this plugin's settings or offered for migration. Nothing else about setup changes.

## 2026-12-02 — unifi-network 1.17.2

- Pins `unifi-network-mcp` [0.53.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.53.2).


## 2026-11-29 — unifi-network 1.17.1

- Pins `unifi-network-mcp` [0.53.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.53.1).


## 2026-11-28 — unifi-network 1.17.0

- Pins `unifi-network-mcp` [0.53.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.53.0).


## 2026-11-28 — unifi-network 1.16.0

- Pins `unifi-network-mcp` [0.52.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.52.0).


## 2026-11-28 — unifi-drive 1.1.1, unifi-network 1.15.1

- The Drive skill counts its 22 tools and says how to use the new ones: page the system log with `next_cursor`, leave disk-stats samples off unless needed, identify scheduled snapshots by their label, and read a user's access level.
- The network skill's ACL tip points to `unifi_set_acl_rule_order` for reordering a whole rule chain.

## 2026-11-28 — unifi-network 1.15.0, unifi-drive 1.1.0

- Pins `unifi-network-mcp` [0.51.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.51.0) and `unifi-drive-mcp` [0.2.0](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.2.0).


## 2026-11-28 — unifi-drive 1.0.1

- Prepares the Drive tool reference for the log, performance, snapshot and user tools that the next Drive server release adds. Nothing changes in what the plugin does until that release moves its pin.

## 2026-11-28 — unifi-network 1.14.8, unifi-access 1.5.4

- Pins `unifi-network-mcp` [0.50.4](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.50.4) and `unifi-access-mcp` [0.10.2](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.10.2).


## 2026-11-25 — unifi-network 1.14.7

- The network skill's tool reference explains how to reorder MAC ACL rules: order is each rule's `acl_index` (lower is evaluated first), changed with `unifi_update_acl_rule`.


## 2026-11-25 — unifi-drive 1.0.0

- New plugin for the UniFi Drive server on a UniFi NAS: storage pools, RAID state, disk SMART health and shared drives, plus preview-first writes that turn SMB, NFS or Time Machine on or off and add, change or remove NFS clients. It pins `unifi-drive-mcp` [0.1.0](https://github.com/sirkirby/unifi-mcp/releases/tag/drive/v0.1.0).
- Setup takes the NAS's own host, a local account on the NAS and one password source. It never reuses the gateway's host or shared console credentials, and every write stays off until you allow it.


## 2026-11-25 — unifi-network 1.14.6, unifi-protect 1.8.3, unifi-access 1.5.3, unifi-sitemanager 1.1.3

- Setup treats UniFi Drive settings found in an older project settings file as another plugin's settings. They are never copied into this plugin's settings or offered for migration. Nothing else about setup changes.


## 2026-11-24 — unifi-network 1.14.5, unifi-protect 1.8.2, unifi-access 1.5.2, unifi-sitemanager 1.1.2

- Pins `unifi-network-mcp` [0.50.3](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.50.3), `unifi-protect-mcp` [0.15.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.15.1), `unifi-access-mcp` [0.10.1](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.10.1) and `unifi-sitemanager-mcp` [0.2.1](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.2.1).


## 2026-11-22 — unifi-network 1.14.4

- Pins `unifi-network-mcp` [0.50.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.50.2).


## 2026-11-21 — unifi-network 1.14.3

- `unifi-network`: the firewall manager skill says a policy's `description` can now be changed (an empty string clears it), and that `unifi_update_firewall_policy` refuses unknown top-level fields by name instead of dropping them, as the pinned server does.

## 2026-11-21 — unifi-network 1.14.2

- Pins `unifi-network-mcp` [0.50.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.50.1).


## 2026-11-21 — unifi-network 1.14.1, unifi-protect 1.8.1, unifi-access 1.5.1, unifi-sitemanager 1.1.1

- The skills describe batches as the pinned servers run them: writes in a batch run one at a time in the order you submit them, reads run side by side up to a limit, and the new `*_batch_cancel` tool withdraws jobs that have not started. Batch status now shows `queued` (with the job's place in line) and `cancelled`.
- `unifi-network`: the firewall manager skill now covers reordering policies with a username and password (`unifi_get_firewall_policy_order` and `unifi_set_firewall_policy_order`), not only with an API key, and names `UNIFI_NETWORK_API_KEY` first. It also says that changing a policy's source or destination target clears the old IP, address-group and network selections, so they cannot come back if you switch the target back later. The skill explains that a call refused because the controller is busy changed nothing and can be retried.

## 2026-11-21 — unifi-network 1.14.0, unifi-protect 1.8.0, unifi-access 1.5.0, unifi-sitemanager 1.1.0

- Pins `unifi-network-mcp` [0.50.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.50.0), `unifi-protect-mcp` [0.15.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.15.0), `unifi-access-mcp` [0.10.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.10.0) and `unifi-sitemanager-mcp` [0.2.0](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.2.0).


## 2026-11-20 — unifi-network 1.13.2, unifi-protect 1.7.3, unifi-access 1.4.6

- Pins `unifi-network-mcp` [0.49.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.49.2), `unifi-protect-mcp` [0.14.2](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.14.2) and `unifi-access-mcp` [0.9.4](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.9.4).


## 2026-11-20 — unifi-network 1.13.1

- Pins `unifi-network-mcp` [0.49.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.49.1).


## 2026-11-20 — unifi-network 1.13.0

- Pins `unifi-network-mcp` [0.49.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.49.0).


## 2026-11-20 — unifi-network 1.12.4, unifi-protect 1.7.2, unifi-access 1.4.5, unifi-sitemanager 1.0.5

- Pins `unifi-network-mcp` [0.48.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.48.2), `unifi-protect-mcp` [0.14.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.14.1), `unifi-access-mcp` [0.9.3](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.9.3) and `unifi-sitemanager-mcp` [0.1.4](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.1.4).


## 2026-11-20 — unifi-network 1.12.3, unifi-protect 1.7.1, unifi-access 1.4.4, unifi-sitemanager 1.0.4

- The Network, Protect and Access setup skills say a server whose host is not the `UNIFI_HOST` console needs its own username and password (or API key): newer server releases ignore the shared ones there and log which variable they ignored. `--migrate` copies shared credentials from project settings only when the plugin's host after migration is the project's `UNIFI_HOST`, and names any it leaves behind.
- unifi-sitemanager ships the same setup helper; its setup is unchanged.


## 2026-11-20 — unifi-protect 1.7.0

- Pins `unifi-protect-mcp` [0.14.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.14.0).


## 2026-11-19 — unifi-network 1.12.2

- Pins `unifi-network-mcp` [0.48.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.48.1).


## 2026-11-19 — unifi-network 1.12.1

- The setup skill describes API-key-only Network access as verified reads (inventory, settings, system information and rule lists); mutations, events, statistics reports and full client details still need a username and password.


## 2026-11-17 — unifi-network 1.12.0

- Pins `unifi-network-mcp` [0.48.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.48.0).


## 2026-11-17 — unifi-network 1.11.1

- Pins `unifi-network-mcp` [0.47.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.47.1).


## 2026-11-17 — unifi-network 1.11.0, unifi-protect 1.6.3, unifi-access 1.4.3, unifi-sitemanager 1.0.3

- Pins `unifi-network-mcp` [0.47.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.47.0), `unifi-protect-mcp` [0.13.2](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.13.2), `unifi-access-mcp` [0.9.2](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.9.2) and `unifi-sitemanager-mcp` [0.1.3](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.1.3).


## 2026-11-15 — unifi-network 1.10.0

- Pins `unifi-network-mcp` [0.46.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.46.0).


## 2026-11-15 — unifi-network 1.9.6

- The firewall-manager skill looks up DPI category IDs with `unifi_list_dpi_categories`; `unifi_get_dpi_stats` returns restriction rules, not categories. The firewall-auditor skill and the tool reference describe `unifi_get_dpi_stats` the same way.


## 2026-11-14 — unifi-network 1.9.5, unifi-protect 1.6.2, unifi-access 1.4.2, unifi-sitemanager 1.0.2

- Pins `unifi-network-mcp` [0.45.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.45.2), `unifi-protect-mcp` [0.13.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.13.1), `unifi-access-mcp` [0.9.1](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.9.1) and `unifi-sitemanager-mcp` [0.1.2](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.1.2).


## 2026-11-13 — unifi-sitemanager 1.0.1

- Pins `unifi-sitemanager-mcp` [0.1.1](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.1.1).


## 2026-11-13 — unifi-sitemanager 1.0.0

- New plugin for the read-only Site Manager server: hosts, sites, devices, ISP metrics and SD-WAN configurations across every console on a Ubiquiti account. It pins `unifi-sitemanager-mcp` [0.1.0](https://github.com/sirkirby/unifi-mcp/releases/tag/sitemanager/v0.1.0).
- Setup takes one Site Manager API key, or a file or command that provides it. It never asks for a console host, username or password, and it refuses to reuse a console API key.


## 2026-11-13 — unifi-network 1.9.4, unifi-protect 1.6.1, unifi-access 1.4.1

- Setup treats a Site Manager key found in an older project settings file as another plugin's setting. It is never copied into this plugin's settings or offered for migration. Nothing else about setup changes.


## 2026-11-12 — unifi-network 1.9.3

- Pins `unifi-network-mcp` [0.45.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.45.1).


## 2026-11-12 — unifi-protect 1.6.0

- Pins `unifi-protect-mcp` [0.13.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.13.0).


## 2026-11-06 — unifi-network 1.9.2

- `firewall-auditor` can be installed by agents that scan skills before installing. The audit-history step no longer pipes JSON into an interpreter, and the DNS-redirect test uses named placeholders (`UNUSED_IP` for a documentation-range address nothing answers, `SYNTHETIC_A_RECORD` for the synthetic answer) instead of literal addresses.
- The same step no longer interpolates the score JSON into an inline Python program. That removes a quoting hazard the scanner classifies as obfuscation; a history file that exists but cannot be parsed still fails loudly instead of being silently replaced.


## 2026-11-05 — unifi-network 1.9.1

- The Network skill now says port override tools merge by port: send only the ports to change, and clear a port's override with `remove_port_idxs`. It no longer tells agents to send the full array.
- It also explains that fixed IP reservations land on the network that holds the address (or `network_id`), and how to release a fixed IP while a local DNS record is on.


## 2026-11-06 — unifi-network 1.9.0

- Pins `unifi-network-mcp` [0.45.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.45.0).


## 2026-11-05 — unifi-network 1.8.1

- Pins `unifi-network-mcp` [0.44.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.44.1).


## 2026-11-05 — unifi-network 1.8.0, unifi-protect 1.5.0, unifi-access 1.4.0

- Claude Code: a new **Certificate fingerprint** option pins the console's certificate, so the server checks the console's identity even on its factory self-signed certificate. Access adds **API port certificate fingerprint** for the API key port, which presents a different certificate. A pin also stops the startup warning about unchecked connections. See [TLS verification](docs/tls-verification.md).
- Setup, in every client, now offers to read and set the fingerprint.
- Claude Code: if you set `UNIFI_<PRODUCT>_SSL_FINGERPRINT` in Claude Code's environment, the plugin's option now takes its place, and an empty option leaves the certificate unchecked. A session-start notice names the variable until you save it as the option.


## 2026-11-03 — unifi-network 1.7.0, unifi-protect 1.4.0, unifi-access 1.3.0

- Pins `unifi-network-mcp` [0.44.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.44.0), `unifi-protect-mcp` [0.12.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.12.0) and `unifi-access-mcp` [0.9.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.9.0).


## 2026-11-02 — unifi-network 1.6.2

- Pins `unifi-network-mcp` [0.43.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.43.2).


## 2026-10-30 — unifi-network 1.6.1

- Pins `unifi-network-mcp` [0.43.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.43.1).


## 2026-10-30 — unifi-network 1.6.0

- Pins `unifi-network-mcp` [0.43.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.43.0).


## 2026-10-29 — unifi-access 1.2.0

- Pins `unifi-access-mcp` [0.8.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.8.0).


## 2026-10-29 — unifi-network 1.5.0, unifi-protect 1.3.0

- Pins `unifi-network-mcp` [0.42.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.42.0) and `unifi-protect-mcp` [0.11.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.11.0).


## 2026-10-28 — unifi-access 1.1.0

- Pins `unifi-access-mcp` [0.7.0](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.7.0).


## 2026-10-28 — unifi-network 1.4.0, unifi-protect 1.2.0

- Pins `unifi-network-mcp` [0.41.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.41.0) and `unifi-protect-mcp` [0.10.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.10.0).


## 2026-10-24 — unifi-network 1.3.0

- Pins `unifi-network-mcp` [0.40.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.40.0).


## 2026-10-23 — unifi-network 1.2.6, unifi-protect 1.1.10, unifi-access 1.0.8, unifi-intelligence 1.0.1

- Each plugin now ships its own icon, which Codex shows in its plugin list and composer and Anthropic's plugin directory uses for a listing. Nothing else changes.


## 2026-10-22 — unifi-network 1.2.5, unifi-protect 1.1.9, unifi-access 1.0.7

- Claude Code setup no longer risks losing a password or API key held in the system keychain when you switch it to a `_FILE` or `_COMMAND` provider on a newer Claude Code release. Setup now saves and verifies the new provider before it clears the secret, rolls back if Claude Code keeps the secret, and keeps a saved credential if a step fails or is interrupted; rerunning setup finishes the switch. On those releases, switch one credential per setup run.


## 2026-10-22 — unifi-access 1.0.6

- Pins `unifi-access-mcp` [0.6.17](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.6.17).


## 2026-10-22 — unifi-protect 1.1.8

- Pins `unifi-protect-mcp` [0.9.5](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.9.5).


## 2026-10-22 — unifi-network 1.2.4

- Pins `unifi-network-mcp` [0.39.3](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.39.3).


## 2026-10-22 — unifi-network 1.2.3

- Pins `unifi-network-mcp` [0.39.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.39.2).


## 2026-10-22 — unifi-network 1.2.2, unifi-protect 1.1.7, unifi-access 1.0.5

- The Claude Code prerequisite check no longer fails when the project's `.claude/settings.local.json` has no `env` block, for example when it holds only permissions. It used to report a generic uv or CLI problem.

## 2026-10-20 — unifi-network 1.2.1

- Pins `unifi-network-mcp` [0.39.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.39.1).


## 2026-10-18 — unifi-network 1.2.0

- Pins `unifi-network-mcp` [0.39.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.39.0).


## 2026-10-18 — unifi-network 1.1.9

- The firewall auditor no longer reports a predefined UniFi system policy as shadowed (HYG-05) when a user policy deliberately overrides it, such as blocking guest DNS to internal resolvers. It lists those overrides in the report without changing the score.

## 2026-10-18 — unifi-network 1.1.8

- Pins `unifi-network-mcp` [0.38.6](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.38.6).


## 2026-10-17 — unifi-access 1.0.4

- Pins `unifi-access-mcp` [0.6.16](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.6.16).


## 2026-10-17 — unifi-protect 1.1.6

- Pins `unifi-protect-mcp` [0.9.4](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.9.4).


## 2026-10-17 — unifi-network 1.1.7

- Pins `unifi-network-mcp` [0.38.5](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.38.5).


## 2026-10-17 — unifi-network 1.1.6

- Pins `unifi-network-mcp` [0.38.4](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.38.4).


## 2026-10-15 — unifi-protect 1.1.5

- Pins `unifi-protect-mcp` [0.9.3](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.9.3).


## 2026-10-15 — unifi-network 1.1.5

- Pins `unifi-network-mcp` [0.38.3](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.38.3).


## 2026-10-14 — unifi-network 1.1.4, unifi-protect 1.1.4, unifi-access 1.0.3

- Pins `unifi-network-mcp` [0.38.2](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.38.2), `unifi-protect-mcp` [0.9.2](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.9.2) and `unifi-access-mcp` [0.6.15](https://github.com/sirkirby/unifi-mcp/releases/tag/access/v0.6.15).


## 2026-10-13 — unifi-network 1.1.3, unifi-protect 1.1.3, unifi-access 1.0.2

- **Codex has the UniFi tools in its first session after setup.** Codex setup and
  `--refresh` start the plugin's server once, in setup mode with no credentials, so
  Codex doesn't hit a server's slow first launch. A failed warm-up prints a notice
  and never fails setup.

## 2026-10-13 — unifi-intelligence 1.0.0

- **A new plugin, listed in the Claude Code and Codex marketplaces.** It ships
  skills only: Incident Investigation, Security Patrol and Visitor Audit. It
  replaces the unlisted `cross-product` bundle.
- **It needs the Network and Protect plugins.** Claude Code installs
  `unifi-network` and `unifi-protect` with it; on Codex and OpenClaw, install and
  set up those two first.
- **Incident Investigation runs locally.** It investigates one Network device
  incident with Protect camera context from the servers' read-only incident
  evidence tools, and cites every claim.
- **Security Patrol and Visitor Audit need the cloud worker**, which provides the
  merged location timeline through a connected relay.

## 2026-10-13 — unifi-network 1.1.2, unifi-protect 1.1.2

- Pins `unifi-network-mcp` [0.38.1](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.38.1)
  and `unifi-protect-mcp` [0.9.1](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.9.1),
  which list the camera mapping lookups directly in lazy mode.

## 2026-10-13 — unifi-network 1.1.1, unifi-protect 1.1.1

- The skill references list the incident evidence tools. In 1.1.0 they gave the
  new tool counts without listing those tools.

## 2026-10-13 — unifi-network 1.1.0, unifi-protect 1.1.0

- Pins `unifi-network-mcp` [0.38.0](https://github.com/sirkirby/unifi-mcp/releases/tag/network/v0.38.0)
  and `unifi-protect-mcp` [0.9.0](https://github.com/sirkirby/unifi-mcp/releases/tag/protect/v0.9.0),
  which add the bounded read-only incident evidence tools.

## 2026-10-12 — unifi-network 1.0.1, unifi-protect 1.0.1, unifi-access 1.0.1

- **A down controller no longer fails the plugin.** The servers answer the client
  before the controller connects. While it is unreachable, tools say the server is
  still connecting or cannot reach the controller, and recover on their own once it
  is back.
- **Connection errors name the real cause.** A network failure says the controller
  is unreachable instead of asking you to check your credentials.
- **Claude Code setup protects a keychain-held secret.** Claude Code cannot clear a
  password or API key it holds in the system keychain, so setup refuses, before
  writing, a change that would clear one. It says how to switch: uninstall and
  reinstall the plugin, then run setup with the provider and the options it lists.
- Pins `unifi-network-mcp` 0.37.2, `unifi-protect-mcp` 0.8.19 and
  `unifi-access-mcp` 0.6.14.

## 2026-10-12 — unifi-network 1.0.0, unifi-protect 1.0.0, unifi-access 1.0.0

- **Claude Code keeps settings as plugin options.** The plugins no longer read the
  project's `.claude/settings.local.json`; passwords and API keys entered as options
  go to the system keychain. Existing users run the setup migration once per plugin
  (`set-env.sh --target claude --migrate`). Options apply in every project, so a
  project's own settings stop being used once another project is migrated; the
  upgrade guide covers several projects.
- **No secrets in chat or command arguments.** Setup uses a password or API-key
  file or command provider, and every configuration write is validated and atomic.
- **Plugin versions are independent of server versions.** Before 1.0.0, each
  plugin's version followed its server's.
- **Server improvements.** The pinned servers (`unifi-network-mcp` 0.37.1,
  `unifi-protect-mcp` 0.8.18, `unifi-access-mcp` 0.6.13) reconnect Access and
  Protect after a failed start, read Codex's settings file, and start in setup mode
  with a read-only `*_setup_status` tool instead of exiting when unconfigured.
- **Skills report their coverage** and give no all-clear from missing, partial or
  capped data.
