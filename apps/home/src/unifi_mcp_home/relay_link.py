"""Trade a home code for this home's relay token."""

from __future__ import annotations

import re
import secrets

import aiohttp

from unifi_mcp_home.web import read_object

TIMEOUT = 20
# As it is printed first, then as someone may type it. An address can hold the word "home" too.
_PRINTED = re.compile(r"(?<![A-Z0-9-])HOME(?:-[A-Z2-7]{4}){4}(?![A-Z0-9-])", re.IGNORECASE)
_TYPED = re.compile(r"(?<![A-Z0-9.-])HOME(?:[ -]*[A-Z2-7]){16}(?![A-Z0-9.-])", re.IGNORECASE)


class LinkProblem(Exception):
    """Something the person can act on. Never holds the code or a token."""


class CodeRefused(LinkProblem):
    """The relay answered, and this code will never work."""


def is_attempt(saved: dict) -> bool:
    """Whether this is a code whose use may have started, with no answer kept yet."""
    return all(isinstance(saved.get(key), str) and saved[key] for key in ("url", "code", "token"))


def new_token() -> str:
    return secrets.token_urlsafe(32)


def parse_home_code(text: str) -> tuple[str | None, str]:
    """The relay's address, when it was pasted along, and the code."""
    found = _PRINTED.search(text) or _TYPED.search(text)
    if found is None:
        raise LinkProblem("That does not look like a home code. It starts with HOME- and has four more groups.")
    address = (text[: found.start()] + text[found.end() :]).strip(" /#")
    return (parse_relay(address) if address else None), found[0]


def parse_relay(text: str) -> str:
    host = text.strip().removeprefix("https://").strip("/")
    if not re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z0-9-]+(?::\d{1,5})?", host):
        raise LinkProblem("The relay's address looks like unifi-mcp-relay.your-name.workers.dev")
    return f"https://{host.lower()}"


async def link(relay: str, code: str, token: str) -> dict[str, str]:
    """Use a home code, and return this home's relay link.

    The device brings its own token, and asking again with the same code and token
    gets the same answer, so nothing is lost when an answer is. The relay's
    certificate is checked as usual, and redirects are refused.
    """
    try:
        async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as session:
            async with session.post(
                f"{relay}/enroll", json={"code": code, "token": token}, allow_redirects=False
            ) as answer:
                status, home = answer.status, await read_object(answer, 16 * 1024)
    except (aiohttp.ClientError, OSError, TimeoutError):
        raise LinkProblem(
            f"Could not reach {relay}. Check the address and this device's internet connection."
        ) from None
    if status == 403:
        raise CodeRefused(
            "The relay did not accept that code. A code works once, for an hour. Make a new one and try again."
        )
    if status == 429:
        raise LinkProblem("Too many tries. Wait a minute, then try again.")
    if status in (404, 401):
        raise CodeRefused("That relay does not know home codes yet. Update it with: npx unifi-mcp-worker upgrade")
    given, name = home.get("token"), home.get("location_name")
    if status != 201 or not isinstance(given, str) or not isinstance(name, str) or not given or not name:
        raise LinkProblem(f"The relay gave an answer this container does not understand ({status}).")
    return {"url": relay, "token": given, "location_name": name}
