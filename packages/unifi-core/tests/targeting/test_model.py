"""Console profiles, identities and the registry refuse ambiguous configurations."""

from __future__ import annotations

import pytest
from unifi_core.targeting import (
    ConsoleConfigurationError,
    ConsoleIdentity,
    ConsoleProfile,
    ConsoleRegistry,
    Target,
    normalize_console_host,
    url_host,
)


def _identity(n: int) -> ConsoleIdentity:
    return ConsoleIdentity(kind="mac", value=f"02:00:00:00:00:{n:02x}")


def _profile(handle: str, n: int, **overrides) -> ConsoleProfile:
    values = {"console": handle, "host": f"10.0.0.{n}", "identity": _identity(n)}
    values.update(overrides)
    return ConsoleProfile(**values)


class TestConsoleIdentity:
    def test_mac_is_canonical(self):
        assert ConsoleIdentity(kind="mac", value="02-00-00-AA-BB-CC").value == "02:00:00:aa:bb:cc"
        assert ConsoleIdentity(kind="mac", value="020000aabbcc") == ConsoleIdentity(
            kind="mac", value="02:00:00:AA:BB:CC"
        )

    def test_mac_must_be_a_mac(self):
        with pytest.raises(ValueError):
            ConsoleIdentity(kind="mac", value="not-a-mac")

    def test_controller_uuid_is_case_folded(self):
        identity = ConsoleIdentity(kind="controller", value="ABCDEF01-0000-4000-8000-000000000000")
        assert identity.value == "abcdef01-0000-4000-8000-000000000000"

    def test_surrounding_whitespace_is_refused_not_trimmed(self):
        with pytest.raises(ValueError):
            ConsoleIdentity(kind="controller", value=" abc ")

    @pytest.mark.parametrize("mac", ["00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"])
    def test_placeholder_macs_are_refused(self, mac):
        with pytest.raises(ValueError):
            ConsoleIdentity(kind="mac", value=mac)

    def test_unknown_kind_is_refused(self):
        with pytest.raises(ValueError):
            ConsoleIdentity(kind="serial", value="x")

    def test_token_round_trips(self):
        identity = _identity(7)
        assert identity.token == "mac:02:00:00:00:00:07"
        assert ConsoleIdentity.parse(identity.token) == identity

    @pytest.mark.parametrize("text", ["", "02:00:00:00:00:07x", "nokind", "serial:abc"])
    def test_parse_refuses_malformed_text(self, text):
        with pytest.raises(ValueError):
            ConsoleIdentity.parse(text)

    def test_validation_errors_do_not_echo_the_value(self):
        with pytest.raises(ValueError) as error:
            ConsoleIdentity(kind="mac", value="secret-looking-value")
        assert "secret-looking-value" not in str(error.value)


class TestConsoleProfile:
    @pytest.mark.parametrize("handle", ["Home", "all", "default", "", "a_b", "x" * 33, "home\n", "home\r"])
    def test_bad_handles_are_refused(self, handle):
        with pytest.raises(ValueError):
            ConsoleProfile(console=handle, host="10.0.0.1")

    def test_blank_host_is_refused(self):
        with pytest.raises(ValueError):
            ConsoleProfile(console="home", host="  ")

    @pytest.mark.parametrize("site", ["", " ", " lab", "lab\x00", "x" * 129])
    def test_invalid_default_site_is_refused(self, site):
        with pytest.raises(ValueError):
            ConsoleProfile(console="home", host="10.0.0.1", default_site=site)

    def test_default_site_is_kept_as_given(self):
        assert ConsoleProfile(console="home", host="10.0.0.1", default_site="Main Office").default_site == "Main Office"

    def test_profile_is_immutable(self):
        profile = _profile("home", 1)
        with pytest.raises(ValueError):
            profile.console = "office"


