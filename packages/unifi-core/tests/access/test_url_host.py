"""Access builds every console URL with an IPv6 address in brackets."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import yarl
from unifi_core.access.managers.connection_manager import AccessConnectionManager


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        ("2001:db8::12", "https://[2001:db8::12]:443"),
        ("[2001:db8::12]", "https://[2001:db8::12]:443"),
        ("192.0.2.12", "https://192.0.2.12:443"),
        ("console.example", "https://console.example:443"),
    ],
)
def test_the_origin_is_a_valid_url_for_every_host_form(host, origin) -> None:
    cm = AccessConnectionManager(host=host, username="u", password="p")
    assert cm._origin(443) == origin
    assert yarl.URL(f"{origin}/api/auth/login").host in {"2001:db8::12", "192.0.2.12", "console.example"}


@pytest.mark.asyncio
async def test_login_posts_to_a_bracketed_ipv6_origin() -> None:
    cm = AccessConnectionManager(host="2001:db8::12", username="u", password="p")
    response = MagicMock(status=200, headers={"x-csrf-token": "t"})
    context = MagicMock()
    context.__aenter__.return_value = response
    context.__aexit__.return_value = False
    session = MagicMock()
    session.post.return_value = context
    cm._proxy_session = session
    await cm._proxy_login()
    assert session.post.call_args.args[0] == "https://[2001:db8::12]:443/api/auth/login"
