"""When a secret that a setting points to is read, and what is said when it cannot be."""

import asyncio
import importlib.util
import logging
import sys
import time

import pytest
from omegaconf import OmegaConf
from unifi_core.late_secrets import SecretNotReadError
from unifi_core.vault import Secret, VaultRefusedError
from unifi_mcp_shared import secret_settings
from unifi_mcp_shared.bootstrap import late_secrets, load_server_config, pointed_secret, secret_or_later
from unifi_mcp_shared.console_settings import ConsoleSettingsError, load_console_files
from unifi_mcp_shared.secret_settings import SecretUnresolved, Stop

LOGGER = logging.getLogger("test")
PASSWORD_AT = "op://home/console/password"
KEY_AT = "op://home/console/key"


class FakeVault:
    scheme = "op"

    def __init__(self):
        self.holds = {PASSWORD_AT: "SENTINEL-password", KEY_AT: "SENTINEL-key"}
        self.asked = []
        self.token = None
        self.turns_down = False

    async def read(self, references):
        self.asked.append(sorted(references))
        if self.turns_down:
            raise VaultRefusedError("1Password signed out this token.")
        for one in references:
            if one not in self.holds:
                raise VaultRefusedError("1Password found no such item in that vault.", reference=one)
        return {one: Secret(self.holds[one], one) for one in references}


@pytest.fixture(autouse=True)
def vault(monkeypatch):
    import os

    for name in list(os.environ):
        if name.startswith("UNIFI_"):
            monkeypatch.delenv(name)
    fake = FakeVault()

    def signed_in(token):
        fake.token = token
        return fake

    monkeypatch.setattr(secret_settings, "_onepassword", signed_in)
    secret_settings._service_account.cache_clear()
    find = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: name == "onepassword" or find(name, *a))
    return fake


@pytest.fixture
def load(tmp_path, monkeypatch):
    """Load a server's configuration with these settings."""

    def _load(on_demand=False, reads_late=True, **settings):
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
        path = tmp_path / "config.yaml"
        OmegaConf.save({"unifi": {"host": "10.0.0.1"}, "server": {"defer_controller_init": on_demand}}, path)
        monkeypatch.setenv("CONFIG_PATH", str(path))
        cfg = load_server_config(
            package_name="unifi_mcp_shared", env_prefix="NETWORK", logger=LOGGER, reads_late=reads_late
        )
        return cfg, late_secrets("NETWORK")

    return _load


def helper(tmp_path, body):
    path = tmp_path / "helper.py"
    path.write_text(body, encoding="utf-8")
    return f"{sys.executable} {path}"


async def test_a_login_in_the_vault_is_read_when_connecting_and_in_one_request(load, vault):
    cfg, late = load(
        UNIFI_NETWORK_PASSWORD_REF=PASSWORD_AT, UNIFI_API_KEY_REF=KEY_AT, UNIFI_ONEPASSWORD_TOKEN="ops_token"
    )
    assert (cfg.unifi.password, cfg.unifi.api_key) == ("", "")
    assert "password" in late and "api_key" in late and vault.asked == []
    await late.settle("password", "api_key")
    assert (late.get("password"), late.get("api_key")) == ("SENTINEL-password", "SENTINEL-key")
    assert vault.asked == [sorted([PASSWORD_AT, KEY_AT])] and vault.token == "ops_token"


async def test_the_token_can_be_in_a_file(load, vault, tmp_path):
    (tmp_path / "token").write_text("ops_from_file\n", encoding="utf-8")
    _cfg, late = load(UNIFI_PASSWORD_REF=PASSWORD_AT, UNIFI_ONEPASSWORD_TOKEN_FILE=str(tmp_path / "token"))
    await late.settle("password", "api_key")
    assert vault.token == "ops_from_file"


async def test_what_the_vault_refuses_names_the_setting_and_never_the_address(load, caplog):
    _cfg, late = load(UNIFI_PASSWORD_REF="op://home/gone/password", UNIFI_ONEPASSWORD_TOKEN="ops_token")
    with pytest.raises(SecretNotReadError, match="UNIFI_PASSWORD_REF: 1Password found no such item") as caught:
        await late.settle("password", "api_key")
    assert "gone" not in str(caught.value) + caplog.text


