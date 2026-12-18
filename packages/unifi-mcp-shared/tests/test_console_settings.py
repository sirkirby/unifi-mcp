"""Extra consoles come from one owner-only settings file each, and a bad one stops the server."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
from unifi_mcp_shared.console_settings import (
    ConsoleSettingsError,
    console_directory,
    load_console_files,
    load_console_registry,
)
from unifi_mcp_shared.console_targeting import published_consoles, set_console_registry, set_lone_console

ID_A = "mac:02:00:00:00:00:0a"
ID_B = "mac:02:00:00:00:00:0b"


def _write(directory: Path, name: str, body: str, mode: int = 0o600) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(body)
    os.chmod(path, mode)
    return path


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {"UNIFI_NETWORK_CONSOLES_DIR": str(tmp_path / "network.d"), **extra}


def test_default_directory_is_per_product(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert console_directory("network", {}) == tmp_path / ".config" / "unifi-mcp" / "network.d"


def test_directory_override_must_be_absolute():
    with pytest.raises(ConsoleSettingsError, match="absolute"):
        console_directory("network", {"UNIFI_NETWORK_CONSOLES_DIR": "relative/dir"})


def test_no_console_files_leaves_the_one_console_untouched(tmp_path):
    # Not even the host is parsed: a host the old path accepted keeps working.
    registry, extras = load_console_registry("network", host="https://odd", port=443, site=None, environ=_env(tmp_path))
    assert registry is None and extras == []


def test_console_files_make_a_multi_console_registry(tmp_path):
    _write(
        tmp_path / "network.d", "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\nUNIFI_SITE=cabin\n"
    )
    environ = _env(tmp_path, UNIFI_NETWORK_CONSOLE_NAME="home", UNIFI_NETWORK_CONSOLE_IDENTITY=ID_A)
    registry, extras = load_console_registry("network", host="10.0.0.1", port="443", site="default", environ=environ)
    assert registry.mode == "multi"
    assert sorted(registry.handles()) == ["home", "lake"]
    assert registry.get("lake").default_site == "cabin"
    assert extras[0].get("UNIFI_HOST") == "10.0.0.2"


def test_own_console_needs_a_name_once_others_exist(tmp_path):
    _write(tmp_path / "network.d", "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n")
    with pytest.raises(ConsoleSettingsError, match="UNIFI_NETWORK_CONSOLE_NAME"):
        load_console_registry("network", host="10.0.0.1", port=443, site=None, environ=_env(tmp_path))


def test_own_console_needs_an_identity_once_others_exist(tmp_path):
    _write(tmp_path / "network.d", "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n")
    environ = _env(tmp_path, UNIFI_NETWORK_CONSOLE_NAME="home")
    with pytest.raises(ConsoleSettingsError, match="cannot be used together"):
        load_console_registry("network", host="10.0.0.1", port=443, site=None, environ=environ)


def test_two_files_for_one_console_are_refused(tmp_path):
    _write(tmp_path / "network.d", "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n")
    environ = _env(tmp_path, UNIFI_NETWORK_CONSOLE_NAME="home", UNIFI_NETWORK_CONSOLE_IDENTITY=ID_B)
    with pytest.raises(ConsoleSettingsError, match="cannot be used together"):
        load_console_registry("network", host="10.0.0.1", port=443, site=None, environ=environ)


@pytest.mark.parametrize("name", ["Lake.env", "all.env", "-lake.env", "lake_house.env"])
def test_file_must_be_named_after_a_handle(tmp_path, name):
    _write(tmp_path, name, f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n")
    with pytest.raises(ConsoleSettingsError, match="console handle"):
        load_console_files(tmp_path)


def test_server_wide_settings_cannot_be_set_per_console(tmp_path):
    _write(
        tmp_path, "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\nUNIFI_POLICY_NETWORK_DELETE=true\n"
    )
    with pytest.raises(ConsoleSettingsError, match="UNIFI_POLICY_NETWORK_DELETE"):
        load_console_files(tmp_path)


@pytest.mark.parametrize(
    ("body", "match"),
    [
        (f"UNIFI_CONSOLE_IDENTITY={ID_B}\n", "no UNIFI_HOST"),
        ("UNIFI_HOST=10.0.0.2\n", "no UNIFI_CONSOLE_IDENTITY"),
        (f"UNIFI_HOST=10.0.0.2\nUNIFI_PORT=http\nUNIFI_CONSOLE_IDENTITY={ID_B}\n", "invalid"),
        ("UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY=serial:abc\n", "invalid"),
    ],
)
def test_incomplete_files_are_refused(tmp_path, body, match):
    _write(tmp_path, "lake.env", body)
    with pytest.raises(ConsoleSettingsError, match=match):
        load_console_files(tmp_path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_a_file_others_can_write_is_refused(tmp_path):
    _write(tmp_path, "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n", mode=0o622)
    with pytest.raises(ConsoleSettingsError, match="chmod 600"):
        load_console_files(tmp_path)


def test_errors_never_quote_a_secret(tmp_path):
    _write(
        tmp_path,
        "lake.env",
        f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\nUNIFI_PASSWORD=hunter2\nUNIFI_PASSWORD_FILE=/x\n",
    )
    (console,) = load_console_files(tmp_path)
    with pytest.raises(ConsoleSettingsError) as caught:
        console.secret("UNIFI_PASSWORD", logging.getLogger("test"))
    assert "hunter2" not in str(caught.value)


def test_secrets_are_read_only_through_secret(tmp_path):
    secret_file = _write(tmp_path / "secrets", "lake-key", "key-value\n")
    _write(
        tmp_path / "d",
        "lake.env",
        f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\nUNIFI_API_KEY_FILE={secret_file}\nUNIFI_USERNAME=admin\n",
    )
    (console,) = load_console_files(tmp_path / "d")
    assert console.get("UNIFI_USERNAME") == "admin"
    with pytest.raises(KeyError):
        console.get("UNIFI_API_KEY_FILE")
    assert console.secret("UNIFI_API_KEY", logging.getLogger("test")) == "key-value"
    assert console.secret("UNIFI_PASSWORD", logging.getLogger("test")) is None


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX modes; root reads anything")
def test_an_unreadable_directory_refuses_instead_of_dropping_consoles(tmp_path):
    directory = tmp_path / "network.d"
    _write(directory, "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n")
    directory.chmod(0)
    try:
        with pytest.raises(ConsoleSettingsError, match="cannot be read"):
            load_console_files(directory)
    finally:
        directory.chmod(0o700)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX modes; root reads anything")
def test_a_parent_that_cannot_be_searched_refuses_instead_of_dropping_consoles(tmp_path):
    directory = tmp_path / "parent" / "network.d"
    _write(directory, "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n")
    directory.parent.chmod(0)
    try:
        with pytest.raises(ConsoleSettingsError, match="cannot be checked"):
            load_console_files(directory)
    finally:
        directory.parent.chmod(0o700)


def test_a_missing_directory_means_no_consoles(tmp_path):
    assert load_console_files(tmp_path / "absent" / "network.d") == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_a_directory_others_can_write_is_refused(tmp_path):
    directory = tmp_path / "network.d"
    _write(directory, "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n")
    directory.chmod(0o777)
    with pytest.raises(ConsoleSettingsError, match="chmod 700"):
        load_console_files(directory)


@pytest.mark.parametrize(
    ("line", "match"),
    [
        ('UNIFI_PASSWORD="abc', "unclosed quote"),
        ("PASSWORD=x", "not a UNIFI_ setting"),
        ("export UNIFI_POLICY_NETWORK_DELETE=true", "not KEY=VALUE"),
    ],
)
def test_a_line_that_would_be_skipped_is_refused(tmp_path, line, match):
    _write(tmp_path, "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n{line}\n")
    with pytest.raises(ConsoleSettingsError, match=match) as caught:
        load_console_files(tmp_path)
    assert "abc" not in str(caught.value) and "lake" in str(caught.value)


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_a_file_others_can_read_loads_with_a_warning(tmp_path, caplog):
    _write(tmp_path, "lake.env", f"UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\nUNIFI_PASSWORD=x\n", 0o644)
    with caplog.at_level(logging.WARNING):
        assert load_console_files(tmp_path, logger=logging.getLogger("t"))
    assert "chmod 600" in caplog.text and "lake" in caplog.text


def test_a_console_that_names_no_site_gets_the_product_default(tmp_path):
    _write(tmp_path / "network.d", "lake.env", f"UNIFI_HOST=192.0.2.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n")
    _write(
        tmp_path / "network.d",
        "cabin.env",
        "UNIFI_HOST=192.0.2.3\nUNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0c\nUNIFI_SITE=woods\n",
    )
    environ = _env(tmp_path, UNIFI_NETWORK_CONSOLE_NAME="home", UNIFI_NETWORK_CONSOLE_IDENTITY=ID_A)
    registry, _ = load_console_registry(
        "network", host="192.0.2.1", port=443, site=None, environ=environ, default_site="default"
    )
    assert registry.get("lake").default_site == "default"
    assert registry.get("cabin").default_site == "woods"
    assert registry.get("home").default_site == "default"


def test_without_a_product_default_a_console_has_no_site(tmp_path):
    _write(tmp_path / "network.d", "lake.env", f"UNIFI_HOST=192.0.2.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n")
    environ = _env(tmp_path, UNIFI_NETWORK_CONSOLE_NAME="home", UNIFI_NETWORK_CONSOLE_IDENTITY=ID_A)
    registry, _ = load_console_registry("network", host="192.0.2.1", port=443, site=None, environ=environ)
    assert registry.get("lake").default_site is None


def test_a_product_key_is_accepted_only_by_a_server_that_applies_it(tmp_path):
    _write(
        tmp_path / "network.d",
        "lake.env",
        f"UNIFI_HOST=192.0.2.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\nUNIFI_CONTROLLER_TYPE=proxy\n",
    )
    with pytest.raises(ConsoleSettingsError, match="UNIFI_CONTROLLER_TYPE"):
        load_console_files(tmp_path / "network.d")
    (lake,) = load_console_files(tmp_path / "network.d", extra_keys=frozenset({"UNIFI_CONTROLLER_TYPE"}))
    assert lake.get("UNIFI_CONTROLLER_TYPE") == "proxy"


class TestLoneConsolePublication:
    """A single-console server publishes its console for gateways once setup has named it and recorded its identity."""

    @pytest.fixture(autouse=True)
    def _clear(self):
        set_lone_console(None)
        yield
        set_lone_console(None)

    def test_a_named_console_with_an_identity_is_published(self, tmp_path):
        environ = _env(
            tmp_path, UNIFI_NETWORK_CONSOLE_NAME="home", UNIFI_NETWORK_CONSOLE_IDENTITY="mac:02-00-00-00-00-0A"
        )
        registry, _ = load_console_registry("network", host="https://odd", port=443, site=None, environ=environ)
        assert registry is None
        assert published_consoles() == [{"console": "home", "identity": ID_A, "default_site": None}]

    def test_the_site_is_the_one_the_server_runs_on(self, tmp_path):
        environ = _env(tmp_path, UNIFI_NETWORK_CONSOLE_NAME="home", UNIFI_NETWORK_CONSOLE_IDENTITY=ID_A)
        load_console_registry("network", host="192.0.2.1", port=443, site=None, environ=environ, default_site="default")
        assert published_consoles()[0]["default_site"] == "default"

    @pytest.mark.parametrize(
        "extra",
        [
            {},
            {"UNIFI_NETWORK_CONSOLE_NAME": "home"},
            {"UNIFI_NETWORK_CONSOLE_IDENTITY": ID_A},
        ],
    )
    def test_without_both_nothing_is_published(self, tmp_path, extra):
        set_lone_console("stale", ID_B)
        load_console_registry("network", host="192.0.2.1", port=443, site=None, environ=_env(tmp_path, **extra))
        assert published_consoles() is None

    @pytest.mark.parametrize(
        ("name", "identity"), [("Home Lab", ID_A), ("all", ID_A), ("home", "mac:00:00:00:00:00:00"), ("home", "x")]
    )
    def test_an_invalid_name_or_identity_is_not_published_and_does_not_stop_the_server(
        self, tmp_path, caplog, name, identity
    ):
        environ = _env(tmp_path, UNIFI_NETWORK_CONSOLE_NAME=name, UNIFI_NETWORK_CONSOLE_IDENTITY=identity)
        with caplog.at_level(logging.WARNING):
            registry, _ = load_console_registry(
                "network", host="192.0.2.1", port=443, site=None, environ=environ, logger=logging.getLogger("t")
            )
        assert registry is None and published_consoles() is None
        assert "not published" in caplog.text
        assert identity not in caplog.text

    def test_console_files_publish_the_registry_instead(self, tmp_path):
        _write(tmp_path / "network.d", "lake.env", f"UNIFI_HOST=192.0.2.2\nUNIFI_CONSOLE_IDENTITY={ID_B}\n")
        set_lone_console("stale", ID_B)
        environ = _env(tmp_path, UNIFI_NETWORK_CONSOLE_NAME="home", UNIFI_NETWORK_CONSOLE_IDENTITY=ID_A)
        registry, _ = load_console_registry("network", host="192.0.2.1", port=443, site=None, environ=environ)
        set_console_registry(registry)
        try:
            assert [entry["console"] for entry in published_consoles()] == ["home", "lake"]
        finally:
            set_console_registry(None)
