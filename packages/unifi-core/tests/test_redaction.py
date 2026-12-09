import json
from copy import deepcopy
from urllib.parse import quote

import pytest
from unifi_core.redaction import (
    REDACTED,
    is_sensitive_key,
    redact_sensitive_fields,
    redact_sensitive_pairs,
    redact_value,
    redaction_marker_paths,
)

from tests.secret_assertions import ESCAPED_SECRET, assert_unrecoverable


@pytest.mark.parametrize(
    "key",
    [
        "x_authkey",
        "x_auth_key",
        "X-API-Key",
        "x_api_key",
        "x_inform_authkey",
        "x_vwirekey",
        "syslog_key",
        "x_mgmt_key",
        "x_ssh_sha512passwd",
        "x_adopt_password",
        "guest_token",
        "x_ca_key",
        "x_server_key",
        "x_shared_client_key",
        "xAuthkey",
        "xInformAuthkey",
        "xVwirekey",
        "syslogKey",
        "xCaKey",
        "xServerKey",
        "xSharedClientKey",
    ],
)
def test_controller_credentials_are_redacted_and_reject_marker_writeback(key: str) -> None:
    payload = {"nested": [{key: "synthetic-controller-secret"}]}
    assert is_sensitive_key(key)
    assert is_sensitive_key(key.upper())
    redacted = redact_sensitive_fields(payload)
    assert redacted == {"nested": [{key: REDACTED}]}
    assert redaction_marker_paths(redacted) == [f"nested[0].{key}"]
    assert redact_sensitive_fields(payload, redact_sensitive=False) == payload
    assert payload["nested"][0][key] == "synthetic-controller-secret"


def test_device_public_keys_and_vpn_certificates_remain_visible() -> None:
    payload = dict.fromkeys(
        ["x_ssh_hostkey_fingerprint", "x_ca_crt", "x_server_crt", "x_shared_client_crt", "public_key"],
        "public-material",
    )
    assert redact_sensitive_fields(payload) == payload


def test_redacts_exact_and_compound_sensitive_keys() -> None:
    payload = {
        "x_passphrase": "wifi-secret",
        "privateKey": "wg-private",
        "private_preshared_keys": [{"id": "k1", "psk": "wifi-psk"}],
        "private_preshared_keys_enabled": True,
        "wireguard_private_key": "wg-private",
        "preshared_key": "wg-psk",
        "x_iapp_key": "wlan-iapp",
        "apiToken": "api-token",
        "community": "snmp-secret",
        "tls_crypt": "tls-secret",
        "pin_code": "123456",
        "rtsp_alias": "stream-alias",
        "rtsps_url": "rtsps://nvr.local:7441/stream-alias",
        "rtsp_url": "rtsp://nvr.local:7447/stream-alias",
        "rtsps_streams": {"high": "rtsps://nvr.local:7441/high"},
        "name": "Guest",
    }

    redacted = redact_sensitive_fields(payload)

    assert redacted["x_passphrase"] == REDACTED
    assert redacted["privateKey"] == REDACTED
    assert redacted["private_preshared_keys"] == REDACTED
    # The boolean feature flag is NOT a secret — redacting it would hide
    # useful, non-sensitive configuration state from the agent.
    assert redacted["private_preshared_keys_enabled"] is True
    assert redacted["wireguard_private_key"] == REDACTED
    assert redacted["preshared_key"] == REDACTED
    assert redacted["x_iapp_key"] == REDACTED
    assert redacted["apiToken"] == REDACTED
    assert redacted["community"] == REDACTED
    assert redacted["tls_crypt"] == REDACTED
    assert redacted["pin_code"] == REDACTED
    assert redacted["rtsp_alias"] == REDACTED
    assert redacted["rtsps_url"] == REDACTED
    assert redacted["rtsp_url"] == REDACTED
    assert redacted["rtsps_streams"] == REDACTED
    assert redacted["name"] == "Guest"


