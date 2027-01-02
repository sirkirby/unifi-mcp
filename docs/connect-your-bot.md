# Connect Your Bot

Connect Grok Bot, Muse, Claude, Claude Duet, ChatGPT or another compatible bot to your UniFi home. You run one command on your computer and one on a device that stays on at home, and do the rest in your browser. Nothing is opened in your router and there are no files to edit.

Your bot talks to a small relay in your own Cloudflare account, and your home device calls out to that relay. Bots can only look unless you allow more.

## What you need

- **A computer** with a browser and Node.js 22 or newer.
- **A free Cloudflare account.** The relay runs there and belongs to you.
- **A device that stays on at home** with Docker, such as a Raspberry Pi, NAS or mini PC, 64-bit Intel or ARM.
- **A local UniFi account made just for this.** In UniFi, open Settings > Admins & Users > Create New, then Restrict to Local Access Only. Give it the View Only role if your bots will only look.

## 1. Start on your computer

```bash
npx unifi-mcp-worker connect
```

It signs you in to Cloudflare, sets up your relay and asks what to call your home. Then it shows a one-time home code and waits.

## 2. Set up your home device

Run the command it shows you on the device that stays on. Docker publishes port 8443 on the host. Use a trusted network and set the page password immediately. You don't need to forward a port on your router.

```bash
docker run -d --name unifi-mcp --restart unless-stopped -p 8443:8443 -v unifi-mcp:/config ghcr.io/sirkirby/unifi-mcp
```

