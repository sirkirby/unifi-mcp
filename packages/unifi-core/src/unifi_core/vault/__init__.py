"""Read secrets from the person's vault instead of keeping copies of them.

A secret is named by an address such as ``op://home/console/password``. Its scheme says which :class:`Vault` reads
it, so every vault has the same shape here whatever it needs to sign in. We only read: nothing here writes to a vault.

An address is never put in a message or a log. Someone who pastes the password itself where its address belongs must
not find it there. :attr:`VaultError.reference` lets the caller name the setting instead.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from unifi_core.exceptions import UniFiError


class VaultError(UniFiError):
    """A secret could not be read. The message is fixed text, safe to log and to show."""

    def __init__(self, message: str, *, reference: str | None = None) -> None:
        super().__init__(message)
        self.reference = reference


class VaultRefusedError(VaultError):
    """The address or the sign-in is wrong. Trying again does not help until someone changes it."""


class VaultUnavailableError(VaultError):
    """The vault gave no answer this time. A later try may work; wait longer after each one."""


class Vault(Protocol):
    """One vault, signed in one way."""

    scheme: str
    """What its addresses start with, without ``://``."""

    async def read(self, references: list[str]) -> dict[str, str]:
        """The secret behind each address, all of them or a :class:`VaultError`.

        Vaults count and limit requests, so all addresses come in one call.
        """
        ...


def scheme_of(reference: str) -> str:
    """The scheme of an address, or an empty string when *reference* is not an address."""
    scheme, found, rest = reference.partition("://")
    return scheme if found and rest else ""


async def read_secrets(references: Iterable[str], vaults: Iterable[Vault]) -> dict[str, str]:
    """The secret behind each address, with one read per vault however many addresses it holds."""
    by_scheme = {vault.scheme: vault for vault in vaults}
    wanted: dict[str, list[str]] = {}
    for reference in dict.fromkeys(references):
        scheme = scheme_of(reference)
        if scheme not in by_scheme:
            known = ", ".join(f"{name}://" for name in sorted(by_scheme)) or "none, because no vault is set up"
            raise VaultRefusedError(
                f"This is not an address in a vault that is set up here. Known: {known}.", reference=reference
            )
        wanted.setdefault(scheme, []).append(reference)

    secrets: dict[str, str] = {}
    for scheme, addresses in wanted.items():
        found = await by_scheme[scheme].read(list(addresses))
        for reference in addresses:
            secrets[reference] = _one_line(found.get(reference), reference)
    return secrets


def _one_line(secret: str | None, reference: str) -> str:
    """*secret* without its trailing newline.

    A second line is not part of a password, and an empty one is not a password: accepted here, either would come back
    later as a login the console refuses, which can lock the account.
    """
    if secret is None:
        raise VaultUnavailableError("The vault left this secret out of its answer.", reference=reference)
    secret = secret.rstrip("\r\n")
    if not secret:
        raise VaultRefusedError("The vault holds an empty value at this address.", reference=reference)
    if "\n" in secret or "\r" in secret:
        raise VaultRefusedError("The vault holds more than one line at this address.", reference=reference)
    return secret
