"""Which failures of a lookup an action caller is told about in core's own words.

A core error's text can quote the controller or the submitted values, so the
default answer is general and the detail goes to the audit log. Listed here are
the errors whose text is fixed in core and says what to do about it.
"""

from __future__ import annotations

from collections.abc import Mapping

from unifi_core.exceptions import UniFiAuthError, UniFiMalformedResponseError, UniFiValidationError
from unifi_core.network.managers.stats_manager import (
    AnomaliesUnavailableError,
    PortHistoryUnavailableError,
    StatsPermissionError,
    StatsWindowError,
)

from unifi_api.services.managers import ControllerLoginRefused

ACCESS_TOKEN_NEEDED = (
    "Access visitors need a UniFi Access API token with visitor access, and this controller has no working one. "
    "Make one in UniFi Access and set it as access_api_token via PATCH /v1/controllers/{id} "
    "(or the Controllers tab in the admin UI)."
)
_VISITOR_READS = ("access_list_visitors", "access_get_visitor")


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
    if tool_name in _VISITOR_READS and isinstance(error, (UniFiAuthError, ControllerLoginRefused)):
        return ReadUnavailable(UniFiAuthError(ACCESS_TOKEN_NEEDED))  # Core's text can quote the controller.
    if isinstance(error, (*_FIXED_TEXT_ERRORS, *_FIXED_TEXT_ERRORS_BY_TOOL.get(tool_name, ()))):
        return ReadUnavailable(error)
    return None
