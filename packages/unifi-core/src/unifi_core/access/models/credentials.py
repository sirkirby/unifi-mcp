"""Shared field model for Access credentials (read + create).

Mirrors the Strawberry type in
``unifi_api.graphql.types.access.credentials``.

- ``Credential`` — access_list_credentials + access_get_credential +
  access_create_credential (mutable fields only)

Factory helpers:
- ``from_controller``      — normalise the raw manager dict → Credential
- ``to_controller_create`` — translate a Credential → manager create payload

``MUTABLE_FIELDS`` drives the cross-layer symmetry test: the Strawberry
type must expose every field listed here.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from pydantic import Field

from unifi_core.core_model import CoreModel

# ---------------------------------------------------------------------------
# Pydantic domain model
# ---------------------------------------------------------------------------


class Credential(CoreModel):
    """Canonical Access credential model (read + mutable create fields)."""

    # --- read-only ---
    id: Optional[str] = Field(
        default=None,
        description="Stable ID of this credential in our answers; it does not reveal the card's token",
        json_schema_extra={"mutable": False},
    )
    display_id: Optional[str] = Field(
        default=None,
        description="Card ID as UniFi Access shows it",
        json_schema_extra={"mutable": False},
    )
    name: Optional[str] = Field(
        default=None,
        description="Name given to the card or pass",
        json_schema_extra={"mutable": False},
    )
    user_name: Optional[str] = Field(
        default=None,
        description="Name of the user it is assigned to; missing when it is assigned to nobody",
        json_schema_extra={"mutable": False},
    )
    status: Optional[str] = Field(
        default=None,
        description="Status in the console's words: assigned for a card in use, ACTIVE or INACTIVE for a wallet pass",
        json_schema_extra={"mutable": False},
    )
    expiry: Optional[str] = Field(
        default=None,
        description="When a wallet pass expires (ISO 8601); cards do not expire",
        json_schema_extra={"mutable": False},
    )
    last_used: Optional[str] = Field(
        default=None,
        description="When it was last active (ISO 8601)",
        json_schema_extra={"mutable": False},
    )

    # --- mutable (accepted by create) ---
    type: Optional[str] = Field(
        default=None,
        description="Credential type: nfc (card), mobile (wallet pass) or pin",
    )
    user_id: Optional[str] = Field(
        default=None,
        description="UUID of the user this credential is assigned to",
    )
    token: Optional[str] = Field(
        default=None,
        description="NFC token value (NFC credentials only)",
    )
    pin_code: Optional[str] = Field(
        default=None,
        description="PIN code value (PIN credentials only)",
    )


# ---------------------------------------------------------------------------
# Field sets
# ---------------------------------------------------------------------------

MUTABLE_FIELDS: frozenset[str] = frozenset(
    name for name, field in Credential.model_fields.items() if (field.json_schema_extra or {}).get("mutable", True)
)

READ_ONLY_FIELDS: frozenset[str] = frozenset(
    name
    for name, field in Credential.model_fields.items()
    if (field.json_schema_extra or {}).get("mutable", True) is False
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


# ---------------------------------------------------------------------------
# Public factory helpers
# ---------------------------------------------------------------------------


def from_card(raw: Dict[str, Any]) -> Credential:
    """Build a Credential from an NFC card as the console stores it."""
    user = raw["user"] if isinstance(raw.get("user"), dict) else {}
    token = raw["token"]
    return Credential(
        id=hashlib.sha256(token.encode()).hexdigest()[:32],  # The console knows a card only by its secret token.
        display_id=raw.get("display_id") or None,
        name=raw.get("alias") or raw.get("note") or None,
        type="nfc",
        status=raw.get("card_status") or None,
        user_id=raw.get("user_id") or None,
        user_name=user.get("name") or None,
        last_used=_epoch_to_iso(raw.get("last_activity")),
        token=token,
    )


def from_wallet_pass(raw: Dict[str, Any]) -> Credential:
    """Build a Credential from an Apple or Google wallet pass as the console stores it."""
    return Credential(
        id=raw["unique_id"],
        display_id=raw.get("card_id") or None,
        name=raw.get("card_name") or None,
        type="mobile",
        status=raw.get("status") or None,
        user_id=raw.get("user_id") or None,
        user_name=raw.get("user_name") or None,
        expiry=raw.get("expired_at") or None,
        last_used=raw.get("last_activity") or None,
    )


def _epoch_to_iso(value: Any) -> Optional[str]:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def from_controller(raw: Any) -> Credential:
    """Build a Credential from what ``CredentialManager`` returns.

    Coalesces:
    - ``last_used`` / ``last_used_at`` → ``last_used``
    - ``expiry`` / ``expires_at`` → ``expiry``

    Secrets (``token``, ``pin_code``) are carried verbatim — redaction is a
    response-boundary concern applied by the serving surface, not the domain
    model.
    """
    last_used = _get(raw, "last_used") or _get(raw, "last_used_at")
    expiry = _get(raw, "expiry") or _get(raw, "expires_at")
    return Credential(
        id=_get(raw, "id"),
        display_id=_get(raw, "display_id"),
        name=_get(raw, "name"),
        user_name=_get(raw, "user_name"),
        status=_get(raw, "status"),
        expiry=expiry,
        last_used=last_used,
        type=_get(raw, "type"),
        user_id=_get(raw, "user_id"),
        token=_get(raw, "token"),
        pin_code=_get(raw, "pin_code"),
    )


def to_controller_create(model: Credential) -> Dict[str, Any]:
    """Produce the payload for ``apply_create_credential(credential_type, data)``.

    The manager signature is ``apply_create_credential(credential_type, data)``
    where it builds ``{"type": credential_type, **data}`` before posting.
    We therefore return a dict that separates ``type`` (passed as the first
    positional arg) from the ``data`` dict — callers should unpack as:

        payload = to_controller_create(model)
        await mgr.apply_create_credential(payload["credential_type"], payload["data"])
    """
    data: Dict[str, Any] = {}
    if model.user_id is not None:
        data["user_id"] = model.user_id
    if model.token is not None:
        data["token"] = model.token
    if model.pin_code is not None:
        data["pin_code"] = model.pin_code
    return {
        "credential_type": model.type,
        "data": data,
    }
