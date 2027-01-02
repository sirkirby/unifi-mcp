# Upgrading the UniFi plugins

This page tells existing plugin users what to do when a new plugin release
lands. Install steps are in the [agent install guide](agent-install.md);
prerequisites and verification status are in the
[plugin support matrix](plugin-support.md).

## More tools count as disruptive

From Network 0.64.0, Protect 0.25.0 and Access 0.16.0, 53 tools that used to run
through `*_change` run through `*_disrupt`. Each one can cut something off, let
someone in or lower protection, depending on what it is given.

- **Network (39):** Wi-Fi and networks; routes; DNS, dynamic DNS and mDNS;
  speed limits; guest access and vouchers; adopting devices and unblocking
  clients; groups that rules use; content filters; and some gateway, VPN, backup
  and radio settings.
- **Protect (13):** camera and sensor settings, moving a camera, alarm rules and
  their webhooks, known faces and plates, RTSP streams and AI settings.
- **Access (1):** door device settings. No Access tool is an ordinary change now.

What you may notice:

- **Your client asks again** for these tools if you always allow `*_change`.
- **A saved prompt or script that runs one of them through `*_change` is
  refused**, and nothing is sent. The answer names the tool to use in `run_with`.
- **Previews, confirmation and policy settings are unchanged.**