def test_recurses_into_nested_dicts_and_lists_without_mutating_input() -> None:
    original = {
        "outer": {
            "wireguard": [
                {"private_key": "private"},
                {"server": "vpn.example.test"},
            ],
        }
    }
    snapshot = deepcopy(original)

    redacted = redact_sensitive_fields(original)

    assert redacted["outer"]["wireguard"][0]["private_key"] == REDACTED
    assert redacted["outer"]["wireguard"][1]["server"] == "vpn.example.test"
    assert original == snapshot


def test_does_not_redact_unrelated_key_words() -> None:
    payload = {
        "network_key": "sort-key",
        "monkey": "value",
        "public_key": "public-key-material",
        "token_count": 4,
        "community_id": "community-1",
    }

    assert redact_sensitive_fields(payload) == payload
    assert is_sensitive_key("network_key") is False
    assert is_sensitive_key("monkey") is False
    assert is_sensitive_key("public_key") is False
    assert is_sensitive_key("token_count") is False
    assert is_sensitive_key("community_id") is False


def test_redact_sensitive_false_returns_values_unchanged() -> None:
    payload = {"password": "secret", "nested": [{"token": "tok"}]}

    assert redact_sensitive_fields(payload, redact_sensitive=False) == payload


def test_preserves_none_sensitive_values() -> None:
    payload = {"token": None, "pin_code": None}

    assert redact_sensitive_fields(payload) == payload


def test_redact_value_redacts_sensitive_keys_only() -> None:
    assert redact_value("x_passphrase", "wifi-secret") == REDACTED
    assert redact_value("token", "tok") == REDACTED
    assert redact_value("name", "Guest") == "Guest"
    # None is exempt (nothing to hide), matching redact_sensitive_fields.
    assert redact_value("token", None) is None
    # Disabling redaction returns the raw value untouched.
    assert redact_value("token", "tok", redact_sensitive=False) == "tok"


def test_does_not_redact_preshared_keys_enabled_flag() -> None:
    # The boolean toggle is non-sensitive config, unlike the keys list itself.
    assert is_sensitive_key("private_preshared_keys_enabled") is False
    assert is_sensitive_key("private_preshared_keys") is True


def test_redacts_role_infixed_private_and_preshared_keys() -> None:
    # Real UniFi networkconf field names (WireGuard manual mode) carry a role
    # infix (wireguard_client_*/wireguard_server_*) that the bare exact-match
    # vocabulary missed, leaking key material.
    assert is_sensitive_key("wireguard_client_private_key") is True
    assert is_sensitive_key("wireguard_server_private_key") is True
    assert is_sensitive_key("x_wireguard_private_key") is True
    assert is_sensitive_key("wireguard_client_preshared_key") is True
    assert is_sensitive_key("wireguard_server_preshared_key") is True
    # Public keys are not secret and must stay visible.
    assert is_sensitive_key("public_key") is False
    assert is_sensitive_key("wireguard_client_public_key") is False


def test_redacts_underscore_split_preshared_key_fields() -> None:
    # Real UniFi networkconf field for L2TP/IPsec VPNs: "pre" and "shared" are
    # split into separate underscore-delimited segments, so the bare
    # "preshared" qualifier match misses it and the PSK leaks in cleartext.
    assert is_sensitive_key("x_ipsec_pre_shared_key") is True
    assert is_sensitive_key("ipsec_pre_shared_key") is True
    assert is_sensitive_key("remote_pre_shared_key") is True


def test_redacts_vpn_config_blob_fields() -> None:
    # The secret rides inside a config-blob string under an innocuous key,
    # so the whole blob field is treated as a secret (suppression).
    assert is_sensitive_key("openvpn_configuration") is True
    assert is_sensitive_key("wireguard_client_configuration_file") is True
    assert is_sensitive_key("wireguard_server_configuration_file") is True
    # Sibling metadata keys are NOT secret and must remain visible.
    assert is_sensitive_key("openvpn_configuration_status") is False
    assert is_sensitive_key("openvpn_configuration_filename") is False
    assert is_sensitive_key("wireguard_client_configuration_filename") is False
    assert is_sensitive_key("wireguard_client_mode") is False


