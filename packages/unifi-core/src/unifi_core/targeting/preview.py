"""Preview tokens bound to the exact request a preview described, including where it runs.

One digest and one store for every surface that issues previews (the MCP
servers and the API server), so a token means the same thing everywhere: this
tool, these arguments, on this console and site, for this caller.

A token is single use (spent whatever the outcome, so a refused confirm needs a
fresh preview), expires after its TTL, and lives in the issuing process's memory
only, so a restart drops every outstanding token.

A token proves the surface produced a preview for this request. It does not
prove a person read it; that belongs to the client showing the preview.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel

from unifi_core.targeting.model import Target

__all__ = [
    "DIGEST_EXCLUDED_ARGUMENTS",
    "MAX_OUTSTANDING_TOKENS",
    "PreviewTokenStore",
    "request_digest",
]

# Arguments that steer the call rather than describe the change. ``console`` is
# carried by the target instead, which is resolved and canonical.
DIGEST_EXCLUDED_ARGUMENTS = frozenset({"confirm", "preview_token", "console"})
# Bounds memory if a caller requests previews and never confirms them.
MAX_OUTSTANDING_TOKENS = 1024


def request_digest(
    tool: str,
    arguments: Mapping[str, Any],
    *,
    target: Target | None,
    principal: str | None = None,
) -> str:
    """Digest of one request: tool, arguments, target and caller.

    ``target`` has no default: a caller states that a request is untargeted
    (``None``, single-console surfaces only) rather than forgetting it.
    Callers pass arguments with defaults applied, so leaving an argument out and
    sending its default value produce the same digest. ``principal`` is the
    caller's identity where the surface has one (the API key).

    Arguments must be plain JSON values: text keys, and strings, numbers,
    booleans, None, lists and mappings (a pydantic model is dumped as JSON
    first). Anything else is refused, so two different values can never share a
    digest through a lossy text form. The digest is a Python surface's own
    binding and is not part of the cross-runtime contract.

    Raises:
        ValueError: ``arguments`` names a console but no target was resolved
            for it, or holds a value that is not plain JSON.
    """
    if not isinstance(tool, str) or not tool:
        raise ValueError("tool must be a non-empty string")
    if target is not None and not isinstance(target, Target):
        raise ValueError("target must be a resolved Target or None")
    if not all(isinstance(key, str) for key in arguments):
        raise ValueError("argument names must be text")
    if target is None and "console" in arguments:
        raise ValueError("a request that names a console must be digested with its resolved target")
    payload = {key: _plain_json(value, key) for key, value in arguments.items() if key not in DIGEST_EXCLUDED_ARGUMENTS}
    canonical = json.dumps(
        {
            "v": 1,
            "tool": tool,
            "target": None if target is None else [target.console, target.site],
            "principal": principal,
            "args": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _plain_json(value: Any, where: object) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise ValueError(f"argument {where!s} has a mapping with non-text keys")
        return {key: _plain_json(item, where) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item, where) for item in value]
    raise ValueError(f"argument {where!s} is not a plain JSON value ({type(value).__name__})")


class PreviewTokenStore:
    """In-memory, single-use, expiring tokens bound to a request digest."""

    def __init__(
        self,
        ttl_seconds: int,
        *,
        max_tokens: int = MAX_OUTSTANDING_TOKENS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self.ttl_seconds = ttl_seconds
        self._max_tokens = max_tokens
        self._clock = clock
        self._tokens: OrderedDict[str, tuple[str, float]] = OrderedDict()

    def issue(self, digest: str) -> str:
        """Mint a token for *digest*. The oldest token is dropped when the store is full."""
        now = self._clock()
        self._prune(now)
        while len(self._tokens) >= self._max_tokens:
            self._tokens.popitem(last=False)
        token = secrets.token_urlsafe(32)
        self._tokens[token] = (digest, now + self.ttl_seconds)
        return token

    def redeem(self, token: str | None, digest: str) -> str | None:
        """Spend *token*. Returns None when it is valid for *digest*, else why it is not.

        A presented token is spent whatever the outcome, so a failed attempt
        needs a fresh preview.
        """
        if not isinstance(token, str) or not token:
            return "no token was sent"
        entry = self._tokens.pop(token, None)
        if entry is None:
            return "it is unknown or was already used"
        bound_digest, expires_at = entry
        if self._clock() >= expires_at:
            return "it has expired"
        if not secrets.compare_digest(bound_digest, digest):
            return "it was issued for a different request (tool, arguments, console or site)"
        return None

    def __len__(self) -> int:
        return len(self._tokens)

    def _prune(self, now: float) -> None:
        expired = [token for token, (_, expires_at) in self._tokens.items() if now >= expires_at]
        for token in expired:
            del self._tokens[token]
