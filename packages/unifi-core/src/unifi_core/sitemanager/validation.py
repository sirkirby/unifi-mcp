"""Shared argument validation helpers for Site Manager models and managers."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import quote

from unifi_core.exceptions import UniFiValidationError

MAX_PAGE_SIZE = 500
_MAX_ID_LENGTH = 256
_UNSAFE_SEGMENT = re.compile(r"[/?#%\\\s\x00-\x1f\x7f]")

# Windows the API accepts for each interval, first entry the default.
DURATIONS: dict[str, tuple[str, ...]] = {"5m": ("24h",), "1h": ("7d", "30d")}


def page_params(page_size: int | None, next_token: str | None) -> list[tuple[str, str]]:
    """Query parameters for one page of a paged collection."""
    params: list[tuple[str, str]] = []
    if page_size is not None:
        if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= MAX_PAGE_SIZE:
            raise UniFiValidationError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        params.append(("pageSize", str(page_size)))
    if next_token is not None:
        if not isinstance(next_token, str) or not next_token.strip():
            raise UniFiValidationError("next_token must be the token returned by the previous page")
        params.append(("nextToken", next_token))
    return params


def rfc3339(value: Any, name: str) -> str:
    """Return ``value`` if it is an RFC 3339 timestamp with a UTC offset."""
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.tzinfo is not None:
            return value
    raise UniFiValidationError(f"{name} must be an RFC 3339 timestamp such as 2026-01-31T00:00:00Z")


def path_segment(value: Any, kind: str) -> str:
    """Return ``value`` percent-encoded for use as exactly one URL path segment.

    Site Manager ids are opaque and contain characters such as ``:``, so they
    are encoded rather than restricted to an alphabet. Separators, dot
    segments, existing percent-encoding and control characters are refused: an
    id must not be able to address a different resource. The rejected value is
    not echoed.
    """
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_ID_LENGTH
        or value in {".", ".."}
        or _UNSAFE_SEGMENT.search(value)
    ):
        raise UniFiValidationError(f"Invalid {kind} id")
    return quote(value, safe="")
