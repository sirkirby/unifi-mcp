"""Strawberry types for access/credentials.

Phase 6 PR4 Task B migration target. The single read serializer
(``CredentialSerializer``) maps to one Strawberry class:

- ``Credential`` — access_list_credentials + access_get_credential

Resource-registered (LIST + DETAIL paths). Mutation acks
(``access_create_credential`` / ``access_revoke_credential``) stay in
``serializers/access/credentials.py``; the API action path dispatches to
the manager mutation methods and serializes their dict acknowledgements.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import strawberry
from unifi_core.redaction import redact_value


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    raw = getattr(obj, "raw", None)
    if isinstance(raw, dict):
        return raw.get(key, default)
    return getattr(obj, key, default)


@strawberry.type(description="A UniFi Access credential: an NFC card or a mobile wallet pass.")
class Credential:
    """Mirrors ``CredentialSerializer.serialize`` projection byte-for-byte."""

    id: strawberry.ID | None
    user_id: str | None
    user_name: str | None
    name: str | None
    display_id: str | None
    type: str | None
    status: str | None
    expiry: str | None
    last_used: str | None
    token: str | None
    pin_code: str | None

    # Context for relationship edges — NOT in SDL, NOT in to_dict().
    _controller_id: strawberry.Private[str | None] = None

    @classmethod
    def render_hint(cls, kind: str) -> dict:
        return {
            "kind": kind,
            "primary_key": "id",
            "display_columns": ["user_name", "type", "status", "last_used"],
        }

    @classmethod
    def from_manager_output(cls, obj: Any, *, redact_sensitive: bool = True) -> "Credential":
        return cls(
            id=_get(obj, "id"),
            user_id=_get(obj, "user_id"),
            user_name=_get(obj, "user_name"),
            name=_get(obj, "name"),
            display_id=_get(obj, "display_id"),
            type=_get(obj, "type"),
            status=_get(obj, "status"),
            expiry=_get(obj, "expiry"),
            last_used=_get(obj, "last_used"),
            token=redact_value("token", _get(obj, "token"), redact_sensitive=redact_sensitive),
            pin_code=redact_value("pin_code", _get(obj, "pin_code"), redact_sensitive=redact_sensitive),
        )

    def to_dict(self) -> dict:
        out = asdict(self)
        return {k: v for k, v in out.items() if not k.startswith("_") and not callable(v)}
