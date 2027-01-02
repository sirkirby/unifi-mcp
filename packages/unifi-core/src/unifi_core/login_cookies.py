"""The cookie jar of a console login that several requests share."""

from collections.abc import Mapping, Sequence
from http.cookies import Morsel

import aiohttp
from aiohttp.typedefs import LooseCookies
from yarl import URL


class LoginCookieJar(aiohttp.CookieJar):
    """Keeps a login's cookie until the next login replaces it.

    A UniFi OS console empties the login cookie with every 401. When a session ends under several requests,
    the 401 of a slow one arrives after another has logged in again. An ordinary jar then drops the new cookie,
    and the requests that are sent again go out without one: they are refused although the login worked.
    """

    def __init__(self) -> None:
        super().__init__(unsafe=True)  # A console is often addressed by its IP.

    def update_cookies(self, cookies: LooseCookies, response_url: URL = URL()) -> None:
        pairs = cookies.items() if isinstance(cookies, Mapping) else cookies
        kept = [(name, cookie) for name, cookie in pairs if (cookie.value if isinstance(cookie, Morsel) else cookie)]
        super().update_cookies(kept, response_url)

    def update_cookies_from_headers(self, headers: Sequence[str], response_url: URL) -> None:
        # What a response sets. It does not pass through update_cookies().
        kept = [header for header in headers if header.partition(";")[0].partition("=")[2].strip(' "')]
        super().update_cookies_from_headers(kept, response_url)


def forget_login(session: aiohttp.ClientSession | None) -> None:
    """Drop the cookie of the login before, so that the next login is sent without one."""
    jar = getattr(session, "cookie_jar", None)
    if isinstance(jar, LoginCookieJar):
        jar.clear()
