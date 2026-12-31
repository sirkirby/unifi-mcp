"""Say which server has no login at a console right now, why, and what happens next."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from unifi_core import sign_ins

from unifi_mcp_home.settings import ProductSettings
from unifi_mcp_home.web import plain

# In the settings folder, so a container that is started again still knows of the sign-ins before.
RECORD = "sign-ins.db"


def share_turns(config_dir: Path) -> None:
    """Count sign-ins together with the servers, and be able to read how theirs went."""
    os.environ.pop(sign_ins.NAME_VARIABLE, None)
    sign_ins.share_turns(config_dir / RECORD)


def to_tell(products: Iterable[ProductSettings]) -> list[str]:
    """One sentence for each login that did not work or still waits. Empty when all is well."""
    return [
        text
        for item in products
        for handle, host, port, key in item.reached
        if (text := _tell(item.product.name, handle, host, port, key))
    ]


def _tell(name: str, handle: str, host: str, port: int, key: bool) -> str:
    went = sign_ins.last_login(name, host, port)
    if went in (None, sign_ins.WORKED):
        return ""
    where = f"{name.capitalize()} on {plain(handle)}" if handle else name.capitalize()
    meanwhile = " Until then it can do only what its API key allows." if key else ""
    if went == sign_ins.REFUSED:
        return f"{where}: the console refused the login. Check the username and password.{meanwhile}"
    if went == sign_ins.FAILED:
        return f"{where}: the login did not work because the console did not answer as expected.{meanwhile}"
    seconds = round(sign_ins.seconds_until_free(host, port))
    when = f"in about {seconds} seconds" if seconds else "in a moment"
    return (
        f"{where}: waiting to log in. UniFi takes only {sign_ins.PER_MINUTE} sign-ins a minute, "
        f"so it logs in by itself {when}.{meanwhile}"
    )
