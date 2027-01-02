"""Credential management for UniFi Access.

Provides methods to query and manage access credentials (NFC cards, PINs,
mobile credentials) via the Access controller API.

All methods use the proxy session path since credential management is
not exposed by the py-unifi-access API client.

The console keeps each kind in its own place:
- ``nfcs/by_page`` -- NFC cards, in pages
- ``wallet_nfc`` -- Apple and Google wallet passes, in pages

PINs, faces and license plates are not read here.
"""

from __future__ import annotations

import itertools
import logging
from typing import Any, Dict, List

from unifi_core.access.managers.connection_manager import AccessConnectionManager, reconnects_on_demand
from unifi_core.access.models.credentials import from_card, from_wallet_pass
from unifi_core.exceptions import UniFiConnectionError, UniFiNotFoundError, UniFiOperationError, UniFiValidationError
from unifi_core.request_paths import object_id

logger = logging.getLogger(__name__)

_PAGE_SIZE = 100


@reconnects_on_demand
class CredentialManager:
    """Reads and mutates credential data from the Access controller."""

    def __init__(self, connection_manager: AccessConnectionManager) -> None:
        self._cm = connection_manager

    # ------------------------------------------------------------------
    # Read-only methods
    # ------------------------------------------------------------------

    async def list_credentials(self) -> List[Dict[str, Any]]:
        """Return every NFC card and wallet pass, by the field names of ``Credential``."""
        if not self._cm.has_proxy:
            raise self._cm.unavailable_error("No proxy session available for list_credentials")
        try:
            cards = [from_card(raw) for raw in await self._all_pages("nfcs/by_page")]
            passes = [from_wallet_pass(raw) for raw in await self._all_pages("wallet_nfc")]
        except UniFiConnectionError:
            raise
        except Exception as e:
            logger.error("Failed to list credentials: %s", e, exc_info=True)
            raise
        return [credential.model_dump() for credential in (*cards, *passes)]

    async def _all_pages(self, path: str) -> List[Dict[str, Any]]:
        """Read as many records as the console says there are.

        Its total decides, not an empty page: after a full last page ``wallet_nfc`` answers with every record again.
        """
        records: List[Dict[str, Any]] = []
        for page in itertools.count(1):
            reply = await self._cm.proxy_request("GET", f"{path}?page_num={page}&page_size={_PAGE_SIZE}")
            rows, total = self._cm.extract_data(reply), reply.get("total") if isinstance(reply, dict) else None
            if not isinstance(rows, list) or not isinstance(total, int):
                raise UniFiOperationError(f"The console did not answer {path} with a list of records and their total.")
            records += rows
            if len(records) >= total:
                return records
            if not rows:
                raise UniFiOperationError(
                    f"The console says {path} has {total} records, but gave {len(records)}. Ask again."
                )
        raise AssertionError("unreachable")

    async def get_credential(self, credential_id: str) -> Dict[str, Any]:
        """Return one NFC card or wallet pass."""
        if not credential_id:
            raise ValueError("credential_id is required")
        credential_id = object_id(credential_id, "credential")
        for credential in await self.list_credentials():
            if credential["id"] == credential_id:
                return credential
        raise UniFiNotFoundError("credential", credential_id)

    # ------------------------------------------------------------------
    # Mutation methods: refused, because the console has no address that does what they ask
    # ------------------------------------------------------------------

    async def create_credential(self, credential_type: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Refuse: adding a credential is only possible in UniFi Access."""
        if not credential_type:
            raise ValueError("credential_type is required")
        if not data:
            raise ValueError("credential data must not be empty")
        raise UniFiValidationError(
            "This server cannot add credentials. Nothing was changed. Add the card, PIN or pass in UniFi Access."
        )

    async def apply_create_credential(self, credential_type: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Refuse, like the preview."""
        return await self.create_credential(credential_type, data)

    async def revoke_credential(self, credential_id: str) -> Dict[str, Any]:
        """Refuse: taking a credential away is only possible in UniFi Access."""
        if not credential_id:
            raise ValueError("credential_id is required")
        object_id(credential_id, "credential")
        raise UniFiValidationError(
            "This server cannot revoke credentials. Nothing was changed. Take the card or pass away from the user in "
            "UniFi Access."
        )

    async def apply_revoke_credential(self, credential_id: str) -> Dict[str, Any]:
        """Refuse, like the preview."""
        return await self.revoke_credential(credential_id)
