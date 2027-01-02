"""A verify_ssl written in the config file is parsed as strictly as the environment variable."""

import logging

import pytest
from omegaconf import OmegaConf

from unifi_network_mcp import runtime


def _config_with(value):
    unifi = OmegaConf.to_container(runtime.get_config().unifi, resolve=True)
    unifi["verify_ssl"] = value
    return OmegaConf.create({"unifi": unifi})


@pytest.fixture
def build(monkeypatch, caplog):
    for name in (
        "UNIFI_SSL_FINGERPRINT",
        "UNIFI_NETWORK_SSL_FINGERPRINT",
        "UNIFI_NETWORK_VERIFY_SSL",
        "UNIFI_VERIFY_SSL",
    ):
        monkeypatch.delenv(name, raising=False)
    logger = logging.getLogger("test-config-verify-ssl")
    monkeypatch.setattr(runtime, "logger", logger)
    caplog.set_level(logging.DEBUG, logger=logger.name)

    def run(value):
        cfg = _config_with(value)
        monkeypatch.setattr(runtime, "get_config", lambda: cfg)
        return runtime.get_connection_manager.__wrapped__()

    return run


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        ("true", True),
        ("1", True),
        (1, True),
        (False, False),
        ("false", False),
        ("0", False),
        (0, False),
        ("", False),
        (None, False),
    ],
)
def test_config_file_values_keep_their_meaning(build, value, expected):
    assert build(value).verify_ssl is expected


@pytest.mark.parametrize("value", ["ture", "off-ish", "maybe"])
def test_a_typo_stops_startup_instead_of_turning_verification_off(build, caplog, value):
    with pytest.raises(SystemExit) as excinfo:
        build(value)
    assert excinfo.value.code == 2
    assert "unifi.verify_ssl in the config file" in caplog.text
    assert value not in caplog.text
