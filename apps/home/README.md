# UniFi MCP for home

One container that runs the UniFi MCP servers you choose and the relay that connects them to your bots. It needs no open ports: it calls out to your own Cloudflare relay, and your bots talk to that. If you like, you can turn on a [control page](#control-page) for your home network.

[Connect Your Bot](../../docs/connect-your-bot.md) walks through the whole setup. On the device that stays on at home, it comes down to:

```bash
docker run -d --name unifi-mcp --restart unless-stopped -v unifi-mcp:/config ghcr.io/sirkirby/unifi-mcp
docker exec -it unifi-mcp setup
```

## Setup

Setup asks for:

1. **Your home code.** It links this device to your relay. Your relay makes the code; see [Home Codes](../worker/README.md#home-codes).
2. **Your console's address and a login.** Setup shows you which console answered before it asks for a password, and finds the apps it runs. You can add more consoles, such as a separate recorder or NAS.
3. **What bots may see and do.** You choose for each app, and only looking is the default. Locking and unlocking doors is a separate choice.
4. **API keys, if you want them.** Network, Protect and Access keep a few things behind a key; see [what each one adds](../../docs/connect-your-bot.md#api-keys). Setup tries a key before it saves it.

It then shows what your bots will get. Nothing is saved, and your home code is not used, until you agree.

Run `docker exec -it unifi-mcp setup` again to change what bots may do, to add or remove an API key, or to start over with your consoles. The container picks up the new settings by itself.

### What bots may do

| Choice | Bots can | In Network, for example |
|---|---|---|
| Only look | Read | List devices, check what is offline |
| Look and make ordinary changes | Also make everyday changes that lock nobody out | Rename a device, run a speed test |
| Everything | Also do what can disrupt or delete, or change who gets in | Change firewall rules, restart equipment |

The middle choice includes a light's settings, so a bot could stop that light from turning on when something moves. Access has no middle choice, because every change there can affect a door or who gets in.

This is the most any bot can do here, whatever your relay allows it. A bot also needs the same level on the relay. If you allowed changes before there were three choices, that means Everything, and it stays that way until you run setup again.

Use a local UniFi account made just for this, and give it the View Only role if your bots will only look.

## Control page

A page in your browser does what setup does: what bots may do in each app, your consoles and your API keys. It is off until you turn it on:

```bash
docker exec -it unifi-mcp page
```

It asks for this device's address on your home network, makes a password, and shows the command that makes the container again with the page's port open. Your settings stay. For a device at `192.168.1.50` that is:

```bash
docker rm -f unifi-mcp
docker run -d --name unifi-mcp --restart unless-stopped -p 192.168.1.50:8443:8443 -v unifi-mcp:/config ghcr.io/sirkirby/unifi-mcp
```

Then open `https://192.168.1.50:8443`. Your browser warns you the first time, because the container signs its own certificate. Before you go on, open the certificate there and compare its SHA-256 fingerprint with the one `page` showed you.

- **Only your home network should reach it.** Keep your device's address in front of the port, and do not forward the port on your router. Docker opens a published port past most firewalls on the device itself.
- **Bots can't open it.** It has its own password, and nothing your relay or a bot has works there.
- **You sign in again** after 30 minutes without use, or 12 hours in all.
- **Lost the password, or locked out?** Run `page` again. It can give you a one-time code, set a new password, change the address or turn the page off.
- **Turning an app off** on the page keeps its login and key, so you can turn it on again. Removing a console deletes them.

What one connected bot may do is set on the relay: run `npx unifi-mcp-worker connect` on your computer.

## Check on it

```bash
docker exec unifi-mcp status
docker logs unifi-mcp
```

## Update it

```bash
docker pull ghcr.io/sirkirby/unifi-mcp
docker rm -f unifi-mcp
docker run -d --name unifi-mcp --restart unless-stopped -v unifi-mcp:/config ghcr.io/sirkirby/unifi-mcp
```

If you use the control page, keep its `-p` part in the last command, or the page can't be reached.

Your settings are in the `unifi-mcp` volume, so they stay, and your bots stay connected. Run `docker exec unifi-mcp status` to check that everything came back.

## What to know about security

- The `/config` volume holds your console's password, any API keys and this home's relay token, readable only by the container's user. Backups of that volume hold them too, so treat one as a key to your home. If you lose one, change the console login, the API keys and the control page's password, and link the home again with a new home code.
- The container talks only to the console you confirmed, with the certificate it showed then. If you replace the console or its certificate, run setup again.
- An API key is not limited by a View Only login. What limits your bots is what you allow in setup.
- Access takes its keys on a port of its own, with another certificate. Setup shows it to you and sends the key only if you agree, then keeps to that certificate.
- The servers share one user inside the container. That limits mistakes; it does not isolate a server that has been broken into from the others.
- Names on your network, such as a guest's device or a visitor, are text a bot reads. Someone could put instructions in one. Let bots only look in apps where that would matter.
- Whoever controls your Cloudflare account or the relay's admin token controls everything this container exposes.

## Build it yourself

From a checkout of this repository:

```bash
docker build -f apps/home/Dockerfile -t unifi-mcp --build-arg PACKAGE_VERSIONS="$(python3 scripts/package_versions.py --home)" .
```
