"""Configuration loading from environment variables."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class RelayConfig:
    """MCP relay configuration."""

    relay_url: str
    relay_token: str
    location_name: str
    servers: list[str] = field(default_factory=lambda: ["http://localhost:3000"])
    refresh_interval: int = 300
    reconnect_max_delay: int = 60
    # Bearer token each local server asks for, by server URL. Never sent to the worker.
    server_tokens: dict[str, str] = field(default_factory=dict, repr=False)
    # Where to record the connection's state for whatever supervises this process.
    status_file: str | None = None


def _load_server_tokens(servers: list[str]) -> dict[str, str]:
    """Read ``UNIFI_RELAY_SERVER_TOKENS``, a JSON object of server URL to bearer token.

    An unusable value stops the relay rather than sending a request without its
    token. Errors name only the variable and configured servers: a mistyped map
    can hold a token anywhere, keys included.
    """
    name = "UNIFI_RELAY_SERVER_TOKENS"
    raw = os.environ.get(name, "")
    if not raw.strip():
        return {}
    try:
        given = json.loads(raw)
    except ValueError:
        given = None
    if not isinstance(given, dict):
        raise ValueError(f"{name} must be a JSON object of server URL to token")
    by_url = {url.rstrip("/"): url for url in servers}
    tokens: dict[str, str] = {}
    for url, token in given.items():
        server = by_url.get(url.rstrip("/"))
        if server is None:
            raise ValueError(f"{name} names a server that is not in UNIFI_RELAY_SERVERS ({', '.join(servers)})")
        if not isinstance(token, str) or not token or not all("!" <= char <= "~" for char in token):
            raise ValueError(f"{name} has an unusable token for {server}: use printable ASCII without spaces")
        tokens[server] = token
    return tokens


def load_config() -> RelayConfig:
    """Load config from environment variables. Raises ValueError for missing required vars."""
    relay_url = os.environ.get("UNIFI_RELAY_URL", "")
    relay_token = os.environ.get("UNIFI_RELAY_TOKEN", "")
    location_name = os.environ.get("UNIFI_RELAY_LOCATION_NAME", "")

    missing = []
    if not relay_url:
        missing.append("UNIFI_RELAY_URL")
    if not relay_token:
        missing.append("UNIFI_RELAY_TOKEN")
    if not location_name:
        missing.append("UNIFI_RELAY_LOCATION_NAME")
    if missing:
        raise ValueError(f"Missing required environment variables: {', '.join(missing)}")

    servers_raw = os.environ.get("UNIFI_RELAY_SERVERS", "http://localhost:3000")
    servers = [s.strip() for s in servers_raw.split(",") if s.strip()]

    try:
        refresh_interval = int(os.environ.get("UNIFI_RELAY_REFRESH_INTERVAL", "300"))
    except ValueError:
        raise ValueError(
            f"UNIFI_RELAY_REFRESH_INTERVAL must be an integer (seconds), "
            f"got: {os.environ.get('UNIFI_RELAY_REFRESH_INTERVAL')!r}"
        )
    try:
        reconnect_max_delay = int(os.environ.get("UNIFI_RELAY_RECONNECT_MAX_DELAY", "60"))
    except ValueError:
        raise ValueError(
            f"UNIFI_RELAY_RECONNECT_MAX_DELAY must be an integer (seconds), "
            f"got: {os.environ.get('UNIFI_RELAY_RECONNECT_MAX_DELAY')!r}"
        )

    return RelayConfig(
        relay_url=relay_url,
        relay_token=relay_token,
        location_name=location_name,
        servers=servers,
        refresh_interval=refresh_interval,
        reconnect_max_delay=reconnect_max_delay,
        server_tokens=_load_server_tokens(servers),
        status_file=os.environ.get("UNIFI_RELAY_STATUS_FILE") or None,
    )
