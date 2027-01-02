"""Secrets that a setting points to instead of holding, and when they are read.

``<VAR>_FILE`` names a file, ``<VAR>_COMMAND`` a program and ``<VAR>_REF`` an address in the person's vault. A file is
read at startup. A vault is read when the server connects, so that one that does not answer right now delays the
connection and not the server. A program runs at startup, or for a server that connects on demand when the first tool
needs the console: it can ask the person, who should be asked when they need it and not whenever a server starts.
"""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import logging
import threading
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TypeVar

from unifi_core.late_secrets import LateSecrets, SecretNotReadError
from unifi_core.vault import Item, ItemField, Secret, Vault, VaultError, VaultRefusedError, read_secrets, scheme_of

logger = logging.getLogger(__name__)

Answer = TypeVar("Answer")

TOKEN = "UNIFI_ONEPASSWORD_TOKEN"
REFERENCE = "_REF"
COMMAND = "_COMMAND"

# Distinct from the generic 1 (used for missing credentials) so a client that
# supervises the process can tell "secret unavailable" from "misconfigured".
EXIT_SECRET_UNRESOLVED = 6


class SecretUnresolved(SystemExit):
    """A credential source does not work. At startup it ends the process with :data:`EXIT_SECRET_UNRESOLVED`."""

    def __init__(self, message: str) -> None:
        super().__init__(EXIT_SECRET_UNRESOLVED)
        self.message = message
        """Names the setting and never a value."""


class Stop:
    """Ends a program from another thread, also one that is only just starting."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._end: Callable[[], object] | None = None
        self.asked = False

    def ask(self) -> None:
        with self._lock:
            self.asked = True
            if self._end is not None:
                self._end()

    def watch(self, end: Callable[[], object] | None) -> None:
        """*end* ends the program that runs now; ``None`` once it is over."""
        with self._lock:
            self._end = end
            if self.asked and end is not None:
                end()


@dataclass(frozen=True)
class PointedSecret:
    """One setting that says where a secret is."""

    var: str
    raw: str = field(repr=False)
    suffix: str
    read: Callable[[logging.Logger, Stop], str] = field(repr=False, compare=False)
    """Its one line, or a :class:`SecretUnresolved`."""

    def is_late(self, on_demand: bool) -> bool:
        """Whether it is read when connecting, for a server that connects *on_demand* or at startup."""
        return self.suffix == REFERENCE or (on_demand and self.suffix == COMMAND)


Token = str | PointedSecret | None


def check_reference(var: str, raw: str, token: Token) -> str | None:
    """What is wrong with an address that can never be read here, or ``None``. Never quotes the address."""
    # A vault, an item, perhaps a section, and a field.
    parts = raw.removeprefix("op://").split("/")
    if scheme_of(raw) != "op" or len(parts) not in (3, 4) or not all(part.strip() for part in parts):
        return f"{var} is not a complete address in 1Password. It looks like op://vault/item/field."
    if token is None:
        return f"{var} needs a 1Password service account. Set {TOKEN} to its token, or {TOKEN}_FILE or {TOKEN}_COMMAND."
    return support_missing(var)


def support_missing(var: str) -> str | None:
    """Why *var* cannot work on this installation, or ``None``."""
    if importlib.util.find_spec("onepassword") is not None:
        return None
    return (
        f"{var} needs 1Password support, which is not installed. Our images have it; elsewhere install this server "
        'with its "onepassword" extra, for example uvx "unifi-network-mcp[onepassword]".'
    )


def _onepassword(token: str) -> Vault:
    from unifi_core.vault.onepassword import OnePasswordVault

    return OnePasswordVault(token)


class _ServiceAccount:
    """1Password, signed in once for all consoles of the server."""

    def __init__(self, token: Token) -> None:
        self._typed = token if isinstance(token, str) else ""
        self._late = LateSecrets()
        if isinstance(token, PointedSecret):

            async def read() -> dict[str, str]:
                return {"token": await _in_thread(token)}

            self._late = LateSecrets({"token"}, read)
        # The SDK frees a sign-in only when Python exits, so there is a new one only for a new token.
        self._vault: tuple[str, Vault] | None = None

    async def read(self, addresses: list[str]) -> dict[str, Secret]:
        return await self._ask(lambda vault: read_secrets(addresses, [vault]))

    async def items(self) -> list[Item]:
        return await self._ask(lambda vault: vault.items())

    async def fields(self, item_id: str) -> list[ItemField]:
        return await self._ask(lambda vault: vault.fields(item_id))

    async def _ask(self, question: Callable[[Vault], Awaitable[Answer]]) -> Answer:
        await self._late.settle("token")
        token = self._late.get("token") or self._typed
        if self._vault is None or self._vault[0] != token:
            self._vault = (token, _onepassword(token))
        try:
            return await question(self._vault[1])
        except VaultRefusedError as error:
            if error.reference is None:
                self._late.refused("token")
            raise


service_account = functools.lru_cache(maxsize=1)(_ServiceAccount)


async def _in_thread(secret: PointedSecret) -> str:
    stop = Stop()

    def read() -> str:
        try:
            return secret.read(logger, stop)
        except SecretUnresolved as error:
            raise SecretNotReadError(error.message) from None

    try:
        return await asyncio.to_thread(read)
    except asyncio.CancelledError:
        # The server is closing, and it would wait for the program, which may be waiting for the person.
        stop.ask()
        raise


async def _from_vault(addresses: Mapping[str, PointedSecret], token: Token) -> dict[str, str]:
    try:
        found = await service_account(token).read([one.raw for one in addresses.values()])
    except VaultError as error:
        at_fault = [one.var for one in addresses.values() if error.reference in (None, one.raw)]
        raise SecretNotReadError(f"{' and '.join(at_fault)}: {error}") from None
    return {name: found[one.raw].value for name, one in addresses.items()}


def read_later(
    secrets: Mapping[str, PointedSecret], vault_token: Callable[[], Token], *, where: str = ""
) -> LateSecrets:
    """*secrets*, by name, as something a connection reads. *vault_token* is asked for only when one is in a vault.

    *where* starts every message, to say which console it is about.
    """
    addresses = {name: one for name, one in secrets.items() if one.suffix == REFERENCE}
    programs = {name: one for name, one in secrets.items() if one.suffix != REFERENCE}
    token = vault_token() if addresses else None

    async def read() -> dict[str, str]:
        try:
            values = {name: await _in_thread(one) for name, one in programs.items()}
            return values | (await _from_vault(addresses, token) if addresses else {})
        except SecretNotReadError as error:
            raise SecretNotReadError(f"{where}{error.reason}") from None

    token_asks = isinstance(token, PointedSecret) and token.suffix == COMMAND
    return LateSecrets(secrets, read, asks=bool(programs) or token_asks)
