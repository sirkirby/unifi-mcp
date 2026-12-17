"""The Access SDK's log lines never carry a console's address."""

import logging
from unittest.mock import MagicMock

import pytest
from unifi_access_api.client import UnifiAccessApiClient

from unifi_access_mcp.sdk_logging import SDK_LOGGERS, ConsoleAddressFilter, install_console_address_filter


@pytest.fixture
def restore_sdk_filters():
    saved = {name: list(logging.getLogger(name).filters) for name in SDK_LOGGERS}
    yield
    for name, filters in saved.items():
        logging.getLogger(name).filters[:] = filters


def test_the_certificate_warning_names_no_address_with_one_console(caplog, restore_sdk_filters):
    install_console_address_filter({"Console.Example": None})
    with caplog.at_level(logging.WARNING, logger="unifi_access_api.client"):
        UnifiAccessApiClient(host="https://console.example:12445", api_token="token", session=MagicMock())
    assert "SSL certificate verification disabled for https://<console>:12445" in caplog.text
    assert "console.example" not in caplog.text.lower()


def test_each_console_is_named_by_its_handle(caplog, restore_sdk_filters):
    install_console_address_filter({"192.0.2.11": "home", "192.0.2.12": "lake"})
    with caplog.at_level(logging.WARNING, logger="unifi_access_api.client"):
        UnifiAccessApiClient(host="https://192.0.2.12:12445", api_token="token", session=MagicMock())
    assert "<console 'lake'>" in caplog.text
    assert "192.0.2." not in caplog.text


def test_connection_errors_and_tracebacks_are_scrubbed(caplog, restore_sdk_filters):
    install_console_address_filter({"192.0.2.11": None})
    sdk = logging.getLogger("unifi_access_api.websocket")
    with caplog.at_level(logging.ERROR, logger="unifi_access_api.websocket"):
        sdk.error("Websocket connection error: %s", OSError("Cannot connect to host 192.0.2.11:12445"))
        try:
            raise OSError("wss://192.0.2.11:12445/api refused")
        except OSError:
            sdk.exception("Error handling websocket message")
    assert "Cannot connect to host <console>:12445" in caplog.text
    assert "192.0.2.11" not in caplog.text
    assert all("192.0.2.11" not in (record.exc_text or "") for record in caplog.records)


def test_installing_again_replaces_the_filter(restore_sdk_filters):
    install_console_address_filter({"192.0.2.11": None})
    install_console_address_filter({"192.0.2.12": None})
    for name in SDK_LOGGERS:
        assert sum(isinstance(f, ConsoleAddressFilter) for f in logging.getLogger(name).filters) == 1
