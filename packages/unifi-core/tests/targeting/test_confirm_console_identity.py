"""The shared check every connection manager runs before it sends credentials to a console."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, patch

import pytest
from unifi_core.targeting import (
    ConsoleIdentity,
    ConsoleIdentityMismatch,
    ConsoleIdentityUnavailable,
    ConsoleIdentityUnreachable,
    confirm_console_identity,
)
from unifi_core.tls import CertificateVerificationError

HOST = "192.0.2.21"
RECORDED = ConsoleIdentity(kind="mac", value="02:00:00:00:00:21")
VERIFY = "unifi_core.targeting.identity.verify_console_identity"
STALL = ConsoleIdentityUnreachable("The console did not answer in time to read its identity.")


async def _confirm(**kwargs):
    kwargs.setdefault("expected", RECORDED)
    kwargs.setdefault("retry_delay", 0)
    kwargs.setdefault("product", "drive")
    expected = kwargs.pop("expected")
    return await confirm_console_identity(HOST, 443, expected, **kwargs)


async def test_without_a_recorded_identity_nothing_is_asked():
    with patch(VERIFY, new=AsyncMock()) as verify:
        assert await _confirm(expected=None) is None
    verify.assert_not_called()


async def test_a_matching_console_is_confirmed_over_the_profiles_tls_settings():
    with patch(VERIFY, new=AsyncMock(return_value=None)) as verify:
        assert await _confirm(verify_ssl=True, ssl_fingerprint="ab" * 32) is None
    profile = verify.await_args.args[0]
    assert (profile.host, profile.port, profile.identity) == (HOST, 443, RECORDED)
    assert verify.await_args.kwargs == {"verify_ssl": True, "ssl_fingerprint": "ab" * 32}


async def test_a_console_that_stalls_once_is_asked_again():
    with patch(VERIFY, new=AsyncMock(side_effect=[STALL, None])) as verify:
        assert await _confirm(attempts=3) is None
    assert verify.await_count == 2


async def test_a_console_that_never_answers_is_refused_after_every_attempt():
    with patch(VERIFY, new=AsyncMock(side_effect=STALL)) as verify:
        assert await _confirm(attempts=3) == str(STALL)
    assert verify.await_count == 3


async def test_the_retry_waits_the_given_delay():
    with (
        patch(VERIFY, new=AsyncMock(side_effect=[STALL, None])),
        patch("unifi_core.targeting.identity.asyncio.sleep", new=AsyncMock()) as sleep,
    ):
        await _confirm(attempts=2, retry_delay=1.5)
    sleep.assert_awaited_once_with(1.5)


@pytest.mark.parametrize(
    "error",
    [
        ConsoleIdentityMismatch("Console 'console' now answers as a different console."),
        ConsoleIdentityUnavailable("The console did not report an identity."),
        CertificateVerificationError("The console's certificate did not match the pinned fingerprint."),
    ],
)
async def test_any_other_answer_is_final(error):
    with patch(VERIFY, new=AsyncMock(side_effect=error)) as verify:
        failure = await _confirm(attempts=3)
    assert verify.await_count == 1
    assert failure and "'console'" not in failure


async def test_a_mismatch_names_the_console_generically():
    error = ConsoleIdentityMismatch("Console 'console' now answers as a different console.")
    with patch(VERIFY, new=AsyncMock(side_effect=error)):
        assert await _confirm() == "The console now answers as a different console."


async def test_an_invalid_host_is_final_and_fixed_text():
    with patch(VERIFY, new=AsyncMock(side_effect=ValueError(f"bad host {HOST}"))) as verify:
        failure = await _confirm(attempts=3)
    assert verify.await_count == 1
    assert failure == "The console's host is not a hostname or IP address, so its identity cannot be checked."


async def test_an_injected_check_replaces_the_default():
    injected = AsyncMock(side_effect=ConsoleIdentityUnavailable("none"))
    with patch(VERIFY, new=AsyncMock(side_effect=AssertionError("default check used"))):
        assert await _confirm(verify=injected) == "none"
    injected.assert_awaited_once()


async def test_the_log_names_the_product_and_never_the_address(caplog):
    error = ConsoleIdentityMismatch("Console 'console' now answers as a different console.")
    caplog.set_level(logging.DEBUG)
    with patch(VERIFY, new=AsyncMock(side_effect=[STALL, error])):
        failure = await _confirm(attempts=2, product="drive")
    assert "[drive] Identity check did not get an answer; asking again." in caplog.text
    assert f"[drive] Not logging in: {failure}" in caplog.text
    assert HOST not in caplog.text


async def test_the_log_names_the_console_when_it_has_a_handle(caplog):
    caplog.set_level(logging.ERROR)
    with patch(VERIFY, new=AsyncMock(side_effect=ConsoleIdentityUnavailable("No identity."))):
        await _confirm(product="protect", console_name="unas")
    assert "[protect] Not logging in to console 'unas': No identity." in caplog.text
    assert HOST not in caplog.text
