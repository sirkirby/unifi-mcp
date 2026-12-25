"""Link this home to its relay, and save that together with everything else in one step.

``/config/link.json`` holds what has begun and is not in the settings yet: a code that was sent, with the token it was
sent with, or the link it gave. A relay accepts a used code only with that same token, so losing one loses the code.
The newest is the file itself, and older ones stand in its ``before``::

    {"url": "https://...", "code": "HOME-...", "token": "...", "location_name": "Home", "before": [{...}]}

Only this module reads or changes it, and only while it holds the settings.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from unifi_mcp_home import relay_link
from unifi_mcp_home import settings as home
from unifi_mcp_home.relay_link import CodeRefused, NotReached

# More than a relay's address, a token and the name it gives this home ever take, for each one that is kept.
ROOM_FOR_LINK = 4 * 1024
MOST_KEPT = 20
Link = Callable[[str, str, str], Awaitable[dict[str, str]]]


def unfinished(config_dir: Path) -> dict[str, str] | None:
    """The newest code that may have been used, or link that was made, without the settings being saved after it."""
    return next(iter(_kept(config_dir)), None)


def is_made(link: dict[str, str]) -> bool:
    """Whether this is a link the relay gave, and not a code that still has to be used."""
    return "location_name" in link


def forget(config_dir: Path, link: dict[str, str]) -> None:
    """Give up on one that was not finished."""
    with home.locked(config_dir):
        _keep(config_dir, [one for one in _kept(config_dir) if one["token"] != link["token"]])


async def link_and_save(
    config_dir: Path,
    base: str | None,
    given: dict[str, str],
    apps: dict[str, dict],
    link: Link = relay_link.link,
    check: Callable[[], None] = lambda: None,
) -> dict:
    """Save *apps* with a link that was made, or with the one a code gives: *given* is either. The new settings.

    Nobody else can save meanwhile, so nothing they changed is lost and a code is not used in vain. Never ask the
    person anything in here: whoever else wants to save would wait for someone who walked away. *check* can stop it
    with an error, for what must still be so at the moment of saving.
    """
    with home.saving(config_dir, base):
        check()
        # A code cuts off the device it replaces, so it is used only now that the rest is ready to save and the disk
        # has room for it.
        with home.room_for(config_dir / home.HOME_FILE, len(json.dumps(apps, indent=2)) + ROOM_FOR_LINK) as save:
            made = given if is_made(given) else await _use(config_dir, given, link)
            saved = {"id": uuid.uuid4().hex, "relay": {key: made[key] for key in home.RELAY_KEYS}, **apps}
            home.parse(saved)
            save(saved)
        _keep(config_dir, [one for one in _kept(config_dir) if one["token"] != made["token"]])
        return saved


async def _use(config_dir: Path, given: dict[str, str], link: Link) -> dict[str, str]:
    """The link that a code gives, or gave before."""
    before = _kept(config_dir)
    known = next((one for one in before if _same(one, given)), None)
    if known and is_made(known):
        return known
    trying = known or {"url": given["url"], "code": given["code"], "token": relay_link.new_token()}
    others = [one for one in before if one is not known]
    # Saved first: if the answer is lost, or this stops, the same code and token work again.
    _keep(config_dir, [trying, *others])
    with home.room_for(config_dir / home.LINK_FILE, ROOM_FOR_LINK) as save:
        try:
            made = {**await link(trying["url"], trying["code"], trying["token"]), "code": trying["code"]}
        except CodeRefused:
            _keep(config_dir, others)
            raise
        except NotReached:
            # This try used nothing. One before it may have.
            _keep(config_dir, before)
            raise
        # One that worked takes the place of all before it.
        save(made)
    return made


def _same(one: dict[str, str], other: dict[str, str]) -> bool:
    def code(link: dict[str, str]) -> str:
        return re.sub(r"[ -]", "", link.get("code", "")).upper()

    return one["url"] == other["url"] and code(one) == code(other)


def _kept(config_dir: Path) -> list[dict[str, str]]:
    """What has begun, the newest first. What cannot be used is left out."""
    try:
        newest = home.read_json(config_dir / home.LINK_FILE)
    except home.SettingsError:
        return []
    before = newest.pop("before", None)
    return [one for one in [newest, *(before if isinstance(before, list) else [])] if _is_whole(one)]


def _is_whole(one: object) -> bool:
    if not isinstance(one, dict):
        return False
    needed = home.RELAY_KEYS if is_made(one) else ("url", "code", "token")
    return all(isinstance(one.get(key), str) and one[key] for key in needed)


def _keep(config_dir: Path, links: list[dict[str, str]]) -> None:
    path = config_dir / home.LINK_FILE
    if not links:
        path.unlink(missing_ok=True)
        return
    newest, *before = links[:MOST_KEPT]
    home.write_private(path, {**newest, **({"before": before} if before else {})})
