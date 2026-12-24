"""Which failures of a lookup an action caller is told about in core's own words.

A core error's text can quote the controller or the submitted values, so the
default answer is general and the detail goes to the audit log. Listed here are
the errors whose text is fixed in core and says what to do about it.
"""

from __future__ import annotations

from collections.abc import Mapping

from unifi_core.exceptions import UniFiMalformedResponseError, UniFiValidationError
from unifi_core.network.managers.stats_manager import (
    AnomaliesUnavailableError,
    PortHistoryUnavailableError,
    StatsPermissionError,
    StatsWindowError,
)


class ReadUnavailable(Exception):
    """A lookup that cannot be answered; the message is fixed text and safe for the caller."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(str(cause))
        self.error_kind = type(cause).__name__


# Fixed text wherever they are raised.
_FIXED_TEXT_ERRORS: tuple[type[Exception], ...] = (
    AnomaliesUnavailableError,
    PortHistoryUnavailableError,
    StatsPermissionError,
    StatsWindowError,
)

# General classes that other lookups raise with controller text: only for the
# tools whose every such message in core is fixed.
_FIXED_TEXT_ERRORS_BY_TOOL: Mapping[str, tuple[type[Exception], ...]] = {
    "unifi_get_port_stats": (UniFiMalformedResponseError, UniFiValidationError),
}


def explained(tool_name: str, error: Exception) -> ReadUnavailable | None:
    """``error`` as something the caller may read, or ``None`` when its text may not leave the audit log."""
    if isinstance(error, (*_FIXED_TEXT_ERRORS, *_FIXED_TEXT_ERRORS_BY_TOOL.get(tool_name, ()))):
        return ReadUnavailable(error)
    return None
