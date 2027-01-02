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
from unifi_mcp_shared.console_settings import CONSOLE_FILE_KEYS, load_console_registry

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

    def test_setting_the_same_name_again_reads_the_identity_again(self, setup):
        # How a replaced console at the same address is re-pinned.
        patch = setup.with_console_identity(
            OWN, {"UNIFI_NETWORK_CONSOLE_NAME": "home"}, "NETWORK", None, "x", dry_run=False
        )
        assert setup.reads == [("192.0.2.11", "443", "", "")]
        assert patch["UNIFI_NETWORK_CONSOLE_IDENTITY"]

    def test_unrelated_changes_read_nothing(self, setup):
        patch = {"UNIFI_POLICY_NETWORK_DELETE": "true"}
        assert setup.with_console_identity(OWN, patch, "NETWORK", None, "x", dry_run=False) == patch
        assert setup.reads == []

    def test_clearing_the_name_clears_the_identity(self, setup):
        patch = setup.with_console_identity(
            OWN, {"UNIFI_NETWORK_CONSOLE_NAME": None}, "NETWORK", None, "x", dry_run=False
        )
        assert patch == {"UNIFI_NETWORK_CONSOLE_NAME": None, "UNIFI_NETWORK_CONSOLE_IDENTITY": None}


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


# Every product whose server reaches more than one console, and what each server
# takes in a console file besides the shared connection settings. Drive and
# InnerSpace log in with a password only and have no sites.
CONSOLE_PRODUCTS = ("NETWORK", "PROTECT", "ACCESS", "DRIVE", "INNERSPACE")
_API_KEYS = {"UNIFI_API_KEY" + suffix for suffix in ("", "_FILE", "_COMMAND", "_REF")}
_BASE_KEYS = CONSOLE_FILE_KEYS - {"UNIFI_CONSOLE_IDENTITY"}
SERVER_KEYS = {
    "NETWORK": _BASE_KEYS | {"UNIFI_CONTROLLER_TYPE"},
    "PROTECT": _BASE_KEYS,
    "ACCESS": _BASE_KEYS | {"UNIFI_API_SSL_FINGERPRINT"},
    "DRIVE": _BASE_KEYS - {"UNIFI_SITE"} - _API_KEYS,
    "INNERSPACE": _BASE_KEYS - {"UNIFI_SITE"} - _API_KEYS,
}
EXTRA_KEYS = {
    "NETWORK": frozenset({"UNIFI_CONTROLLER_TYPE"}),
    "ACCESS": frozenset({"UNIFI_API_SSL_FINGERPRINT"}),
}
PIN = "AB:" * 31 + "AB"
# Beyond the connection settings and a password: what each server also takes.
EXTRA_SETTINGS = {
    "NETWORK": {"UNIFI_API_KEY": "k", "UNIFI_SITE": "cabin", "UNIFI_CONTROLLER_TYPE": "direct"},
    "PROTECT": {"UNIFI_API_KEY": "k", "UNIFI_SITE": "cabin"},
    "ACCESS": {"UNIFI_API_KEY": "k", "UNIFI_SITE": "cabin", "UNIFI_API_SSL_FINGERPRINT": PIN},
    "DRIVE": {},
    "INNERSPACE": {},
}


def _own(product):
    return {
        f"UNIFI_{product}_HOST": "192.0.2.11",
        f"UNIFI_{product}_CONSOLE_NAME": "home",
        f"UNIFI_{product}_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0a",
    }


def _console_setup(product, directory, monkeypatch):
    """The plugin's setup module with a private console directory and a stub identity reader."""
    module = load(product.lower())
    monkeypatch.setenv(f"UNIFI_{product}_CONSOLES_DIR", str(directory))
    reads = []

    def identity(root, plugin, host, port, verify_ssl, fingerprint):
        reads.append(host)
        return {"192.0.2.11": "mac:02:00:00:00:00:0a"}.get(host, "mac:02:00:00:00:00:0b")

    monkeypatch.setattr(module, "read_console_identity", identity)
    module.reads = reads
    return module


