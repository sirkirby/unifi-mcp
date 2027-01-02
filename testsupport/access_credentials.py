"""NFC cards and wallet passes, as a real Access console (4.4) lists them."""

from __future__ import annotations

import hashlib
from typing import Any

from fake_controller import Paged

ALEX, SAM = "user-alex", "user-sam"


def card(number: int, user: str = "", name: str = "") -> dict[str, Any]:
    """An NFC card; without a user it is a spare one."""
    return {
        "note": f"{number}",
        "alias": f"Card {number}",
        "token": hashlib.sha256(f"card {number}".encode()).hexdigest(),
        "display_id": f"{number:06d}",
        "status": 1,
        "card_type": "ua_card",
        "card_status": "assigned" if user else "pending",
        "nfc_id": f"04{number:012X}",
        "user_id": user,
        "user_type": "USER" if user else "",
        "user": {"user_id": user, "name": name, "status": "ACTIVE"} if user else None,
        "last_activity": 1767200000 if user else 0,
    }


def wallet_pass(number: int, user: str = "", name: str = "") -> dict[str, Any]:
    """A wallet pass; the console leaves the dates out while nobody has it."""
    record = {
        "unique_id": f"pass-{number}",
        "card_id": f"0000-0000-0000-{number:04d}",
        "card_name": "",
        "status": "ACTIVE" if user else "INACTIVE",
        "user_id": user,
        "user_name": name,
        "wallet_nfc_type": "wallet_nfc_apple",
        "bundles": [{"bundle_id": "b", "access_token": "pass-secret"}],
    }
    if user:
        record |= {"expired_at": "2027-06-01T00:00:00Z", "last_activity": "2027-01-01T08:00:00Z"}
    return record


class AccessCredentials:
    """Answers the credential requests of one console; pass ``reply`` to ``FakeController.access_reply``."""

    def __init__(self, cards: list[dict[str, Any]], passes: list[dict[str, Any]]) -> None:
        self.changes: list[tuple[str, str]] = []
        self.lists = {"nfcs/by_page": Paged(cards), "wallet_nfc": Paged(passes)}
        self.lists["wallet_nfc"].starts_over = True

    def reply(self, method: str, path: str, body: Any) -> Any:
        if method != "GET":
            self.changes.append((method, path))
            raise LookupError(path)
        return self.lists[path]
