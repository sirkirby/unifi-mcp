"""Ask the relay about the bots and keys that reach this home, with this home's own token.

The relay decides what this home has a say in. Everything it answers is checked here, because the page shows it.
"""

from __future__ import annotations

import re

import aiohttp

from unifi_mcp_home.relay_link import TIMEOUT, LinkProblem
from unifi_mcp_home.settings import LEVELS
from unifi_mcp_home.web import plain, read_object

LARGEST = 1024 * 1024
UPDATE = "Your relay does not know this yet. On your computer, update it with: npx unifi-mcp-worker@latest upgrade"
# What the relay says no with, in words for the person.
REFUSED = {
    "unknown_home": "Your relay refuses this home. Make a new home code on your computer, and link this home again.",
    "not_confirmed": "This home is not confirmed yet. Go back to the computer where you got the home code.",
    "sign_in_off": "Bots can't sign in to your relay yet. On your computer, run: npx unifi-mcp-worker@latest connect",
    "shared": "This one reaches your other homes too, so you change it on the computer where you set up your relay.",
    "gone": "That is not there any more.",
}
_ADDRESS = re.compile(r"https://[A-Za-z0-9.-]+(?::\d{1,5})?/oauth/mcp")
_CODE = re.compile(r"[A-Za-z0-9-]{8,64}")


class TryLater(LinkProblem):
    """The relay did not say yes or no, so the same can be asked again."""


class NotUnderstood(LinkProblem):
    def __init__(self) -> None:
        super().__init__("Your relay gave an answer this container does not understand. Update both, then try again.")


async def ask(relay: dict, what: dict, connector: aiohttp.BaseConnector | None = None) -> dict:
    """One question or change, and the relay's answer. The certificate is checked as usual, redirects are refused."""
    try:
        async with aiohttp.ClientSession(
            trust_env=False, timeout=aiohttp.ClientTimeout(total=TIMEOUT), connector=connector
        ) as session:
            async with session.post(
                f"{relay['url']}/manage/connections",
                json=what,
                headers={"Authorization": f"Bearer {relay['token']}"},
                allow_redirects=False,
            ) as answer:
                status, said = answer.status, await read_object(answer, LARGEST)
    except (aiohttp.ClientError, OSError, TimeoutError):
        raise TryLater("Your relay did not answer. Check your home's internet connection, then try again.") from None
    if status == 200:
        return said
    if status == 429:
        raise TryLater("That was too much at once. Wait a minute, then try again.")
    if status == 404:
        raise LinkProblem(UPDATE)
    error = said.get("error")
    raise LinkProblem(REFUSED[error]) if isinstance(error, str) and error in REFUSED else NotUnderstood()


def read_list(said: dict) -> dict:
    """What reaches this home, and the address where bots sign in, or None while they can't."""
    found = said.get("connections")
    if not isinstance(found, list):
        raise NotUnderstood()
    return {
        "address": _address(said),
        "master_key": said.get("master_key") is True,
        "connections": [_connection(one) for one in found],
    }


def read_code(said: dict) -> dict:
    """A code that signs in one bot, and where."""
    address, code = _address(said), said.get("code")
    if address is None or not isinstance(code, str) or not _CODE.fullmatch(code):
        raise NotUnderstood()
    return {"id": _text(said, "id"), "address": address, "code": code}


def read_outcome(said: dict) -> dict:
    """What became of a code: ``open``, ``approved`` until the bot has what it needs, ``done`` or ``over``."""
    if said.get("state") == "open":
        return {"state": "open"}
    grant = said.get("grant")
    if said.get("state") != "used" or not isinstance(grant, dict) or grant.get("state") not in ("pending", "active"):
        return {"state": "over"}
    return {"state": "done" if grant.get("signed_in") is True else "approved"}


def _connection(one: object) -> dict:
    # A tuple, because what the relay sends may be a list or object, and those can't be looked up in a dict.
    if not isinstance(one, dict) or one.get("kind") not in ("bot", "key") or one.get("level") not in tuple(LEVELS):
        raise NotUnderstood()
    name, publisher, added, used = (one.get(key) for key in ("name", "publisher", "added", "used"))
    if type(added) is not int or not (used is None or type(used) is int):
        raise NotUnderstood()
    return {
        "id": _text(one, "id"),
        "kind": one["kind"],
        "name": (plain(name) if isinstance(name, str) else "") or "Unnamed",
        "publisher": plain(publisher) if isinstance(publisher, str) else None,
        "level": one["level"],
        "added": added,
        "used": used,
        "yours": one.get("yours") is True,
    }


def _address(said: dict) -> str | None:
    address = said.get("address")
    if address is None:
        return None
    if not isinstance(address, str) or not _ADDRESS.fullmatch(address):
        raise NotUnderstood()
    return address


def _text(said: dict, key: str) -> str:
    text = said.get(key)
    if not isinstance(text, str) or not text.isprintable() or not 0 < len(text) <= 200:
        raise NotUnderstood()
    return text
