"""One console reached through any surface shares one gate."""

from __future__ import annotations

import pytest
from unifi_core.operation_gate import GateKey
from unifi_core.targeting import ConsoleIdentity


def test_identity_and_its_text_give_the_same_key():
    identity = ConsoleIdentity(kind="mac", value="02:00:00:00:00:01")
    assert GateKey.for_console(identity, "network") == GateKey.for_console("mac:02-00-00-00-00-01", "Network")


def test_products_stay_separate():
    assert GateKey.for_console("mac:02:00:00:00:00:01", "network") != GateKey.for_console(
        "mac:02:00:00:00:00:01", "protect"
    )


def test_log_name_never_carries_the_address():
    key = GateKey.for_console("mac:02:00:00:00:00:01", "network")
    assert key.log_name == "network"


@pytest.mark.parametrize("bad", ["", "02:00:00:00:00:01", 7, None])
def test_bad_identity_is_refused(bad):
    with pytest.raises(ValueError):
        GateKey.for_console(bad, "network")
