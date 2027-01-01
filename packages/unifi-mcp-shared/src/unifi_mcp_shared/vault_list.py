"""The setup tool that shows what is in the person's vault, so that they choose a login and never type an address.

Setup cannot list the vault itself: the client keeps the token in the system's keychain and gives it to the server
only. The tool names items and fields and never shows what a field holds, except a username, which setup saves as a
setting. It is offered only while a token is set, and never by a server that answers HTTP: the names are for the
person at this computer.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Annotated, Any

from mcp.types import ToolAnnotations
from pydantic import Field
from unifi_core.config_helpers import parse_config_bool
from unifi_core.late_secrets import SecretNotReadError
from unifi_core.vault import VaultError

from unifi_mcp_shared.secret_settings import COMMAND, TOKEN, SecretUnresolved, service_account, support_missing


def vault_list_offered(server_config: Any) -> bool:
    """Whether the server has a token, and only the client that started it can call it."""
    token_set = any(os.getenv(TOKEN + spelling) for spelling in ("", "_FILE", COMMAND))
    return token_set and not parse_config_bool(server_config.get("http", {}).get("enabled", False))


def vault_list_name(tool_prefix: str) -> str:
    return f"{tool_prefix}_setup_list_vault"


def register_vault_list(tool_decorator: Callable[..., Any], tool_prefix: str) -> None:
    """Add the tool. No other tool can run it, so a client asks its user about it by its own name."""

    @tool_decorator(
        name=vault_list_name(tool_prefix),
        description=(
            "For setup: list what the 1Password service account can read, so the user can choose a login. Without "
            "item it lists the items. With item it lists that item's fields, each with the address to save in a _REF "
            "setting. It never returns a password or key."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=True),
    )
    async def setup_list_vault(
        item: Annotated[str | None, Field(description="The id of an item, as this tool listed it")] = None,
    ) -> dict[str, Any]:
        from unifi_mcp_shared.bootstrap import vault_token

        try:
            token = vault_token()
            if token is None or (missing := support_missing(TOKEN)):
                return {"success": False, "error": f"{TOKEN} is not set." if token is None else missing}
            account = service_account(token)
            return {"success": True, "data": await (_items(account) if item is None else _fields(account, item))}
        except SecretUnresolved as error:
            return {"success": False, "error": error.message}
        except (SecretNotReadError, VaultError) as error:
            return {"success": False, "error": str(error)}


async def _items(account: Any) -> dict[str, Any]:
    found = sorted(await account.items(), key=lambda one: (not one.is_login, one.vault.lower(), one.name.lower()))
    return {"items": [{"id": one.id, "name": one.name, "vault": one.vault, "is_login": one.is_login} for one in found]}


async def _fields(account: Any, item: str) -> dict[str, Any]:
    return {
        "fields": [
            {"name": one.name, "kind": one.kind, "address": one.address}
            | ({"value": one.value} if one.kind == "username" else {})
            for one in await account.fields(item)
        ]
    }
