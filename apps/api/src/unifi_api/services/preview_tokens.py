"""Preview tokens for actions whose confirmed call must follow their own preview.

An action with a forcing risk class (``erases_data`` or ``reachability``)
executes only with a token from a preview of the same request: the same action,
controller, site and arguments, sent with the same API key. A token is single
use (spent whatever the outcome, so a refused confirm needs a fresh preview),
expires after :data:`TOKEN_TTL_SECONDS`, and lives in this process's memory
only, so a restart drops every outstanding token. These are the MCP servers'
preview-token rules; the API keeps its own store because it issues its own
previews.

A token proves the API produced a preview for this request. It does not prove
a person read it.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import Any

TOKEN_TTL_SECONDS = 300
# Bounds memory if a caller requests previews and never confirms them.
MAX_OUTSTANDING_TOKENS = 1024


class PreviewTokenRejected(Exception):
    """A confirmed call of a forced-preview action had no valid token from its own preview."""


def request_digest(*, tool_name: str, controller_id: str, site: str, key_id: str, args: Mapping[str, Any]) -> str:
    """Digest binding a token to one request: action, controller, site, API key and arguments."""
    canonical = json.dumps(
        [tool_name, controller_id, site, key_id, dict(args)],
        sort_keys=True,
        separators=(",", ":"),
        default=repr,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PreviewTokenStore:
    """In-memory, single-use, expiring tokens bound to a request digest."""

    def __init__(
        self,
        ttl_seconds: int = TOKEN_TTL_SECONDS,
        *,
        max_tokens: int = MAX_OUTSTANDING_TOKENS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self._max_tokens = max_tokens
        self._clock = clock
        self._tokens: OrderedDict[str, tuple[str, float]] = OrderedDict()

    def issue(self, digest: str) -> str:
        """Mint a token for *digest*; the oldest token is dropped when the store is full."""
        now = self._clock()
        self._prune(now)
        while len(self._tokens) >= self._max_tokens:
            self._tokens.popitem(last=False)
        token = secrets.token_urlsafe(32)
        self._tokens[token] = (digest, now + self.ttl_seconds)
        return token

    def redeem(self, token: str | None, digest: str) -> None:
        """Spend *token* for *digest*, or raise :class:`PreviewTokenRejected` saying why it is not valid."""
        if not token:
            raise PreviewTokenRejected(
                "This action requires a preview first: send it with confirm=false, then confirm with the "
                "preview_token from that response and the same arguments."
            )
        entry = self._tokens.pop(token, None)
        if entry is None:
            reason = "it is unknown or was already used"
        elif self._clock() >= entry[1]:
            reason = "it has expired"
        elif not secrets.compare_digest(entry[0], digest):
            reason = "it was issued for a different request"
        else:
            return
        raise PreviewTokenRejected(
            f"The preview_token was refused: {reason}. Preview the action again (confirm=false) and confirm "
            "with the new token and the same arguments."
        )

    def __len__(self) -> int:
        return len(self._tokens)

    def _prune(self, now: float) -> None:
        expired = [token for token, (_, expires_at) in self._tokens.items() if now >= expires_at]
        for token in expired:
            del self._tokens[token]
