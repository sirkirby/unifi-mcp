"""Read selected kernel and networkd evidence from a local UniFi OS archive.

Never extract a member, run a command, or return log text. Kernel rotations
and the system journal overlap, so each has its own coverage and counters.
"""

from __future__ import annotations

import gzip
import os
import re
import stat
import sys
import tarfile
import zlib
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, BinaryIO, Literal

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

from unifi_core.exceptions import UniFiValidationError

_MAX_ARCHIVE = 256 * 1024**2
_MAX_UNPACKED = 1024**3
_MAX_LOGS = 256 * 1024**2
_MAX_LINE = 64 * 1024
_MAX_MEMBERS = 20000
_LOG = re.compile(
    r"(?:support-[^/]+/)?system/(?:systemd/(?P<journal>journalctl-all)|"
    r"var/log/kern\.log(?:\.(?P<rotation>[0-9]{1,4}))?(?:\.(?:gz|zst))?)"
)
_BOOT = re.compile(rb"-- (?:Boot [0-9a-fA-F]{32}|Reboot) --")
_KERNEL_BOOT = re.compile(rb"kernel:\s+(?:\[\s*\d+\.\d+\]\s+)?Linux version ")
_TIMESTAMP = re.compile(rb"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)) ")
Boot = Literal["all", "latest", "previous"]


@dataclass
class _Counts:
    transmit_timeouts: int = 0
    driver_resets: int = 0
    carrier_lost: int = 0
    carrier_gained: int = 0
    link_down: int = 0
    uncompleted_tx: int = 0


@dataclass
class _Span:
    """Part of one boot. Coverage is independent of interface and time filters."""

    boundary: bool = False
    first: datetime | None = None
    last: datetime | None = None
    counts: _Counts = field(default_factory=_Counts)

    def observe(self, at: datetime) -> None:
        if self.first is None or at < self.first:
            self.first = at
        if self.last is None or at > self.last:
            self.last = at

    def merge(self, other: _Span) -> None:
        if other.first and other.last:
            self.observe(other.first)
            self.observe(other.last)
            for key, count in asdict(other.counts).items():
                setattr(self.counts, key, getattr(self.counts, key) + count)


