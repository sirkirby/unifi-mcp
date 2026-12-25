#!/usr/bin/env bash
# Start the home image locked down, and check it waits for setup, listens to
# nothing outside, reports real versions, shows its control page only when that is
# turned on, and stops cleanly. Contacts no console.
set -euo pipefail
image="${1:?usage: smoke-home-image.sh IMAGE}"
name="unifi-mcp-smoke-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true; docker volume rm "$name" >/dev/null 2>&1 || true' EXIT

docker run -d --name "$name" --cap-drop ALL --security-opt no-new-privileges \
  --read-only --tmpfs /tmp -v "$name:/config" "$image" >/dev/null
for _ in $(seq 1 30); do
  status="$(docker exec "$name" unifi-mcp-home status || true)"
  [[ "$status" == Waiting* ]] && break
  sleep 1
done
[[ "$status" == Waiting* ]] || { echo "not waiting for setup: $status"; docker logs "$name"; exit 1; }
docker exec "$name" unifi-mcp-home health
if docker exec "$name" setup </dev/null 2>/dev/null; then echo "setup ran without a terminal"; exit 1; fi
[[ "$(docker exec "$name" status)" == Waiting* ]] || { echo "the status command does not work"; exit 1; }
[[ -z "$(docker port "$name")" ]] || { echo "publishes a port"; exit 1; }
[[ "$(docker exec "$name" id -u)" == 1000 ]] || { echo "does not run as its own user"; exit 1; }
docker exec "$name" python -c '
import importlib.metadata as metadata
names = ["unifi-core", "unifi-mcp-shared", "unifi-mcp-relay"]
names += [f"unifi-{product}-mcp" for product in ("network", "protect", "access", "drive", "innerspace")]
versions = {name: metadata.version(name) for name in names}
print(versions)
assert not any(version.startswith("0.0.0") for version in versions.values()), "a package has no real version"
'

# Settings for a console and a relay that do not exist: every server must still
# come up, because a home restarts its console and its bots' container together.
docker exec -i "$name" python - <<'SETUP'
import json, os
products = {}
for product in ("network", "protect", "access", "drive", "innerspace"):
    login = {"HOST": "192.0.2.1", "USERNAME": "bot", "PASSWORD": "none"}
    login = {f"UNIFI_{product.upper()}_{key}": value for key, value in login.items()}
    products[product] = {"changes": False, "doors": False, "login": login, "consoles": {}}
relay = {"url": "https://relay.invalid", "token": "none", "location_name": "Smoke"}
os.umask(0o077)
with open("/config/home.json.new", "w") as file:
    json.dump({"id": "smoke", "relay": relay, "products": products}, file)
os.replace("/config/home.json.new", "/config/home.json")
SETUP
for _ in $(seq 1 60); do
  status="$(docker exec "$name" unifi-mcp-home status || true)"
  [[ "$status" == Offline* ]] && break
  sleep 1
done
echo "$status"
[[ "$status" == Offline* ]] || { docker logs "$name" 2>&1 | tail -40; exit 1; }
[[ "$(grep -c "running, can only look" <<<"$status")" == 5 ]] || { echo "not every server is running"; exit 1; }
if docker exec "$name" unifi-mcp-home health; then echo "healthy while offline"; exit 1; fi

# The control page is off until someone turns it on, and then answers only at its own address.
listens() { docker exec "$name" python -c 'import socket; socket.create_connection(("127.0.0.1", 8443), 2)' 2>/dev/null; }
if listens; then echo "the control page is on without anyone turning it on"; exit 1; fi
if docker exec "$name" page </dev/null 2>/dev/null; then echo "page ran without a terminal"; exit 1; fi
docker exec "$name" python -c '
import os
from unifi_mcp_home.page import access
os.umask(0o077)
access.turn_on(access.home.CONFIG_DIR, "127.0.0.1:8443", "only for this check")'
for _ in $(seq 1 30); do listens && break; sleep 1; done
docker exec -i "$name" python - <<'PAGE'
import asyncio
import aiohttp
from unifi_mcp_home.page import access

page = access.load()
pin = aiohttp.Fingerprint(bytes.fromhex(page.fingerprint))

async def ask(path, body=None, status=200, **headers):
    headers = {"Origin": page.url, **headers}
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=pin)) as http:
        async with http.request("POST" if body is not None else "GET", page.url + path, json=body, headers=headers) as answer:
            assert answer.status == status, (path, answer.status)
            return await (answer.json() if body is not None else answer.text())

async def main():
    for path in ("/", "/page.js", "/page.css"):
        assert await ask(path)
    await ask("/", status=421, Host="elsewhere.example")
    await ask("/call/settings", {}, status=401)
    token = (await ask("/sign-in", {"password": "only for this check"}))["session"]
    shown = await ask("/call/settings", {}, **{"X-Session": token})
    assert shown["base"] == "smoke" and len(shown["consoles"]) == 1

asyncio.run(main())
PAGE
# The supervisor writes its status every two seconds, so it can be a little behind the page.
shows_page() { [[ "$(docker exec "$name" status)" == *"control page: running, https://127.0.0.1:8443"* ]]; }
for _ in $(seq 1 15); do shows_page && break; sleep 1; done
shows_page || { echo "status does not show the page"; exit 1; }

docker stop "$name" >/dev/null
[[ "$(docker inspect -f '{{.State.ExitCode}}' "$name")" == 0 ]] || { echo "did not stop cleanly"; exit 1; }
echo "home image OK"
