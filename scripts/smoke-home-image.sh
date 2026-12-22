#!/usr/bin/env bash
# Start the home image locked down, and check it waits for setup, listens to
# nothing outside, reports real versions and stops cleanly. Contacts no console.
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
docker stop "$name" >/dev/null
[[ "$(docker inspect -f '{{.State.ExitCode}}' "$name")" == 0 ]] || { echo "did not stop cleanly"; exit 1; }
echo "home image OK"
