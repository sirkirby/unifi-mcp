"""Preview tokens for actions whose confirmed call must follow their own preview.

The digest and the token rules are Core's (:mod:`unifi_core.targeting.preview`),
the same ones the MCP servers use: a token is bound to the action, its
arguments, the controller and site it runs on (the target) and the API key that
asked for the preview (the principal). It is single use (spent whatever the
outcome, so a refused confirm needs a fresh preview), expires after
:data:`TOKEN_TTL_SECONDS`, and lives in this process's memory only, so a
restart drops every outstanding token.

Each API key has its own bounded set of outstanding tokens, so one key that
asks for previews and never confirms them cannot push another key's tokens out.

Which actions need a token: an action with a forcing risk class
(``erases_data`` or ``reachability``) always does, and with more than one
controller configured every change does, so a preview for one controller can
never be confirmed on another.

A token proves the API produced a preview for this request. It does not prove
a person read it.
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from typing import Any

from unifi_core.targeting import Target
from unifi_core.targeting.preview import PreviewTokenStore as _CoreStore
from unifi_core.targeting.preview import request_digest as _core_request_digest

TOKEN_TTL_SECONDS = 300
# Outstanding tokens per API key; the oldest is dropped when a key exceeds it.
MAX_TOKENS_PER_KEY = 128
# API keys with outstanding tokens kept at once; the least recently used key's
# tokens are dropped beyond it. Keys are created by an administrator, so this is
# a memory bound, not a limit anyone reaches in use.
MAX_KEYS = 256


class PreviewTokenRejected(Exception):
    """A confirmed call that needs a preview token had no valid token from its own preview."""


def request_digest(*, tool_name: str, controller_id: str, site: str, key_id: str, args: Mapping[str, Any]) -> str:
    """Core's digest of one request: action and arguments, on this controller and site, for this API key.

    Raises:
        ValueError: An argument is not a plain JSON value.
    """
    return _core_request_digest(tool_name, args, target=Target(console=controller_id, site=site), principal=key_id)


class PreviewTokenStore:
    """Core token stores, one per API key."""

    def __init__(
        self,
        ttl_seconds: int = TOKEN_TTL_SECONDS,
        *,
        max_tokens_per_key: int = MAX_TOKENS_PER_KEY,
        max_keys: int = MAX_KEYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self._max_tokens_per_key = max_tokens_per_key
        self._max_keys = max_keys
        self._clock = clock
        self._stores: OrderedDict[str, _CoreStore] = OrderedDict()
        # Which key's set each token was issued in, and each key's tokens in
        # issue order. A key keeps at most as many entries as its set keeps
        # tokens and drops them with its set, so every token a set still holds
        # has its owner here: no key's issuing can push out another's.
        self._owners: dict[str, str] = {}
        self._issued: dict[str, deque[str]] = {}

    def _store(self, key_id: str) -> _CoreStore:
        store = self._stores.get(key_id)
        if store is None:
            while len(self._stores) >= self._max_keys:
                evicted, _ = self._stores.popitem(last=False)
                for token in self._issued.pop(evicted, ()):
                    self._owners.pop(token, None)
            store = _CoreStore(self.ttl_seconds, max_tokens=self._max_tokens_per_key, clock=self._clock)
            self._stores[key_id] = store
        self._stores.move_to_end(key_id)
        return store

    def issue(self, digest: str, *, key_id: str = "") -> str:
        """Mint a token for *digest* in *key_id*'s set."""
        token = self._store(key_id).issue(digest)
        issued = self._issued.setdefault(key_id, deque())
        issued.append(token)
        self._owners[token] = key_id
        # The set drops its oldest token past its bound; drop the same entry here.
        while len(issued) > self._max_tokens_per_key:
            self._owners.pop(issued.popleft(), None)
        return token

    def redeem(self, token: str | None, digest: str, *, key_id: str = "") -> None:
        """Spend *token* for *digest*, or raise :class:`PreviewTokenRejected` saying why it is not valid."""
        if not token:
            raise PreviewTokenRejected(
                "This action requires a preview first: send it with confirm=false, then confirm with the "
                "preview_token from that response and the same arguments."
            )
        # The token is spent in whichever key's set holds it: presented by another
        # key it is refused (the digest names the key) and still spent, as always.
        owner = self._owners.pop(token, None)
        if owner is not None and token in self._issued.get(owner, ()):
            self._issued[owner].remove(token)
        holder = self._stores.get(owner) if owner is not None else None
        reason = (holder or self._store(key_id)).redeem(token, digest)
        if reason is not None:
            raise PreviewTokenRejected(
                f"The preview_token was refused: {reason}. Preview the action again (confirm=false) and confirm "
                "with the new token and the same arguments."
            )

    def __len__(self) -> int:
        return sum(len(store) for store in self._stores.values())
