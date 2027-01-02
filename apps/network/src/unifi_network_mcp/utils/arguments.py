"""How tool arguments are read before they are checked."""

from __future__ import annotations

from typing import Any

from pydantic import BeforeValidator


def _joined(value: Any) -> Any:
    return ",".join(value) if isinstance(value, list) and all(isinstance(item, str) for item in value) else value


# Agents often send a list where a tool takes comma-separated text. The schema still asks for text.
COMMA_SEPARATED = BeforeValidator(_joined)
