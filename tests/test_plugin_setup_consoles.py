"""Setup names the server's own console, adds others as owner-only files, and records every identity itself.

The files setup writes are read back with the server's own loader, so the two
can never disagree about a console file.
"""

from __future__ import annotations

import importlib.util
import io
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from unifi_mcp_shared.console_settings import load_console_registry

PLUGINS = Path(__file__).resolve().parents[1] / "plugins"
OWN = {
    "UNIFI_NETWORK_HOST": "192.0.2.11",
    "UNIFI_NETWORK_CONSOLE_NAME": "home",
    "UNIFI_NETWORK_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0a",
}


def load(product: str = "network"):
    path = PLUGINS / f"unifi-{product}" / "scripts" / "setup_config.py"
    spec = importlib.util.spec_from_file_location(f"setup_consoles_{product}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def setup(tmp_path, monkeypatch):
    module = load()
    monkeypatch.setenv("UNIFI_NETWORK_CONSOLES_DIR", str(tmp_path / "network.d"))
    reads = []

    def identity(root, name, host, port, verify_ssl, fingerprint):
        reads.append((host, str(port), verify_ssl, fingerprint))
        return {"192.0.2.11": "mac:02:00:00:00:00:0a", "192.0.2.12": "mac:02:00:00:00:00:0b"}.get(
            host, "controller:2f0c5a1e-0000-4000-8000-000000000001"
        )

    monkeypatch.setattr(module, "read_console_identity", identity)
    module.reads = reads
    return module


def _args(**kwargs):
    base = {"console_list": False, "console_add": None, "console_remove": None, "dry_run": False}
    return SimpleNamespace(**{**base, **kwargs})


def _add(module, monkeypatch, handle, settings, own=OWN):
    import json

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(settings).encode())))
    module.console_main(_args(console_add=handle), PLUGINS / "unifi-network", "unifi-network", "NETWORK", own)


class TestOwnConsole:
    def test_naming_the_console_records_its_identity(self, setup):
        before = {"UNIFI_NETWORK_HOST": "192.0.2.11"}
        patch = setup.with_console_identity(
            before, {"UNIFI_NETWORK_CONSOLE_NAME": "home"}, "NETWORK", None, "unifi-network", dry_run=False
        )
        assert patch["UNIFI_NETWORK_CONSOLE_IDENTITY"] == "mac:02:00:00:00:00:0a"

    def test_an_identity_cannot_be_set_by_hand(self, setup):
        with pytest.raises(setup.SetupError, match="records"):
            setup.with_console_identity(
                OWN, {"UNIFI_NETWORK_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0c"}, "NETWORK", None, "x", dry_run=False
            )

    def test_changing_the_address_records_the_identity_again(self, setup):
        patch = setup.with_console_identity(
            OWN, {"UNIFI_NETWORK_HOST": "192.0.2.99"}, "NETWORK", None, "x", dry_run=False
        )
        assert patch["UNIFI_NETWORK_CONSOLE_IDENTITY"].startswith("controller:")
        assert setup.reads == [("192.0.2.99", "443", "", "")]

    def test_unrelated_changes_read_nothing(self, setup):
        patch = {"UNIFI_POLICY_NETWORK_DELETE": "true"}
        assert setup.with_console_identity(OWN, patch, "NETWORK", None, "x", dry_run=False) == patch
        assert setup.reads == []

    def test_clearing_the_name_clears_the_identity(self, setup):
        patch = setup.with_console_identity(
            OWN, {"UNIFI_NETWORK_CONSOLE_NAME": None}, "NETWORK", None, "x", dry_run=False
        )
        assert patch == {"UNIFI_NETWORK_CONSOLE_NAME": None, "UNIFI_NETWORK_CONSOLE_IDENTITY": None}

    def test_one_console_products_have_no_console_name(self):
        module = load("protect")
        with pytest.raises(module.SetupError, match="one console"):
            module.with_console_identity(
                {}, {"UNIFI_PROTECT_CONSOLE_NAME": "home"}, "PROTECT", None, "x", dry_run=False
            )