You can now also limit what a server runs at all: see
[Effect Limit](permissions.md#effect-limit).

## Separate read, change and disrupt tools

Each server now lists three general tools in place of `*_execute` and `*_batch`:

| Tool | What it runs |
|---|---|
| `*_read` | Lookups, one or several together |
| `*_change` | One create or edit |
| `*_disrupt` | One delete, or anything that interrupts service or changes who gets in or what is protected |

- **Your client asks again.** An "always allow" you gave `*_execute` or
  `*_batch` does not carry over. Many people allow `*_read` always and keep the
  other two on ask.
- **Your own prompts and scripts keep working for now.** The old tools are no
  longer listed but still answer by name, and each answer says what replaces
  it. They stay for at least 90 days after this release. With more than one
  console set up, the first servers to have the new tools (Network 0.62.0,
  Protect 0.22.0, Access 0.15.0, Site Manager 0.3.0, InnerSpace 0.5.0 and Drive
  0.6.0) refuse the old names; use the new tools there, or a later server.
- Site Manager only reads, so it lists `sitemanager_read` alone.
- Previews, confirmation and policy settings are unchanged.

## After unifi-network 1.17.4: up to unifi-network 1.27.2, unifi-protect 1.15.1, unifi-access 1.9.0, unifi-sitemanager 1.1.12, unifi-drive 1.4.3, unifi-innerspace 1.3.0

Most of these releases move a server pin; the [changelog](../CHANGELOG.md)
links each one. Update with the ordinary client update steps. These need a
decision or an action from existing users:

- **Data-erasing tools are off by default (unifi-network 1.19.0 and
  unifi-protect 1.10.0).** `unifi_delete_backup` and
  `unifi_forget_client` now also need the destructive gate:
  `UNIFI_POLICY_NETWORK_SYSTEM_DESTRUCTIVE=true` for backups,
  `UNIFI_POLICY_NETWORK_CLIENTS_DESTRUCTIVE=true` for forgetting a client, or
  `UNIFI_POLICY_NETWORK_DESTRUCTIVE=true` for both. Changes that can cut a
  device off always need their own preview and token, even in bypass mode, and
  `unifi_batch` refuses them. Protect's `protect_update_ai_policy` needs
  `UNIFI_POLICY_PROTECT_AI_DESTRUCTIVE=true` to turn face recognition, plate
  recognition or object indexing off. Codex and OpenClaw setup accept these
  variables. Claude Code takes the server-wide one since unifi-network 1.28.0 and
  unifi-protect 1.16.0, as the option **Allow data-erasing changes**, off until
  you turn it on; earlier versions had no option for it. If you started Claude
  Code with that variable set in your shell, the option now replaces it, so turn
  the option on after updating, or run setup with the variable. See
  [Risk classes](permissions.md#risk-classes).
- **More than one console per server (unifi-network 1.21.0; Protect 1.12.0,
  Access 1.8.0, Drive 1.4.0, InnerSpace 1.2.0).** Setup can name this console
  and add others with `--console-add <name>`; `--console-list` and
  `--console-remove <name>` manage them. Nothing changes until you add one.
  Once a second console exists, every tool call names its console and every
  change previews first.
- **A named console is pinned to its identity (1.23.5, 1.12.2, 1.8.2, 1.4.2,
  1.2.2).** With a console name set, the server checks the console's recorded
  identity before every login and refuses to log in if the address reaches a
  different console. If you replaced the console on purpose, set the same name
  again to re-pin it.
- **Site Manager key scope (unifi-sitemanager 1.1.10).** Create the API key
  with Site Manager ticked and UniFi Applications unticked. A key made with the
  page's defaults can also read Network and Protect on consoles you own
  through Ubiquiti's cloud, which the server never uses. If your key has UniFi
  Applications, create a new one without it, set it up, and revoke the old one.

## unifi-network 1.17.4, unifi-protect 1.8.5, unifi-access 1.5.6, unifi-sitemanager 1.1.5, unifi-drive 1.1.3, unifi-innerspace 1.0.1

These releases ship two setup safety fixes in the shared setup helper across all
six bundles. Server pins are unchanged.

- **UniFi Drive first-setup write gates on Codex and OpenClaw:** a first Drive
  setup on Codex or OpenClaw (or a setup over an empty `drive.env`) now saves
  `UNIFI_POLICY_DRIVE_CREATE=false`, `UNIFI_POLICY_DRIVE_UPDATE=false`,
  `UNIFI_POLICY_DRIVE_DELETE=false` and
  `UNIFI_DRIVE_TOOL_PERMISSION_MODE=confirm` unless the run sets them, matching
  the Claude Code defaults. Existing `drive.env` files are not modified
  automatically: if you ran a login-only Drive setup on Codex or OpenClaw before
  this release, write tools remain allowed because those gates were unset. To
  turn writes off, rerun setup once with the gates set:

  ```bash
  bash <plugin-root>/scripts/set-env.sh --target <codex|openclaw> \
    UNIFI_DRIVE_TOOL_PERMISSION_MODE=confirm \
    UNIFI_POLICY_DRIVE_CREATE=false \
    UNIFI_POLICY_DRIVE_UPDATE=false \
    UNIFI_POLICY_DRIVE_DELETE=false
  ```

- **Strict `VERIFY_SSL` validation:** setup now checks `UNIFI_VERIFY_SSL` and
  `UNIFI_*_VERIFY_SSL`. It accepts the values the servers accept (`true`, `1`,
  `yes`, `false`, `0`, `no`, in any case and with surrounding spaces), saves
  them as `true` or `false`, and refuses anything else (such as a typo, `on` or
  `off`) without modifying the settings file. Previously, an unchecked typo or
  padded value could silently turn certificate verification off. If an existing
  settings file holds a value setup refuses, rerun setup with `true` or `false`
  (or a `null` deletion via `--input-json`) to repair it.

Update these plugins using the ordinary client update steps; existing users who
already have valid settings need no setup rerun unless they want to disable
Drive writes as noted above.

## unifi-innerspace 1.0.0

The new `unifi-innerspace` bundle pins `unifi-innerspace-mcp==0.2.1` and
supports the same Claude Code, Codex and OpenClaw bundle mechanisms. Real-client
acceptance is not yet measured.

Setup takes the console login: `UNIFI_INNERSPACE_HOST`,
`UNIFI_INNERSPACE_USERNAME`, one of `UNIFI_INNERSPACE_PASSWORD`, `_PASSWORD_FILE`
or `_PASSWORD_COMMAND`, the port, Verify SSL or a certificate fingerprint, and
the tool registration mode. It also takes the write gates
`UNIFI_POLICY_INNERSPACE_CREATE`, `_UPDATE` and `_DELETE` (off unless you opt
in) and `UNIFI_INNERSPACE_TOOL_PERMISSION_MODE` (`confirm` by default, or
`bypass`), plus, for Codex and OpenClaw, the category gates,
`UNIFI_INNERSPACE_READ_ONLY`, `UNIFI_INNERSPACE_REQUIRE_PREVIEW_TOKEN`, the
operation-gate budgets and the MCP content mode. A first Codex or OpenClaw
setup saves the create, update and delete gates off and the mode as `confirm`
unless you choose otherwise. API keys, the MCP HTTP settings, the redaction
switch and the shared `UNIFI_*` login keys are refused. Codex and OpenClaw read
`~/.config/unifi-mcp/innerspace.env` through the bundled `.mcp.codex.json`;
Claude Code keeps a raw password in its keychain. There is no earlier InnerSpace
setup to migrate: remove any `unifi-innerspace` server you registered by hand in
the client editor, as the earlier README described, since Codex and OpenClaw
setup refuses while that entry shadows the bundled server.

## unifi-network 1.17.3, unifi-protect 1.8.4, unifi-access 1.5.5, unifi-sitemanager 1.1.4, unifi-drive 1.1.2

These releases ship the shared setup helper with an InnerSpace mode. In these
five plugins, InnerSpace settings (`UNIFI_INNERSPACE_*` and
`UNIFI_POLICY_INNERSPACE_*`) found in a project's older
`.claude/settings.local.json` are treated as another plugin's settings: they are
never migrated into this plugin's options or reported as shared settings.
Console credential validation, Site Manager and Drive handling and server
pins are unchanged. Update these plugins using the ordinary client update steps;
existing users need no setup rerun.

## Credentials follow the host (newer Network, Protect and Access server releases)

Newer Network, Protect and Access server releases send the shared
`UNIFI_USERNAME`, `UNIFI_PASSWORD` and `UNIFI_API_KEY` (and their `_FILE` /
`_COMMAND` forms) only to the console `UNIFI_HOST` names; older releases send
them to any host. The username and password part lives in `unifi-mcp-shared`,
which a plugin's pinned server takes at its newest compatible version, so it
reaches a plugin as soon as `uvx` resolves that shared release, before the
plugin's server pin moves. The API key part arrives with the server pin. In Claude Code the plugins pass their `host` option as the
server's own host (`UNIFI_<PRODUCT>_HOST`); in Codex, check
`UNIFI_<PRODUCT>_HOST` in the settings file. Check this if you set only the
host there and kept the username and password as shared `UNIFI_*` variables in
your shell, launcher or project settings:

- **The plugin's host is the `UNIFI_HOST` console**, written the same way
  (letter case aside) and on the same port: nothing changes. An IP address and
  a hostname for the same console count as different.
- **The plugin's host is another console, or `UNIFI_HOST` is not set**: set
  the plugin's own username and password (or API key) with the setup skill.
  A server with the host rule starts, logs which shared variable it ignored,
  and fails its first login until you do. An older server would send the
  shared credentials to that other host, so the same setting is right for
  both.

unifi-network 1.12.3, unifi-protect 1.7.1 and unifi-access 1.4.4 ship the setup
side of this: the setup skills say the above, and `set-env.sh --target claude
--migrate` copies shared credentials from a project's
`.claude/settings.local.json` only when that project sets `UNIFI_HOST` and the
plugin's host after the migration names the same console. It names the ones
it leaves behind, without values. These releases do not move the server pin.
`unifi-sitemanager` 1.0.4 ships the same setup helper; Site Manager setup is
unchanged.

## unifi-drive 1.0.0

The new `unifi-drive` bundle pins `unifi-drive-mcp==0.1.0` and supports the
same Claude Code, Codex and OpenClaw bundle mechanisms. Real-client acceptance
is not yet measured.

The NAS is its own UniFi OS console. Setup takes `UNIFI_DRIVE_HOST`,
`UNIFI_DRIVE_USERNAME` (a local account on the NAS) and exactly one of
`UNIFI_DRIVE_PASSWORD`, `_PASSWORD_FILE` or `_PASSWORD_COMMAND`. The gateway's
shared `UNIFI_HOST`, `UNIFI_USERNAME`, `UNIFI_PASSWORD`, `UNIFI_PORT` and
`UNIFI_SSL_FINGERPRINT` and any API key are refused and never migrated. Writes
stay off until allowed and are previewed first. Codex and OpenClaw read
`~/.config/unifi-mcp/drive.env` through the bundled `.mcp.codex.json`; setup
creates no MCP client entry. There is no earlier Drive setup to migrate.

The shared setup helper also ships in `unifi-network` 1.14.6, `unifi-protect`
1.8.3, `unifi-access` 1.5.3 and `unifi-sitemanager` 1.1.3. Their setup and
server pins are unchanged, except that Drive settings in a project's
`.claude/settings.local.json` count as another plugin's settings during a
legacy migration, not as shared console settings. Update them with the
ordinary client update steps; existing users need no setup rerun.

## unifi-sitemanager 1.0.0

The new `unifi-sitemanager` bundle pins `unifi-sitemanager-mcp==0.1.0` and
supports the same Claude Code, Codex and OpenClaw bundle mechanisms. The
server package must be published before this candidate can be installed.
Real-client acceptance is not yet measured.

Setup is cloud-key-only: choose `UNIFI_SITEMANAGER_API_KEY`, `_API_KEY_FILE`
or `_API_KEY_COMMAND` with the full `UNIFI_SITEMANAGER` prefix. Exactly one
nonempty form is allowed. Console credentials, shared `UNIFI_API_KEY`, host,
port, site, TLS and policy/permission settings are refused and never migrated.
The key can see the whole account through `https://api.ui.com`; internet and
Ubiquiti's cloud are required. All nine domain tools are reads.

Claude Code keeps a masked key in its keychain or saves provider references
as plugin options. Reload plugins or start a new session after changing them.
Codex and OpenClaw read `~/.config/unifi-mcp/sitemanager.env` through the
bundled `.mcp.codex.json` and `UNIFI_SETTINGS_FILE`; setup creates no shadowing
MCP entry. Start a new Codex or OpenClaw session after initial setup; an open OpenClaw
session may keep the unconfigured server until a Gateway restart. Later plugin
upgrades take effect from the next OpenClaw turn.
There is no earlier Site Manager setup to migrate: remove any manual shadowing
entry in the client editor rather than importing console settings.

The shared setup helper also ships in `unifi-network` 1.9.4 (was 1.9.3),
`unifi-protect` 1.6.1 (was 1.6.0), and `unifi-access` 1.4.1 (was 1.4.0).
Their console credential validation and server pins remain unchanged. Site
Manager settings are kept separate during legacy console migration, rather
than treated as shared console settings. Update these plugins using the ordinary
client update steps; existing users need no setup rerun.

## unifi-intelligence 1.0.0

The cross-product skills move from the unlisted `cross-product` bundle into a
new plugin, `unifi-intelligence` ("UniFi Intelligence"), listed in the Claude
Code and Codex marketplaces. It is a new plugin, so it starts at 1.0.0, and it
ships skills only: Incident Investigation, Security Patrol and Visitor Audit.

- **It requires `unifi-network` and `unifi-protect`.** Claude Code installs and
  enables them with it. Codex and OpenClaw do not install plugin dependencies:
  install and set up both first. See the
  [install guide](agent-install.md#unifi-intelligence).
- **Security Patrol and Visitor Audit need the cloud worker.** They call
  `unifi_location_timeline`, which only the cloud worker provides, through a
  connected relay; local servers do not. Both now read Access door events
  separately, because the timeline reports Access as unsupported, and turn an
  area into exact device MACs and camera IDs instead of passing an area name.
- **If you installed the old bundle's skills** with
  `npx skills add .../plugins/cross-product`, that path no longer exists. Remove
  those skills with the skills CLI and install the plugin, or add the skills
  again from `plugins/unifi-intelligence`.

## 1.0.1

`unifi-network`, `unifi-protect` and `unifi-access` move to 1.0.1 and start
`unifi-network-mcp` 0.37.2, `unifi-protect-mcp` 0.8.19 and `unifi-access-mcp`
0.6.14. Update as for any release; there is nothing to rerun.

- **A down controller no longer fails the plugin.** The servers answer the
  client at once and connect to the controller in the background. Before, a
  controller that was down or slow kept the server from answering until the
  client gave up and marked it failed. Tools now say the server is still
  connecting or cannot reach the controller, and work again once it is back.
- **Connection errors name the real cause.** A network failure says the
  controller is unreachable; only a rejected login points at your credentials.
- **Claude Code setup refuses to clear a keychain-held secret.** Setup refuses,
  before writing, a change that would clear a password or API key Claude Code
  holds in the system keychain, and says how to switch. See
  [Moving a raw secret to a provider](#moving-a-raw-secret-to-a-provider).

## 1.0.0

Every UniFi plugin (`unifi-network`, `unifi-protect`, `unifi-access` and the
unlisted `cross-product` bundle) moves to version 1.0.0. The plugins now start
newer server releases: `unifi-network-mcp` 0.37.1, `unifi-protect-mcp` 0.8.18
and `unifi-access-mcp` 0.6.13. They bring three things:

- **Access and Protect reconnect.** If the controller was down when the server
  started, or the first connection was rejected, the Access and Protect servers
  reconnect on their own before the next tool call instead of staying unusable
  until the client restarts the server.
- **A settings file for Codex and OpenClaw.** The servers read the private
  settings file that Codex and OpenClaw setup write, named by `UNIFI_SETTINGS_FILE`. Reading it is implemented
  in `unifi-mcp-shared` 0.6.28, and the 1.0.0 plugins pin server releases that
  require it.
- **Setup mode instead of a silent failure.** With no controller host
  configured, a server answers the client and offers only a read-only
  `unifi_setup_status`, `protect_setup_status` or `access_setup_status` tool that
  says how to configure it. Earlier releases exited, and the client showed only
  a failed server.

What else changes:

- **Plugin versions are independent of server versions.** Before 1.0.0 a
  plugin's version matched the server it pinned. From now on the plugin version
  describes what the plugin ships, and the server pin moves separately.
- **Claude Code reads settings from plugin options (breaking).** The plugin's
  servers no longer read `.claude/settings.local.json` in your project. Each
  plugin keeps its settings as plugin options instead. See
  [Claude Code](#claude-code).
- **Credentials stay out of chat and command arguments.** Setup no longer asks
  you to type a password or API key into the conversation, and the setup scripts
  refuse a raw password or API key as a command argument. See
  [Moving a raw secret to a provider](#moving-a-raw-secret-to-a-provider).
- **Codex runs the plugin's own server.** Codex setup now saves your settings in
  a private file that the plugin's bundled server reads, instead of a separate
  `config.toml` entry, so plugin upgrades upgrade the server. If you ran Codex
  setup before 1.0.0, run one command once; see [Codex](#codex).
- **OpenClaw runs the plugin's own server too.** OpenClaw setup writes the same
  settings file and no `openclaw.json` entry. If you ran OpenClaw setup before
  1.0.0, run one command once; see [OpenClaw](#openclaw).
- **Setup is transactional.** Setup validates every change before writing it and
  replaces the client configuration atomically. If anything fails, the previous
  configuration stays in place and usable.
- **Skills report their coverage.** Each skill states which servers it requires
  and which are optional, and its reports include a Coverage and Limitations
  section. A skill gives no all-clear from data that was unavailable, partial or
  capped, and it does not treat timing or similar names as proof of identity or
  cause. Stale tool names and parameters were corrected.

The setup helpers (`check-prereqs`, `set-env`) need Python 3.11 or newer on
`PATH`, or `uv`, which then supplies a managed Python.

### Claude Code

**After the update, start a new session.** This applies whether you ran the
update or auto-update did. The migration notice below appears only when a
session starts. Claude Code's update banner suggests `/reload-plugins`, which
loads the new plugin without the notice, so the UniFi servers stay unconfigured
until your next session or until you ask Claude to run the plugin's setup
skill.

Auto-update is off by default for this marketplace. If you turned it on
(`/plugin`, then **Marketplaces**, then `unifi-plugins`, then **Enable
auto-update**), Claude Code installs 1.0.0 in the background during a session
and shows `Plugins updated: … Run /reload-plugins to apply`. Otherwise, update
yourself:

```bash
claude plugin marketplace update unifi-plugins
claude plugin update unifi-network@unifi-plugins
```

Repeat the second command for `unifi-protect@unifi-plugins` and
`unifi-access@unifi-plugins` if you have them. You can also use `/plugin`, then
**Installed**, then **Update now**.

#### Move your settings into plugin options

Plugin options are saved once for your user and apply in every project. A
password or API key entered as an option is stored in the system keychain;
everything else, including file and command provider paths, is stored in your
user `settings.json`.

> **More than one project?** A project's own settings are no longer read. Once
> you migrate one project, every other project uses those options, which may
> name a different controller. In any project that still holds its own
> `UNIFI_<PRODUCT>_*` keys, the session-start notice says so. There, either
> migrate with `--replace`, which makes that project's settings the options for
> every project, or remove the leftover keys to keep the saved options. Plugin
> options cannot name a different controller per project. When the project's
> host, username, port and site equal the saved options, the notice says that
> nothing changes: remove the leftover keys, or run `--migrate` to tidy up.

If an earlier version configured this project, the first new session shows a
notice like this:

> UniFi Network plugin: this project's .claude/settings.local.json still holds
> UNIFI_NETWORK_* settings, which this plugin version no longer reads, so the
> UniFi Network server starts unconfigured. Ask Claude to run the
> unifi-network-setup migration (set-env.sh --target claude --migrate), then run
> /reload-plugins or start a new session (use /mcp reconnect
> plugin:unifi-network:unifi-network only if /mcp shows the server as failed).

Claude also offers to run the migration when you next ask about the plugin.
Until you migrate, the server either starts in setup mode (`/mcp` shows
`plugin:unifi-network:unifi-network` connected, but it offers only
`unifi_setup_status`, because no controller host is configured) or, when the
project file also holds a shared `UNIFI_HOST`, connects
with the shared `UNIFI_*` settings, which may name a different controller. In
that case the port is the plugin option's default, 443, not a shared
`UNIFI_PORT`.

To migrate, ask Claude to run the `unifi-network-setup` migration, or run the
plugin's script yourself from the project directory:

```bash
bash <plugin-root>/scripts/set-env.sh --target claude --migrate
```

On Windows: `& <plugin-root>/scripts/set-env.ps1 -Target claude -Migrate`.
`<plugin-root>` is the installed plugin's directory; Claude Code keeps it under
`~/.claude/plugins/cache/unifi-plugins/<plugin>/<version>/`.

The migration copies this plugin's settings into its options, then removes only
this plugin's keys from `.claude/settings.local.json`. If options saved from
another project already hold a different host, username, port or site, it
refuses, names those variables and changes nothing; rerun with `--replace`
(`-Replace` on Windows) to make this project's settings the options for every
project. Its output names variables only, never values:

- **Migrated:** settings now held as options.
- **Not migrated:** this plugin's settings that have no Claude Code option,
  such as per-category policy overrides. A leftover `UNIFI_AUTO_CONFIRM` is
  named too; it has no option, so use the permission mode instead.
- **Shared settings kept:** shared `UNIFI_*` keys stay in the project file,
  because setup cannot prove that another plugin or a standalone server no
  longer uses them. Once no UniFi plugin keys remain, `check-prereqs` names the
  shared keys still there. Claude Code exports them into every process it
  starts in that project, shell commands and MCP servers included, so remove
  them by hand once nothing else needs them.

Then, in the session that was already open, run `/reload-plugins`, or start a
new session. If you ran the migration in a terminal, Claude in that session may
still suggest migrating from the notice it saw at the start; a new session
clears it. Repeat the migration for each UniFi plugin you use.

`/mcp reconnect` alone keeps the options the session started with. It reports
success, but the server stays in setup mode, so use `/reload-plugins` or a new
session after setup or migration. Use
`/mcp reconnect plugin:unifi-network:unifi-network` only for a server that `/mcp`
shows as failed: Claude Code skips a server that failed to start in the last 15
minutes while its settings are unchanged, and a new session or
`/reload-plugins` leaves it skipped (`/mcp` reports "recent failure cached").
Saving new options counts as a change, so after setup or migration
`/reload-plugins` or a new session starts the server again.

If the project has no earlier settings, or you are configuring from scratch, run
the setup skill (`/unifi-network:unifi-network-setup`) or edit the options with
`/plugin`, then the plugin, then **Configure options**.

#### Per-category policy overrides

Besides the connection settings, Claude Code options hold only the server-level
create, update and delete gates, the server-level destructive gate (Network and
Protect), the permission mode and the tool registration mode. Overrides such as
`UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_UPDATE` have no option, and setup
refuses them. Instead, allow the action server-wide and keep the permission
mode at `confirm`, so every change is previewed and you can decline the ones
you do not want; or keep the action off. Codex and OpenClaw still accept
per-category overrides.

#### Confirm the result

In a session, run `/mcp` and select the plugin's server: it should offer more
than one tool. A server that offers only `unifi_setup_status`
(`protect_setup_status`, `access_setup_status`) is still unconfigured. `claude
mcp list` is not enough: it also shows an unconfigured server in setup mode as
connected. The migration notice no longer appears in new sessions.

### Codex

Codex upgrades its plugin marketplaces at the start of every session and
reinstalls any plugin whose version changed, so 1.0.0 arrives on its own. To
upgrade without starting a session, run:

```bash
codex plugin marketplace upgrade
```

#### One-time step if you ran Codex setup before 1.0.0

Earlier setup saved your settings in a `[mcp_servers.unifi-network]` entry
(or `unifi-protect`, `unifi-access`) in Codex's `config.toml`. That entry takes
precedence over the plugin's own server, so it keeps running the server version
it names, whatever the plugin installs. Once 1.0.0 is installed, run this once
for each plugin you set up, then restart Codex:

```bash
bash <plugin-root>/scripts/set-env.sh --target codex --refresh
```

On Windows: `& <plugin-root>/scripts/set-env.ps1 -Target codex -Refresh`.
`<plugin-root>` is the installed plugin, for example
`~/.codex/plugins/cache/unifi-plugins/unifi-network/1.0.0`. You can also ask
Codex to run the plugin's setup skill: its prerequisite check names the entry
and this command.

The command asks for no credentials. It moves the entry's settings, provider
references and per-category policy overrides included, into
`~/.config/unifi-mcp/<product>.env` (`%USERPROFILE%\.config\unifi-mcp\<product>.env`
on Windows), readable by you only, then removes the entry from `config.toml`.
Everything else in `config.toml` stays as written, and the previous file is kept
beside it as `config.toml.bak-unifi-<product>-<time>`. If the entry held anything
other than `UNIFI_` settings, the command names it (never its value); it stays
in the backup. Running the command again changes nothing.

#### After that

Codex runs the plugin's own server, which reads that file, so each plugin
upgrade brings the server version it pins with nothing to rerun. Codex installs
an upgrade in the background as a session starts, then restarts the plugin's
servers on the new version, typically 2 to 6 seconds in and before the first
request. Within that session, the skill files at the old version's cache path
are removed, so a skill that was already loaded may point at files that no
longer exist; start a new session to avoid this. To change a setting, run the
setup skill again. To remove the settings, delete the file.

### OpenClaw

```bash
openclaw plugins update unifi-network
```

A running Gateway applies the update without a restart. OpenClaw asks you to accept the plugin's capabilities before it updates
(`Accept these capabilities and update "unifi-network"? [y/N]`). In a script,
or anywhere without a terminal, add `--accept-capabilities`; without it the
update is refused. Use `openclaw plugins update --all` to update every plugin.
OpenClaw tracks commits rather than versions, and changes nothing until you run
this command.

#### One-time step if you ran OpenClaw setup before 1.0.0

Earlier setup saved your settings in an `mcp.servers.unifi-network` entry (or
`unifi-protect`, `unifi-access`) in `openclaw.json`. That entry replaces the
plugin's own server and pins the server version it names, so plugin updates
never reach the server. Updating the plugin leaves the entry as it is. Once 1.0.0
is installed, run this once for each plugin you set up:

```bash
bash <plugin-root>/scripts/set-env.sh --target openclaw --refresh
```

On Windows: `& <plugin-root>/scripts/set-env.ps1 -Target openclaw -Refresh`.
`<plugin-root>` is the installed plugin, for example
`~/.openclaw/extensions/unifi-network`. You can also ask OpenClaw to run the
plugin's setup skill: its prerequisite check names the entry and this command.

The command asks for no credentials. It moves the entry's settings, provider
references and per-category policy overrides included, into
`~/.config/unifi-mcp/<product>.env` (`%USERPROFILE%\.config\unifi-mcp\<product>.env`
on Windows), readable by you only. It saves the previous file beside it as
`openclaw.json.bak-unifi-<product>-<time>`, readable by you only, then removes
the entry with `openclaw mcp unset`. If the entry held anything other than
`UNIFI_` settings, the command names it (never its value); it stays in the
backup. Running the command again changes nothing. A running Gateway picks up
the change at the next agent turn; it needs no restart.

#### After that

OpenClaw runs the plugin's own server, which reads that file, so each
`openclaw plugins update` brings the server version the plugin pins, with
nothing to rerun. A running Gateway applies the update at the next agent turn.
To change a setting, run the setup skill again. To remove the settings, delete
the file.

### Moving a login to 1Password

Ask the setup skill to use 1Password. It asks for a service account's token outside
the chat, lists what is in the vault, and saves where the login you pick is. The
saved password or key is then no longer needed.

### Moving a raw secret to a provider

If you typed a password or API key into an earlier setup, or passed it as a
`KEY=VALUE` argument, switch to a provider. The scripts now refuse a raw
password or API key on the command line.

1. Outside the chat, put the secret in a file only you can read (`chmod 600`),
   or choose a command that prints it without prompting, such as a keychain,
   `pass` or 1Password helper. The [credential provider guide](credential-providers.md)
   has examples.
2. Ask the setup skill to use that provider, or run setup with the reference.
   A provider reference is a path or a command, not a secret:

   ```bash
   bash <plugin-root>/scripts/set-env.sh --target <claude|codex|openclaw> \
     'UNIFI_NETWORK_PASSWORD_FILE=/absolute/path/to/password-file'
   ```

   Use `UNIFI_NETWORK_PASSWORD_COMMAND`, `UNIFI_NETWORK_API_KEY_FILE` or
   `UNIFI_NETWORK_API_KEY_COMMAND` the same way, with the matching
   `UNIFI_PROTECT_*` or `UNIFI_ACCESS_*` names for the other plugins.

In Codex and OpenClaw, selecting a spelling removes the other saved spellings of
that secret, so the old raw value is removed in the same change.

In Claude Code, a raw password or API key saved as an option (typed into the
options, or moved there by `--migrate`) is held in the system keychain, and
Claude Code cannot clear it: `claude plugin configure` and the options dialog
ignore an empty value. Setup refuses the switch, names the variable and changes
nothing. Either keep the saved secret, or uninstall and reinstall the plugin and
then run setup with the provider:

```bash
claude plugin uninstall unifi-network@unifi-plugins
claude plugin install unifi-network@unifi-plugins
```

Use `unifi-protect@unifi-plugins` or `unifi-access@unifi-plugins` for the other
plugins. Uninstalling clears every option of the plugin, so set the host,
username and your other options again; setup's message lists them. To replace
the raw value with another one instead, enter it in the masked password or API
key field under `/plugin`, then the plugin, then **Configure options**, which
keeps it in the keychain.

To supply a raw value deliberately, pipe a JSON patch from a private file:
`set-env.sh --target <target> --input-json < private.json`
(`set-env.ps1 -Target <target> -InputJson` on Windows). Never put the secret in
chat, a command argument or your shell history.

### Holding off and rollback

What happens when a release lands, and how to stay on your current plugins:

- **Claude Code:** nothing, unless you turned on auto-update for this
  marketplace; then it installs the release in the background during a
  session. To hold off, leave auto-update off (turn it off under `/plugin`,
  then **Marketplaces**, if you enabled it) and don't run the update commands.
- **Codex:** installs the release at the start of your next session, together
  with the server version it pins. There is no switch to hold off. If you ran
  Codex setup before 1.0.0, your `config.toml` entry keeps its server until you
  run the [one-time step](#one-time-step-if-you-ran-codex-setup-before-100).
- **OpenClaw:** nothing until you run `openclaw plugins update`. To hold off,
  don't run it. If you ran OpenClaw setup before 1.0.0, your `openclaw.json`
  entry keeps its server until you run the
  [one-time step](#one-time-step-if-you-ran-openclaw-setup-before-100).

If a release breaks something for you, open an issue. A bad plugin release is
rolled back by publishing a higher version with the fix or the revert, which
you install with the same update commands as any other release.

Hermes Agent cannot load the current plugin layout and is not supported.

### Known limits

- The Claude Code session-start notice runs `sh` (Git Bash on Windows). Without
  it you see no notice; `check-prereqs` and setup still name leftover settings.
- If Claude Code reports a keychain write but does not keep it, setup restores
  the previous non-secret options and says so, but cannot restore the previous
  keychain value. Re-enter it, or switch to a file or command provider.
- The unlisted `cross-product` bundle has become the listed
  `unifi-intelligence` plugin; see
  [unifi-intelligence 1.0.0](#unifi-intelligence-100). Its Security Patrol and
  Visitor Audit workflows need `unifi_location_timeline`, which the cloud
  worker provides through a connected relay and local servers do not. See
  [Cross-Product Capabilities](cross-product.md).