@pytest.mark.parametrize(
    ("settings", "said"),
    [
        ({"UNIFI_PASSWORD_REF": "hunter2", "UNIFI_ONEPASSWORD_TOKEN": "ops_t"}, "not a complete address in 1Password"),
        *(
            ({"UNIFI_PASSWORD_REF": raw, "UNIFI_ONEPASSWORD_TOKEN": "ops_t"}, "not a complete address in 1Password")
            for raw in ("op://", "op://home", "op://home/console", "op://home//password", "op://a/b/c/d/e")
        ),
        ({"UNIFI_PASSWORD_REF": PASSWORD_AT}, "needs a 1Password service account"),
        ({"UNIFI_PASSWORD_REF": PASSWORD_AT, "UNIFI_PASSWORD": "hunter2"}, "keep exactly one"),
        (
            {"UNIFI_PASSWORD_REF": PASSWORD_AT, "UNIFI_ONEPASSWORD_TOKEN": "a", "UNIFI_ONEPASSWORD_TOKEN_FILE": "b"},
            "keep exactly one",
        ),
    ],
)
def test_what_can_never_work_refuses_to_start(load, vault, caplog, settings, said):
    with pytest.raises(SystemExit) as caught:
        load(**settings)
    assert caught.value.code == 6 and said in caplog.text and "Refusing to start" in caplog.text
    assert "hunter2" not in caplog.text and vault.asked == []


def test_without_the_sdk_it_says_what_to_install(load, caplog, monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None)
    with pytest.raises(SystemExit):
        load(UNIFI_PASSWORD_REF=PASSWORD_AT, UNIFI_ONEPASSWORD_TOKEN="ops_t")
    assert "[onepassword]" in caplog.text


async def test_a_program_runs_at_startup_or_with_the_first_connection(load, tmp_path):
    ran = tmp_path / "ran"
    command = helper(tmp_path, f"open({str(ran)!r}, 'a').write('x')\nprint('SENTINEL')\n")
    cfg, late = load(UNIFI_NETWORK_PASSWORD_COMMAND=command)
    assert cfg.unifi.password == "SENTINEL" and "password" not in late and ran.read_text() == "x"

    cfg, late = load(on_demand=True)
    assert cfg.unifi.password == "" and "password" in late and ran.read_text() == "x"
    await late.settle("password", "api_key")
    assert late.get("password") == "SENTINEL" and ran.read_text() == "xx"


async def test_a_program_that_fails_later_does_not_end_the_server(load, tmp_path, caplog):
    _cfg, late = load(on_demand=True, UNIFI_PASSWORD_COMMAND=helper(tmp_path, "raise SystemExit(3)"))
    with pytest.raises(SecretNotReadError, match="UNIFI_PASSWORD_COMMAND.*status 3"):
        await late.settle("password", "api_key")
    assert "Refusing to start" not in caplog.text


def test_closing_the_server_ends_a_program_that_waits_for_the_person(load, tmp_path):
    started = tmp_path / "started"
    command = helper(tmp_path, f"import time\nopen({str(started)!r}, 'w').close()\ntime.sleep(25)\n")
    _cfg, late = load(on_demand=True, UNIFI_PASSWORD_COMMAND=command)

    async def serve():
        reading = asyncio.create_task(late.settle("password", "api_key"))
        async with asyncio.timeout(10):
            while not started.exists():
                await asyncio.sleep(0.02)
        reading.cancel()

    begun = time.monotonic()
    asyncio.run(serve())
    assert time.monotonic() - begun < 12


async def test_a_consoles_own_file_can_name_the_vault(tmp_path, monkeypatch, vault):
    monkeypatch.setenv("UNIFI_ONEPASSWORD_TOKEN", "ops_token")
    path = tmp_path / "d" / "lake.env"
    path.parent.mkdir()
    base = "UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY=mac:aabbccddeeff\n"
    path.write_text(f"{base}UNIFI_PASSWORD_REF={PASSWORD_AT}\n", encoding="utf-8")
    path.chmod(0o600)
    (console,) = load_console_files(path.parent)
    late = console.late_secrets(on_demand=False)
    assert console.secret("UNIFI_PASSWORD", LOGGER, late) is None
    await late.settle("password", "api_key")
    assert late.get("password") == "SENTINEL-password"

    path.write_text(f"{base}UNIFI_PASSWORD_REF=hunter2\n", encoding="utf-8")
    (console,) = load_console_files(path.parent)
    with pytest.raises(ConsoleSettingsError, match="'lake'.*not a complete address in 1Password") as caught:
        console.late_secrets(on_demand=False)
    assert "hunter2" not in str(caught.value)


