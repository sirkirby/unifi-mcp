"""Dual authentication strategy for UniFi controllers."""

import enum
import logging
from dataclasses import dataclass
from typing import Any, Protocol

import aiohttp
from yarl import URL

from unifi_core.exceptions import UniFiAuthError
from unifi_core.late_secrets import LateSecrets

logger = logging.getLogger(__name__)


def api_key_variables(env_prefix: str | None) -> str | None:
    """The server environment variables that carry an API key, or None.

    Named only for a caller that reads them (an MCP server passes its prefix);
    the API server keeps the key on the controller record. The shared key
    applies only on the console ``UNIFI_HOST`` names.
    """
    if isinstance(env_prefix, str) and env_prefix:
        return f"UNIFI_{env_prefix}_API_KEY (or UNIFI_API_KEY on the UNIFI_HOST console)"
    return None


def session_credentials_remediation(env_prefix: str | None) -> str:
    """Fixed text naming where session credentials go; see :func:`api_key_variables`."""
    if isinstance(env_prefix, str) and env_prefix:
        return f"Configure UNIFI_{env_prefix}_USERNAME and UNIFI_{env_prefix}_PASSWORD."
    return "Add a username and password to this controller's configuration."


class AuthMethod(enum.Enum):
    LOCAL_ONLY = "local_only"
    API_KEY_ONLY = "api_key_only"
    EITHER = "either"
    BOTH = "both"

    @classmethod
    def from_string(cls, value: str | None) -> "AuthMethod":
        if value is None:
            return cls.LOCAL_ONLY
        try:
            return cls(value)
        except ValueError:
            logger.warning("[auth] Unknown auth method '%s', defaulting to local_only", value)
            return cls.LOCAL_ONLY


class LocalAuthProvider(Protocol):
    """Contract that each app fulfills for local auth."""

    async def get_session(self) -> aiohttp.ClientSession: ...


@dataclass(frozen=True)
class AuthenticationStatus:
    """Credential configuration is not proof that a controller accepts it.

    None means a path has not been verified. Products retain their own transports
    and capability checks; this value performs no I/O and contains no secrets.
    """

    session_configured: bool = False
    api_key_configured: bool = False
    session_available: bool | None = None
    api_key_available: bool | None = None

    def configured(self, requirement: AuthMethod) -> bool:
        if requirement is AuthMethod.LOCAL_ONLY:
            return self.session_configured
        if requirement is AuthMethod.API_KEY_ONLY:
            return self.api_key_configured
        if requirement is AuthMethod.BOTH:
            return self.session_configured and self.api_key_configured
        return self.session_configured or self.api_key_configured


class UniFiAuth:
    """Dual auth: API key and/or local auth provider."""

    def __init__(
        self,
        api_key: str | None = None,
        local_provider: LocalAuthProvider | None = None,
        late_secrets: LateSecrets | None = None,
    ):
        """``late_secrets`` may hold the ``api_key``; it is then read when first used."""
        self._api_key = api_key
        self._late = late_secrets or LateSecrets()
        self._local_provider = local_provider

    @property
    def has_api_key(self) -> bool:
        return bool(self._api_key) or "api_key" in self._late

    @property
    def has_local(self) -> bool:
        return self._local_provider is not None

    def set_local_provider(self, provider: LocalAuthProvider) -> None:
        self._local_provider = provider

    async def get_api_key_session(self, controller_url: str, **session_options: Any) -> aiohttp.ClientSession:
        """Return a session that sends the API key only to *controller_url*'s origin.

        The key is attached per request by session middleware, never as a default
        header: aiohttp re-sends default headers on every redirect hop, so a redirect
        to another host would carry the key with it. Middleware runs on every hop, so
        a request that leaves the controller origin is refused before it is sent. A
        per-request ``middlewares=`` override drops the key rather than leaking it.
        """
        if not self.has_api_key:
            raise UniFiAuthError("API key authentication not configured for this controller.")
        target = URL(controller_url)
        if not target.absolute or target.scheme not in {"http", "https"}:
            raise UniFiAuthError("API key sessions require an absolute http(s) controller URL.")
        origin = (target.scheme, target.host, target.port)
        # Not left to the first request, whose own time limit would count the read.
        await self._late.settle("api_key")

        async def attach_api_key(request: aiohttp.ClientRequest, handler: Any) -> aiohttp.ClientResponse:
            if (request.url.scheme, request.url.host, request.url.port) != origin:
                raise UniFiAuthError("API-key requests cannot leave the configured controller.")
            await self._late.settle("api_key")
            request.headers["X-API-Key"] = self._late.get("api_key", self._api_key)
            response = await handler(request)
            if response.status == 401:
                self._late.refused("api_key")
            return response

        middlewares = (*session_options.pop("middlewares", ()), attach_api_key)
        return aiohttp.ClientSession(middlewares=middlewares, **session_options)

    async def get_local_session(self) -> aiohttp.ClientSession:
        if not self.has_local:
            raise UniFiAuthError("Local authentication not configured for this controller.")
        return await self._local_provider.get_session()

    async def get_session(self, method: AuthMethod, controller_url: str | None = None) -> aiohttp.ClientSession:
        if method == AuthMethod.BOTH:
            raise UniFiAuthError("Both authentication paths are required; request each session explicitly.")
        if method == AuthMethod.API_KEY_ONLY:
            return await self._api_key_session_for(controller_url)
        elif method == AuthMethod.LOCAL_ONLY:
            return await self.get_local_session()
        elif method == AuthMethod.EITHER:
            if self.has_api_key:
                return await self._api_key_session_for(controller_url)
            return await self.get_local_session()
        raise UniFiAuthError(f"Unknown auth method: {method}")

    async def _api_key_session_for(self, controller_url: str | None) -> aiohttp.ClientSession:
        if controller_url is None:
            raise UniFiAuthError("API key sessions require the controller URL the key may be sent to.")
        return await self.get_api_key_session(controller_url)