Then open `https://<that device's address>:8443` in your browser, such as `https://192.168.1.50:8443`. Your browser warns you the first time, because the device signs its own certificate, so [check the certificate fingerprint](../apps/home/README.md#the-page) before continuing. The page asks for:

1. **A password for the page.** Whoever opens it first chooses it, so do this right away. If it asks you to sign in instead, [someone else was first](../apps/home/README.md#someone-else-chose-the-password).
2. **Your console's address and the login you made.** The page shows which console answered before it asks for the password. If your cameras or files are on a separate recorder or NAS, add that too.
3. **What your bots may do in each app.** Start with looking only. Where available, you can also allow ordinary changes or disruptive actions. Access has no ordinary-change level. Door locking and unlocking have a separate control. You can also add an API key here; see [API keys](#api-keys).
4. **Your home code.** Paste the whole line from your computer. It holds your relay's address and the code.

When the page says **Connected**, go back to your computer. It asks whether the page says Connected before any bot can reach it, in case someone else used your code.

## 3. Add your bot

Pick your bot and what it may do:

- **Only look.** The default.
- **Look and make ordinary changes,** such as renaming a device.
- **Everything your home device allows, including what can disrupt or delete,** such as a restart.

`connect` shows your relay's address and a one-time code, then waits for the bot to sign in.

**Grok Bot**

1. In the Grok Bot desktop app, open Connect apps in the sidebar, then Add a custom connector.
2. Name it UniFi and set Type to Remote HTTPS.
3. Paste this as the Server URL: `https://<your-relay>/oauth/mcp`
4. Leave the headers, client ID and secret empty, then choose Add plugin.

**Claude and Claude Duet** (they share the same connector)

1. In Claude, open Connectors, then + Add, then Add custom connector.
2. Name it UniFi and paste this address: `https://<your-relay>/oauth/mcp`
3. Add it, then choose Connect.

**ChatGPT**

1. In ChatGPT, open Plugins, then Add, then Add custom MCP server.
2. Name it UniFi and paste this under Connection: `https://<your-relay>/oauth/mcp`
3. Accept the warning, choose Create as a plugin, then Continue.

**Muse**

1. In Muse, start a new chat and send this: `Use your built-in Custom Connector feature to add a connector called UniFi. Don't write your own client to sign in, and don't use curl or your cloud computer for it. The server is https://<your-relay>/oauth/mcp over remote Streamable HTTP, with OAuth 2.1, PKCE and dynamic client registration. Leave the client ID and secret empty. Send the header User-Agent: Muse-UniFi-Connector/1.0 with every request, because Cloudflare blocks the default Python one. Start the secure sign-in flow so I can approve it in my browser. I enter the pairing code there, so don't ask me for it.`
2. When Muse offers to connect, choose that.

**Another bot or app**

1. Add a custom or remote MCP server. It must support signing in with OAuth.
2. Paste this address: `https://<your-relay>/oauth/mcp`
3. Leave any client ID, secret, token or header empty.

Your browser then opens your relay's sign-in page. Check that its address starts with your relay's address, paste the code, choose **Review access**, check what it says, then **Approve**. Paste the code only on that page, never into a chat.

## Try it

- "Is anything on my network offline?"
- "Which access points are the busiest right now?"
- "Are all my cameras connected and recording?"
- "Show me the driveway camera."

## Change your mind later

| To | Do this |
|---|---|
| Change what any bot may do, your consoles or API keys | Open your home device's page |
| Get back into that page without its password | `docker exec -it unifi-mcp page` on the home device |
| Add another bot | **Connections** on your home's page |
| Change what one connected bot may do | **Connections** on your home's page |
| Rename or disconnect a bot, or remove an access key | **Connections** on your home's page |
| Move to a new home device | `npx unifi-mcp-worker connect` on your computer |
| Check the home device | `docker exec unifi-mcp status` |
| Update the home device | The three commands in [Update it](../apps/home/README.md#update-it) |

Your home device's [page](../apps/home/README.md#the-page) works on your home network and has its own password. You can also [register a passkey for access from away](../apps/home/README.md#from-away). This gives full control of the page. Leave it off if you only need bot access.

A bot added under **Connections** reaches only that home. On a relay with several homes, shared connections also appear here. Manage them on your computer with `npx unifi-mcp-worker connect`. Renaming a bot preserves access. Disconnecting it or removing an access key ends that connection's access.

A bot can make a change only if you allowed it in both places: when you added the bot, and for that app on the home device. To let a bot do more or less, change it under **Connections** on your home's page. It stays signed in. `connect` can do the same on your computer. If its new tools don't show up, refresh the connector in the bot's settings or start a new conversation.

If a bot is told a change isn't on the relay's list of ordinary changes, update your relay with `npx unifi-mcp-worker@latest upgrade`.

The relay expires an OAuth grant after 30 days without use. Your bot may ask you to sign in again sooner. Relays older than 1.15.0 end every connection after 30 days, so update yours with `npx unifi-mcp-worker@latest upgrade`.

If you can't add a connector, check that your plan and workspace allow remote MCP and that your bot supports OAuth or a bearer token. If Cloudflare returns error 1010 (HTTP 403) before a custom bot reaches the relay, have the bot send its own User-Agent instead of the default Python-urllib value.

The bot has controls of its own too. Most let you choose, for each tool, whether it may run without asking you.

Keep the `.unifi-mcp-worker` folder in your computer's home folder. It holds your relay's settings and keys, and `connect` needs it.

## API keys

Most things work with only the console login. UniFi keeps a few behind an API key:

| App | A key adds | Make it as an administrator in |
|---|---|---|
| Network | App names in traffic reports, the order of firewall rules, and adding, renaming and deleting firewall zones | UniFi Network: Settings > Control Plane > Integrations |
| Protect | Full-quality snapshots, some camera, sensor, viewer, light and chime settings, alarms that start a webhook | UniFi Protect: Settings > Control Plane > Integrations |
| Access | Visitors and live door events | UniFi Access: Settings > General > API Token |

Make a key in each app you want one for. Access refuses a key from the console's Integrations page.

An Access key takes the place of the login for doors, devices and visitors, so give it permission to view all three. If you let bots unlock doors or make visitor passes, the key needs permission for those as well.

To add, replace or remove a key later, open Consoles on your home device's page. You don't need the console's password for that. The key is tried before it is saved.

A View Only login doesn't limit an API key. What you allow for each app still does.

## If something doesn't work

- **"Cloudflare is still switching to the new version"**: wait. It can take up to five minutes after your relay is set up or updated.
- **The code was refused or ran out**: a home code works once, for 60 minutes. A bot's code works once, for 10 minutes. Run `connect` again for a new one.
- **The page doesn't open**: check that you typed `https://` and `:8443`, and that the container was started with `-p 8443:8443`. If another program uses that port, see [The page](../apps/home/README.md#the-page).
- **The page tells you to choose its password in the terminal**: the device was set up before 0.5.0. Run `docker exec -it unifi-mcp page` on it.
- **The device isn't connected**: run `docker exec unifi-mcp status` on it. It says what it's waiting for.
- **Status says your relay no longer accepts this home**: another device was linked in its place, or the home was removed. Run `connect` for a new home code, then open Relay on your home device's page and link it again.
- **Bots stopped working after you added a second home**: the first one was set up without names for its consoles. See [Homes Without Console Names](../apps/worker/README.md#homes-without-console-names).
- **The bot says to name a console**: you have more than one. Tell it which one you mean, or ask it to look at all of them.
- **The bot says something needs an API key**: add one under Consoles on your home device's page. See [API keys](#api-keys).
- **An app reports a rejected login right after a restart**: UniFi limits how often an account can sign in. Wait a minute and ask again.

## Before you allow changes

- Names on your network, such as a guest's device or a visitor, are text your bot reads. Someone could put instructions in one. Let bots only look in any app where that would matter to you.
- The home device keeps your console's password and any API keys in its Docker volume, so backups of that volume hold them too. If you use 1Password, it can [read them from there](../apps/home/README.md#passwords-in-1password) instead, and keeps only a token for that.
- Whoever controls your Cloudflare account controls everything your home device allows. Turn on two-factor sign-in there.

More detail: [home container](../apps/home/README.md), [relay](../apps/worker/README.md), [security](../SECURITY.md).