class TestOtherConsoles:
    def test_added_console_is_read_back_by_the_server(self, setup, monkeypatch, tmp_path):
        _add(
            setup,
            monkeypatch,
            "lake",
            {"UNIFI_HOST": "192.0.2.12", "UNIFI_USERNAME": "admin", "UNIFI_PASSWORD": "hunter2", "UNIFI_SITE": "cabin"},
        )
        path = tmp_path / "network.d" / "lake.env"
        if os.name != "nt":
            assert path.stat().st_mode & 0o777 == 0o600
        environ = {**OWN, "UNIFI_NETWORK_CONSOLES_DIR": str(tmp_path / "network.d")}
        registry, extras = load_console_registry("network", host="192.0.2.11", port=443, site=None, environ=environ)
        assert sorted(registry.handles()) == ["home", "lake"]
        assert registry.get("lake").identity.token == "mac:02:00:00:00:00:0b"
        assert extras[0].secret("UNIFI_PASSWORD", logging.getLogger("t")) == "hunter2"

    def test_a_console_can_set_its_own_controller_type(self, setup, monkeypatch, tmp_path):
        _add(
            setup,
            monkeypatch,
            "lake",
            {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "x", "UNIFI_CONTROLLER_TYPE": " PROXY"},
        )
        assert 'UNIFI_CONTROLLER_TYPE="proxy"' in (tmp_path / "network.d" / "lake.env").read_text()
        environ = {**OWN, "UNIFI_NETWORK_CONSOLES_DIR": str(tmp_path / "network.d")}
        _, extras = load_console_registry(
            "network", host="192.0.2.11", port=443, site=None, environ=environ, extra_keys={"UNIFI_CONTROLLER_TYPE"}
        )
        assert extras[0].values["UNIFI_CONTROLLER_TYPE"] == "proxy"

    def test_an_unknown_controller_type_is_refused(self, setup, monkeypatch, tmp_path):
        with pytest.raises(setup.SetupError, match="auto, proxy or direct"):
            _add(
                setup,
                monkeypatch,
                "lake",
                {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "x", "UNIFI_CONTROLLER_TYPE": "udm"},
            )
        assert not (tmp_path / "network.d" / "lake.env").exists()

    def test_own_console_must_be_named_first(self, setup, monkeypatch):
        with pytest.raises(setup.SetupError, match="own console first"):
            _add(setup, monkeypatch, "lake", {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "x"}, own={})

    def test_the_same_console_twice_is_refused(self, setup, monkeypatch):
        with pytest.raises(setup.SetupError, match="already configured, as home"):
            _add(setup, monkeypatch, "lake", {"UNIFI_HOST": "192.0.2.11", "UNIFI_PASSWORD": "x"})

    def test_server_wide_settings_are_refused(self, setup, monkeypatch):
        with pytest.raises(setup.SetupError, match="UNIFI_POLICY_NETWORK_DELETE"):
            _add(
                setup,
                monkeypatch,
                "lake",
                {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "x", "UNIFI_POLICY_NETWORK_DELETE": "true"},
            )

    @pytest.mark.parametrize("handle", ["Lake", "all", "lake_house", "-lake"])
    def test_names_follow_the_handle_rule(self, setup, monkeypatch, handle):
        with pytest.raises(setup.SetupError, match="console name"):
            _add(setup, monkeypatch, handle, {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "x"})

    def test_a_console_needs_a_credential(self, setup, monkeypatch):
        with pytest.raises(setup.SetupError, match="password or an API key"):
            _add(setup, monkeypatch, "lake", {"UNIFI_HOST": "192.0.2.12"})

    def test_updating_credentials_keeps_the_recorded_identity(self, setup, monkeypatch):
        _add(setup, monkeypatch, "lake", {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "x"})
        setup.reads.clear()
        _add(setup, monkeypatch, "lake", {"UNIFI_API_KEY": "k", "UNIFI_PASSWORD": None})
        assert setup.reads == []

    def test_errors_and_output_never_quote_a_secret(self, setup, monkeypatch, capsys):
        _add(setup, monkeypatch, "lake", {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "hunter2"})
        setup.console_main(_args(console_list=True), None, "unifi-network", "NETWORK", OWN)
        out = capsys.readouterr().out
        assert "hunter2" not in out and "Console lake: 192.0.2.12 (mac)" in out

    def test_remove(self, setup, monkeypatch, tmp_path):
        _add(setup, monkeypatch, "lake", {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "x"})
        setup.console_main(_args(console_remove="lake"), None, "unifi-network", "NETWORK", OWN)
        assert not (tmp_path / "network.d" / "lake.env").exists()
        with pytest.raises(setup.SetupError, match="No console named lake"):
            setup.console_main(_args(console_remove="lake"), None, "unifi-network", "NETWORK", OWN)

    def test_own_console_cannot_take_an_existing_name(self, setup, monkeypatch):
        _add(setup, monkeypatch, "lake", {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "x"})
        with pytest.raises(setup.SetupError, match="already named lake"):
            setup.with_console_identity(
                OWN, {"UNIFI_NETWORK_CONSOLE_NAME": "lake"}, "NETWORK", None, "x", dry_run=False
            )


class TestIdentityCommand:
    def test_runs_the_pinned_server_package_without_credentials(self, monkeypatch):
        module = load()
        seen = {}

        def run(command, **kwargs):
            seen["command"], seen["env"] = command, kwargs["env"]
            return SimpleNamespace(returncode=0, stdout=b"mac:02:00:00:00:00:0b\n", stderr=b"")

        monkeypatch.setattr(module.subprocess, "run", run)
        monkeypatch.setenv("UNIFI_NETWORK_PASSWORD", "hunter2")
        root = PLUGINS / "unifi-network"
        token = module.read_console_identity(root, "unifi-network", "192.0.2.12", "8443", "true", "AB:CD")
        assert token == "mac:02:00:00:00:00:0b"
        command = seen["command"]
        assert command[command.index("--from") + 1] == module.package_pin(root, "unifi-network", bundled=True)
        assert command[command.index("python") : command.index("python") + 4] == [
            "python",
            "-I",
            "-m",
            "unifi_core.targeting.read_identity",
        ]
        assert command[command.index("--host") :] == [
            "--host",
            "192.0.2.12",
            "--port",
            "8443",
            "--verify-ssl",
            "--ssl-fingerprint",
            "AB:CD",
        ]
        assert not any(key.startswith("UNIFI_") for key in seen["env"])

    def test_a_failed_read_is_refused_with_the_reason(self, monkeypatch):
        module = load()
        monkeypatch.setattr(
            module.subprocess,
            "run",
            lambda command, **kwargs: SimpleNamespace(
                returncode=1, stdout=b"", stderr=b"The console did not answer in time to read its identity.\n"
            ),
        )
        with pytest.raises(module.SetupError, match="did not answer in time"):
            module.read_console_identity(PLUGINS / "unifi-network", "unifi-network", "192.0.2.12", "443", "", "")