def test_redaction_marker_paths_reports_only_sensitive_marker_values() -> None:
    payload = {
        "update_data": {
            "x_passphrase": REDACTED,
            "name": REDACTED,
            "nested": [{"community": REDACTED}, {"community_id": REDACTED}],
        }
    }

    assert redaction_marker_paths(payload) == ["update_data.x_passphrase", "update_data.nested[0].community"]


# ---------------------------------------------------------------------------
# Value scrubbing (error paths)
# ---------------------------------------------------------------------------


def test_collect_secret_values_walks_nested_sensitive_keys():
    from unifi_core.redaction import collect_secret_values

    payload = {
        "enabled": True,
        "x_password": "pw-one",
        "nested": {"community": "pw-two", "port": 161},
        "items": [{"auth_key": "pw-three"}, {"name": "visible"}],
        "pin_code": 1234,
        "token_count": 9,
    }
    assert collect_secret_values(payload) == {"pw-one", "pw-two", "pw-three", "1234"}


def test_collect_secret_values_ignores_bools_and_empty():
    from unifi_core.redaction import collect_secret_values

    assert collect_secret_values({"x_password": "", "psk": None, "secret": True}) == set()


def test_scrub_secret_values_longest_first_and_boundaries():
    from unifi_core.redaction import REDACTED, scrub_secret_values

    text = "rejected {'x_password': 'abc', 'community': 'abcdef'} port 12 of 8443, rc 12"
    out = scrub_secret_values(text, {"abc", "abcdef", "12"})
    assert "abcdef" not in out
    assert "'abc'" not in out
    assert out.count(REDACTED) == 4
    assert "8443" in out  # short-secret boundary match must not shred longer numbers


def test_sanitize_exception_rewrites_args_message_and_cause():
    from unifi_core.redaction import REDACTED, sanitize_exception

    try:
        try:
            raise ValueError("inner hunter2")
        except ValueError as inner:
            raise RuntimeError("outer hunter2") from inner
    except RuntimeError as caught:
        error = caught
    error.message = "attr hunter2"  # type: ignore[attr-defined]
    error.add_note("note hunter2")
    result = sanitize_exception(error, {"hunter2"})

    assert result is error
    assert str(error) == f"outer {REDACTED}"
    assert error.message == f"attr {REDACTED}"  # type: ignore[attr-defined]
    assert error.__notes__ == [f"note {REDACTED}"]
    assert str(error.__cause__) == f"inner {REDACTED}"


def test_sanitize_exception_no_secrets_is_a_no_op():
    from unifi_core.redaction import sanitize_exception

    error = ValueError("unchanged")
    assert sanitize_exception(error, set()) is error
    assert str(error) == "unchanged"


def test_sanitize_exception_redacts_dict_args_like_aiounifi():
    """aiounifi raises ``ERRORS[msg](decoded_response_dict)``; the dict arg must be cleaned too."""
    from unifi_core.redaction import REDACTED, sanitize_exception

    error = ValueError({"meta": {"rc": "error", "msg": "api.err.Invalid hunter2"}, "data": [{"x_password": "hunter2"}]})
    sanitize_exception(error, {"hunter2"})

    assert "hunter2" not in str(error)
    assert error.args[0]["data"][0]["x_password"] == REDACTED
    assert error.args[0]["meta"]["msg"] == f"api.err.Invalid {REDACTED}"


