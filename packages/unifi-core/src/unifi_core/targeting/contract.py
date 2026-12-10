"""The versioned targeting contract other runtimes implement.

The cloud worker is TypeScript, so it cannot import these rules. It implements
them against ``contract_v1.json`` instead: the constants and the cases that
:mod:`unifi_core.targeting.rules` is tested against too. A change to the rules
changes the contract file in the same commit, and a change that alters an
existing case's outcome is a new contract version.
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources
from typing import Any

__all__ = ["TARGETING_CONTRACT_VERSION", "load_targeting_contract"]

TARGETING_CONTRACT_VERSION = 1


@lru_cache(maxsize=1)
def _contract_text() -> str:
    return (
        resources.files("unifi_core.targeting")
        .joinpath(f"contract_v{TARGETING_CONTRACT_VERSION}.json")
        .read_text(encoding="utf-8")
    )


def load_targeting_contract() -> dict[str, Any]:
    """A fresh copy of the current contract."""
    return json.loads(_contract_text())
