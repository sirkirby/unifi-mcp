# UniFi MCP for home

One container that runs the UniFi MCP servers you choose and the relay that connects them to your bots. It opens no ports: it calls out to your own Cloudflare relay, and your bots talk to that.

[Connect Your Bot](../../docs/connect-your-bot.md) walks through the whole setup. On the device that stays on at home, it comes down to:

```bash
docker run -d --name unifi-mcp --restart unless-stopped -v unifi-mcp:/config ghcr.io/sirkirby/unifi-mcp
docker exec -it unifi-mcp setup
```

## Setup

Setup asks for:

1. **Your home code.** It links this device to your relay. Your relay makes the code; see [Home Codes](../worker/README.md#home-codes).
2. **Your console's address and a login.** Setup shows you which console answered before it asks for a password, and finds the apps it runs. You can add more consoles, such as a separate recorder or NAS.
3. **What bots may see and do.** Bots can only look unless you allow changes, one app at a time. Locking and unlocking doors is a separate choice.

Run `docker exec -it unifi-mcp setup` again to change what bots may do, or to start over with your consoles. The container picks up the new settings by itself.

Use a local UniFi account made just for this, and give it the View Only role if your bots will only look.

## Check on it

```bash
docker exec unifi-mcp status
docker logs unifi-mcp
```

## What to know about security

- The `/config` volume holds your console's password and this home's relay token, readable only by the container's user. Backups of that volume hold them too.
- The container talks only to the console you confirmed, with the certificate it showed then. If you replace the console or its certificate, run setup again.
- The servers share one user inside the container. That limits mistakes; it does not isolate a server that has been broken into from the others.
- Names on your network, such as a guest's device or a visitor, are text a bot reads. Someone could put instructions in one. Leave changes off for apps where that would matter.
- Whoever controls your Cloudflare account or the relay's admin token controls everything this container exposes.

## Build it yourself

From a checkout of this repository:

```bash
docker build -f apps/home/Dockerfile -t unifi-mcp --build-arg PACKAGE_VERSIONS="$(python3 scripts/package_versions.py --home)" .
```
