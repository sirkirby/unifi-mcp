# Install UniFi MCP with an agent

Last reviewed: 2026-12-26

This guide is written for both people and coding agents. It separates three
things that are easy to confuse:

1. A **plugin** can install the MCP server definition and its skills together.
2. A **skill install** adds guidance for the agent, but does not register or run
   an MCP server.
3. A **manual MCP install** registers a published UniFi MCP package with a
   client that already supports MCP.

Install only the UniFi products the user needs. Each application
has its own server. Start with the products the user wants and keep the
default lazy discovery mode unless the client needs direct tools.

Site Manager is a fourth server of a different kind. It reads every console,
site and device on a UI account from Ubiquiti's cloud API at `api.ui.com`, with
one account-wide key, and has no console host, local account or write tools.
Offer it when the user wants an account-wide inventory, WAN health or SD-WAN
status rather than work inside one console; see
[Site Manager (cloud account)](#site-manager-cloud-account).

Drive is for a UniFi NAS (UNAS). The NAS is its own console, not the gateway, so
it needs its own host and a local account on the NAS; see
[Drive (UniFi NAS)](#drive-unifi-nas).

InnerSpace is a console server for the floor-plan application on a UniFi OS
console. Offer it when the user wants to inspect floor plans and
device placements or edit walls, attenuation and plan settings. See [InnerSpace (console login)](#innerspace-console-login).

## Instructions for the installing agent

Before changing anything:

1. Identify the user's operating system and agent client.
2. Ask whether they need Network, Protect, Access, Site Manager, Drive,
   InnerSpace, or more than one product.
3. Check that `uvx` is available. If it is missing, explain the official
   [uv installation options](https://docs.astral.sh/uv/getting-started/installation/)
   and wait before installing software globally.
4. Show the exact commands and configuration files you intend to change, then
   wait for confirmation.

During setup:

- When session authentication is selected, use a dedicated local UniFi account,
  not a Ubiquiti cloud SSO account. API-key-only setup does not require that
  account.
- Do not ask the user to paste a password or API key into the chat. Prefer a
  `*_PASSWORD_FILE`, `*_PASSWORD_COMMAND`, `*_API_KEY_FILE`, or
  `*_API_KEY_COMMAND` setting where the selected server supports it. Otherwise,
  direct the user to the client's own sensitive-value prompt or configuration
  UI.
- Explicitly set the selected server's permission mode to `confirm`. Before
  applying policy defaults to an existing configuration, remove its
  product-scoped category overrides (`UNIFI_POLICY_<SERVER>_<CATEGORY>_<ACTION>`),
  because those take precedence over server-level gates. Unless the user
  separately requests write access, set the server's `CREATE`, `UPDATE`, and
  `DELETE` gates to `false` (and `DESTRUCTIVE` too for Network and Protect); then add back only the category/action overrides
  the user selected. Claude Code plugin options hold only the server-level
  gates: per-category overrides are not available there, and setup refuses
  them.
- Do not disable TLS verification without explaining the tradeoff. Many local
  UniFi consoles use a self-signed certificate, but a trusted certificate is
  preferred.
- Do not edit shell startup files or machine-wide settings unless the user
  explicitly approves that separate change.

After setup, reload the client, confirm that the MCP server connects, and list
its tools. With session credentials, run one harmless read-only
system-information or health request. For Network API-key-only setup, use a
supported inventory request such as listing devices, clients, networks, or
WLANs instead. If any step is unavailable or differs from the client's current
documentation, stop and explain the mismatch instead of guessing.

## Choose an installation path

| Client | Recommended path | Status |
|---|---|---|
| Claude Code | Repository plugin marketplace | Supported |
| Codex | Repository plugin marketplace | Supported |
| GitHub Copilot CLI | Repository plugin marketplace | Plugin installation verified; MCP connection validation pending |
| OpenClaw | Repository plugin marketplace | Supported |
| OpenCode | Native `opencode mcp add`; optional standalone skills or plugin | Native MCP support verified; plugin packaging is a later convenience option |
| Antigravity CLI / IDE | Native MCP configuration, Agent Skills, or plugin | Native formats verified; UniFi packaging under validation |
| Cursor | Native MCP configuration; marketplace packaging planned | Manual setup under validation |
| Devin Local in Devin Desktop / Devin CLI | Native `devin mcp add`; optional standalone skills or plugin | Shared harness and MCP config verified; UniFi packaging under validation |
| Cascade in Devin Desktop | Devin Settings > Cascade > MCP Servers | Separate legacy Desktop path; manual setup only |

Gemini CLI is not a recommended individual-user path. Google has moved that
terminal experience to Antigravity CLI. Devin Desktop is the current name for
Windsurf, so new documentation should use Devin terminology even where legacy
configuration paths remain during migration.

## Native plugin marketplaces

See the [plugin support matrix](plugin-support.md) for prerequisites, version
boundaries and which client combinations have real install evidence. To update
an existing plugin install, follow the [plugin upgrade guide](plugin-upgrade.md).

### Claude Code

In Claude Code:

```text
/plugin marketplace add sirkirby/unifi-mcp
/plugin install unifi-network@unifi-plugins
/unifi-network:unifi-network-setup
```

Replace `unifi-network` with `unifi-protect` or `unifi-access` as needed; Site
Manager, Drive and InnerSpace have their own sections below.
`/plugin install` of a product plugin opens its options dialog straight away
(plugins installed as dependencies open none; run their setup skills). Fill it in
there, or press Esc and run the setup skill, which asks for each setting and
never needs a password or API key typed into the chat. From a shell,
`claude plugin install` instead reports the options as not yet set and suggests
`--config KEY=VALUE`; those keys are the option names (`host`, `username`,
`password_file`, `registration_mode` and so on), not the `UNIFI_*` variables.
Pass only non-secret options that way, since command arguments reach your shell
history; the setup skill saves the same options and validates them first.

The setup skill checks prerequisites and guides credential and permission
configuration, then saves the plugin's Claude Code options with
`claude plugin configure`. Options apply in every project; a raw password or
API key entered as an option is stored in the system keychain. Earlier plugin
versions wrote the project's `.claude/settings.local.json` instead; the setup
skill's migration moves those settings into the options. Because options apply
in every project, a second project's migration refuses to replace a different
saved host, username, port or site unless the user chooses `--replace`; see the
[plugin upgrade guide](plugin-upgrade.md#claude-code).

Rollback: use Claude Code's `/plugin` interface to uninstall only the UniFi
plugin that was added. Remove leftover `UNIFI_*` values from an older project's
`.claude/settings.local.json` if no other consumer needs them.

### Codex

Register the marketplace once:

```bash
codex plugin marketplace add sirkirby/unifi-mcp
```

Open Codex, run `/plugins`, install the chosen UniFi product, then ask:

```text
Use the unifi-network-setup skill to configure this for Codex.
```

Setup saves your settings in `~/.config/unifi-mcp/<product>.env`, readable by you
only, and the plugin's own server reads that file. Restart Codex after
configuration. Codex installs plugin upgrades itself at the start of a session,
and the plugin's server comes with them, so nothing needs rerunning. If you ran
Codex setup before plugin 1.0.0, run its one-time `--refresh` (see the
[plugin upgrade guide](plugin-upgrade.md#one-time-step-if-you-ran-codex-setup-before-100)).
Roll back by uninstalling the selected plugin and deleting its settings file.

The first launch of each server version takes a few seconds, and Codex builds a
session's first tool list after waiting 1 s. Setup therefore starts the server
once, without its settings, so the first session after setup finds it ready. After
a plugin upgrade that moves the server pin, the next session is a first launch
again, and a `codex exec` prompt sent then can run without the UniFi tools. See
[Codex: tools on the first turn](plugin-support.md#codex-tools-on-the-first-turn).

### GitHub Copilot CLI

The existing marketplace can be discovered and installed by Copilot CLI:

```bash
copilot plugin marketplace add sirkirby/unifi-mcp
copilot plugin install unifi-network@unifi-plugins
```

Plugin discovery and installation have been verified in a clean profile. Treat
the MCP connection as provisional until the installed plugin completes an
end-to-end launch and handshake test. Use `copilot plugin` help for the current
uninstall command rather than deleting profile directories manually.

### OpenClaw

```bash
openclaw plugins install unifi-network \
  --marketplace https://github.com/sirkirby/unifi-mcp
openclaw gateway restart
```

Setup can also be run as a script, with the password in a file:

```bash
bash ~/.openclaw/extensions/unifi-network/scripts/set-env.sh --target openclaw \
  UNIFI_NETWORK_HOST=192.168.1.1 \
  UNIFI_NETWORK_USERNAME=admin \
  'UNIFI_NETWORK_PASSWORD_FILE=/absolute/path/to/password-file'
```

Without a terminal, as when an agent runs it, OpenClaw refuses the install
until it gets `--force` (confirming a source outside ClawHub) and
`--accept-capabilities`; ask the user before adding them. Run the matching setup
skill after restart. Setup saves the settings in a private per-user file that the
plugin's own server reads and writes no `openclaw.json` entry, so a later
`openclaw plugins update` brings the new server with nothing to rerun. A session
that is already open keeps the unconfigured server until a new session starts or
`openclaw gateway restart` runs. Repeat only for other UniFi products the user
selected.

### UniFi Intelligence

`unifi-intelligence` is a skills-only plugin: Incident Investigation, Security
Patrol and Visitor Audit. It ships no MCP server and requires the
`unifi-network` and `unifi-protect` plugins, each set up with its own setup
skill.

- **Claude Code** installs both as dependencies:
  `/plugin install unifi-intelligence@unifi-plugins`. It opens no options
  dialog for them, so run the setup skill of each one not yet configured.
  Network and Protect plugins you already installed are kept as they are.
  `claude plugin prune` later removes only the plugins it installed as
  dependencies, once no installed plugin still needs them.
- **Codex and OpenClaw** install no plugin dependencies. Install and set up
  `unifi-network` and `unifi-protect` first, then install `unifi-intelligence`
  the same way.

Incident Investigation uses the local Network and Protect servers. Security
Patrol and Visitor Audit need the cloud worker: they call
`unifi_location_timeline`, which only the
[cloud worker](../apps/worker/) provides, through a connected
[relay](../packages/unifi-mcp-relay/). Without it they stop with no tool
call and say so; they may offer local reads, and make none until you agree.

## Standalone skills through npm

The open [skills CLI](https://skills.sh/docs/cli) runs through `npx`; UniFi MCP
does not need a separate npm package. Use a product subtree so the installer
does not discover contributor-only skills from the repository root:

```bash
npx skills add https://github.com/sirkirby/unifi-mcp/tree/main/plugins/unifi-network
npx skills add https://github.com/sirkirby/unifi-mcp/tree/main/plugins/unifi-protect
npx skills add https://github.com/sirkirby/unifi-mcp/tree/main/plugins/unifi-access
npx skills add https://github.com/sirkirby/unifi-mcp/tree/main/plugins/unifi-sitemanager
npx skills add https://github.com/sirkirby/unifi-mcp/tree/main/plugins/unifi-drive
npx skills add https://github.com/sirkirby/unifi-mcp/tree/main/plugins/unifi-innerspace
npx skills add https://github.com/sirkirby/unifi-mcp/tree/main/plugins/unifi-intelligence
```

Choose only the relevant command. The installer prompts for the destination
agent and skills. These commands install instructions, not the MCP process. The
agent must still register the corresponding PyPI package through a native
plugin or the client's MCP configuration.

Do not use `npx skills add sirkirby/unifi-mcp` at the repository root. That
scope also discovers maintainer workflow skills that are not part of the user
product.

## Native OpenCode MCP setup

OpenCode supports local MCP servers directly; a UniFi-specific OpenCode plugin
is not required to launch the server. Its npm plugin API can also register MCP
servers and skills, so a plugin could provide a useful one-install experience,
guided setup, and UniFi-specific safety guidance. It should be treated as a
convenience layer over native MCP rather than a transport requirement.

From the project that should use UniFi Network, register a local server using a
credential file rather than putting the password itself on the command line:

```bash
opencode mcp add unifi-network \
  --env UNIFI_NETWORK_HOST=controller.example.local \
  --env UNIFI_NETWORK_USERNAME=unifi-mcp \
  --env 'UNIFI_NETWORK_PASSWORD_FILE=/absolute/path/to/password-file' \
  --env UNIFI_NETWORK_TOOL_PERMISSION_MODE=confirm \
  --env UNIFI_POLICY_NETWORK_CREATE=false \
  --env UNIFI_POLICY_NETWORK_UPDATE=false \
  --env UNIFI_POLICY_NETWORK_DELETE=false \
  -- uvx --python-preference system unifi-network-mcp@latest

opencode mcp list
```

`opencode mcp add` writes to OpenCode's user-level configuration, so this server
will be available across projects. There is no `--global` switch. If the user
wants project-only access, add the equivalent local MCP entry to that project's
`opencode.json` instead. Substitute `unifi-protect-mcp` and
`UNIFI_PROTECT_*`, or `unifi-access-mcp` and `UNIFI_ACCESS_*`, for the other
products. OpenCode's [current MCP documentation](https://opencode.ai/v2/docs/mcp-servers)
is the source of truth for its configuration schema and rollback commands.

An OpenCode npm plugin is worth a small packaging prototype after the native
flow is proven. Keep it only if it reduces setup steps while preserving secure
credential entry, product selection, and the normal OpenCode MCP lifecycle.

## Antigravity

Antigravity CLI and IDE support MCP servers, Agent Skills, and plugins. A plugin
can package the MCP definition and existing skills together, making it a better
long-term fit than the retired Gemini extension path. Antigravity discovers
workspace skills from `.agents/skills/` and stores workspace MCP servers in
`.agents/mcp_config.json`.

The current UniFi plugin bundles are not Antigravity plugins yet. Until a clean
install validates its secret-entry and plugin-root behavior, use Antigravity's
MCP management UI or current configuration documentation to add a local stdio
server with the `uvx` command and the selected package from the table below.

## Devin Local in Devin Desktop and Devin CLI

Devin Desktop is the current name for Windsurf. Its primary Devin Local agent
shares the Devin CLI harness and MCP configuration, so the `devin mcp` flow
below configures both Devin Local and Devin CLI. Cascade remains available as a
separate legacy agent and does not use this registration path.

Register the server first, without putting credentials on the command line:

```bash
devin mcp add unifi-network -- \
  uvx --python-preference system unifi-network-mcp@latest
```

Then add product variables to `.devin/mcp_config.local.json`, which Devin keeps
local and gitignored. Prefer a UniFi `*_PASSWORD_FILE` or `*_PASSWORD_COMMAND`
provider, and set the product's server-level `CREATE`, `UPDATE`, and `DELETE`
policy gates to `false` unless the user opted into writes. Verify with
`devin mcp list`; roll back with `devin mcp remove unifi-network`.

See Devin's [current MCP configuration](https://docs.devin.ai/cli/extensibility/mcp/configuration).

If the user explicitly uses Cascade, open **Devin Settings > Cascade > MCP
Servers** and add the local stdio server there, or edit Cascade's raw
`mcp_config.json`. Follow the separate [Cascade MCP guide](https://docs.devin.ai/desktop/cascade/mcp)
instead of running the Devin Local/CLI commands above.

## Cursor and other native MCP clients

Cursor has native MCP support, but its current secret-entry flow and planned
marketplace packaging need a clean-profile validation before this project
publishes copy-and-paste configuration. For now:

1. Open the client's current MCP management UI or official MCP documentation.
2. Add a local stdio server whose command is `uvx`.
3. Use arguments `--python-preference`, `system`, and the selected package name
   ending in `@latest`.
4. Add the product-specific host, username, and indirect credential variables
   through the client's secure configuration flow.
5. Set the product's server-level `CREATE`, `UPDATE`, and `DELETE` policy gates
   to `false` unless the user opted into writes.
6. Reload the client and perform the authentication-appropriate read-only
   verification described above.

Current first-party references:

- [Antigravity plugins](https://antigravity.google/docs/plugins)
- [Migrating Gemini CLI configuration to Antigravity](https://antigravity.google/docs/cli/gcli-migration/)
- [Cursor MCP documentation](https://docs.cursor.com/context/model-context-protocol)

## Site Manager (cloud account)

Install the `unifi-sitemanager` plugin from the same marketplace as the other
products (`/plugin install unifi-sitemanager@unifi-plugins` in Claude Code,
`/plugins` in Codex, `openclaw plugins install unifi-sitemanager --marketplace
https://github.com/sirkirby/unifi-mcp` in OpenClaw) and run its setup skill, or
register the `unifi-sitemanager-mcp` package manually. Setup differs from the
console servers:

- Ask for no host, username, password, port, site or TLS setting, and do not
  ask about write permissions or policy gates. The server has none; every tool
  reads.
- Tell the user that every request goes to Ubiquiti's cloud at
  `https://api.ui.com`, even over local stdio, and that the key reads every
  console on the account.
- The only credential is one Site Manager API key, created at
  [unifi.ui.com](https://unifi.ui.com) under Settings > API Keys, with **Site
  Manager** ticked and **UniFi Applications** unticked (the default also grants
  Network and Protect access to consoles the user owns, which the server never
  uses). Give it as
  `UNIFI_SITEMANAGER_API_KEY_FILE` (a file only the user can read) or
  `UNIFI_SITEMANAGER_API_KEY_COMMAND`, exactly one of them. Do not ask for the
  key in chat, and never offer `UNIFI_API_KEY` or another console key in its
  place: the server never reads them.

For a manual install, register a local stdio server whose command is `uvx`
with the arguments `--python-preference`, `system`, and
`unifi-sitemanager-mcp@latest`. In OpenCode, for example:

```bash
opencode mcp add unifi-sitemanager \
  --env 'UNIFI_SITEMANAGER_API_KEY_FILE=/absolute/path/to/sitemanager-api-key' \
  -- uvx --python-preference system unifi-sitemanager-mcp@latest
```

For other native clients, add the same command and the one key variable
through the client's MCP configuration flow. Verify by listing hosts
(`sitemanager_list_hosts`). Without a key the server lists only
`sitemanager_setup_status`, which explains what to set. Support for this
server in each client has not been verified yet. See
[Site Manager configuration](../apps/sitemanager/docs/configuration.md).

## Drive (UniFi NAS)

Install the `unifi-drive` plugin from the same marketplace as the other
products (`/plugin install unifi-drive@unifi-plugins` in Claude Code, `/plugins`
in Codex, `openclaw plugins install unifi-drive --marketplace
https://github.com/sirkirby/unifi-mcp` in OpenClaw) and run
its setup skill, or register the `unifi-drive-mcp` package manually. Setup
differs from the other console servers:

- Ask for the NAS's address, not the gateway's. The server never reads
  `UNIFI_HOST`, `UNIFI_USERNAME`, `UNIFI_PASSWORD` or `UNIFI_SSL_FINGERPRINT`;
  give it `UNIFI_DRIVE_HOST`, `UNIFI_DRIVE_USERNAME` and one
  `UNIFI_DRIVE_PASSWORD*` provider.
- The account is a local UniFi OS account on the NAS. A UI.com account with
  MFA cannot log in. There is no API key setting.
- Its writes preview first by default. Offer policy gates such as
  `UNIFI_POLICY_DRIVE_NFS_CONNECTIONS_DELETE=false` if the user wants a
  write switched off.

For a manual install, register a local stdio server whose command is `uvx`
with the arguments `--python-preference`, `system`, and
`unifi-drive-mcp@latest`. In OpenCode, for example:

```bash
opencode mcp add unifi-drive \
  --env 'UNIFI_DRIVE_HOST=192.168.1.20' \
  --env 'UNIFI_DRIVE_USERNAME=mcp' \
  --env 'UNIFI_DRIVE_PASSWORD_FILE=/absolute/path/to/drive-password' \
  -- uvx --python-preference system unifi-drive-mcp@latest
```

Verify by reading the NAS's system information (`drive_get_system_info`): the
first tool call logs in. Without a host the server lists only
`drive_setup_status`, which explains what to set. See
[Drive configuration](../apps/drive/docs/configuration.md).

## InnerSpace (console login)

Install the `unifi-innerspace` plugin from the same marketplace
(`/plugin install unifi-innerspace@unifi-plugins` in Claude Code, `/plugins` in
Codex, `openclaw plugins install unifi-innerspace --marketplace
https://github.com/sirkirby/unifi-mcp` in OpenClaw) and run its setup skill, or
register the `unifi-innerspace-mcp` package manually. Setup differs from the
other console servers:

- It uses the console login only: a host, a local username and one password
  provider. Never offer `UNIFI_API_KEY` or any API key; the server has no API
  key setting.
- Pin the console's certificate with `UNIFI_INNERSPACE_SSL_FINGERPRINT` before
  asking for a password provider. Without verification or a pin, anyone on the
  network path can read the password at login.
- Give the password as `UNIFI_INNERSPACE_PASSWORD_FILE` (a file only the user
  can read) or `UNIFI_INNERSPACE_PASSWORD_COMMAND`, exactly one of them. Do not
  ask for the password in chat. The console port is 443 unless the user says
  otherwise; 3005 is the server's own HTTP port, not the console's.
- Its writes preview first and apply only with `confirm=true`.

For a manual install, register a local stdio server whose command is `uvx`
with the arguments `--python-preference`, `system`, and
`unifi-innerspace-mcp@latest`. In OpenCode, for example:

```bash
opencode mcp add unifi-innerspace \
  --env 'UNIFI_INNERSPACE_HOST=192.168.1.1' \
  --env 'UNIFI_INNERSPACE_SSL_FINGERPRINT=<sha256 fingerprint>' \
  --env 'UNIFI_INNERSPACE_USERNAME=<local username>' \
  --env 'UNIFI_INNERSPACE_PASSWORD_FILE=/absolute/path/to/innerspace-password' \
  -- uvx --python-preference system unifi-innerspace-mcp@latest
```

Verify with `innerspace_get_status`, which says whether InnerSpace is
installed and running. Without a host the server lists only
`innerspace_setup_status`. See
[InnerSpace configuration](../apps/innerspace/docs/configuration.md).

## Server names and variables

| Product | MCP name | Package | Minimum connection variables |
|---|---|---|---|
| Network | `unifi-network` | `unifi-network-mcp@latest` | `UNIFI_NETWORK_HOST`, plus an API-key provider for limited inventory or username and a password provider for session tools |
| Protect | `unifi-protect` | `unifi-protect-mcp@latest` | `UNIFI_PROTECT_HOST`, `UNIFI_PROTECT_USERNAME`, one `UNIFI_PROTECT_PASSWORD*` provider |
| Access | `unifi-access` | `unifi-access-mcp@latest` | `UNIFI_ACCESS_HOST`, plus a supported local credential or API-key provider |
| Site Manager | `unifi-sitemanager` | `unifi-sitemanager-mcp@latest` | One `UNIFI_SITEMANAGER_API_KEY*` provider; no host |
| Drive | `unifi-drive` | `unifi-drive-mcp@latest` | `UNIFI_DRIVE_HOST` (the NAS), `UNIFI_DRIVE_USERNAME`, one `UNIFI_DRIVE_PASSWORD*` provider |
| InnerSpace | `unifi-innerspace` | `unifi-innerspace-mcp@latest` | `UNIFI_INNERSPACE_HOST`, `UNIFI_INNERSPACE_USERNAME`, one `UNIFI_INNERSPACE_PASSWORD*` provider; no API key |

See each product's configuration documentation for ports, sites, API-key
limitations, TLS verification, and policy gates:

- [Network configuration](../apps/network/docs/configuration.md)
- [Protect configuration](../apps/protect/docs/configuration.md)
- [Access configuration](../apps/access/docs/configuration.md)
- [Site Manager configuration](../apps/sitemanager/docs/configuration.md)
- [Drive configuration](../apps/drive/docs/configuration.md)
- [InnerSpace configuration](../apps/innerspace/docs/configuration.md)

## Verification checklist

An installation is complete only when all applicable checks pass:

- The selected client reports the MCP server as connected.
- Tool discovery shows the chosen UniFi product and no unwanted products.
- A read-only request supported by the configured authentication path succeeds.
  For Network API-key-only setup, use device, client, network, or WLAN inventory;
  use system information or health when session credentials are available.
- With the default read-only gates, a mutation request is denied by policy. If
  the user opted into that action, it produces a preview and asks for
  confirmation by default. Site Manager has no mutations, so this check does
  not apply to it.
- No secret was printed in a command log, chat transcript, or committed file.
