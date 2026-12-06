"""Path-segment validation helpers for UniFi Access managers."""

from __future__ import annotations

import re
from typing import Any

# Access entity identifiers (UUIDs, alphanumeric IDs, underscores, hyphens).
# Dots, slashes, percent signs, whitespace, control characters, and
# query/fragment delimiters are deliberately excluded.
_SAFE_PATH_SEGMENT_RE = re.compile(r"[A-Za-z0-9_-]+")


def validate_path_segment(value: Any, *, field_name: str = "id") -> str:
    """Validate that an identifier is a safe, single URL path segment.

    Rejects non-strings, empty or whitespace-only strings, path traversal
    sequences (``..``), path separators (``/``, ``\\``), percent-encoding
    (``%``), query/fragment delimiters (``?``, ``#``), whitespace, null bytes,
    and control characters. Never echoes the rejected value in error text.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} is required and must be a non-empty string.")
    if not _SAFE_PATH_SEGMENT_RE.fullmatch(value):
        raise ValueError(f"Invalid {field_name}: contains unsafe characters or path traversal sequences.")
    return value
