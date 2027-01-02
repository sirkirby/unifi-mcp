"""Singleton cloud account storage. Callers own transactions; outputs omit credentials."""

import uuid
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from unifi_api.db.crypto import ColumnCipher
from unifi_api.db.models import SiteManagerConnection
from unifi_api.services.sitemanager_inputs import SiteManagerConnectionCreate, SiteManagerConnectionPatch


class SiteManagerConnectionNotFound(Exception):
    pass


class SiteManagerConnectionConflict(Exception):
    pass


class SiteManagerConfigurationError(Exception):
    pass


def associated_data(connection_id: str) -> bytes:
    return b"unifi-api:sitemanager:" + connection_id.encode()


def _address_data(connection_id: str) -> bytes:
    # Other data than for a key, so that an address can never be taken for a key and sent, also by an older server.
    return b"unifi-api:sitemanager:address:" + connection_id.encode()


def encrypted_key(
    cipher: ColumnCipher, connection_id: str, payload: SiteManagerConnectionCreate | SiteManagerConnectionPatch
):
    """What to store for the key or its address in *payload*, or ``None`` if it has neither."""
    if "site_manager_api_key_ref" in payload.model_fields_set:
        return cipher.encrypt(payload.site_manager_api_key_ref.encode(), associated_data=_address_data(connection_id))
    if "site_manager_api_key" in payload.model_fields_set:
        key = payload.site_manager_api_key.get_secret_value()
        return cipher.encrypt(key.encode(), associated_data=associated_data(connection_id))
    return None


def stored_key(cipher: ColumnCipher, row: SiteManagerConnection) -> tuple[str, str]:
    """The key of *row* and its address in the vault, one of them empty."""
    try:
        return cipher.decrypt(row.api_key_blob, associated_data=associated_data(row.id)).decode(), ""
    except InvalidTag:
        return "", cipher.decrypt(row.api_key_blob, associated_data=_address_data(row.id)).decode()


def metadata(row: SiteManagerConnection) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "key_configured": True,
        "revision": row.revision,
        "created_at": row.created_at.replace(tzinfo=timezone.utc).isoformat(),
        "updated_at": row.updated_at.replace(tzinfo=timezone.utc).isoformat(),
    }


async def list_connections(session: AsyncSession) -> list[SiteManagerConnection]:
    return list((await session.scalars(select(SiteManagerConnection))).all())


async def get_connection(session: AsyncSession) -> SiteManagerConnection:
    row = (await session.scalars(select(SiteManagerConnection))).one_or_none()
    if row is None:
        raise SiteManagerConnectionNotFound("Site Manager connection is not configured")
    return row


async def create_connection(
    session: AsyncSession, cipher: ColumnCipher, payload: SiteManagerConnectionCreate
) -> SiteManagerConnection:
    connection_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    row = SiteManagerConnection(
        id=connection_id,
        name=payload.name,
        api_key_blob=encrypted_key(cipher, connection_id, payload),
        revision=1,
        created_at=now,
        updated_at=now,
    )
    try:
        session.add(row)
        await session.flush()
    except IntegrityError as exc:
        if "UNIQUE constraint failed: sitemanager_connections.singleton_slot" in str(exc.orig):
            raise SiteManagerConnectionConflict("Site Manager connection is already configured") from None
        raise
    return row


async def update_connection(
    session: AsyncSession, cipher: ColumnCipher, payload: SiteManagerConnectionPatch
) -> SiteManagerConnection:
    row = await get_connection(session)
    changes = {}
    if "name" in payload.model_fields_set and payload.name != row.name:
        changes["name"] = payload.name
    if (blob := encrypted_key(cipher, row.id, payload)) is not None:
        changes["api_key_blob"] = blob
    if changes:
        changes.update(revision=SiteManagerConnection.revision + 1, updated_at=datetime.now(timezone.utc))
        result = await session.execute(
            update(SiteManagerConnection)
            .where(SiteManagerConnection.id == row.id)
            .values(**changes)
            .returning(SiteManagerConnection)
            .execution_options(populate_existing=True)
        )
        row = result.scalar_one_or_none()
        if row is None:
            raise SiteManagerConnectionNotFound("Site Manager connection is not configured")
    return row


async def delete_connection(session: AsyncSession) -> SiteManagerConnection:
    row = await get_connection(session)
    await session.delete(row)
    await session.flush()
    return row
