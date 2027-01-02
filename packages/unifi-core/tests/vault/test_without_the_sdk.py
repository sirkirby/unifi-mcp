"""What core says where 1Password's SDK is not installed. Needs no SDK itself."""

import sys

import pytest
from unifi_core.vault import VaultRefusedError
from unifi_core.vault.onepassword import OnePasswordVault


async def test_the_message_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "onepassword.client", None)
    with pytest.raises(VaultRefusedError, match=r"unifi-core\[onepassword\]"):
        await OnePasswordVault("ops_SENTINEL-token").read(["op://home/console/username"])
