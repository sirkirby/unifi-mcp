"""What a refused resource read tells its caller, beyond the contract's codes."""

from __future__ import annotations

import pytest
from unifi_core.targeting import (
    ConsoleIdentity,
    ConsoleProfile,
    ConsoleRegistry,
    TargetRefused,
    resolve_resource_target,
    split_console_resource_uri,
)


def _registry(*handles: str) -> ConsoleRegistry:
    return ConsoleRegistry(
        ConsoleProfile(
            console=handle,
            host=f"192.0.2.{index + 1}",
            identity=ConsoleIdentity(kind="mac", value=f"02:00:00:00:00:{index + 1:02x}"),
        )
        for index, handle in enumerate(handles)
    )


def _refusal(registry: ConsoleRegistry, uri: object) -> TargetRefused:
    with pytest.raises(TargetRefused) as refused:
        resolve_resource_target(registry, uri)
    return refused.value


def test_a_uri_naming_no_console_is_told_how_to_name_one_and_which_exist():
    message = str(_refusal(_registry("barn", "lake"), "protect://events/stream"))
    assert "scheme://consoles/<console>/<resource>" in message
    assert message.endswith("configured consoles: barn, lake")


def test_every_console_is_refused_as_one_document_from_one_console():
    assert "one console" in str(_refusal(_registry("barn", "lake"), "protect://consoles/*/events/stream"))


def test_caller_text_that_is_not_a_handle_is_never_echoed():
    long_name = "x" * 500
    message = str(_refusal(_registry("barn", "lake"), f"protect://consoles/{long_name}A/events/stream"))
    assert long_name not in message
    assert "that console is not configured" in message


def test_split_returns_the_console_as_written_without_judging_it():
    assert split_console_resource_uri("protect://consoles/Not A Handle/x") == ("Not A Handle", "protect://x")
    assert split_console_resource_uri("protect://events/stream") == (None, "protect://events/stream")
