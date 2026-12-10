"""Keep console addresses out of what the Access SDK logs.

The Access SDK (``unifi_access_api``) puts its host in some log lines, such as
"SSL certificate verification disabled for https://<host>:12445" at WARNING
whenever certificate checks are off, and connection errors that quote the
address. The server's own logs name a console by its handle and never by its
address, so a filter on the SDK's loggers rewrites each record before any
handler sees it: every configured console address becomes ``<console>`` (or
``<console 'handle'>`` when several consoles are configured).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping

__all__ = ["SDK_LOGGERS", "ConsoleAddressFilter", "install_console_address_filter"]

SDK_LOGGERS = ("unifi_access_api.client", "unifi_access_api.websocket")


class ConsoleAddressFilter(logging.Filter):
    """Rewrites a record so every known console address reads as the console's label."""

    def __init__(self, labels: Mapping[str, str]) -> None:
        super().__init__()
        hosts = sorted((host for host in labels if host), key=len, reverse=True)
        self._labels = {host.lower(): labels[host] for host in hosts}
        self._pattern = re.compile("|".join(re.escape(host) for host in hosts), re.IGNORECASE) if hosts else None

    def _scrub(self, text: str) -> str:
        if self._pattern is None:
            return text
        return self._pattern.sub(lambda match: self._labels[match.group(0).lower()], text)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # A malformed record is left for logging to report.
            return True
        scrubbed = self._scrub(message)
        if scrubbed != message:
            record.msg, record.args = scrubbed, ()
        if record.exc_info and not record.exc_text:
            # Formatters reuse exc_text, so the traceback is printed scrubbed too.
            record.exc_text = self._scrub(logging.Formatter().formatException(record.exc_info))
        return True


def install_console_address_filter(consoles: Mapping[str, str | None]) -> ConsoleAddressFilter:
    """Filter the SDK's loggers for *consoles*, a map of console address to handle (``None`` with one console).

    Replaces a filter installed before, so calling it again is safe.
    """
    handles_by_host: dict[str, set[str | None]] = {}
    for host, handle in consoles.items():
        if host:
            handles_by_host.setdefault(host.lower(), set()).add(handle)
    labels = {
        host: f"<console {next(iter(handles))!r}>" if len(handles) == 1 and None not in handles else "<console>"
        for host, handles in handles_by_host.items()
    }
    address_filter = ConsoleAddressFilter(labels)
    for name in SDK_LOGGERS:
        sdk_logger = logging.getLogger(name)
        for old in [f for f in sdk_logger.filters if isinstance(f, ConsoleAddressFilter)]:
            sdk_logger.removeFilter(old)
        sdk_logger.addFilter(address_filter)
    return address_filter
