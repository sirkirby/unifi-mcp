"""Link this home to its relay, and save that together with everything else in one step."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from unifi_mcp_home import relay_link
from unifi_mcp_home import settings as home
from unifi_mcp_home.relay_link import CodeRefused

# More than a relay's address, a token and the name it gives this home ever take.
ROOM_FOR_LINK = 4 * 1024
Link = Callable[[str, str, str], Awaitable[dict[str, str]]]


def unfinished(config_dir: Path) -> dict[str, str] | None:
    """A code that may have been used, or a link that was made, when the settings were not saved after it."""
    try:
        found = home.read_json(config_dir / home.LINK_FILE)
        if not relay_link.is_attempt(found):
            home.relay_from(found)
    except home.SettingsError:
        return None
    return found


def attempt(config_dir: Path, relay: str, code: str) -> dict[str, str]:
    """A code to use. One whose answer was lost works again only with the token it was sent with."""
    before = unfinished(config_dir)
    if before and before.get("url") == relay and _same(before.get("code", ""), code):
        return before
    return {"url": relay, "code": code, "token": relay_link.new_token()}


def _same(one: str, other: str) -> bool:
    return re.sub(r"[ -]", "", one).upper() == re.sub(r"[ -]", "", other).upper()


async def link_and_save(
    config_dir: Path, base: str | None, given: dict[str, str], apps: dict[str, dict], link: Link = relay_link.link
) -> dict:
    """Save *apps* with a link that was made before, or with the one a home code gives. The new settings.

    Nobody else can save meanwhile, so nothing they changed is lost and a code is not used in vain. Never ask the
    person anything in here: whoever else wants to save would wait for someone who walked away.
    """
    with home.saving(config_dir, base):
        # A code cuts off the device it replaces, so it is used only now that the rest is ready to save and the disk
        # has room for it.
        with home.room_for(config_dir / home.HOME_FILE, len(json.dumps(apps, indent=2)) + ROOM_FOR_LINK) as save:
            relay = given if "location_name" in given else await _use(config_dir, given, link)
            saved = {"id": uuid.uuid4().hex, "relay": relay, **apps}
            home.parse(saved)
            save(saved)
        (config_dir / home.LINK_FILE).unlink(missing_ok=True)
        return saved


async def _use(config_dir: Path, given: dict[str, str], link: Link) -> dict[str, str]:
    waiting = config_dir / home.LINK_FILE
    # Saved first: if the answer is lost, or this stops, the same code and token work again.
    home.write_private(waiting, given)
    with home.room_for(waiting, ROOM_FOR_LINK) as save:
        try:
            made = await link(given["url"], given["code"], given["token"])
        except CodeRefused:
            waiting.unlink(missing_ok=True)
            raise
        save(made)
    return made
