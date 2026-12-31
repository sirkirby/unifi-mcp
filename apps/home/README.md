# UniFi MCP for home

One container that runs the UniFi MCP servers you choose and the relay that connects them to your bots. You set it up and manage it in your browser. It calls out to your own Cloudflare relay, and your bots talk to that, so nothing has to be opened in your router.

[Connect Your Bot](../../docs/connect-your-bot.md) walks through the whole setup. Use a trusted network. This command publishes the control page on port 8443. Open it and set the first password right away.

```bash
docker run -d --name unifi-mcp --restart unless-stopped -p 8443:8443 -v unifi-mcp:/config ghcr.io/sirkirby/unifi-mcp
```

Then open `https://<that device's address>:8443` in your browser, such as `https://192.168.1.50:8443`.

## Set it up

Home signs its own certificate. Before continuing past the browser warning, compare the certificate fingerprint with the one from `docker exec -it unifi-mcp page` on the device. Then follow the setup page.

1. **A password for the page.** On a new device, whoever opens the page first chooses it, so do this right after you start the container.
2. **Your console's address and a login.** The page shows which console answered before it asks for a password, and finds the apps it runs. You can add more consoles, such as a separate recorder or NAS. Use a local UniFi account made just for this, and give it the View Only role if your bots will only look.
3. **What bots may do.** You choose for each app, and only looking is the default. Locking and unlocking doors is a separate choice. API keys are optional; see [what each one adds](../../docs/connect-your-bot.md#api-keys).
4. **Your home code.** It links this device to your relay. Your relay makes the code; see [Home Codes](../worker/README.md#home-codes).

You can change all of it later on the same pages. The container picks up new settings by itself.

### What bots may do

| Choice | Bots can | In Network, for example |
|---|---|---|
| Only look | Read | List devices, check what is offline |
| Look and make ordinary changes | Also make everyday changes that lock nobody out | Rename a device, run a speed test |
| Everything | Also do what can disrupt or delete, or change who gets in | Change firewall rules, restart equipment |

The middle choice includes a light's settings, so a bot could stop that light from turning on when something moves. Access has no middle choice, because every change there can affect a door or who gets in.

This is the most any bot can do here, whatever your relay allows it. A bot also needs the same level on the relay. If you allowed changes before there were three choices, that means Everything, and it stays that way until you change it.

## The page

- **Port 8443 is for your home network.** To open the page from elsewhere, use [your relay](#from-away). Do not forward its port in your router, or put a reverse proxy or Tailscale Funnel in front of it that the internet can reach. Docker opens a published port past most firewalls on the device itself. To keep it to one of the device's addresses, put that address in front of the port: `-p 192.168.1.50:8443:8443`.
- **Port 8443 is taken?** Another UniFi server on the same device may use it. Put another number first, such as `-p 9443:8443`, and open the page at that one.
- **A name of your own.** The page answers at the device's addresses and at home names, such as `nas.local` or a Tailscale name. For a name from your own domain, run `docker exec -it unifi-mcp page` and set it. It takes one, and the certificate is made for it.
- **To check the certificate,** compare the SHA-256 fingerprint your browser shows with the one from `docker exec -it unifi-mcp page`.
- **Bots can't open it.** It has its own ways to sign in, and nothing a bot or connected app has works there.
- **You sign in again** after 30 minutes without use, or 12 hours in all.
- **Lost the password, or locked out?** Run `docker exec -it unifi-mcp page`. It can give you a one-time code or set a new password.
- <a id="someone-else-chose-the-password"></a>**Someone else chose the password?** If the page asks you to sign in and you never chose a password, somebody else opened it first, and may have linked it to a relay of their own. Do not just reset the password. Start again with nothing: `docker rm -f unifi-mcp`, then `docker volume rm unifi-mcp`, then the install command.
- **The page says the saved settings can't be used?** Its message says what is wrong. If trying again doesn't help, start again with nothing, with the same commands.
- **A console takes no more sign-ins?** UniFi allows only five a minute, correct ones too. Your servers count theirs together and leave one for you. When a console is full, the page and `status` say which server waits and for how long, and it logs in by itself. If you are signing in on the page, keep it open and your login is sent again.
- **Saving a change** restarts only the servers it affects. The others go on working.
- **Turning an app off** keeps its login and key, so you can turn it on again. Removing a console deletes them.

### Passwords in 1Password

Your home can read console passwords and API keys from 1Password, so they are not saved on the home device. It uses a [service account](https://www.1password.dev/service-accounts/get-started), which works without anyone there to approve it. In a 1Password team or business, an owner or administrator may have to allow you to make one.

1. In 1Password, make a vault just for this home, and put the console's login in it, with its username and password. Add your API keys too if you have any, as extra fields in that login or as items of their own. Name everything as you like. Your Personal, Private, Employee and default Shared vaults can't be used for this.
2. On 1password.com, open **Developer** > **Directory** > **Other** > **Create a Service Account**. Give it only that vault, and only permission to read. You can't change that later. Save the token in 1Password.
3. On the page, add your console or choose **Sign in again**, then **Choose it from 1Password**. Paste the token the first time.
4. Choose the item with the console's login from the list. For each app that can use an API key, choose the item and field that hold it.

You can rename the vault, its items and their fields later. If you move an item to another vault, choose it again.

- **What the page shows.** Whoever is signed in to the page sees the names of the items in that vault and of their fields, but never what is in them.
- **Nothing is saved until it worked.** The page reads the password and signs in to the console with it first.
- **Changed a password or key in 1Password?** Choose **Read again** under **Consoles**. For another username, sign in again. Your home reads them when its servers start and when you save something on the page.
- **New token?** In 1Password, choose **Rotate Token** for the service account and let the old one work for another hour. Then choose **Replace** on the page. You can also give the token an end date, but your home stops reading at that date unless you replace it first.
- **1Password can't be reached?** Servers that run go on. After a restart of the container they wait, and start by themselves once it answers.
- **Stopping with it.** Sign in again and type the password, and replace or remove the API keys that are there. Once nothing uses 1Password, your home deletes the token.

### Your bots

**Connections** lists the bots and access keys that reach this home through your relay. There you can:

- **Connect a bot or app.** The page shows the steps for it, your relay's address and a code that works once, for 10 minutes. A bot you connect here reaches only this home, and starts with only looking.
- **Choose what each bot may do.** That never goes past what your home allows, and holds from its next request.
- **Rename a bot** to make it easier to recognize. Its access stays the same.
- **Disconnect a bot or remove an access key** to end that connection's access right away.

A code nobody finished with ends when you choose **Stop**, set a new password on the page, remove a device or turn off access from away. Bots that are already connected stay.

If your relay has several homes, you can change only what reaches this one alone. The rest you change on your computer, with `npx unifi-mcp-worker connect`.

**"Your relay does not know this yet"?** Update the relay with `npx unifi-mcp-worker@latest upgrade`. A bot stays connected through that.

### From away

You can open the same page from anywhere, through your own relay. It is off until you turn it on:

1. On the page at home, go to **Sign-in** and turn on **Away from home**.
2. Choose **Add a device** and point your phone's camera at the picture. On a computer, open the link instead. Each link adds one device, within 10 minutes.
3. The device makes a passkey, which you use with your face, your fingerprint or the code that unlocks it.

After that, open the address shown there, such as `https://unifi-mcp-relay.your-name.workers.dev/manage/...`, and keep it as a bookmark. The relay's own address works too: your passkey knows which home it opens.

- **It gives full access,** including what bots may do and console logins. Whoever controls your Cloudflare account can change the relay and see what you type, so turn on two-step sign-in there.
- **Lost a device?** Remove it under **Sign-in**. It is signed out right away, and a link it made to add another one stops working.
- **Do your devices share a password manager,** such as 1Password or iCloud Keychain? Then each of them has the passkeys of all of them. A device that has one already can just sign in, without being added. When you lose one of them, first shut it out of the password manager, or it also gets the new passkeys. Then remove every device that shares it, and add the others again.
- **Home can keep you signed in through a brief interruption.** If Home loses its connection to the relay for two minutes or more, use your passkey again. Reconnecting does not reset the 30-minute idle limit or the 12-hour session limit.
- **It turns itself off** when you link this home to another relay, or set a new password with `docker exec -it unifi-mcp page`. Turn it on again and add your devices again.
- **"Your relay does not know this yet"?** Update the relay with `npx unifi-mcp-worker@latest upgrade`.
- **Another device took this home's place?** Two devices are using the same relay token, such as a copy of the `/config` volume. If you did not do that, make a new [home code](../worker/README.md#home-codes) and link this home again.

## Check on it

```bash
docker exec unifi-mcp status
docker logs unifi-mcp
```

## Update it

```bash
docker pull ghcr.io/sirkirby/unifi-mcp
docker rm -f unifi-mcp
docker run -d --name unifi-mcp --restart unless-stopped -p 8443:8443 -v unifi-mcp:/config ghcr.io/sirkirby/unifi-mcp
```

Your settings are in the `unifi-mcp` volume, so they stay, and your bots stay connected. Run `docker exec unifi-mcp status` to check that everything came back.

**Going back to an older version?** One from before 1Password support can't use a login that is there. Type the passwords on the page first, and replace or remove the keys, then go back.

**Set up before 0.5.0?** The command has a new part, `-p 8443:8443`, which opens the page. Your home holds logins already, so choose the page's password with `docker exec -it unifi-mcp page`. If you used the page in 0.4.0, its password still works.

## What to know about security

- The `/config` volume holds your console's password, any API keys and this home's relay token, readable only by the container's user. Backups of that volume hold them too, so treat one as a key to your home. If you lose one, change the console login, the API keys and the page's password, and link the home again with a new home code. Then look under **Connections**: whoever has the relay token can connect a bot of their own to this home, and it stays until you disconnect it.
- With 1Password, the volume holds the service account's token in place of the passwords and keys. Whoever has the token can read that vault from anywhere until you revoke it, so give it nothing else to read. If you lose a backup, choose **Revoke Token** in 1Password, and change what was in the vault too.
- The container talks only to the console you confirmed, with the certificate it showed then. If you replace the console or its certificate, sign in to it again on the page.
- An API key is not limited by a View Only login. What limits your bots is what you allow on the page.
- Access takes its keys on a port of its own, with another certificate. The page shows it to you and sends the key only if you agree, then keeps to that certificate.
- The servers share one user inside the container. That limits mistakes; it does not isolate a server that has been broken into from the others.
- Names on your network, such as a guest's device or a visitor, are text a bot reads. Someone could put instructions in one. Let bots only look in apps where that would matter.
- Whoever controls your Cloudflare account or the relay's admin token controls everything this container exposes.
- If you open the page from away, whoever has this home's relay token could show you a false page there. Such a page can't sign in here, but it could ask you for a console's password. Only the page's own password never belongs there: from away you sign in with a passkey, and nothing asks for it.

## Build it yourself

From a checkout of this repository:

```bash
docker build -f apps/home/Dockerfile -t unifi-mcp --build-arg PACKAGE_VERSIONS="$(python3 scripts/package_versions.py --home)" .
```