# ---------------------------------------------------------------------------
# Encoded representations of a secret
#
# A message that quotes the offending value through ``repr`` or JSON does not
# contain the literal credential: backslashes are doubled, quotes and newlines
# become escape sequences. Matching only the literal leaves the value fully
# recoverable by decoding, so the scrubber must cover those forms too.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "build_text",
    [
        lambda secret: f"1 validation error [type=string_type, input_value={secret!r}, input_type=str]",
        lambda secret: "controller rejected " + json.dumps({"community": secret}),
        lambda secret: f"input_value={[secret]!r}",
        # Node, Jackson and orjson put the body on the wire with non-ASCII
        # left literal while quotes and backslashes are still escaped.
        lambda secret: "controller rejected " + json.dumps({"community": secret}, ensure_ascii=False),
        # aiounifi renders the raw body on its 429 path with repr(bytes).
        lambda secret: f"Call /set/setting/snmp received 429: {json.dumps({'community': secret}).encode()!r}",
    ],
    ids=["repr", "json", "repr_inside_a_list", "json_non_ascii", "bytes_repr"],
)
def test_scrub_secret_values_removes_encoded_secret(build_text):
    from unifi_core.redaction import REDACTED, scrub_secret_values

    out = scrub_secret_values(build_text(ESCAPED_SECRET), {ESCAPED_SECRET})

    assert REDACTED in out
    assert_unrecoverable(out, ESCAPED_SECRET)


def test_sanitize_exception_scrubs_repr_escaped_secret():
    from unifi_core.redaction import sanitize_exception

    error = ValueError(f"controller rejected {{'x_password': {ESCAPED_SECRET!r}}}")

    sanitize_exception(error, {ESCAPED_SECRET})

    assert_unrecoverable(str(error), ESCAPED_SECRET)
    assert_unrecoverable(repr(error.args), ESCAPED_SECRET)


def test_scrub_secret_values_leaves_unrelated_escapes_alone():
    """Only the secret's encodings are scrubbed, not every escape in the text."""
    from unifi_core.redaction import scrub_secret_values

    text = r"path C:\Users\admin rejected 'other\value'"

    assert scrub_secret_values(text, {ESCAPED_SECRET}) == text


def test_short_secret_still_masked_next_to_a_separator():
    """The default boundary rule treats ``-`` and ``_`` as separators, so a
    short secret beside one is still masked."""
    from unifi_core.redaction import REDACTED, scrub_secret_values

    assert scrub_secret_values("pin 123-foo and 123_bar", {"123"}) == f"pin {REDACTED}-foo and {REDACTED}_bar"


def test_sanitize_exception_marks_payload_values_with_the_guarded_marker():
    """A custom marker applies to free text only. Whole values under a
    sensitive key keep ``REDACTED``, which is the marker the write-back guards
    (``redaction_marker_paths``) recognise."""
    from unifi_core.redaction import REDACTED, sanitize_exception

    error = ValueError({"meta": {"msg": "rejected pw-one"}, "data": [{"x_password": "pw-one"}]})

    sanitize_exception(error, {"pw-one"}, marker="<redacted>")

    body = error.args[0]
    assert body["data"][0]["x_password"] == REDACTED
    assert body["meta"]["msg"] == "rejected <redacted>"


def test_scrub_is_linear_in_an_adversarial_secret():
    """The secret set comes from the caller's own payload, and the scrub runs
    synchronously inside the request path. Alternation branches of differing
    length must not let a failed match enumerate every composition."""
    import time

    from unifi_core.redaction import scrub_secret_values

    secret = "\\" * 20 + "Z"
    text = "controller rejected " + "\\" * 200 + " end"

    start = time.perf_counter()
    scrub_secret_values(text, {secret})

    assert time.perf_counter() - start < 1.0


def test_scrub_removes_a_login_that_prefixes_a_submitted_value():
    """Both are scrubbed in one pass, longest first. Masking the login first
    would chop the submitted value and leave its tail beside a mask the reader
    knows is the login."""
    from unifi_core.redaction import scrub_secret_values

    out = scrub_secret_values(
        "rejected {'x_password': 'admin@123'} for admin", {"admin@123": False, "admin": True}, marker="<redacted>"
    )

    assert "@123" not in out
    assert out == "rejected {'x_password': '<redacted>'} for <redacted>"


