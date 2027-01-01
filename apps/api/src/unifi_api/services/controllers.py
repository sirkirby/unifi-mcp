"""Controller CRUD service. Encryption uses ColumnCipher on credentials_blob."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import aiohttp
from sqlalchemy import select
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession
from unifi_core.tls import certificate_safe_middleware, ssl_setting

from unifi_api.db.crypto import ColumnCipher
from unifi_api.db.models import Controller

KNOWN_QUIRKS_BY_PRODUCT = {
    "protect": ["ptz_zoom_misclass"],
    "access": ["credentials_404"],
}


# Products a console controller record may declare. InnerSpace and Drive are
# never probed: they are session-only, and whether the application is installed
# comes from the first read.
CONTROLLER_PRODUCTS = ("network", "protect", "access", "innerspace", "drive")
# Products that use the console login session only and never the API token.
SESSION_ONLY_PRODUCTS = ("innerspace", "drive")
# What a stored login can hold besides the username, each typed or as its address in a vault (``<name>_ref``).
# Access takes only a token made in Access, so a console that also runs another product needs one for each.
SECRETS = ("password", "api_token", "access_api_token")
_PRODUCT_LIST_TEXT = "network, protect, access, innerspace, or drive"


class ControllerNotFound(Exception):
    pass


class InvalidControllerCredentials(ValueError):
    """The merged product/credential configuration cannot authenticate."""


class RedirectRefused(Exception):
    """The change would have the server send the stored login to another console."""


def one_source_each(given: dict[str, str | None]) -> None:
    """Refuse a secret that is given both as a value and as its address in a vault."""
    for name in SECRETS:
        if given.get(name) and given.get(f"{name}_ref"):
            raise InvalidControllerCredentials(f"Provide either {name} or {name}_ref, not both.")


def in_vault(creds: dict) -> dict[str, str]:
    """The address of each secret of a stored login that is in a vault."""
    return {name: address for name in SECRETS if (address := creds.get(f"{name}_ref"))}


def token_for(product: str, creds: dict) -> str:
    """Which secret of a stored login *product* uses as its API token: Access its own, if there is one."""
    own = creds.get("access_api_token") or creds.get("access_api_token_ref")
    return "access_api_token" if product == "access" and own else "api_token"


def login_given(creds: dict) -> tuple[str, str, str, str]:
    """Username, password, API token and Access API token, or the address of each, for the check below."""
    username = creds.get("username") or ""
    password, token, access = (creds.get(name) or creds.get(f"{name}_ref") or "" for name in SECRETS)
    return username, password, token, access


def validate_tls_fingerprint(value: str | None) -> str | None:
    """A SHA-256 certificate fingerprint as Core accepts it, or ``None`` for none. Never quotes the value."""
    if not value:
        return None
    try:
        ssl_setting(True, value)
    except ValueError:
        raise InvalidControllerCredentials(
            "tls_fingerprint must be the certificate's SHA-256 fingerprint (64 hex digits, colons allowed)."
        ) from None
    return value


def validate_controller_credentials(
    product_kinds: list[str],
    username: str,
    password: str,
    api_token: str | None,
    access_api_token: str | None = None,
    *,
    validate_product_kinds: bool = True,
) -> None:
    if validate_product_kinds and any(p not in CONTROLLER_PRODUCTS for p in product_kinds):
        raise InvalidControllerCredentials(f"Controller products must be {_PRODUCT_LIST_TEXT}.")
    if bool(username) != bool(password):
        raise InvalidControllerCredentials(
            "Provide both username and password, or omit both for API-key authentication."
        )
    has_session = bool(username and password)
    if "protect" in product_kinds and not has_session:
        raise InvalidControllerCredentials(
            "Protect requires username and password for session bootstrap, even with an API token."
        )
    if "innerspace" in product_kinds and not has_session:
        raise InvalidControllerCredentials("InnerSpace requires username and password; it does not use an API token.")
    if "drive" in product_kinds and not has_session:
        raise InvalidControllerCredentials("Drive requires username and password; it does not use an API token.")
    if not has_session and not (api_token and api_token.strip()):
        if product_kinds != ["access"] or not (access_api_token and access_api_token.strip()):
            raise InvalidControllerCredentials("Provide a complete username/password pair or an API token.")


@dataclass(frozen=True)
class CreateControllerPayload:
    name: str
    base_url: str
    username: str
    password: str
    api_token: str | None
    product_kinds: list[str]
    verify_tls: bool
    is_default: bool
    tls_fingerprint: str | None = None
    # Where a secret is in the vault, instead of the secret.
    password_ref: str | None = None
    api_token_ref: str | None = None
    access_api_token: str | None = None
    access_api_token_ref: str | None = None


def _serialize_creds(p: CreateControllerPayload) -> bytes:
    creds = {"username": p.username, "password": p.password, "api_token": p.api_token}
    optional = ("access_api_token", *(f"{name}_ref" for name in SECRETS))
    return json.dumps(creds | {name: value for name in optional if (value := getattr(p, name))}).encode("utf-8")


async def _clear_default_flag(session: AsyncSession) -> None:
    await session.execute(sa_update(Controller).values(is_default=False))


async def create_controller(
    session: AsyncSession,
    cipher: ColumnCipher,
    payload: CreateControllerPayload,
) -> Controller:
    one_source_each(vars(payload))
    validate_controller_credentials(payload.product_kinds, *login_given(vars(payload)))
    if payload.is_default:
        await _clear_default_flag(session)
    now = datetime.now(timezone.utc)
    row = Controller(
        id=str(uuid.uuid4()),
        name=payload.name,
        base_url=payload.base_url,
        product_kinds=",".join(payload.product_kinds),
        credentials_blob=cipher.encrypt(_serialize_creds(payload)),
        verify_tls=payload.verify_tls,
        is_default=payload.is_default,
        tls_fingerprint=validate_tls_fingerprint(payload.tls_fingerprint),
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return row


async def list_controllers(session: AsyncSession) -> list[Controller]:
    result = await session.execute(select(Controller).order_by(Controller.created_at))
    return list(result.scalars().all())


async def get_controller(session: AsyncSession, controller_id: str) -> Controller:
    row = (await session.execute(select(Controller).where(Controller.id == controller_id))).scalar_one_or_none()
    if row is None:
        raise ControllerNotFound(controller_id)
    return row


async def update_controller(
    session: AsyncSession,
    cipher: ColumnCipher,
    controller_id: str,
    *,
    name: str | None = None,
    base_url: str | None = None,
    product_kinds: list[str] | None = None,
    verify_tls: bool | None = None,
    is_default: bool | None = None,
    username: str | None = None,
    password: str | None = None,
    api_token: str | None = None,
    password_ref: str | None = None,
    api_token_ref: str | None = None,
    access_api_token: str | None = None,
    access_api_token_ref: str | None = None,
    tls_fingerprint: str | None = None,
    reset_identity: bool = False,
    may_redirect: bool = True,
) -> Controller:
    """Change a controller record.

    A login is never shown to anyone, and whoever decides where it is sent can
    read it there. Without ``may_redirect`` such a change raises
    :class:`RedirectRefused`; a value that stays as it is, and a stricter
    certificate check, are fine.

    The console identity recorded for it is cleared, to be recorded again on the
    next connection, when its address changes or ``reset_identity`` asks for it;
    nothing else re-records it. An empty ``tls_fingerprint`` removes the pin.
    A password or token replaces its address in the vault, and the other way round.
    """
    # Takes the database's write lock before the record is read, so that nothing changes it until this commits.
    await session.execute(
        sa_update(Controller).where(Controller.id == controller_id).values(updated_at=Controller.updated_at)
    )
    row = await get_controller(session, controller_id)
    if not may_redirect and (
        reset_identity
        or (base_url is not None and base_url != row.base_url)
        or (verify_tls is False and row.verify_tls)
        or (tls_fingerprint is not None and tls_fingerprint != (row.tls_fingerprint or ""))
    ):
        raise RedirectRefused
    secrets = {
        "password": password,
        "api_token": api_token,
        "password_ref": password_ref,
        "api_token_ref": api_token_ref,
        "access_api_token": access_api_token,
        "access_api_token_ref": access_api_token_ref,
    }
    one_source_each(secrets)
    creds_changed = username is not None or any(value is not None for value in secrets.values())
    if creds_changed or product_kinds is not None:
        existing = json.loads(cipher.decrypt(row.credentials_blob))
        if username is not None:
            existing["username"] = username
        for secret in SECRETS:
            value, address = secrets[secret], secrets[f"{secret}_ref"]
            if value is not None or address is not None:
                existing.pop(f"{secret}_ref", None)
            if value is not None:
                existing[secret] = value
            if address:
                existing[secret] = ""
                existing[f"{secret}_ref"] = address
        validate_controller_credentials(
            product_kinds if product_kinds is not None else row.product_kinds.split(","),
            *login_given(existing),
            validate_product_kinds=product_kinds is not None,
        )
    if name is not None:
        row.name = name
    if base_url is not None:
        if base_url != row.base_url:
            reset_identity = True
        row.base_url = base_url
    if tls_fingerprint is not None:
        row.tls_fingerprint = validate_tls_fingerprint(tls_fingerprint)
    if reset_identity:
        row.console_identity = None
    if product_kinds is not None:
        row.product_kinds = ",".join(product_kinds)
    if verify_tls is not None:
        row.verify_tls = verify_tls
    if is_default is True:
        await _clear_default_flag(session)
        row.is_default = True
    elif is_default is False:
        row.is_default = False
    if creds_changed:
        row.credentials_blob = cipher.encrypt(json.dumps(existing).encode("utf-8"))
    row.updated_at = datetime.now(timezone.utc)
    await session.flush()
    return row


async def delete_controller(session: AsyncSession, controller_id: str) -> None:
    row = await get_controller(session, controller_id)
    await session.delete(row)
    await session.flush()


async def probe_capabilities(controller: Controller) -> dict:
    """Probe a controller for product presence + version + V2 API support.

    Best-effort: timeouts and per-step exceptions are caught and converted
    to a probe_error field. Always returns the full payload shape.
    """
    payload: dict = {
        "id": controller.id,
        "name": controller.name,
        "base_url": controller.base_url,
        "products": [],
        "version": {"controller": None, "firmware": None},
        "v2_api": False,
        "sites": [],
        "known_quirks": [],
        "probed_at": datetime.now(timezone.utc).isoformat(),
        "probe_error": None,
        "not_probed": [],
    }
    declared = [p for p in controller.product_kinds.split(",") if p]
    # Declared but never probed: InnerSpace and Drive are decided at their first read, with the session.
    payload["not_probed"] = [p for p in declared if p in SESSION_ONLY_PRODUCTS]

    timeout = aiohttp.ClientTimeout(total=5)
    connector = aiohttp.TCPConnector(ssl=ssl_setting(controller.verify_tls, controller.tls_fingerprint))
    # probe_error goes back to the caller, so a failed certificate check must not name the fingerprints.
    middlewares = (certificate_safe_middleware(),)
    try:
        async with aiohttp.ClientSession(timeout=timeout, connector=connector, middlewares=middlewares) as session:
            try:
                async with session.get(f"{controller.base_url}/api/system") as r:
                    if r.status == 200:
                        body = await r.json(content_type=None)
                        payload["version"]["controller"] = body.get("version") or body.get("data", {}).get("version")
            except Exception as e:
                payload["probe_error"] = f"system probe failed: {e}"

            for product in ("network", "protect", "access"):
                if product not in declared:
                    continue
                probe_path = {
                    "network": "/proxy/network/api/s/default/stat/sysinfo",
                    "protect": "/proxy/protect/api/cameras",
                    "access": "/proxy/access/api/v1/developer/devices",
                }[product]
                try:
                    async with session.get(f"{controller.base_url}{probe_path}") as r:
                        if r.status < 500:
                            payload["products"].append(product)
                            payload["known_quirks"].extend(KNOWN_QUIRKS_BY_PRODUCT.get(product, []))
                            if product == "network":
                                text = await r.text()
                                if "v2" in text.lower():
                                    payload["v2_api"] = True
                except Exception as e:
                    if payload["probe_error"] is None:
                        payload["probe_error"] = f"{product} probe failed: {e}"
    except Exception as e:
        payload["probe_error"] = f"probe session failed: {e}"

    return payload
