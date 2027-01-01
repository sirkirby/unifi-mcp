"""1Password, signed in with a service account.

Needs the ``onepassword`` extra. The SDK is 1Password's own and loads a native library; there is no web API to use
instead. Its messages can quote what it was given, so none of them is passed on.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, TypeVar

from unifi_core.vault import (
    Item,
    ItemField,
    Secret,
    VaultError,
    VaultRefusedError,
    VaultUnavailableError,
)

if TYPE_CHECKING:
    from onepassword.client import Client
    from onepassword.types import ItemField as FoundField
    from onepassword.types import ResolvedReference

Answer = TypeVar("Answer")

READ_SECONDS = 20.0
TOKEN_PREFIX = "ops_"

_ID = re.compile(r"[a-z0-9]{26}")
_ITEM = re.compile(rf"op://({_ID.pattern})/({_ID.pattern})")
# What can stand in an address as it is.
_PLAIN = re.compile(r"[A-Za-z0-9 ._-]+")

# From the SDK before it connects, and after 1Password turned the sign-in down.
_TOKEN_REFUSED = ("invalid service account token", "you are not authenticated")

_CANNOT_RUN = "1Password support is not installed, or does not run on this system. Install unifi-core[onepassword]."

_NOT_FOUND = {
    "parsing": "This is not a complete 1Password address. It looks like op://vault/item/field.",
    "vaultNotFound": "1Password found no such vault. Check the name, and that the service account may read that vault.",
    "itemNotFound": "1Password found no such item in that vault.",
    "noMatchingSections": "1Password found no such section in that item.",
    "fieldNotFound": "1Password found no such field in that item.",
    "tooManyVaults": "1Password has more than one vault with that name. Use the vault's ID in the address.",
    "tooManyItems": "1Password has more than one item with that name. Use the item's ID in the address.",
    "tooManyMatchingFields": "That item has more than one field with that name. Use the field's ID in the address.",
}


class OnePasswordVault:
    """Reads ``op://`` addresses with a service account's token."""

    scheme = "op"

    def __init__(self, token: str, *, version: str = "0", read_seconds: float = READ_SECONDS) -> None:
        self._token = token.strip()
        self._version = version
        self._read_seconds = read_seconds
        self._client: Client | None = None
        self._signing_in = asyncio.Lock()

    async def _ask(self, question: Callable[[Client], Awaitable[Answer]]) -> Answer:
        if not self._token.startswith(TOKEN_PREFIX):
            raise VaultRefusedError(f"This is not a 1Password service account token. One starts with {TOKEN_PREFIX}.")
        try:
            async with asyncio.timeout(self._read_seconds):
                return await question(await self._signed_in())
        except VaultError:
            raise
        except TimeoutError:
            raise VaultUnavailableError("1Password did not answer in time.") from None
        except Exception as error:
            problem, signed_out = _explained(error)
            if signed_out:
                self._client = None
            raise problem from None

    async def read(self, references: list[str]) -> dict[str, Secret]:
        answer = await self._ask(lambda client: client.secrets.resolve_all(references))
        secrets = {}
        for reference in references:
            one = answer.individual_responses.get(reference)
            if one is not None and one.error is not None:
                kind = str(getattr(one.error.type, "value", one.error.type))
                text = _NOT_FOUND.get(kind, "1Password could not read this address.")
                raise VaultRefusedError(text, reference=reference)
            if one is not None and one.content is not None:
                secrets[reference] = Secret(one.content.secret, _lasting(reference, one.content))
        return secrets

    async def items(self) -> list[Item]:
        async def look(client: Client) -> list[Item]:
            return [
                Item(f"op://{vault.id}/{item.id}", item.title, vault.title, item.category.value == "Login")
                for vault in await client.vaults.list()
                for item in await client.items.list(vault.id)
                if item.state.value == "active"
            ]

        return await self._ask(look)

    async def fields(self, item_id: str) -> list[ItemField]:
        ids = _ITEM.fullmatch(item_id)
        if ids is None:
            raise VaultRefusedError("This is not an item in 1Password.", reference=item_id)
        found = await self._ask(lambda client: client.items.get(*ids.groups()))
        return [
            ItemField(one.title, address, one.value, kind)
            for one in found.fields
            if one.value and (kind := _kind(one)) and (address := _address(item_id, one))
        ]

    async def _signed_in(self) -> Client:
        # One client until 1Password ends its sign-in, also through failed reads: the SDK frees a client only when
        # Python exits, so a new one for every try would add up.
        async with self._signing_in:
            if self._client is None:
                sdk = await asyncio.to_thread(_load_sdk)
                self._client = await sdk.authenticate(
                    auth=self._token, integration_name="UniFi MCP", integration_version=self._version
                )
            return self._client


def _kind(found: FoundField) -> str:
    """What the field is for. A username may be shown to people, so nothing 1Password hides is ever called one."""
    # 1Password gives the two fields of a login these IDs. In other items a person may have named them so.
    names = {found.title.strip().lower(), found.id if found.section_id is None else ""}
    form = found.field_type.value
    if "password" in names and form in ("Concealed", "Text"):
        return "password"
    if "username" in names and form in ("Text", "Email", "Phone"):
        return "username"
    # Nothing else can be a login or a key, such as a one-time code or a date.
    return {"Concealed": "secret", "Text": "text"}.get(form, "")


def _address(item_id: str, found: FoundField) -> str:
    """Where the field is, by ID, or an empty string if its ID cannot stand in an address."""
    parts = [part for part in (found.section_id, found.id) if part]
    return "/".join([item_id, *parts]) if all(_PLAIN.fullmatch(part) for part in parts) else ""


def _lasting(reference: str, found: ResolvedReference) -> str:
    """*reference* with the IDs of its vault and item, which stay when those are renamed.

    1Password does not say the ID of the field, so its name stays.
    """
    _vault, _, rest = reference.removeprefix("op://").partition("/")
    _item, _, field = rest.partition("/")
    return f"op://{found.vault_id}/{found.item_id}/{field}"


def _load_sdk() -> type[Client]:
    try:
        from onepassword.client import Client
    except (ImportError, OSError):
        raise VaultRefusedError(_CANNOT_RUN) from None
    return Client


def _explained(error: Exception) -> tuple[VaultError, bool]:
    """What went wrong, and whether it ended the sign-in."""
    from onepassword.errors import AuthExpiredException, RateLimitExceededException

    if isinstance(error, (ImportError, OSError)):
        # The native library loads at sign-in, not with the import: an unknown processor, or Linux without glibc.
        return VaultRefusedError(_CANNOT_RUN), False
    if isinstance(error, RateLimitExceededException):
        text = "The 1Password request limit is reached. It is counted by the hour and the day."
        return VaultUnavailableError(text), False
    if isinstance(error, AuthExpiredException):
        return VaultUnavailableError("The 1Password sign-in ended. The next try signs in again."), True
    # Everything else is a bare Exception. Only its words tell a token that is refused from a network that is down.
    said = str(error).lower()
    if any(words in said for words in _TOKEN_REFUSED):
        text = "1Password does not accept this service account token. It may be incomplete, revoked or expired."
        return VaultRefusedError(text), True
    return VaultUnavailableError("1Password could not be read. Check that it can be reached from here."), False