@pytest.mark.parametrize(
    ("secret", "build_text"),
    [
        # repr switches to single quotes when the value holds a double quote,
        # and then escapes the single ones.
        ("pw'quote\"both", lambda s: f"rejected {s!r}"),
        # A PHP- or Jackson-style encoder escapes the forward slash.
        ("pw/slash/value", lambda s: 'rejected "' + s.replace("/", "\\/") + '"'),
        # ascii() writes a non-ASCII character as \xNN, which neither repr nor
        # json.dumps produces.
        ("pw-ä-ascii-form", lambda s: f"rejected {ascii(s)}"),
        # A URL carries it percent-encoded, which is how aiohttp's
        # ClientResponseError renders the request it failed on.
        ('pw "space', lambda s: f"url='https://h/api?token={quote(s, safe='')}'"),
    ],
    ids=["repr_single_quote", "escaped_slash", "ascii_escape", "percent_encoded"],
)
def test_scrub_covers_each_character_form(secret, build_text):
    """Each rendering ``_char_forms`` enumerates needs its own case: without
    one, deleting that form from production leaves the suite green."""
    from unifi_core.redaction import scrub_secret_values

    assert_unrecoverable(scrub_secret_values(build_text(secret), {secret}), secret)


@pytest.mark.parametrize(
    ("secret", "text"),
    [
        ("p\\\\q", 'rejected {"x_password": "p\\\\q"}'),
        ("CORP\\admin", "login CORP\\admin failed"),
        ("a%25b", "pw=a%25b end"),
        ("\\\\", "pw=\\\\ end"),
    ],
    ids=["double_backslash_secret", "domain_login", "percent_literal", "backslash_run"],
)
def test_scrub_never_misses_the_literal_form(secret, text):
    """Whatever the encoded matching does, the value as written must always be
    found: a match that has to guess how many characters of the text one
    character of the secret occupies can guess wrong and leave it whole."""
    from unifi_core.redaction import scrub_secret_values

    assert secret not in scrub_secret_values(text, {secret})


def test_scrub_cost_stays_flat_as_an_adversarial_secret_grows():
    """Shape, not a wall-clock point: an ambiguous secret must not cost more as
    it lengthens, or a caller picks how long the event loop blocks."""
    import time

    from unifi_core.redaction import scrub_secret_values

    text = "controller rejected " + "\\" * 200 + " end"

    def _cost(length: int) -> float:
        secret = "\\" * length + "Z"
        start = time.perf_counter()
        scrub_secret_values(text, {secret})
        return time.perf_counter() - start

    short, long = _cost(12), _cost(24)

    assert long < max(short * 8, 0.05), f"cost grew from {short:.4f}s to {long:.4f}s"


def test_snmp_v3_secret_is_redacted_and_its_siblings_stay_visible() -> None:
    """The v3 password key is x_password; the user name and the two enable
    flags are plain state an operator needs to see."""
    assert is_sensitive_key("x_password") is True
    assert is_sensitive_key("username") is False
    assert is_sensitive_key("enabledV3") is False
    assert is_sensitive_key("enabled_v3") is False


def test_redacts_device_ssh_and_management_credentials() -> None:
    """The mgmt site setting carries the device-SSH password hash and the
    management key; ``passwd`` is a spelling the vocabulary did not know."""
    payload = {
        "x_ssh_sha512passwd": "$6$hash",
        "x_ssh_md5passwd": "$1$hash",
        "x_ssh_password": "clear",
        "x_mgmt_key": "0123456789abcdef",
        "x_api_token": "tok",
    }
    redacted = redact_sensitive_fields(payload)
    assert all(value == REDACTED for value in redacted.values()), redacted
    assert is_sensitive_key("x_ssh_bcrypt_passwd") and is_sensitive_key("xSshSha512Passwd")
    assert is_sensitive_key("xMgmtKey")


