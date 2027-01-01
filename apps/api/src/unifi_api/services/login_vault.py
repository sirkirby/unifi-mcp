"""Logins that stay in the person's vault.

A stored controller can hold the address of its password or API token instead of the value. The value is read when a
connection needs it, again after the console refuses it, and is never stored. One service account, set for the whole
server, signs in to the vault.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from unifi_core.late_secrets import LateSecrets, SecretNotReadError
from unifi_core.vault import Item, ItemField, Vault, VaultError, VaultRefusedError, read_secrets

TOKEN = "UNIFI_ONEPASSWORD_TOKEN"

_NO_TOKEN = f"This server is not signed in to 1Password. Set {TOKEN} to a service account's token and restart it."


class LoginVault:
    def __init__(self, token: str = "") -> None:
        self._token = token
        # One for the life of the server: the SDK frees a sign-in only when Python exits.
        self._vault: Vault | None = None

    @classmethod
    def from_environment(cls) -> LoginVault:
        """Signed in with ``UNIFI_ONEPASSWORD_TOKEN`` or the file named by ``UNIFI_ONEPASSWORD_TOKEN_FILE``."""
        token, file = os.environ.get(TOKEN, "").strip(), os.environ.get(f"{TOKEN}_FILE", "").strip()
        if token and file:
            raise RuntimeError(f"Set either {TOKEN} or {TOKEN}_FILE, not both.")
        if file:
            try:
                token = Path(file).read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError):
                raise RuntimeError(f"The file named by {TOKEN}_FILE cannot be read.") from None
            if not token:
                raise RuntimeError(f"The file named by {TOKEN}_FILE is empty.")
        return cls(token)

    @property
    def signed_in(self) -> bool:
        """Whether there is a service account. Only a read shows whether 1Password accepts it."""
        return bool(self._token)

    def _account(self) -> Vault:
        if not self._token:
            raise VaultRefusedError(_NO_TOKEN)
        if self._vault is None:
            from unifi_core.vault.onepassword import OnePasswordVault

            self._vault = OnePasswordVault(self._token)
        return self._vault

    async def items(self) -> list[Item]:
        return await self._account().items()

    async def fields(self, item_id: str) -> list[ItemField]:
        return await self._account().fields(item_id)

    async def lasting(self, addresses: Mapping[str, str | None]) -> dict[str, str]:
        """The addresses to store: read once, so that a wrong one is found now, and safe from renames in the vault.

        They come and go by what each is for, such as ``password``. One that is ``None`` is left out, and an empty one,
        which takes a stored address away, is passed on.

        Raises:
            VaultError: Its text says which one could not be read.
        """
        given = {name: address.strip() for name, address in addresses.items() if address is not None}
        wanted = [address for address in given.values() if address]
        if not wanted:
            return given
        try:
            found = await read_secrets(wanted, [self._account()])
        except VaultError as error:
            raise type(error)(_which(given, error)) from None
        return {name: found[address].address if address else "" for name, address in given.items()}

    def login(self, addresses: Mapping[str, str]) -> VaultLogin:
        """What the connections of one stored login read, by the name of each secret."""
        return VaultLogin(self, addresses)


class VaultLogin:
    """The secrets of one stored controller that are in the vault, read once for all its connections."""

    def __init__(self, vault: LoginVault, addresses: Mapping[str, str]) -> None:
        self._vault = vault
        self._addresses = dict(addresses)
        self.failed = False
        """Whether the last read brought nothing, so that connections wait before they try again."""
        self.secrets = LateSecrets(self._addresses, self._read)

    def for_connection(self, token: str) -> _ForConnection:
        """What one product's connection reads, which uses the stored secret *token* as its API key."""
        names = {"password": "password", "api_key": token}
        return _ForConnection(self.secrets, {name: of for name, of in names.items() if of in self._addresses})

    async def settle(self) -> None:
        """Read what was not read yet, and again what the console refused. Raises ``SecretNotReadError``."""
        await self.secrets.settle(*self._addresses)

    @property
    def values(self) -> dict[str, str]:
        """What was last read, empty before that."""
        found = {name: self.secrets.get(name) for name in self._addresses}
        return {name: value for name, value in found.items() if value is not None}

    async def _read(self) -> dict[str, str]:
        try:
            found = await read_secrets(self._addresses.values(), [self._vault._account()])
        except VaultError as error:
            self.failed = True
            raise SecretNotReadError(_which(self._addresses, error)) from None
        self.failed = False
        return {name: found[address].value for name, address in self._addresses.items()}


class _ForConnection:
    """A :class:`LateSecrets` for one connection, which knows its secrets as ``password`` and ``api_key``."""

    def __init__(self, secrets: LateSecrets, names: Mapping[str, str]) -> None:
        self._secrets = secrets
        self._names = names

    def _stored(self, names: tuple[str, ...]) -> list[str]:
        return [self._names[name] for name in names if name in self._names]

    def __contains__(self, name: object) -> bool:
        return name in self._names

    def get(self, name: str, otherwise: str | None = None) -> str | None:
        return self._secrets.get(self._names[name], otherwise) if name in self._names else otherwise

    @property
    def reading(self) -> bool:
        return self._secrets.reading

    def waits_for_a_call(self, *names: str) -> bool:
        return self._secrets.waits_for_a_call(*self._stored(names))

    def refused(self, *names: str) -> None:
        self._secrets.refused(*self._stored(names))

    async def settle(self, *names: str) -> None:
        await self._secrets.settle(*self._stored(names))


def _which(addresses: Mapping[str, str], error: VaultError) -> str:
    """*error* with the secrets it is about, by name and never by address."""
    names = [
        name.replace("_", " ").replace("api", "API").replace("access", "Access")
        for name, address in addresses.items()
        if address and error.reference in (None, address)
    ]
    return f"The {' and '.join(names)} could not be read from 1Password. {error}"
