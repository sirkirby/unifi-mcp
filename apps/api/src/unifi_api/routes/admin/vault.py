"""Fragments to choose a login or key from the vault, so that nobody has to type an address.

They show item, field and user names, never a password or key. Admin-scoped like every other data fragment.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from unifi_core.vault import VaultError

from unifi_api.auth.middleware import require_scope
from unifi_api.auth.scopes import Scope
from unifi_api.routes.admin._common import render

router = APIRouter(prefix="/admin/vault", include_in_schema=False, dependencies=[Depends(require_scope(Scope.ADMIN))])

# What is chosen, by the form field that takes its address.
Purpose = Literal["password_ref", "api_token_ref", "access_api_token_ref", "site_manager_api_key_ref"]


@router.get("/_items")
async def items(request: Request, purpose: Purpose):
    """The entries to choose from, those that are likely for *purpose* first."""
    try:
        found = await request.app.state.login_vault.items()
    except VaultError as error:
        return render(request, "vault/_items.html", {"error": str(error)})
    for_login = purpose == "password_ref"
    found.sort(key=lambda item: (item.is_login != for_login, item.name.lower(), item.vault.lower()))
    several = len({item.vault for item in found}) > 1
    return render(request, "vault/_items.html", {"items": found, "several": several, "purpose": purpose})


@router.get("/_fields")
async def fields(request: Request, purpose: Purpose, item: str = ""):
    """What the chosen entry holds for *purpose*."""
    if not item:
        return render(request, "vault/_fields.html", {})
    try:
        found = await request.app.state.login_vault.fields(item)
    except VaultError as error:
        return render(request, "vault/_fields.html", {"error": str(error)})
    kinds = ("password", "secret") if purpose == "password_ref" else ("secret", "password", "text")
    choices = sorted((field for field in found if field.kind in kinds), key=lambda field: kinds.index(field.kind))
    likely = [field for field in choices if field.kind == kinds[0]]
    return render(
        request,
        "vault/_fields.html",
        {
            "purpose": purpose,
            "username": next((field.value for field in found if field.kind == "username"), ""),
            # Names only: a template cannot show a value it was not given.
            "choices": [{"name": field.name, "address": field.address} for field in choices],
            "chosen": likely[0].address if len(likely) == 1 else "",
        },
    )