@pytest.fixture(params=CONSOLE_PRODUCTS)
def product(request, tmp_path, monkeypatch):
    name = request.param
    return name, _console_setup(name, tmp_path / f"{name.lower()}.d", monkeypatch)


def _add_to(product, module, monkeypatch, handle, settings, own=()):
    import json

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(settings).encode())))
    plugin = "unifi-" + product.lower()
    module.console_main(_args(console_add=handle), PLUGINS / plugin, plugin, product, {**_own(product), **dict(own)})


class TestEveryConsoleProduct:
    def test_naming_the_own_console_records_its_identity(self, product):
        name, module = product
        before = {f"UNIFI_{name}_HOST": "192.0.2.11"}
        patch = module.with_console_identity(
            before, {f"UNIFI_{name}_CONSOLE_NAME": "home"}, name, None, "x", dry_run=False
        )
        assert patch[f"UNIFI_{name}_CONSOLE_IDENTITY"] == "mac:02:00:00:00:00:0a"
        assert module.reads == ["192.0.2.11"]
        # The product's own setting checks take the name and the recorded identity.
        merged = module.merge_env(before, patch, name, inherited={})
        assert merged[f"UNIFI_{name}_CONSOLE_NAME"] == "home"

    def test_claude_code_options_carry_the_name_and_identity(self, product):
        name, module = product
        mapping, _schema = module.claude_options(PLUGINS / f"unifi-{name.lower()}")
        assert mapping[f"UNIFI_{name}_CONSOLE_NAME"] == "console_name"
        assert mapping[f"UNIFI_{name}_CONSOLE_IDENTITY"] == "console_identity"

    def test_console_file_keys_match_the_server(self, product):
        name, module = product
        assert module.console_file_keys(name) == SERVER_KEYS[name]

    def test_every_key_the_server_takes_is_read_back_by_it(self, product, monkeypatch, tmp_path):
        name, module = product
        settings = {
            "UNIFI_HOST": "192.0.2.12",
            "UNIFI_PORT": "8443",
            "UNIFI_USERNAME": "admin",
            "UNIFI_PASSWORD": "hunter2",
            "UNIFI_VERIFY_SSL": "false",
            "UNIFI_SSL_FINGERPRINT": PIN,
            **EXTRA_SETTINGS[name],
        }
        _add_to(name, module, monkeypatch, "lake", settings)
        directory = tmp_path / f"{name.lower()}.d"
        environ = {**_own(name), f"UNIFI_{name}_CONSOLES_DIR": str(directory)}
        registry, extras = load_console_registry(
            name.lower(),
            host="192.0.2.11",
            port=443,
            site=None,
            environ=environ,
            extra_keys=EXTRA_KEYS.get(name, frozenset()),
        )
        assert sorted(registry.handles()) == ["home", "lake"]
        assert set(extras[0].values) == set(settings) | {"UNIFI_CONSOLE_IDENTITY"}
        assert extras[0].secret("UNIFI_PASSWORD", logging.getLogger("t")) == "hunter2"

    def test_a_console_needs_the_credential_its_server_takes(self, product, monkeypatch):
        name, module = product
        reason = "password or an API key" if "UNIFI_API_KEY" in SERVER_KEYS[name] else "password .*no API key"
        with pytest.raises(module.SetupError, match=reason):
            _add_to(name, module, monkeypatch, "lake", {"UNIFI_HOST": "192.0.2.12", "UNIFI_USERNAME": "admin"})

    def test_a_consoles_password_can_be_in_the_vault_the_server_signs_in_to(self, product, monkeypatch, tmp_path):
        name, module = product
        settings = {"UNIFI_HOST": "192.0.2.12", "UNIFI_USERNAME": "admin", "UNIFI_PASSWORD_REF": "op://v/lake/password"}
        with pytest.raises(module.SetupError, match="needs a 1Password service account"):
            _add_to(name, module, monkeypatch, "lake", settings)
        _add_to(name, module, monkeypatch, "lake", settings, {"UNIFI_ONEPASSWORD_TOKEN": "ops_t"})
        saved = (tmp_path / f"{name.lower()}.d" / "lake.env").read_text(encoding="utf-8")
        assert 'UNIFI_PASSWORD_REF="op://v/lake/password"' in saved and "ops_t" not in saved

    def test_the_token_stays_while_another_console_needs_it(self, product, monkeypatch):
        name, module = product
        token = {"UNIFI_ONEPASSWORD_TOKEN": "ops_t"}
        own = {**_own(name), f"UNIFI_{name}_PASSWORD": "typed", **token}
        reference = {"UNIFI_PASSWORD_REF": "op://v/lake/password"}
        _add_to(name, module, monkeypatch, "lake", {"UNIFI_HOST": "192.0.2.12", **reference}, token)
        with pytest.raises(module.SetupError, match="login of lake is read from 1Password"):
            module.merge_env(own, {"UNIFI_ONEPASSWORD_TOKEN": None}, name, inherited={})
        # Another way to give the token is fine, and so is removing it once the console has a password.
        command = {"UNIFI_ONEPASSWORD_TOKEN_COMMAND": sys.executable}
        assert module.merge_env(own, command, name, inherited={}).items() >= command.items()
        _add_to(name, module, monkeypatch, "lake", {"UNIFI_PASSWORD": "typed"}, token)
        assert not token.keys() & module.merge_env(own, {"UNIFI_ONEPASSWORD_TOKEN": None}, name, inherited={}).keys()

    def test_a_malformed_certificate_pin_is_refused_without_quoting_it(self, product, monkeypatch):
        name, module = product
        settings = {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "x", "UNIFI_SSL_FINGERPRINT": "FAKE-SENTINEL"}
        with pytest.raises(module.SetupError, match="UNIFI_SSL_FINGERPRINT must be") as refused:
            _add_to(name, module, monkeypatch, "lake", settings)
        assert "FAKE-SENTINEL" not in str(refused.value)
        assert module.reads == []


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("PROTECT", "UNIFI_CONTROLLER_TYPE"),
        ("ACCESS", "UNIFI_CONTROLLER_TYPE"),
        ("NETWORK", "UNIFI_API_SSL_FINGERPRINT"),
        ("PROTECT", "UNIFI_API_SSL_FINGERPRINT"),
        ("DRIVE", "UNIFI_SITE"),
        ("DRIVE", "UNIFI_API_KEY"),
        ("DRIVE", "UNIFI_API_KEY_FILE"),
        ("DRIVE", "UNIFI_CONTROLLER_TYPE"),
        ("INNERSPACE", "UNIFI_SITE"),
        ("INNERSPACE", "UNIFI_API_KEY_COMMAND"),
        ("INNERSPACE", "UNIFI_API_SSL_FINGERPRINT"),
    ],
)
def test_a_key_the_server_refuses_is_refused(name, key, tmp_path, monkeypatch):
    module = _console_setup(name, tmp_path / "consoles.d", monkeypatch)
    settings = {"UNIFI_HOST": "192.0.2.12", "UNIFI_PASSWORD": "x", key: "FAKE-SENTINEL-value"}
    with pytest.raises(module.SetupError, match="does not use " + key) as refused:
        _add_to(name, module, monkeypatch, "lake", settings)
    assert "FAKE-SENTINEL" not in str(refused.value)
    assert not (tmp_path / "consoles.d").exists()