def test_boolean_flags_named_after_a_secret_stay_visible() -> None:
    """``x_ssh_auth_password_enabled`` is state an operator needs; a string
    under a secret-looking name is still hidden, and the key itself stays
    sensitive so the write-back guard is unchanged."""
    redacted = redact_sensitive_fields(
        {"x_ssh_auth_password_enabled": True, "x_ssh_password": "clear", "x_secret_enabled": "s3cr3t"}
    )
    assert redacted["x_ssh_auth_password_enabled"] is True
    assert redacted["x_ssh_password"] == REDACTED
    assert redacted["x_secret_enabled"] == REDACTED
    assert is_sensitive_key("x_ssh_auth_password_enabled") is True
    assert redact_value("x_ssh_auth_password_enabled", False) is False
    # A bool is never the marker, so the write-back guard sees the same paths as before.
    assert redaction_marker_paths({"x_ssh_auth_password_enabled": True, "x_ssh_password": REDACTED}) == [
        "x_ssh_password"
    ]


def test_ssh_public_keys_stay_visible() -> None:
    assert is_sensitive_key("x_ssh_keys") is False
    assert redact_sensitive_fields({"x_ssh_keys": [{"name": "laptop", "type": "ssh-ed25519", "key": "AAAA"}]}) == {
        "x_ssh_keys": [{"name": "laptop", "type": "ssh-ed25519", "key": "AAAA"}]
    }


def test_sanitize_exception_dict_arg_keeps_boolean_flags_visible():
    """The boolean rule is one predicate for all three walkers; the exception path must honour it too."""
    from unifi_core.redaction import REDACTED, sanitize_exception

    error = ValueError({"data": [{"x_ssh_auth_password_enabled": True, "x_ssh_password": "hunter2"}]})
    sanitize_exception(error, {"hunter2"})

    assert error.args[0]["data"][0] == {"x_ssh_auth_password_enabled": True, "x_ssh_password": REDACTED}


# ---------------------------------------------------------------------------
# Webhook secrets inside automation actions (Protect alarm rules)
# ---------------------------------------------------------------------------


def _webhook_rule(headers):
    return {
        "id": "rule-1",
        "name": "Arrival",
        "actions": [
            {
                "type": "HTTP_REQUEST",
                "order": -1,
                "metadata": {
                    "url": "https://hooks.example.test/api/webhook/abc123secret",
                    "method": "POST",
                    "headers": headers,
                    "timeout": 30000,
                    "useThumbnail": True,
                },
            }
        ],
    }


def test_action_webhook_url_and_header_values_are_redacted() -> None:
    rule = _webhook_rule(
        [
            {"name": "Authorization", "value": "Bearer s3cr3t"},
            {"name": "X-Hook-Key", "value": "vendor-key"},
            {"name": "Content-Type", "value": "application/json"},
        ]
    )

    redacted = redact_sensitive_fields(rule)
    metadata = redacted["actions"][0]["metadata"]

    assert metadata["url"] == REDACTED
    assert [h["value"] for h in metadata["headers"]] == [REDACTED, REDACTED, "application/json"]
    assert [h["name"] for h in metadata["headers"]] == ["Authorization", "X-Hook-Key", "Content-Type"]
    assert metadata["method"] == "POST"
    assert metadata["timeout"] == 30000
    assert redacted["actions"][0]["type"] == "HTTP_REQUEST"
    # The source is not mutated.
    assert rule["actions"][0]["metadata"]["url"].startswith("https://")


def test_action_headers_as_a_mapping_are_redacted() -> None:
    redacted = redact_sensitive_fields(_webhook_rule({"Authorization": "Bearer s3cr3t", "Accept": "application/json"}))

    assert redacted["actions"][0]["metadata"]["headers"] == {"Authorization": REDACTED, "Accept": "application/json"}


