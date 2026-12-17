"""Shared validation helpers for Protect model/tool boundaries."""

from __future__ import annotations

from datetime import datetime, timezone


def require_non_empty_actions(actions: object) -> None:
    """Reject action lists that would create UI-unopenable alarm rules."""
    if not isinstance(actions, list) or len(actions) == 0:
        raise ValueError(
            "actions must be a non-empty list. Protect accepts rules with no actions, "
            "but the resulting rule cannot be opened in the Protect UI."
        )


def parse_snapshot_timestamp(value: object, *, include_image: bool) -> datetime:
    """Parse a historical snapshot ``timestamp`` into a UTC datetime.

    Accepts ISO 8601 and reads a time without an offset as UTC. Raises
    ValueError for an unparseable or future time, and when ``include_image``
    is false: the snapshot resource URI serves only the live image. The
    messages never quote the submitted value.
    """
    try:
        parsed = datetime.fromisoformat(value.strip())  # type: ignore[union-attr]
        # A time at the edge of the supported range overflows when its offset is applied.
        parsed = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError, OverflowError):
        parsed = None
    if parsed is None:
        # Raised outside the handler: the parser's error quotes the value.
        raise ValueError(
            "invalid timestamp: expected ISO 8601, e.g. '2026-01-15T14:30:00Z' "
            "(a time without an offset is read as UTC)."
        )
    if parsed > datetime.now(timezone.utc):
        raise ValueError("timestamp is in the future; a historical snapshot needs a past time.")
    if not include_image:
        raise ValueError("timestamp requires include_image=true; the snapshot resource URI serves only the live image.")
    return parsed