class TestHosts:
    @pytest.mark.parametrize(
        ("given", "canonical"),
        [
            ("10.0.0.1", "10.0.0.1"),
            ("Gw.Example.", "gw.example"),
            ("gw.example", "gw.example"),
            ("::1", "::1"),
            ("[::1]", "::1"),
            ("[0:0:0:0:0:0:0:1]", "::1"),
            ("unifi", "unifi"),
        ],
    )
    def test_canonical_forms(self, given, canonical):
        assert normalize_console_host(given) == canonical

    @pytest.mark.parametrize(
        "given",
        [
            "",
            "https://10.0.0.1",
            "admin:hunter2@10.0.0.1",
            "10.0.0.1:443",
            "10.0.0.1/path",
            "010.0.0.1",
            "10.0.0",
            "gw example",
            "[gw.example]",
            "-gw.example",
            "gw..example",
            "h\u00f6st.example",
            " 10.0.0.1",
            "10.0.0.1 ",
            "0x0a000001",
            "gw.0x7f000001",
            "167772161",
            "fe80::1%eth0",
            None,
        ],
    )
    def test_refused(self, given):
        with pytest.raises(ValueError) as error:
            normalize_console_host(given)
        if isinstance(given, str) and given:
            # Nothing in the chain quotes it either: a log with a traceback shows the context.
            value = given.strip("[] ")
            link = error.value
            while link is not None:
                assert given not in str(link) and value not in str(link)
                link = link.__cause__ or link.__context__

    def test_url_host_brackets_ipv6(self):
        assert url_host("::1") == "[::1]"
        assert url_host("10.0.0.1") == "10.0.0.1"

    def test_profile_credentials_in_host_are_refused(self):
        with pytest.raises(ValueError) as error:
            ConsoleProfile(console="home", host="admin:hunter2@10.0.0.1")
        assert "hunter2" not in str(error.value)


class TestConsoleRegistry:
    def test_one_console_is_single_mode_and_needs_no_identity(self):
        registry = ConsoleRegistry([ConsoleProfile(console="home", host="10.0.0.1")])
        assert registry.mode == "single"
        assert registry.only().console == "home"

    def test_two_consoles_are_multi_mode(self):
        registry = ConsoleRegistry([_profile("home", 1), _profile("office", 2)])
        assert registry.mode == "multi"
        assert registry.handles() == ("home", "office")
        with pytest.raises(LookupError):
            registry.only()

    def test_empty_is_refused(self):
        with pytest.raises(ConsoleConfigurationError) as error:
            ConsoleRegistry([])
        assert error.value.code == "no_consoles"

    def test_duplicate_handle_is_refused(self):
        with pytest.raises(ValueError, match="configured twice"):
            ConsoleRegistry([_profile("home", 1), _profile("home", 2)])

    def test_same_host_and_port_is_refused(self):
        with pytest.raises(ValueError, match="same host and port"):
            ConsoleRegistry([_profile("home", 1), _profile("office", 2, host="10.0.0.1")])

    @pytest.mark.parametrize(
        ("first", "second"),
        [("Gw.Example", "gw.example."), ("::1", "[::1]"), ("::1", "0:0:0:0:0:0:0:1")],
    )
    def test_two_spellings_of_one_host_are_refused(self, first, second):
        with pytest.raises(ConsoleConfigurationError) as error:
            ConsoleRegistry([_profile("home", 1, host=first), _profile("office", 2, host=second)])
        assert error.value.code == "duplicate_endpoint"

    def test_same_host_other_port_is_allowed(self):
        registry = ConsoleRegistry([_profile("home", 1), _profile("office", 2, host="10.0.0.1", port=8443)])
        assert len(registry) == 2

    def test_same_identity_is_refused(self):
        with pytest.raises(ValueError, match="same console"):
            ConsoleRegistry([_profile("home", 1), _profile("office", 2, identity=_identity(1))])

    def test_multi_mode_requires_every_identity(self):
        with pytest.raises(ValueError, match="identity"):
            ConsoleRegistry([_profile("home", 1), _profile("office", 2, identity=None)])

    def test_registry_takes_profiles_only(self):
        with pytest.raises(TypeError):
            ConsoleRegistry([{"console": "home", "host": "10.0.0.1"}])

    def test_membership_and_lookup(self):
        registry = ConsoleRegistry([_profile("home", 1), _profile("office", 2)])
        assert "home" in registry and "cabin" not in registry and 3 not in registry
        assert registry.get("office").host == "10.0.0.2"
        assert registry.get("cabin") is None


def test_target_label():
    assert Target(console="home", site="default").label() == {"console": "home", "site": "default"}