class TestAccessApiPin:
    @pytest.mark.parametrize("pin", [PIN, PIN.replace(":", "").lower(), "sha256 Fingerprint=" + PIN])
    def test_the_api_port_pin_is_saved_in_every_form_the_server_reads(self, monkeypatch, tmp_path, pin):
        module = _console_setup("ACCESS", tmp_path / "access.d", monkeypatch)
        settings = {"UNIFI_HOST": "192.0.2.12", "UNIFI_API_KEY": "k", "UNIFI_API_SSL_FINGERPRINT": pin}
        _add_to("ACCESS", module, monkeypatch, "lake", settings)
        assert "UNIFI_API_SSL_FINGERPRINT=" in (tmp_path / "access.d" / "lake.env").read_text()

    @pytest.mark.parametrize("pin", ["FAKE-SENTINEL", "AB:CD", PIN + ":AB"])
    def test_a_malformed_api_port_pin_is_refused(self, monkeypatch, tmp_path, pin):
        module = _console_setup("ACCESS", tmp_path / "access.d", monkeypatch)
        settings = {"UNIFI_HOST": "192.0.2.12", "UNIFI_API_KEY": "k", "UNIFI_API_SSL_FINGERPRINT": pin}
        with pytest.raises(module.SetupError, match="UNIFI_API_SSL_FINGERPRINT must be") as refused:
            _add_to("ACCESS", module, monkeypatch, "lake", settings)
        assert pin not in str(refused.value)
        assert not (tmp_path / "access.d").exists()


