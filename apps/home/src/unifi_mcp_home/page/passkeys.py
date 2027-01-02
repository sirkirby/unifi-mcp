"""Check what a browser signs with a passkey.

The browser signs a question only this home can have asked: its own random number together with what it is for and which
home it is for. The page puts in the home that its address names. So another home on the same relay cannot pass one of
these questions on as its own and use what its owner signs here.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from collections.abc import Callable, Sequence
from urllib.parse import urlsplit

from fido2.server import Fido2Server, reject_cross_origin
from fido2.utils import websafe_decode, websafe_encode
from fido2.webauthn import AttestedCredentialData, PublicKeyCredentialRpEntity

from unifi_mcp_home.page.devices import Device
from unifi_mcp_home.page.door import Refused

NAME = "UniFi MCP home"
# The page asks early, because a phone shows its passkeys only right after a tap.
NONCE_LASTS = 10 * 60

# It writes down which passkey was used.
logging.getLogger("fido2").disabled = True
logging.getLogger("fido2.server").disabled = True


def origin_of(relay: str) -> str:
    """The relay's address as a browser names it."""
    return f"https://{urlsplit(relay).netloc.lower().removesuffix(':443')}"


class Passkeys:
    """For one connection to the relay: a question asked over another one is no longer good."""

    def __init__(self, relay: str, home_id: str, now: Callable[[], float] = time.monotonic) -> None:
        origin = origin_of(relay)
        self._server = Fido2Server(
            PublicKeyCredentialRpEntity(name=NAME, id=urlsplit(origin).hostname),
            verify_origin=lambda given: given == origin,
            verify_top_origin=reject_cross_origin,
        )
        self._home_id, self._now = home_id, now
        self._key = secrets.token_bytes(32)
        self._used: dict[str, float] = {}

    def nonce(self) -> str:
        """A new question. It says itself when it was asked, so strangers who ask for many fill nothing here."""
        body = secrets.token_bytes(16) + int(self._now()).to_bytes(8)
        return websafe_encode(body + self._sign(body))

    def new(self, nonce: str, answer: dict) -> AttestedCredentialData:
        """The passkey a device made just now."""
        return self._checked("add", nonce, lambda state: self._server.register_complete(state, answer)).credential_data

    def known(self, nonce: str, answer: dict, devices: Sequence[Device]) -> Device:
        """The device that signed in."""
        passkeys = [one.passkey for one in devices]
        used = self._checked(
            "sign-in", nonce, lambda state: self._server.authenticate_complete(state, passkeys, answer)
        )
        return next(one for one in devices if one.passkey == used)

    def _sign(self, body: bytes) -> bytes:
        return hmac.digest(self._key, body, "sha256")

    def _checked[T](self, purpose: str, nonce: str, check: Callable[[dict], T]) -> T:
        asked = self._asked(nonce)
        if asked is None:
            raise Refused("That took too long. Try again.")
        signed = hashlib.sha256(f"unifi-mcp-home|{purpose}|{self._home_id}|{nonce}".encode()).digest()
        state = {
            "challenge": websafe_encode(signed),
            "user_verification": "required",
            "allowed_algorithms": [one.alg for one in self._server.allowed_algorithms],
        }
        try:
            checked = check(state)
        except Exception:
            # Anyone can send anything here, and the library says in many ways that it does not fit.
            raise Refused(
                "This passkey does not open this home. If the device was removed, add it again on the page at home."
                if purpose == "sign-in"
                else "The passkey this device made cannot be used. Try again, or use another browser."
            ) from None
        now = self._now()
        self._used = {one: until for one, until in self._used.items() if until > now} | {nonce: asked + NONCE_LASTS}
        return checked

    def _asked(self, nonce: str) -> float | None:
        """When this question was asked, if it was asked here and can still be answered."""
        try:
            given = websafe_decode(nonce)
        except (ValueError, TypeError):
            return None
        body, mark = given[:24], given[24:]
        # Written in another way, the same one could be used again.
        if not hmac.compare_digest(mark, self._sign(body)) or websafe_encode(given) != nonce or nonce in self._used:
            return None
        asked = int.from_bytes(body[16:])
        return asked if self._now() < asked + NONCE_LASTS else None
