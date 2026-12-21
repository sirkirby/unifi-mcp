"""Which console each stored controller is, recorded once and checked before every login.

A controller record names an address. The console answering at that address is
identified by Core's identity probe (:func:`unifi_core.targeting.read_console_identity`,
which sends no credentials). The first identity read for a record is stored
with it (trust on first use) and from then on every connection manager built
for the record checks it before it logs in, so a record never silently reaches
another console after an address moves. Changing a record's address, or asking
for it explicitly, clears the identity so the next connection records it again.

With more than one controller configured, a console whose identity cannot be
read is not connected to at all, and two records for one console are refused:
the API's operation gates are per record, so two records for one console would
let two writes reach it at once. With one controller, an unreadable identity
leaves the record unchecked, as before identities were recorded.
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from unifi_core.exceptions import UniFiConnectionError
from unifi_core.targeting import ConsoleIdentity, confirm_console_identity, read_console_identity

from unifi_api.db.models import Controller

logger = logging.getLogger(__name__)


def _same(column, value):
    """SQL equality that treats two NULLs as equal."""
    return column.is_(None) if value is None else column == value


class ConsoleIdentityRefused(ConnectionError):
    """The controller's console cannot be confirmed, so nothing is sent to it. The message is fixed text."""


async def controller_count(session: AsyncSession) -> int:
    """How many controllers are configured; more than one means every request names its controller."""
    return int((await session.execute(select(func.count()).select_from(Controller))).scalar_one())


async def console_identity_for(
    sessionmaker: async_sessionmaker[AsyncSession],
    controller: Controller,
    *,
    host: str,
    port: int,
) -> ConsoleIdentity | None:
    """The identity *controller*'s connection managers must check, recording it on first use.

    Raises:
        ConsoleIdentityRefused: The recorded identity no longer matches (or cannot
            be confirmed); with more than one controller configured, the identity
            could not be read; or the console is already configured as another
            controller.
    """
    if controller.console_identity:
        # Confirmed here too, so a console that moved is refused the same way for
        # every product before any manager is built; each manager still checks
        # its own logins after this.
        recorded = ConsoleIdentity.parse(controller.console_identity)
        failure = await confirm_console_identity(
            host,
            port,
            recorded,
            verify_ssl=controller.verify_tls,
            ssl_fingerprint=controller.tls_fingerprint,
            product="api",
            console_name=controller.name,
        )
        if failure is not None:
            # Core's text points MCP users at setup; here the record is reset instead.
            raise ConsoleIdentityRefused(
                failure.replace("re-run setup for it", "reset the controller's identity (reset_identity)")
            )
        return recorded
    async with sessionmaker() as session:
        several = await controller_count(session) > 1
    try:
        identity = await read_console_identity(
            host, port, verify_ssl=controller.verify_tls, ssl_fingerprint=controller.tls_fingerprint
        )
    # Identity and certificate failures are UniFiConnectionErrors; ValueError is a host that is not one.
    except (UniFiConnectionError, ValueError) as error:
        if not several:
            logger.info(
                "Controller %r: its console's identity could not be read (%s); it stays unchecked while it is the "
                "only controller.",
                controller.name,
                type(error).__name__,
            )
            return None
        raise ConsoleIdentityRefused(
            "The console's identity could not be read, so with more than one controller configured nothing is "
            "sent to it. Check that the console is reachable and its certificate setting is right."
        ) from None
    async with sessionmaker() as session:
        duplicate = (
            await session.execute(
                select(Controller.name).where(
                    Controller.console_identity == identity.token, Controller.id != controller.id
                )
            )
        ).scalar_one_or_none()
        if duplicate is not None:
            raise ConsoleIdentityRefused(
                f"This console is already configured as controller {duplicate!r}; remove one of the two records."
            )
        # Recorded only if nothing was recorded meanwhile and the record still
        # has the address and certificate settings that were probed: one
        # statement, so two first connections, or an edit during the probe,
        # cannot leave an identity read from another configuration.
        try:
            result = await session.execute(
                update(Controller)
                .where(
                    Controller.id == controller.id,
                    Controller.console_identity.is_(None),
                    Controller.base_url == controller.base_url,
                    Controller.verify_tls == controller.verify_tls,
                    _same(Controller.tls_fingerprint, controller.tls_fingerprint),
                )
                .values(console_identity=identity.token)
            )
            await session.commit()
        except IntegrityError:
            # Another record took this identity between the check and the write.
            raise ConsoleIdentityRefused(
                "This console is already configured as another controller; remove one of the two records."
            ) from None
        if result.rowcount != 1:
            row = await session.get(Controller, controller.id, populate_existing=True)
            if (
                row is None
                or row.base_url != controller.base_url
                or row.verify_tls != controller.verify_tls
                or row.tls_fingerprint != controller.tls_fingerprint
            ):
                raise ConsoleIdentityRefused(
                    "The controller's settings changed while its console was being identified; send the request again."
                )
            if row.console_identity and row.console_identity != identity.token:
                # Another connection recorded a different answer first; that record stands.
                return ConsoleIdentity.parse(row.console_identity)
    logger.info("Controller %r: recorded its console's identity.", controller.name)
    return identity