def test_a_key_for_another_destination_never_comes_from_the_shared_setting(monkeypatch):
    monkeypatch.setenv("UNIFI_API_KEY_REF", KEY_AT)
    monkeypatch.setenv("UNIFI_ONEPASSWORD_TOKEN", "ops_token")
    found = secret_or_later("api_key", env_prefix="SITEMANAGER", logger=LOGGER, shared_fallback=False, on_demand=False)
    assert found is None


async def test_all_consoles_share_one_sign_in_and_one_run_of_the_program_that_prints_the_token(
    tmp_path, monkeypatch, vault
):
    ran = tmp_path / "ran"
    program = helper(tmp_path, f"open({str(ran)!r}, 'a').write('x')\nprint('ops_token')\n")
    monkeypatch.setenv("UNIFI_ONEPASSWORD_TOKEN_COMMAND", program)
    directory = tmp_path / "d"
    directory.mkdir()
    for number in range(3):
        path = directory / f"lake{number}.env"
        path.write_text(
            f"UNIFI_HOST=10.0.0.{number + 2}\nUNIFI_CONSOLE_IDENTITY=mac:aabbccddee0{number}\n"
            f"UNIFI_PASSWORD_REF={PASSWORD_AT}\n",
            encoding="utf-8",
        )
        path.chmod(0o600)
    readers = [console.late_secrets(on_demand=False) for console in load_console_files(directory)]
    await asyncio.gather(*(late.settle("password") for late in readers))
    assert [late.get("password") for late in readers] == ["SENTINEL-password"] * 3
    assert ran.read_text() == "x"
    # Only a token that 1Password turned down is asked for again.
    vault.turns_down = True
    readers[0].refused("password")
    with pytest.raises(SecretNotReadError, match="signed out"):
        await readers[0].settle("password")
    vault.turns_down = False
    readers[1].refused("password")
    await readers[1].settle("password")
    assert ran.read_text() == "xx"


def test_a_program_that_is_only_just_starting_is_ended_too(tmp_path):
    secret = pointed_secret("_COMMAND", "UNIFI_X_COMMAND", helper(tmp_path, "import time\ntime.sleep(25)\n"))
    stop = Stop()
    stop.ask()
    begun = time.monotonic()
    with pytest.raises(SecretUnresolved) as caught:
        secret.read(LOGGER, stop)
    assert time.monotonic() - begun < 10 and "closing" in caught.value.message


def test_who_may_be_asked(load, tmp_path):
    _cfg, late = load(UNIFI_PASSWORD_REF=PASSWORD_AT, UNIFI_ONEPASSWORD_TOKEN="ops_t")
    assert not late.waits_for_a_call("password")
    _cfg, late = load(on_demand=True, UNIFI_PASSWORD_REF="", UNIFI_PASSWORD_COMMAND=helper(tmp_path, "print(1)"))
    assert late.waits_for_a_call("password")


def test_a_token_nobody_uses_is_not_looked_at(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_ONEPASSWORD_TOKEN", "ops_a")
    monkeypatch.setenv("UNIFI_ONEPASSWORD_TOKEN_FILE", str(tmp_path / "missing"))
    directory = tmp_path / "d"
    directory.mkdir()
    path = directory / "lake.env"
    path.write_text(
        "UNIFI_HOST=10.0.0.2\nUNIFI_CONSOLE_IDENTITY=mac:aabbccddee00\nUNIFI_PASSWORD=typed\n", encoding="utf-8"
    )
    path.chmod(0o600)
    (console,) = load_console_files(directory)
    assert "password" not in console.late_secrets(on_demand=False)


def test_a_server_that_does_not_read_late_gets_every_secret_at_startup(load, tmp_path, monkeypatch):
    """Released servers install the newest version of this package."""
    program = helper(tmp_path, "print('printed')")
    cfg, late = load(on_demand=True, reads_late=False, UNIFI_PASSWORD_COMMAND=program)
    assert cfg.unifi.password == "printed" and "password" not in late
    monkeypatch.delenv("UNIFI_PASSWORD_COMMAND")
    with pytest.raises(SecretUnresolved):
        load(reads_late=False, UNIFI_PASSWORD_REF=PASSWORD_AT)


def test_an_address_can_name_a_section(load):
    _cfg, late = load(UNIFI_PASSWORD_REF="op://home/console/admin/password", UNIFI_ONEPASSWORD_TOKEN="ops_t")
    assert "password" in late
