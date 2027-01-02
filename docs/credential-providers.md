# Credential providers

The MCP servers read the controller password and API key from the environment.
An MCP client passes that environment to the server it spawns, and to every
other process it spawns, so a plain `UNIFI_PASSWORD` is inherited far more
widely than it needs to be. Three indirect spellings keep the value inside the
server process:

| Spelling | Value |
|----------|-------|
| `UNIFI_<SERVER>_PASSWORD_FILE` | A path to a file whose contents are the password. |
| `UNIFI_<SERVER>_PASSWORD_COMMAND` | An argv, run without a shell, whose stdout is the password. |
| `UNIFI_<SERVER>_PASSWORD_REF` | The password's address in 1Password, `op://vault/item/field`. See [1Password](#1password). |

The same endings work on `UNIFI_<SERVER>_API_KEY`, as do the shared `UNIFI_PASSWORD_*` and `UNIFI_API_KEY_*` forms. Set exactly
one spelling per precedence level; two is refused as ambiguous rather than
resolved by a rule nobody remembers.

## 1Password

A server can read its login from 1Password itself. Nothing is copied: you give it
the address of each secret and a service account that may read them.

1. In 1Password, put the console's login in a vault of its own.
2. On 1password.com, open Developer > Directory > Other > Create a Service
   Account. Let it read that vault only, and copy the token.
3. Set the addresses and the token where you set the rest of the server's
   settings:

```bash
UNIFI_NETWORK_HOST=192.168.1.1
UNIFI_NETWORK_USERNAME=mcp-service
UNIFI_NETWORK_PASSWORD_REF=op://UniFi/Console/password
UNIFI_ONEPASSWORD_TOKEN_FILE=/absolute/path/to/token
```

**With a plugin** (Claude Code, Codex or OpenClaw) you don't need addresses: give the
plugin the token and ask its setup skill to use 1Password. It lists what is in the
vault and you pick the login. In Claude Code the token goes in the plugin's options
(`/plugin`, the plugin, Configure options), which keeps it in the system keychain. The
list shows item, field and user names to the AI model, never a password or key.

