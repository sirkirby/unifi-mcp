"""Controllers CRUD routes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import Field, model_validator
from unifi_core.core_model import CoreModel
from unifi_core.vault import VaultError, VaultRefusedError

from unifi_api.auth.middleware import require_scope
from unifi_api.auth.scopes import Scope
from unifi_api.config import ApiConfig
from unifi_api.db.crypto import ColumnCipher, derive_key
from unifi_api.services.controllers import (
    SECRETS,
    ControllerNotFound,
    CreateControllerPayload,
    InvalidControllerCredentials,
    create_controller,
    delete_controller,
    get_controller,
    list_controllers,
    login_given,
    one_source_each,
    update_controller,
    validate_controller_credentials,
    validate_tls_fingerprint,
)

router = APIRouter()

_ACCESS_TOKEN = (
    "Access API token, made in UniFi Access. Without it, Access uses api_token. "
    "Needed when the console also runs a product that has an API token of its own."
)
_ADDRESS = "Where the {} is in 1Password (op://vault/item/field), instead of the value. Needs an admin key."


class ControllerIn(CoreModel):
    name: str
    base_url: str
    username: str = ""
    password: str = ""
    api_token: str | None = None
    product_kinds: list[Literal["network", "protect", "access", "innerspace", "drive"]]
    verify_tls: bool = True
    is_default: bool = False
    tls_fingerprint: str | None = None
    password_ref: str | None = Field(default=None, description=_ADDRESS.format("password"))
    api_token_ref: str | None = Field(default=None, description=_ADDRESS.format("API token"))
    access_api_token: str | None = Field(default=None, description=_ACCESS_TOKEN)
    access_api_token_ref: str | None = Field(default=None, description=_ADDRESS.format("Access API token"))

    @model_validator(mode="after")
    def validate_credentials(self) -> ControllerIn:
        one_source_each(vars(self))
        validate_controller_credentials(self.product_kinds, *login_given(vars(self)))
        validate_tls_fingerprint(self.tls_fingerprint)
        return self


class ControllerPatch(CoreModel):
    name: str | None = None
    base_url: str | None = None
    product_kinds: list[Literal["network", "protect", "access", "innerspace", "drive"]] | None = None
    verify_tls: bool | None = None
    is_default: bool | None = None
    username: str | None = None
    password: str | None = None
    api_token: str | None = None
    password_ref: str | None = Field(default=None, description=_ADDRESS.format("password"))
    api_token_ref: str | None = Field(default=None, description=_ADDRESS.format("API token"))
    access_api_token: str | None = Field(default=None, description=_ACCESS_TOKEN)
    access_api_token_ref: str | None = Field(default=None, description=_ADDRESS.format("Access API token"))
    # An empty string removes the pin.
    tls_fingerprint: str | None = None
    # Forget the recorded console identity; the next connection records it again.
    reset_identity: bool = False


class ControllerOut(CoreModel):
    id: str
    name: str
    base_url: str
    product_kinds: list[str]
    verify_tls: bool
    is_default: bool
    tls_pinned: bool
    # Whether the console's identity is recorded; it is checked before every login.
    identity_recorded: bool
    created_at: str
    updated_at: str


def _row_to_out(row) -> ControllerOut:
    return ControllerOut(
        id=row.id,
        name=row.name,
        base_url=row.base_url,
        product_kinds=[p for p in row.product_kinds.split(",") if p],
        verify_tls=row.verify_tls,
        is_default=row.is_default,
        tls_pinned=bool(row.tls_fingerprint),
        identity_recorded=bool(row.console_identity),
        created_at=row.created_at.isoformat(),
        updated_at=row.updated_at.isoformat(),
    )


def _cipher() -> ColumnCipher:
    return ColumnCipher(derive_key(ApiConfig.read_db_key()))


async def addresses_to_store(request: Request, given: Mapping[str, str | None]) -> dict[str, str | None]:
    """The addresses among *given* (``password_ref`` and so on), each read once.

    Called before the database is opened: a vault can take seconds.

    Only an admin gives one. Whoever names both an address and a console has the server send that secret there, so a
    write key could otherwise get at everything the service account may read.
    """
    addresses = {name: given.get(f"{name}_ref") for name in SECRETS}
    if any(addresses.values()):
        await require_scope(Scope.ADMIN)(request)
    try:
        found = await request.app.state.login_vault.lasting(addresses)
    except VaultRefusedError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except VaultError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    return {f"{name}_ref": address for name, address in found.items()}


async def _only_an_admin_redirects_a_login(request: Request, cid: str, body: ControllerPatch) -> None:
    """Refuse a write key that would have the server send the stored login to another console.

    A login is never shown to anyone, and whoever decides where it is sent can read it there. A value that stays as it
    is, and a stricter certificate check, are fine.
    """
    async with request.app.state.sessionmaker() as session:
        try:
            row = await get_controller(session, cid)
        except ControllerNotFound:
            return
    if (
        body.reset_identity
        or (body.base_url is not None and body.base_url != row.base_url)
        or (body.verify_tls is False and row.verify_tls)
        or (body.tls_fingerprint is not None and body.tls_fingerprint != (row.tls_fingerprint or ""))
    ):
        await require_scope(Scope.ADMIN)(request)


@router.post(
    "/controllers",
    status_code=status.HTTP_201_CREATED,
    response_model=ControllerOut,
    dependencies=[Depends(require_scope(Scope.WRITE))],
)
async def post_controller(request: Request, body: ControllerIn) -> ControllerOut:
    addresses = await addresses_to_store(request, vars(body))
    sm = request.app.state.sessionmaker
    cipher = _cipher()
    async with sm() as session:
        row = await create_controller(session, cipher, CreateControllerPayload(**body.model_dump() | addresses))
        await session.commit()
        return _row_to_out(row)


@router.get(
    "/controllers",
    response_model=list[ControllerOut],
    dependencies=[Depends(require_scope(Scope.READ))],
)
async def list_endpoint(request: Request) -> list[ControllerOut]:
    sm = request.app.state.sessionmaker
    async with sm() as session:
        rows = await list_controllers(session)
        return [_row_to_out(r) for r in rows]


@router.get(
    "/controllers/{cid}",
    response_model=ControllerOut,
    dependencies=[Depends(require_scope(Scope.READ))],
)
async def get_endpoint(request: Request, cid: str) -> ControllerOut:
    sm = request.app.state.sessionmaker
    async with sm() as session:
        try:
            return _row_to_out(await get_controller(session, cid))
        except ControllerNotFound:
            raise HTTPException(status_code=404, detail="controller not found")


@router.patch(
    "/controllers/{cid}",
    response_model=ControllerOut,
    dependencies=[Depends(require_scope(Scope.WRITE))],
)
async def patch_endpoint(request: Request, cid: str, body: ControllerPatch) -> ControllerOut:
    addresses = await addresses_to_store(request, vars(body))
    await _only_an_admin_redirects_a_login(request, cid, body)
    # Before the change is written: no confirm previewed against the controller
    # as it was may run on what it reaches afterwards.
    request.app.state.preview_tokens.revoke_controller(cid)
    sm = request.app.state.sessionmaker
    cipher = _cipher()
    async with sm() as session:
        try:
            row = await update_controller(session, cipher, cid, **body.model_dump(exclude_unset=True) | addresses)
            await session.commit()
            await request.app.state.manager_factory.invalidate_controller(cid)
            request.app.state.capability_cache.invalidate(cid)
            return _row_to_out(row)
        except ControllerNotFound:
            raise HTTPException(status_code=404, detail="controller not found")
        except InvalidControllerCredentials as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None


@router.delete(
    "/controllers/{cid}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope(Scope.ADMIN))],
)
async def delete_endpoint(request: Request, cid: str) -> None:
    # Before the change is written: no confirm previewed against the controller
    # as it was may run on what it reaches afterwards.
    request.app.state.preview_tokens.revoke_controller(cid)
    sm = request.app.state.sessionmaker
    async with sm() as session:
        try:
            await delete_controller(session, cid)
            await session.commit()
            await request.app.state.manager_factory.invalidate_controller(cid)
            request.app.state.capability_cache.invalidate(cid)
        except ControllerNotFound:
            raise HTTPException(status_code=404, detail="controller not found")


@router.get(
    "/controllers/{cid}/capabilities",
    dependencies=[Depends(require_scope(Scope.READ))],
)
async def capabilities_endpoint(request: Request, cid: str, refresh: bool = False) -> dict:
    cache = request.app.state.capability_cache
    if not refresh:
        hit = cache.get(cid)
        if hit is not None:
            return hit
    sm = request.app.state.sessionmaker
    async with sm() as session:
        try:
            controller = await get_controller(session, cid)
        except ControllerNotFound:
            raise HTTPException(status_code=404, detail="controller not found")
    from unifi_api.services.controllers import probe_capabilities

    payload = await probe_capabilities(controller)
    cache.put(cid, payload)
    return payload


@router.post(
    "/controllers/{cid}/probe",
    dependencies=[Depends(require_scope(Scope.ADMIN))],
)
async def probe_endpoint(request: Request, cid: str) -> dict:
    sm = request.app.state.sessionmaker
    async with sm() as session:
        try:
            await get_controller(session, cid)
        except ControllerNotFound:
            raise HTTPException(status_code=404, detail="controller not found")
    return await request.app.state.manager_factory.probe_controller(cid)