def test_action_header_with_a_container_value_is_redacted() -> None:
    redacted = redact_sensitive_fields(
        _webhook_rule({"Authorization": ["Bearer s3cr3t"], "X-Hook": {"key": "vendor-key"}, "Accept": ["text/plain"]})
    )

    assert redacted["actions"][0]["metadata"]["headers"] == {
        "Authorization": [REDACTED],
        "X-Hook": {"key": REDACTED},
        "Accept": ["text/plain"],
    }
    assert "s3cr3t" not in json.dumps(redacted)


def test_action_header_entry_hides_a_secret_named_sibling_of_its_value() -> None:
    redacted = redact_sensitive_fields(
        _webhook_rule([{"name": "Accept", "value": "application/json", "token": "s3cr3t"}])
    )

    assert redacted["actions"][0]["metadata"]["headers"] == [
        {"name": "Accept", "value": "application/json", "token": REDACTED}
    ]


def test_action_header_entry_with_a_list_value_is_redacted() -> None:
    redacted = redact_sensitive_fields(_webhook_rule([{"name": "Authorization", "value": ["Bearer s3cr3t"]}]))

    assert redacted["actions"][0]["metadata"]["headers"] == [{"name": "Authorization", "value": [REDACTED]}]


def test_url_outside_actions_is_left_alone() -> None:
    payload = {"links": {"url": "https://docs.example.test/page"}, "camera": {"snapshot_url": "/snap.jpg"}}

    assert redact_sensitive_fields(payload) == payload


def test_action_redaction_respects_the_policy_switch() -> None:
    rule = _webhook_rule([{"name": "Authorization", "value": "Bearer s3cr3t"}])

    assert redact_sensitive_fields(rule, redact_sensitive=False) is rule


def test_redacted_actions_echoed_back_are_caught_by_the_write_back_guard() -> None:
    """A read, redacted rule sent back as an update must not save the marker as the webhook URL."""
    redacted = redact_sensitive_fields(_webhook_rule([{"name": "Authorization", "value": "Bearer s3cr3t"}]))
    arguments = {"rule_id": "rule-1", "actions": redacted["actions"], "confirm": True}

    assert redaction_marker_paths(arguments) == [
        "actions[0].metadata.url",
        "actions[0].metadata.headers[0].value",
    ]


def test_marker_anywhere_inside_actions_is_refused() -> None:
    assert redaction_marker_paths({"actions": [{"metadata": {"note": REDACTED}}, REDACTED]}) == [
        "actions[0].metadata.note",
        "actions[1]",
    ]


def test_marker_under_a_plain_key_outside_actions_is_still_allowed() -> None:
    assert redaction_marker_paths({"name": REDACTED, "metadata": {"url": REDACTED}}) == []


def test_action_secrets_do_not_survive_serialization() -> None:
    rule = _webhook_rule([{"key": "Authorization", "value": "Bearer s3cr3t"}])

    text = json.dumps(redact_sensitive_fields(rule))

    assert "abc123secret" not in text
    assert "s3cr3t" not in text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("invalid x_passphrase=hunter2 for wlan", f"invalid x_passphrase={REDACTED} for wlan"),
        ('{"api_key": "abc123", "name": "lab"}', f'{{"api_key": "{REDACTED}", "name": "lab"}}'),
        ("{'x_password': 'two words'}", f"{{'x_password': '{REDACTED}'}}"),
        ("see /hook?token=abc&page=1", f"see /hook?token={REDACTED}&page=1"),
        # Prose, non-sensitive keys and state flags stay readable.
        ("Password: must be at least 8 characters", "Password: must be at least 8 characters"),
        ("name=lab enabled=true", "name=lab enabled=true"),
        ("", ""),
    ],
)
def test_redact_sensitive_pairs_hides_values_under_sensitive_keys(text, expected):
    assert redact_sensitive_pairs(text) == expected
