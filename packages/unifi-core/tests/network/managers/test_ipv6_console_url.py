"""Network builds every console URL with an IPv6 address in brackets."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yarl
from aiounifi.errors import RequestError
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.network.managers.dpi_manager import DpiManager
from unifi_core.network.managers.firewall_manager import FirewallManager
from unifi_core.targeting.model import url_host

MODULE = "unifi_core.network.managers.connection_manager"

HOSTS = [
    ("2001:db8::12", "https://[2001:db8::12]:443"),
    ("[2001:db8::12]", "https://[2001:db8::12]:443"),
    ("192.0.2.12", "https://192.0.2.12:443"),
    ("console.example", "https://console.example:443"),
]


@pytest.mark.parametrize(("host", "origin"), HOSTS)
def test_url_base_is_a_valid_url_for_every_host_form(host, origin) -> None:
    manager = ConnectionManager(host, "u", "p")
    assert manager.url_base == origin
    # The API-key transport parses it; an unbracketed IPv6 address does not parse.
    assert yarl.URL(manager.url_base).port == 443


@pytest.mark.parametrize(("host", "origin"), HOSTS)
@pytest.mark.asyncio
async def test_the_sdk_is_given_a_host_that_builds_a_valid_url(host, origin) -> None:
    manager = ConnectionManager(host, "u", "p", max_retries=1, controller_type="proxy")
    controller = MagicMock()
    controller.connectivity = MagicMock(is_unifi_os=False)
    controller.login = AsyncMock(side_effect=RequestError("stop after the first login"))
    with patch(f"{MODULE}.Controller", return_value=controller) as controller_class:
        await manager.initialize()
    await manager.cleanup()

    assert controller_class.call_args.kwargs["config"].url == origin


@pytest.mark.parametrize(("host", "origin"), HOSTS)
@pytest.mark.asyncio
async def test_the_dpi_catalog_calls_a_valid_origin(host, origin) -> None:
    connection = MagicMock()
    connection.host = host
    connection.port = 443
    connection.ssl = False
    auth = MagicMock()
    auth.has_api_key = True
    session = AsyncMock()
    response = AsyncMock(status=200)
    response.json = AsyncMock(return_value={"data": []})
    context = AsyncMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=None)
    session.get = MagicMock(return_value=context)
    auth.get_api_key_session = AsyncMock(return_value=session)

    await DpiManager(connection, auth)._request_integration_api("/v1/dpi/applications")

    auth.get_api_key_session.assert_awaited_once_with(origin)
    assert session.get.call_args.args[0] == f"{origin}/proxy/network/integration/v1/dpi/applications"
    assert isinstance(yarl.URL(session.get.call_args.args[0]).port, int)


@pytest.mark.parametrize(("host", "origin"), HOSTS)
@pytest.mark.asyncio
async def test_the_firewall_integration_api_calls_a_valid_origin(host, origin) -> None:
    connection = MagicMock()
    connection.host = host
    connection.port = 443
    connection.ssl = False
    auth = MagicMock()
    auth.has_api_key = True
    session = MagicMock()
    session.close = AsyncMock()
    response = AsyncMock(status=200)
    response.json = AsyncMock(return_value={"data": []})
    context = AsyncMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=None)
    session.request = MagicMock(return_value=context)
    auth.get_api_key_session = AsyncMock(return_value=session)

    await FirewallManager(connection, auth=auth)._request_integration_api("get", "/v1/sites")

    auth.get_api_key_session.assert_awaited_once_with(origin)
    assert session.request.call_args.args[1] == f"{origin}/proxy/network/integration/v1/sites"


def test_url_host_leaves_a_bracketed_address_alone() -> None:
    assert url_host("[::1]") == "[::1]"
    assert url_host("::1") == "[::1]"
    assert url_host("192.0.2.1") == "192.0.2.1"