**With the API server** you don't need addresses either: set the token and pick the login
in its admin page. See [Logins in 1Password](../apps/api/README.md#logins-in-1password).

An address is the names you see in 1Password: the vault, the item and the field, as
in `op://UniFi/Console/password`. After you rename one of them, change the address
too, or use IDs in place of names. To copy an address instead of typing it, turn on
Settings > Developer > Integrate with 1Password CLI in the 1Password app, then open
the arrow beside the field and choose Copy Secret Reference.

The token is one setting for all servers: `UNIFI_ONEPASSWORD_TOKEN`, or its
`_FILE` or `_COMMAND` form. Whoever has it can read that vault, so keep it like a
password.

- **What to install.** The Docker images have 1Password support. With pip or uvx,
  install the server with its `onepassword` extra, for example
  `uvx "unifi-network-mcp[onepassword]"`. It uses 1Password's own Python SDK, which
  has ready-made packages for Linux, macOS and Windows on Python 3.13.
- **When it is read.** When the server connects to the console, and again before
  the next login after the console refuses one, so a changed password is picked up
  without a restart. All secrets of one console come in one request. A changed API
  key is picked up the same way by Network and Site Manager; Protect and Access
  read it again only after a refused login or a restart.
- **When it fails.** The server keeps running and sends nothing to the console.
  The tool's answer names the setting and says why. A call 15 seconds later tries
  again, then the pauses grow to 1, 4 and 15 minutes, because 1Password limits how
  many reads an account gets in a day. Restart the server to try sooner. Protect's
  real-time events stay off until a call has connected. A setting
  that can never work (not an address, no token, support not installed) refuses
  startup instead.

Without a service account, 1Password's own command line tool works in two ways:

- `op run -- <the server's command>` replaces `op://` addresses in ordinary
  settings such as `UNIFI_NETWORK_PASSWORD` before the server starts.
- `UNIFI_NETWORK_PASSWORD_COMMAND="/usr/local/bin/op read op://UniFi/Console/password"`
  has the server ask it. If `op` asks you to approve that, see the next section.

## When a program runs

By default the server runs a `_COMMAND` program when it starts. If the program asks
you for something, every start asks: each new chat in a desktop client, for example.

Set `UNIFI_DEFER_CONTROLLER_INIT=true` to have the server connect, and run the
program, only when the first tool needs the console. It asks once for each time the
server runs, again after the console refused the login, and not at all when no tool
is used. Real-time events start with that first connection. For Network, Protect,
Access and InnerSpace the first call waits up to 15 seconds; if you take longer to
answer, it says so and the next call goes on from there. Drive and Site Manager
wait until the program is done. The program itself has 30 seconds. After a failure the server runs the
program again only after 15 seconds, then after 1, 4 and 15 minutes, so it does not
ask on every call.

A program that fails then does not stop the server. The tool's answer names the
setting and what went wrong.

`_FILE` is always read at startup, and `_REF` always when connecting. The 1Password
token is read with the first `_REF`, whichever form it has.

## Site Manager: one level, no shared fallback

The Site Manager server has one secret, its cloud API key, and one precedence
level. It reads `UNIFI_SITEMANAGER_API_KEY` or its `_FILE`, `_COMMAND` or `_REF`
form, exactly one of them, and for a `_REF` the 1Password token. It reads no other
credential:

- No shared fallback. It never reads `UNIFI_API_KEY` in any form. That holds a
  console credential, which must never be sent to Ubiquiti's cloud.
- No configuration file. `config.yaml` and a `CONFIG_PATH` file hold no
  credential for this server.
- No password and no host. The destination is the fixed `https://api.ui.com`.
- No migration. Setup never offers to reuse or copy a console's `UNIFI_API_KEY`
  as a Site Manager key; they are different credentials for different places.

Setting two of the spellings refuses startup, and a provider that fails at
startup refuses it rather than falling back. The `_FILE` and `_COMMAND` contract
below applies unchanged. A per-user settings file named by
`UNIFI_SETTINGS_FILE` may hold the provider for clients without per-user
server options; see
[Site Manager configuration](../apps/sitemanager/docs/configuration.md).

## Shared and product-specific precedence

This section applies to the four console servers. Network, Protect, Access and
InnerSpace resolve non-empty product-specific values before shared values:
`UNIFI_NETWORK_*`, `UNIFI_PROTECT_*`, `UNIFI_ACCESS_*` or `UNIFI_INNERSPACE_*` >
`UNIFI_*`. Empty variables count as unset. This applies to the host, port, site, TLS
settings and other connection settings, and to the credentials as described below.
InnerSpace has no site and takes no API key; see
[InnerSpace configuration](../apps/innerspace/docs/configuration.md). The shared
bootstrap overlays this rule after loading the bundled YAML, so the YAML variable
names alone do not define precedence.

The Drive server is the exception among the console servers. A UniFi NAS is its
own console, so its host, port, username and password come from `UNIFI_DRIVE_*`
only and never fall back to `UNIFI_HOST`, `UNIFI_PORT`, `UNIFI_USERNAME` or
`UNIFI_PASSWORD`; its certificate pin comes from `UNIFI_DRIVE_SSL_FINGERPRINT`
only. The password takes the same `_FILE`, `_COMMAND` and `_REF` providers. Only
`UNIFI_DRIVE_VERIFY_SSL` falls back to `UNIFI_VERIFY_SSL`. See
[Drive configuration](../apps/drive/docs/configuration.md).

### Credentials follow the host

The username, password and API key belong to one console, so they come from the
level the host came from:

- **No product-specific host** (`UNIFI_PROTECT_HOST` unset or empty): the
  credentials fall back to the shared level like every other setting.
- **A product-specific host that names the same console as `UNIFI_HOST`**: the
  shared credentials still apply. The two hosts are compared as written apart
  from letter case, together with the effective port (`UNIFI_PROTECT_PORT`,
  else `UNIFI_PORT`, else 443). Nothing else is normalised: the server connects
  to the host as written, so `https://console`, `console/`, `console:443` and
  ` console` are not the same console as `console`, and an IP address and a
  hostname for the same console count as different.
- **Any other product-specific host, or no `UNIFI_HOST` to compare against**: the
  credentials come from the product level only. A shared `UNIFI_USERNAME`,
  `UNIFI_PASSWORD` or `UNIFI_API_KEY`, or a `_FILE`, `_COMMAND` or `_REF` spelling
  of the two secrets, is not read and not run. The server names each one it ignored in a
  startup warning, without values, for example: `UNIFI_PASSWORD is set but not
  used: the host comes from UNIFI_PROTECT_HOST, which differs from UNIFI_HOST;
  set UNIFI_PROTECT_PASSWORD (or its _FILE/_COMMAND form).` When the hosts
  match and only the port differs, the line says instead `which names the
  UNIFI_HOST console on another port (UNIFI_PROTECT_PORT or UNIFI_PORT)`. The
  server still starts, and its login fails until the product-level credential
  is set. The login error a tool call returns names the ignored variable the
  same way, since MCP clients rarely show the startup log. When no username and
  password or API key is left, the server sends no login at all and the error
  says no credentials are configured.

Port, site, `verify_ssl` and the TLS fingerprint keep falling back in every case.
A host written in a `CONFIG_PATH` file is not an environment level and does not
trigger the rule: the shared credentials then go to the file's host. A password or
API key in a `CONFIG_PATH` file that equals the shared variable the server is not
using (for example a file that interpolates `UNIFI_PASSWORD`) is dropped, with a
warning that names the variable; a different value in the file is kept and used.
A username is dropped only when the file interpolates it; a username written
literally in the file is kept.
This is the behaviour of newer server releases. Older releases sent the shared
credentials to whatever host was configured, so whenever a server's host differs
from `UNIFI_HOST`, give that server its own credentials.

For each secret the server reads, the first level with a non-empty spelling is
selected. Exactly one of its plain, `_FILE`, `_COMMAND` or `_REF` spellings may be set;
ambiguity or a failing provider at that level refuses startup rather than falling
back. Lower levels are ignored once a level is selected. Removing a
product-specific provider can therefore reactivate a shared provider, when the
shared credentials apply to the server's host.

Plugin setup switches saved spellings at the same level in one transaction.
Selecting `_FILE`, for example, removes the saved plain and `_COMMAND` siblings.
A JSON stdin patch can delete keys with `null`; the helper preserves unrelated
settings and never executes a provider. It also checks the inherited environment:
correct conflicting provider spellings in the client launcher before retrying.
Raw credentials belong only in private stdin input, never command arguments.

## Claude Code plugin options

In Claude Code, each product plugin keeps its settings as plugin options
(`userConfig`) rather than environment settings. The Site Manager plugin has
only its three API key options and none of the safety options below:

- Non-secret options, including `password_file`, `password_command`,
  `api_key_file` and `api_key_command`, are saved in the user's
  `~/.claude/settings.json` under `pluginConfigs`.
- The `password` and `api_key` options are sensitive: Claude Code stores them in
  the system keychain.
- The options apply in every project. They reach only that plugin's MCP server,
  not Bash commands, hooks or other servers.

Setup saves the options with `claude plugin configure --values-stdin`. They can
also be edited from `/plugin`, then the plugin, then Configure options.

The server declared in the plugin's `.claude-plugin/plugin.json` maps each
option onto its product-specific variable,
for example `UNIFI_NETWORK_PASSWORD_FILE`. It always sets all three spellings
of each secret, and an unset option arrives as an empty value, which counts as
unset. So a product-level spelling can come only from the plugin's options:

- A `UNIFI_<SERVER>_*` value inherited from the environment or from older
  project settings cannot add a second spelling.
- Shared `UNIFI_*` credentials still apply when the product options are empty
  and the plugin's host option is empty or names the same console as
  `UNIFI_HOST` (see [Credentials follow the host](#credentials-follow-the-host)).
- Setting a second source in the options dialog refuses startup, the same as two
  environment spellings.

The safety options always carry a value:

| Options | Default |
|---|---|
| Create, update and delete gates (`UNIFI_POLICY_<SERVER>_<ACTION>`) | `false` |
| Permission mode | `confirm` |
| Tool registration | `lazy` |

Per-category policy overrides and the deprecated auto-confirm switch have no
Claude Code option; setup refuses both.

Plugin versions before 1.0.0 stored Claude Code settings in the project's
`.claude/settings.local.json`, which plugin servers received only after a startup
race. `set-env.sh --target claude --migrate` (or `set-env.ps1 -Target claude
-Migrate`) moves them into the options; the
[plugin upgrade guide](plugin-upgrade.md#claude-code) walks through it.

## Startup failures

Every failure while starting refuses startup with exit code 6 and names the
variable. A console file that cannot be used, for example because its `_REF` is
not an address, exits with code 2. Nothing the file, the helper or the vault produces is ever logged. What
is read later, when connecting, reports the same failure in the tool's answer
instead and leaves the server running.

The file provider is the simpler one and covers the Docker and systemd secrets
convention. The rest of this page is the contract for the command provider,
which executes a program and therefore needs its boundaries written down.

## Supported platforms

| Platform | Status | Basis |
|----------|--------|-------|
| Linux | Supported | Verified end to end against a real provider, GnuPG 2.4.4: server start, controller authentication, one read-only call, and the failure cases below. |
| macOS | Provider acceptance unverified | Synthetic-helper tests cover output, startup isolation, and process-group cleanup, including an exited group leader. Keychain-backed controller authentication has not been verified. |
| Windows | Unverified | The threaded reader is tested with real pipes on POSIX, but native path handling and process-tree termination (`taskkill /T /F`) remain unverified. The server logs a warning naming the variable when the command provider is used there, and `UNIFI_<VAR>_FILE` is the tested option on Windows. |

"Unverified" is a statement about evidence, not a prediction of failure. Report a
platform that works and it moves up; the failure modes are all fail-closed, so a
platform that does not work refuses startup rather than running with a wrong
credential. macOS and Windows differ in kind, not just in degree: macOS runs the
same POSIX code path as Linux, whereas Windows has native process and path handling
that these tests do not exercise, which is why only Windows warns at runtime.

A provider that prompts in the terminal is not supported on any platform. The
helper's stdin is closed, so a helper that needs a passphrase or a PIN there fails
immediately instead of hanging the server or reading the MCP client's protocol
stream. One that asks in a window of its own can work with
[`UNIFI_DEFER_CONTROLLER_INIT=true`](#when-a-program-runs). Otherwise unlock the
agent before the server starts: `gpg-agent` with a cached passphrase, a logged-in `op` session, an
unlocked Keychain.

## What the boundary does not cover

The indirection keeps the secret out of the MCP client's environment. It does not make
the *launcher* trustworthy. Everything the server reads -- the controller host, the port,
`CONFIG_PATH`, and these credential spellings -- comes from the environment the launcher
supplies, so whoever controls the launcher chooses where a resolved credential is sent.
If you load an env file explicitly (`uv run --env-file`, Docker `env_file:`), its values
enter that trusted environment: select only files you control.

The server does not discover configuration on its own. It never loads a project `.env`,
and `CONFIG_PATH` must be an absolute path in the process environment, so the directory
an MCP client happens to start the server in is not part of the trust boundary.

The helper's exit status is the only completeness signal. A helper that writes part of the
credential and still exits 0 -- a shell pipeline without `set -o pipefail`, say, where an
earlier stage dies -- yields a short value that nothing here can distinguish from a short
password. Have the helper fail loudly rather than partially.

## Executable resolution

The command is split into an argv the way a shell would split it, using
`shlex`, and then run directly. No shell is involved, so `$VAR`, `~`, globs,
pipes and redirects reach the program as literal text. On Windows write paths
with forward slashes, because backslash is an escape character to `shlex`.

The first element is resolved under one rule:

- An **absolute path** is used as given.
- A **bare name** with no path separator is looked up on the `PATH` of the
  environment the server was started with.
- Anything else, such as `./helper.sh` or `bin/helper`, is **refused**. A
  relative path names a location relative to a working directory the operator
  did not choose, which is the working directory the MCP client picked.

This rule is specific to the command provider, because the helper is executed.
`_FILE` still resolves a relative path against the working directory the way any
other path-valued setting does; give it an absolute path anyway.

Prefer an absolute path. A bare name is convenient but depends on the `PATH`
your MCP client happened to export, which is often not your shell's `PATH`.

On POSIX the server logs a warning when the resolved helper, or the directory
that holds it, is writable by group or others (a sticky directory such as
`/tmp` excepted): whoever can rewrite it chooses what runs as the server.

## Process lifecycle

- **Working directory.** The helper runs in a neutral directory, the filesystem
  root on POSIX and `%SystemRoot%` on Windows, never the working directory the
  server was started in. That directory belongs to whatever project the user
  opened in their editor, and it is on `sys.path` for a Python helper, so
  inheriting it would let that project decide what `python -m helper` imports.
  Every path your helper needs must be absolute.
- **Environment.** The helper receives the environment the server process was
  started with, restricted to the variable names present at startup. A name
  introduced after that -- `PYTHONPATH`, `LD_PRELOAD` or similar -- is not passed
  to the helper. Provider settings such as `PASSWORD_STORE_DIR`, `GNUPGHOME` or
  `GPG_TTY` must be exported to the server by its launcher.
- **Trust.** The `_COMMAND`, `_FILE` and `_REF` variables are honoured only for names
  present in that startup snapshot. The server never loads a project `.env`, so
  a directory an MCP client opens cannot supply any of these, nor a plain
  password.
- **stdin** is closed. **stdout** is captured, capped at 64 KiB, and must be a
  single non-empty line after trailing newlines are dropped. **stderr** is
  discarded, not captured: a failing helper frequently prints the credential
  there, and no truncation rule makes that safe to log. Run the helper yourself
  in a terminal to see why it failed.
- **Timeout.** The helper gets 30 seconds, and that budget covers reading its
  output as well as running it. On expiry the helper's session is terminated,
  not just the process that was started: it runs in its own session on POSIX
  and its own process group on Windows, so a descendant it left in the
  background is killed with it. POSIX cleanup retains the original process-group
  ID even when the helper has already exited or been reaped. `SIGTERM` is followed
  by `SIGKILL` after a short grace period. A descendant that left the session on its own -- by
  calling `setsid`, as a daemonising agent does -- is reached by neither
  signal, and may still be running when startup is refused; the refusal message
  says which of the two happened rather than claiming a termination that did
  not occur. Such a descendant cannot delay the refusal: the read is bounded by
  the deadline whether or not anything still holds the pipe open.
- **Agents the provider starts are its own.** A provider may deliberately
  daemonise a long-lived agent and detach it: GnuPG starts `gpg-agent` on first
  use and leaves it running after the helper exits. That agent is outside the
  helper's session on purpose, so the timeout above does not reach it, and
  should not: killing the operator's credential agent is not the server's
  business. Stop or configure it through the provider's own tooling, for example
  `gpgconf --kill gpg-agent`.
- **Failure.** A non-zero exit, a timeout, an unresolvable executable, output
  that is empty, multi-line, oversized or not valid UTF-8, all refuse startup
  with exit code 6, or fail the connection when the program runs later. The log names the variable, the executable and the status,
  and nothing else.

## Examples

Exporting these in the MCP client's `env` block, or in the shell that starts a
container, keeps the secret out of the client process:

```bash
# pass (Linux), absolute path to the binary
UNIFI_NETWORK_PASSWORD_COMMAND="/usr/bin/pass show unifi/admin"

# gpg directly, when the passphrase is already cached by gpg-agent
UNIFI_NETWORK_PASSWORD_COMMAND="/usr/bin/gpg --quiet --decrypt /etc/unifi/password.gpg"

# macOS Keychain
UNIFI_NETWORK_PASSWORD_COMMAND="/usr/bin/security find-generic-password -a admin -s unifi-mcp -w"

# 1Password CLI, with an already-signed-in session (see 1Password above for a way without it)
UNIFI_NETWORK_PASSWORD_COMMAND="/usr/local/bin/op read op://Private/UniFi/password"
```

The file provider needs no contract beyond the file itself:

```bash
UNIFI_NETWORK_PASSWORD_FILE=/run/secrets/unifi_password
```

A secret file readable by group or others gets a warning; `chmod 600` it.

## Codex plugin upgrades

Codex setup saves provider references in a separate, version-pinned MCP entry.
That entry takes precedence over the plugin's bundled server. After upgrading a
plugin, use the newly installed plugin's scripts to update the package pin while
preserving all saved provider references:

```bash
bash <new-plugin-root>/scripts/set-env.sh --target codex --refresh
```

PowerShell: `& <new-plugin-root>/scripts/set-env.ps1 -Target codex -Refresh`.
No credential input is needed. The helper validates provider availability without
reading secrets or contacting the controller, pins the package in the server
entry's `args`, and prints the package version on success. Restart Codex
afterwards. If there is no saved environment, run ordinary setup.

Setup edits only the UniFi server's tables in `config.toml`; your comments and
other servers stay as written. `codex mcp add` and `codex mcp remove` rewrite
the file and drop the comments inside every `[mcp_servers.*]` table, so avoid
them on a file whose comments you want to keep.
