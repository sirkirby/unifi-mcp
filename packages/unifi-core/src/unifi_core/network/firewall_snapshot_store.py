"""Firewall snapshots held in memory between a change and its check.

A snapshot holds private network details, so the store never writes one to
disk: a snapshot lasts until it expires, is pushed out by newer ones, or the
process stops. Expiry is checked whenever the store is used, so an expired
snapshot can stay in memory until the next save or read; at most
``max_snapshots`` are ever held.

The store keeps its own copy of each snapshot and hands out copies, so a caller
changing a snapshot it saved or read cannot change the saved baseline.
"""

from __future__ import annotations

import secrets
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.network.models.firewall_snapshot import FirewallSnapshot

#: Snapshots one process keeps; saving another drops the oldest.
DEFAULT_MAX_SNAPSHOTS = 20
#: How long a snapshot is kept after it is saved.
DEFAULT_TTL_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class StoredFirewallSnapshot:
    """A saved snapshot, its ID and when the store lets it go."""

    snapshot_id: str
    snapshot: FirewallSnapshot
    kept_until: datetime


def _detached(stored: StoredFirewallSnapshot) -> StoredFirewallSnapshot:
    return StoredFirewallSnapshot(
        snapshot_id=stored.snapshot_id, snapshot=stored.snapshot.model_copy(deep=True), kept_until=stored.kept_until
    )


class FirewallSnapshotStore:
    """A bounded, expiring, in-memory store of firewall snapshots, keyed by a random ID."""

    def __init__(
        self,
        *,
        max_snapshots: int = DEFAULT_MAX_SNAPSHOTS,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_snapshots < 1:
            raise ValueError("max_snapshots must be at least 1")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._max = max_snapshots
        self._ttl = ttl_seconds
        self._clock = clock
        self._entries: OrderedDict[str, tuple[float, StoredFirewallSnapshot]] = OrderedDict()

    @property
    def max_snapshots(self) -> int:
        return self._max

    def save(self, snapshot: FirewallSnapshot) -> StoredFirewallSnapshot:
        """Keep ``snapshot`` and return it with its new ID, dropping expired and surplus snapshots."""
        self._drop_expired()
        snapshot_id = f"fws_{secrets.token_hex(8)}"
        kept_until = datetime.now(timezone.utc) + timedelta(seconds=self._ttl)
        stored = StoredFirewallSnapshot(
            snapshot_id=snapshot_id, snapshot=snapshot.model_copy(deep=True), kept_until=kept_until
        )
        self._entries[snapshot_id] = (self._clock() + self._ttl, stored)
        while len(self._entries) > self._max:
            self._entries.popitem(last=False)
        return _detached(stored)

    def get(self, snapshot_id: str) -> StoredFirewallSnapshot:
        """The snapshot saved under ``snapshot_id``.

        Raises:
            UniFiNotFoundError: No such snapshot: never saved, expired, pushed out
                by newer ones, or saved before the process restarted.
        """
        self._drop_expired()
        entry = self._entries.get(snapshot_id) if isinstance(snapshot_id, str) else None
        if entry is None:
            raise UniFiNotFoundError(
                "Firewall snapshot",
                str(snapshot_id),
                f"Firewall snapshot '{snapshot_id}' not found: it was never saved, it expired, newer snapshots "
                "pushed it out, or the server restarted since.",
            )
        return _detached(entry[1])

    def _drop_expired(self) -> None:
        now = self._clock()
        for snapshot_id in [key for key, (expires, _) in self._entries.items() if expires <= now]:
            del self._entries[snapshot_id]