def _time(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    raise UniFiValidationError("Use ISO 8601 timestamps with a UTC offset.") from None


class _BoundedArchive(gzip.GzipFile):
    def read(self, size: int = -1) -> bytes:
        if size < 0 or self.tell() + size > _MAX_UNPACKED:
            raise UniFiValidationError("Support archive exceeds the decompression limit.")
        return super().read(size)


def _scan(
    stream: BinaryIO,
    journal: bool,
    device: re.Pattern[bytes],
    start: datetime | None,
    end: datetime | None,
    budget: int,
) -> tuple[list[_Span], int]:
    spans = [_Span()]
    while line := stream.readline(_MAX_LINE + 1):
        budget -= len(line)
        if budget < 0 or len(line) > _MAX_LINE:
            raise UniFiValidationError("Support logs exceed the scan limits.")
        if len(spans) > 1024:
            raise UniFiValidationError("Too many support log boot boundaries.")
        if journal and _BOOT.fullmatch(line.strip()):
            spans.append(_Span(boundary=True))
            continue
        stamp = _TIMESTAMP.match(line)
        if not stamp:
            continue
        at = _time(stamp[1].decode("ascii"))
        assert at is not None
        message = line[stamp.end() :]
        if not journal:
            # kern.log includes the hostname. journalctl-all omits it.
            message = message.partition(b" ")[2]
            if _KERNEL_BOOT.match(message):
                spans.append(_Span(boundary=True))
        span = spans[-1]
        span.observe(at)
        if (start and at < start) or (end and at >= end):
            continue
        if not (message.startswith(b"kernel: ") or message.startswith(b"systemd-networkd[")):
            continue
        match = device.search(message)
        if not match:
            continue
        detail = message[match.end() :]
        if message.startswith(b"systemd-networkd["):
            if detail.startswith(b": Lost carrier"):
                span.counts.carrier_lost += 1
            elif detail.startswith(b": Gained carrier"):
                span.counts.carrier_gained += 1
        elif b"NETDEV WATCHDOG" in message and b"transmit queue" in message and b"timed out" in message:
            span.counts.transmit_timeouts += 1
        elif b"reset_task restarting interface" in detail:
            span.counts.driver_resets += 1
        elif b"free uncompleted tx skb" in detail:
            span.counts.uncompleted_tx += 1
        elif b"link down" in detail.lower():
            span.counts.link_down += 1
    return spans, budget


def _read_logs(
    archive: tarfile.TarFile,
    device: re.Pattern[bytes],
    start: datetime | None,
    end: datetime | None,
) -> dict[str, dict[int, list[_Span]]]:
    logs: dict[str, dict[int, list[_Span]]] = {"kernel": {}, "journal": {}}
    budget = _MAX_LOGS
    for index, member in enumerate(archive):
        if index >= _MAX_MEMBERS:
            raise UniFiValidationError("Too many support archive members.")
        match = _LOG.fullmatch(member.name.removeprefix("./"))
        if not match:
            continue
        journal = bool(match["journal"])
        source = logs["journal" if journal else "kernel"]
        rotation = int(match["rotation"] or 0)
        if not member.isfile() or member.issparse() or rotation in source:
            raise UniFiValidationError("Expected unique, regular support logs.")
        with ExitStack() as stack:
            stream = stack.enter_context(archive.extractfile(member))
            if member.name.endswith(".zst"):
                stream = stack.enter_context(
                    zstd.ZstdFile(stream, options={zstd.DecompressionParameter.window_log_max: 25})
                )
            elif member.name.endswith(".gz"):
                stream = stack.enter_context(gzip.GzipFile(fileobj=stream))
            source[rotation], budget = _scan(stream, journal, device, start, end, budget)
    return logs


def _summary(
    rotations: dict[int, list[_Span]], boot: Boot, start: datetime | None, end: datetime | None
) -> dict[str, Any]:
    # Tar order is arbitrary. A boot can span several kernel log rotations.
    boots: list[_Span] = []
    for index in sorted(rotations, reverse=True):
        for part in rotations[index]:
            if not boots or part.boundary:
                boots.append(_Span(boundary=part.boundary))
            boots[-1].merge(part)
    boots = [span for span in boots if span.first]
    coverage = {
        "retained_from": min(span.first for span in boots).isoformat() if boots else None,
        "retained_to": max(span.last for span in boots).isoformat() if boots else None,
    }
    bounded = any(span.boundary for span in boots)
    if boot == "all":
        selected = boots
    elif bounded and (boot == "latest" or len(boots) >= 2):
        selected = [boots[-1 if boot == "latest" else -2]]
    else:
        selected = []
    total = _Span()
    for span in selected:
        total.merge(span)
    overlaps = any((not start or span.last >= start) and (not end or span.first < end) for span in selected)
    return {
        **coverage,
        "boot_boundary_observed": bounded,
        "selected_from": total.first.isoformat() if total.first else None,
        "selected_to": total.last.isoformat() if total.last else None,
        "counts": asdict(total.counts) if overlaps else None,
    }


def summarize_support_file(
    path: str,
    interface: str,
    boot: Boot = "all",
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Summarize an operator-selected local file, with an inclusive start and exclusive end."""
    if not path or not os.path.isabs(path) or not path.endswith((".tgz", ".tar.gz")):
        raise UniFiValidationError("Configure an absolute local .tgz or .tar.gz support file.")
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,14}", interface) or boot not in ("all", "previous", "latest"):
        raise UniFiValidationError("Invalid interface or boot selection.")
    lower, upper = _time(start), _time(end)
    if lower and upper and lower >= upper:
        raise UniFiValidationError("start must precede end.")
    device = re.compile(rb"(?<![\w.-])" + re.escape(interface.encode("ascii")) + rb"(?=[: ])")
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise UniFiValidationError("Select a regular local support file.")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as raw:
            info = os.fstat(raw.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_ARCHIVE:
                raise UniFiValidationError("Expected a regular support archive up to 256 MiB.")
            with (
                _BoundedArchive(fileobj=raw, mode="rb") as data,
                tarfile.open(fileobj=data, mode="r|", stream=True) as archive,
            ):
                logs = _read_logs(archive, device, lower, upper)
    except UniFiValidationError:
        raise
    except (OSError, ValueError, EOFError, tarfile.TarError, zstd.ZstdError, zlib.error):
        raise UniFiValidationError("Cannot read the selected UniFi OS support archive.") from None
    return {
        "interface": interface,
        "boot": boot,
        "start": lower.isoformat() if lower else None,
        "end": upper.isoformat() if upper else None,
        "sources": {name: _summary(parts, boot, lower, upper) for name, parts in logs.items()},
        "note": "Counts are matching log lines. Sources overlap. Do not add them. Retained ranges may contain gaps. "
        "Null counts mean no observed coverage for the selected boot and time window.",
    }