class TestSiteManager:
    def test_has_no_console_name(self):
        module = load("sitemanager")
        with pytest.raises(module.SetupError, match="UniFi cloud, not a console"):
            module.with_console_identity(
                {}, {"UNIFI_SITEMANAGER_CONSOLE_NAME": "home"}, "SITEMANAGER", None, "x", dry_run=False
            )

    @pytest.mark.parametrize("command", [{"console_list": True}, {"console_add": "lake"}, {"console_remove": "lake"}])
    def test_has_no_consoles_to_manage(self, command):
        module = load("sitemanager")
        with pytest.raises(module.SetupError, match="no consoles to manage"):
            module.console_main(_args(**command), None, "unifi-sitemanager", "SITEMANAGER", {})


@pytest.mark.parametrize("name", CONSOLE_PRODUCTS)
@pytest.mark.parametrize("named", [False, True])
def test_session_start_warns_when_other_consoles_need_this_one_named(tmp_path, name, named):
    import json
    import subprocess

    lower = name.lower()
    directory = tmp_path / "consoles"
    directory.mkdir()
    (directory / "lake.env").write_text('UNIFI_HOST="192.0.2.12"\n')
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "CLAUDE_PROJECT_DIR": str(tmp_path),
        f"UNIFI_{name}_CONSOLES_DIR": str(directory),
        "CLAUDE_PLUGIN_OPTION_HOST": "192.0.2.11",
    }
    if named:
        env["CLAUDE_PLUGIN_OPTION_CONSOLE_NAME"] = "home"
        env["CLAUDE_PLUGIN_OPTION_CONSOLE_IDENTITY"] = "mac:02:00:00:00:00:0a"
    hook = PLUGINS / f"unifi-{lower}" / "scripts" / "claude-session-check.sh"
    result = subprocess.run(
        ["sh", str(hook), lower], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0 and result.stderr == ""
    if named:
        assert result.stdout == ""
        return
    notice = json.loads(result.stdout)
    assert str(directory) in notice["systemMessage"] and "will not start" in notice["systemMessage"]
    assert f"UNIFI_{name}_CONSOLE_NAME=<name>" in notice["hookSpecificOutput"]["additionalContext"]
    assert "192.0.2.12" not in result.stdout


@pytest.mark.parametrize("name", CONSOLE_PRODUCTS)
@pytest.mark.parametrize("odd", ['con"soles', "con\\soles", "con\nsoles", "con\tsoles"])
def test_session_start_notice_is_valid_json_for_any_console_directory(tmp_path, name, odd):
    import json
    import subprocess

    lower = name.lower()
    directory = tmp_path / odd
    directory.mkdir()
    (directory / "lake.env").write_text('UNIFI_HOST="192.0.2.12"\n')
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "CLAUDE_PROJECT_DIR": str(tmp_path),
        f"UNIFI_{name}_CONSOLES_DIR": str(directory),
        "CLAUDE_PLUGIN_OPTION_HOST": "192.0.2.11",
    }
    hook = PLUGINS / f"unifi-{lower}" / "scripts" / "claude-session-check.sh"
    result = subprocess.run(
        ["sh", str(hook), lower], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0 and result.stderr == ""
    notice = json.loads(result.stdout)
    assert "will not start" in notice["systemMessage"]
    assert "".join(ch for ch in str(directory) if ord(ch) >= 32) in notice["systemMessage"]
