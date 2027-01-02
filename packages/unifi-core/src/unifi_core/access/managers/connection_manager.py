"""Connection management for UniFi Access.

Handles authentication and communication with the UniFi Access controller
via two independent auth paths:

1. **API key path** -- uses ``py-unifi-access`` (``UnifiAccessApiClient``) on the
   dedicated Access API port (default 12445).
2. **Proxy session path** -- logs in via ``/api/auth/login`` on the UniFi OS
   Console (port 443) and proxies requests through
   ``/proxy/access/api/v2/...`` with cookie + CSRF token.

At least one path must succeed during :meth:`initialize`; otherwise it
returns ``False`` and records :attr:`last_connection_error`.  Managers
decorated with :func:`reconnects_on_demand` then make one rate-limited
reconnect attempt before an operation while the controller stays
unreachable, and an authentication rejection pauses those attempts on an
escalating cool-down so repeated calls cannot lock the account out.  A console
that takes no more logins for now is not such a rejection
(:mod:`unifi_core.sign_ins`): the API key serves meanwhile, and the proxy
session is regained in the background.  When both are available the caller can
choose which path to use per-request (API client is generally preferred for
supported endpoints; the proxy path covers everything else).
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import ssl
import time
from typing import Any, Awaitable, Callable, Dict, TypeVar

import aiohttp

from unifi_core import sign_ins
from unifi_core.auth import AuthenticationStatus, AuthMethod, api_key_variables
from unifi_core.connect_attempt import ConnectAttempt
from unifi_core.exceptions import UniFiAuthError, UniFiConnectionError, UniFiRateLimitError
from unifi_core.late_secrets import STILL_READING, LateSecrets, SecretNotReadError
from unifi_core.login_cookies import LoginCookieJar, forget_login
from unifi_core.operation_gate import write_request_bound
from unifi_core.redaction import (
    append_exception_hint,
    strip_exception_url_origins,
    strip_origins_from_methods,
    strip_url_origins,
)
from unifi_core.request_budget import create_uncharged_task
from unifi_core.request_paths import check_request_path
from unifi_core.retry import RetryPolicy, retry_with_backoff
from unifi_core.support_bundle import (
    ConnectivityProbe,
    SafeConnectionAttempt,
    connection_attempt_failed,
    connection_attempt_not_configured,
    connection_attempt_started,
    connection_attempt_succeeded,
    connectivity_http_outcome,
    connectivity_probe_result,
    failure_label,
)
from unifi_core.support_transport import no_retry_support_request
from unifi_core.targeting.identity import confirm_console_identity
from unifi_core.targeting.model import ConsoleIdentity
from unifi_core.tls import (
    CertificateVerificationError,
    SslSetting,
    certificate_error_hint,
    certificate_failure,
    certificate_safe_middleware,
    is_certificate_error,
    parse_fingerprint,
    ssl_setting,
)

logger = logging.getLogger(__name__)

# Automatic reconnects make one attempt per interval, each bounded by a timeout,
# so a controller that stays down costs at most one short wait per interval
# instead of a wait on every call.
_RECONNECT_MIN_INTERVAL_SECONDS = 30.0
_CONNECT_ATTEMPT_TIMEOUT_SECONDS = 15.0

_DEVELOPER_REQUEST_TIMEOUT_SECONDS = 10.0

# Auth-circuit cool-down: a rejected login blocks automatic reconnects for the
# base interval, doubling per consecutive rejection up to the cap, then allows
# one half-open attempt. Retrying a rejected login on every call is what locks
# controller accounts out.
_RECONNECT_BLOCK_BASE_SECONDS = 60.0
_RECONNECT_BLOCK_MAX_SECONDS = 900.0

_PROXY_REJECTED_STATUSES = frozenset({401, 403})

# The start-up identity check asks a console that did not answer on the same
# schedule as the start-up connection's own back-off.
_STARTUP_IDENTITY_ATTEMPTS = 4
_STARTUP_IDENTITY_RETRY_DELAY_SECONDS = 2.0

# A 403 names only the request; the caller cannot tell a missing role from an
# outage. Fixed text: it never quotes the controller.
_PROXY_FORBIDDEN_HINT = (
    "The Access account lacks permission for this operation; changes need a role with Full Management "
    "of Access, and user changes need permission to manage UniFi OS users."
)
_API_TOKEN_FORBIDDEN_HINT = (
    "The UniFi Access API token lacks the permission this operation needs; "
    "grant it in the token's permission settings in the Access application."
)

# Every py-unifi-access request passes through these client methods, which
# quote the absolute request URL or aiohttp's "Cannot connect to host <host>".
_SDK_REQUEST_METHODS = ("_request", "get_thumbnail")


def _write_bounded(method: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """``method`` bounded, inside a held write, by what is left of its hold budget."""

    @functools.wraps(method)
    async def bounded(*args: Any, **kwargs: Any) -> Any:
        async with write_request_bound():
            return await method(*args, **kwargs)

    return bounded


def _hint_forbidden_api_token(error: BaseException) -> None:
    try:
        from unifi_access_api import ApiForbiddenError
    except ImportError:  # pragma: no cover - the [access] extra ships the SDK
        return
    if isinstance(error, ApiForbiddenError):
        append_exception_hint(error, _API_TOKEN_FORBIDDEN_HINT)


def access_api_token_remediation(env_prefix: str | None) -> str:
    """Fixed text naming where a valid Access API token goes."""
    variables = api_key_variables(env_prefix)
    if variables:
        return f"Set {variables} to a valid UniFi Access API token."
    return "Add a valid UniFi Access API token to this controller's configuration."


class AccessUnavailableError(UniFiConnectionError):
    """No auth path can serve the operation; carries the last connection failure."""


class _IdentityRefused(Exception):
    """The console could not be confirmed before a connection attempt; the failure is already recorded."""


class AccessConnectionManager:
    """Manages the dual-path connection to the UniFi Access controller.

    Parameters
    ----------
    host:
        IP or hostname of the UniFi OS Console running Access.
    username:
        Local admin username (required for proxy path).
    password:
        Local admin password (required for proxy path).
    port:
        HTTPS port for the UniFi OS Console (default 443).
    verify_ssl:
        Whether to verify the server's TLS certificate (default ``False``).
    ssl_fingerprint:
        SHA-256 fingerprint of the certificate on ``port``. When set, it pins
        the proxy path and takes precedence over ``verify_ssl``; see
        :mod:`unifi_core.tls`.
    api_ssl_fingerprint:
        The same for the developer API on ``api_port``, which presents a
        different certificate. A path with no pin and no ``verify_ssl`` is
        refused while the other path is pinned, before its credentials are sent.
    tls_env_prefix:
        Server-specific prefix naming the settings a certificate error points
        at, e.g. ``"ACCESS"``. Leave unset for a consumer that does not read
        those variables.
    api_key:
        Optional API key for the official Access API (port ``api_port``).
    api_port:
        Port for the ``py-unifi-access`` API (default 12445).
    auth_failure_hint:
        Fixed text appended to the connection failure when the controller
        rejected the credentials or none are configured, and to no other
        failure. It is shown to callers verbatim, so it must not carry a secret.
    console_identity:
        The identity recorded when this console was set up. When given, every
        connection, reconnection and proxy re-login first reads the console's
        identity (no credentials sent) and stops if it differs or cannot be
        read; see :mod:`unifi_core.targeting.identity`.
    console_name:
        The console's handle when a server reaches several; logs name the
        console by it and never by its address.
    late_secrets:
        A ``password`` or ``api_key`` that is read when a connection is made.
    """

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        port: int = 443,
        verify_ssl: bool = False,
        api_key: str | None = None,
        api_port: int = 12445,
        ssl_fingerprint: str | None = None,
        tls_env_prefix: str | None = None,
        api_ssl_fingerprint: str | None = None,
        auth_failure_hint: str | None = None,
        *,
        console_identity: ConsoleIdentity | None = None,
        console_name: str | None = None,
        late_secrets: LateSecrets | None = None,
    ) -> None:
        self.host = host
        self.username = username
        self.password = password
        self.port = port
        self.verify_ssl = verify_ssl
        self.ssl_fingerprint = ssl_fingerprint
        self.api_ssl_fingerprint = api_ssl_fingerprint
        self.tls_env_prefix = tls_env_prefix
        self.auth_failure_hint = auth_failure_hint
        self.console_identity = console_identity
        self.console_name = console_name
        # A malformed pin fails here, not on the first request.
        ssl_setting(verify_ssl, ssl_fingerprint)
        ssl_setting(verify_ssl, api_ssl_fingerprint)

        # Path 1: py-unifi-access (API key auth on dedicated port)
        self._api_client: Any | None = None  # UnifiAccessApiClient
        self._api_key = api_key
        self._late = late_secrets or LateSecrets()
        self._api_port = api_port
        self._api_session: aiohttp.ClientSession | None = None

        # Path 2: Proxy session (cookie + CSRF on UniFi OS Console port)
        self._proxy_session: aiohttp.ClientSession | None = None
        self._csrf_token: str = ""
        self._auth_lock = asyncio.Lock()

        # State
        self._api_client_available = False
        self._proxy_available = False
        self._initialized = False
        self._last_connection_error: str | None = None
        self._path_failures: list[BaseException] = []
        self._api_certificate_failure: str | None = None
        self._proxy_certificate_failure: str | None = None
        self._last_attempt_at: float | None = None
        self._reconnect_lock = asyncio.Lock()
        self._attempt = ConnectAttempt()
        self._reconnect_block_until = 0.0
        self._reconnect_block_count = 0
        self._reconnect_callbacks: list[Callable[[], Awaitable[None]]] = []
        # Gets the proxy session back while the API key serves; see _regain_proxy_session().
        self._regaining: asyncio.Task[None] | None = None
        # Why there is no proxy session beside an API key that works (fixed text).
        self._why_no_proxy: str | None = None
        # When a call may send a login again that did not work while the API key serves.
        self._login_failures = 0
        self._login_again_at = 0.0
        self._closed = False
        self._initialize_attempted = False
        self._support_attempt = SafeConnectionAttempt().model_dump(mode="json")
        self._api_support_attempt = (
            SafeConnectionAttempt().model_dump(mode="json") if self.has_api_key else connection_attempt_not_configured()
        )
        self._proxy_support_attempt = (
            SafeConnectionAttempt().model_dump(mode="json")
            if self._login_configured
            else connection_attempt_not_configured()
        )

    # ------------------------------------------------------------------
    # SSL helper
    # ------------------------------------------------------------------

    @functools.cached_property
    def _unverified_context(self) -> ssl.SSLContext:
        """Cached to avoid recreating the SSL context (and reloading the CA bundle) on every request."""
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _path_context(self, fingerprint: str | None) -> ssl.SSLContext | SslSetting:
        """A path's aiohttp ``ssl=`` value: its pin if set, otherwise ``verify_ssl`` decides."""
        setting = ssl_setting(self.verify_ssl, fingerprint)
        return self._unverified_context if setting is False else setting

    @property
    def _ssl_context(self) -> ssl.SSLContext | SslSetting:
        """The proxy path's ``ssl=`` value."""
        return self._path_context(self.ssl_fingerprint)

    @property
    def _api_ssl_context(self) -> ssl.SSLContext | SslSetting:
        """The developer API path's ``ssl=`` value."""
        return self._path_context(self.api_ssl_fingerprint)

    @staticmethod
    def _unpinned_beside_a_pin(context: ssl.SSLContext | SslSetting, other_fingerprint: str | None) -> bool:
        """Whether a path would go unchecked though the operator pinned the other one."""
        return isinstance(context, ssl.SSLContext) and parse_fingerprint(other_fingerprint) is not None

    @property
    def _api_pin_variable(self) -> str | None:
        return f"UNIFI_{self.tls_env_prefix}_API_SSL_FINGERPRINT" if self.tls_env_prefix else None

    def _unpinned_path_refusal(self, pin_variable: str | None) -> CertificateVerificationError:
        fix = f"Set {pin_variable}" if pin_variable else "Pin it"
        return CertificateVerificationError(
            f"Not used: the other path is pinned and this one is not, so its certificate would go unchecked. {fix} "
            "with this port's SHA-256 fingerprint."
        )

    def _path_certificate_failure(self, error: BaseException, pin_variable: str | None) -> str | None:
        """The fixed text to report for a path's failed attempt, when it was a certificate failure."""
        if not is_certificate_error(error):
            return None
        if isinstance(error, CertificateVerificationError):
            return str(error)
        return str(certificate_failure(error, env_prefix=self.tls_env_prefix, pin_variable=pin_variable))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self) -> bool:
        """Authenticate via API key and/or proxy session.

        Tries both paths independently.  Uses ``retry_with_backoff`` from
        :mod:`unifi_core.retry` so transient network errors during startup
        are retried; a rejected login is not retried and opens the auth
        circuit instead.

        Returns ``True`` when at least one path succeeds, ``False`` otherwise.
        On failure :attr:`last_connection_error` says whether credentials are
        missing, the controller rejected them, or it could not be reached.

        It runs as the manager's one connection attempt, so a server can call
        it in the background and operations wait on it within a bound.
        """
        self._closed = False
        self._initialize_attempted = True
        if self._initialized and (self._api_client_available or self._proxy_available):
            return True
        if self._attempt.in_progress:
            # Let an automatic reconnect finish rather than run a second attempt.
            if await self._attempt.join():
                return True
        self._attempt.start(self._initialize_with_retries, name="access-connect")
        return await self._attempt.join()

    async def _initialize_with_retries(self) -> bool:
        self._support_attempt = connection_attempt_started()
        if not self._credentials_configured():
            error = UniFiConnectionError(
                self._with_auth_failure_hint(
                    "No UniFi Access credentials are configured. Set an API key or a username and password."
                )
            )
            self._record_connect_failure(error)
            return False
        if not await self._read_secrets():
            return False
        policy = RetryPolicy(
            max_retries=3,
            base_delay=2.0,
            max_delay=30.0,
            retryable_exceptions=(UniFiConnectionError,),
        )
        attempts = 0

        async def _confirmed_attempt() -> None:
            # Every attempt confirms the console first: the address can reach
            # another console during the back-off. The first is asked on the
            # start-up schedule; a refusal is final and ends the back-off.
            nonlocal attempts
            attempts += 1
            schedule = (
                {"attempts": _STARTUP_IDENTITY_ATTEMPTS, "retry_delay": _STARTUP_IDENTITY_RETRY_DELAY_SECONDS}
                if attempts == 1
                else {}
            )
            if not await self._confirm_console_identity(**schedule):
                raise _IdentityRefused
            await self._connect_once()

        try:
            await retry_with_backoff(_confirmed_attempt, policy=policy)
        except _IdentityRefused:
            # Recorded by the check; no login was attempted.
            return False
        except Exception as exc:
            self._record_connect_failure(exc)
            return False
        finally:
            self._last_attempt_at = time.monotonic()
        self._mark_connected()
        return True

    def connect_on_demand(self) -> None:
        """Let the first operation make the connection, instead of :meth:`initialize`."""
        self._closed = False
        self._initialize_attempted = True

    async def reconnect(self) -> bool:
        """Make one automatic reconnect attempt when one is due.

        Returns ``True`` when connected afterwards.  Skips the attempt while
        connected, after :meth:`close`, during the auth cool-down, or within
        the minimum interval since the last attempt.  Registered reconnect
        callbacks run after a successful attempt.

        Callers share one attempt, including a start-up :meth:`initialize`
        still running, and wait for it only within the attempt's wait window;
        the attempt itself continues in the background.
        """
        if not self._attempt.in_progress:
            if not self.reconnect_due:
                return self.is_connected
            self._attempt.start(self._reconnect_once, name="access-reconnect")
        await self._attempt.wait()
        return self.is_connected

    async def _reconnect_once(self) -> bool:
        async with self._reconnect_lock:
            if not self.reconnect_due:
                return self.is_connected
            logger.info("[access-cm] Attempting automatic reconnect to %s", self._console_label())
            self._support_attempt = connection_attempt_started()
            if not await self._read_secrets() or not await self._confirm_console_identity():
                return False
            try:
                await self._connect_once()
            except Exception as exc:
                self._record_connect_failure(exc)
                return False
            finally:
                self._last_attempt_at = time.monotonic()
            self._mark_connected()
        await self._run_reconnect_callbacks()
        return True

    @property
    def connect_in_progress(self) -> bool:
        """Whether a connection attempt, at start-up or automatic, is running."""
        return self._attempt.in_progress

    @property
    def reconnect_due(self) -> bool:
        """Whether an automatic reconnect attempt would run now.

        Only a manager whose owner has called :meth:`initialize` or
        :meth:`connect_on_demand` connects; one that was never started stays inert.
        """
        if not self._initialize_attempted or self._closed or self.is_connected:
            return False
        if not self._credentials_configured():
            return False
        if self._reconnect_block_remaining() > 0:
            return False
        return self._reconnect_interval_remaining() <= 0

    def add_reconnect_callback(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Run ``callback`` after each successful automatic reconnect."""
        self._reconnect_callbacks.append(callback)

    async def _run_reconnect_callbacks(self) -> None:
        for callback in list(self._reconnect_callbacks):
            try:
                await callback()
            except Exception as exc:
                logger.error("[access-cm] Reconnect callback failed: %s", type(exc).__name__)

    def _console_label(self) -> str:
        """How logs name this console: its handle when it has one, never its address."""
        return f"UniFi Access on console {self.console_name!r}" if self.console_name else "UniFi Access"

    async def _check_console_identity(
        self, attempts: int | None = None, retry_delay: float | None = None
    ) -> str | None:
        """``None`` when the console is confirmed (or has no recorded identity), else the fixed failure text."""
        # Both paths log in to the same console: the proxy path's TLS settings check its identity.
        return await confirm_console_identity(
            self.host,
            self.port,
            self.console_identity,
            verify_ssl=self.verify_ssl,
            ssl_fingerprint=self.ssl_fingerprint,
            attempts=attempts,
            retry_delay=retry_delay,
            product="access",
            console_name=self.console_name,
        )

    async def _confirm_console_identity(self, *, attempts: int | None = None, retry_delay: float | None = None) -> bool:
        """Whether a connection may log in: the console is still the one recorded for it.

        Sends no credentials on either path. A failure is recorded as the
        connection error, without opening the auth circuit (no login was
        rejected), and spaces the next automatic reconnect like any failed attempt.
        """
        failure = await self._check_console_identity(attempts, retry_delay)
        if failure is None:
            return True
        self._not_logging_in(failure)
        return False

    async def _read_secrets(self) -> bool:
        """Read a login that is kept elsewhere. A failure is recorded as the connection error."""
        try:
            await self._late.settle("password", "api_key")
        except SecretNotReadError as error:
            self._not_logging_in(str(error))
            logger.error("[access-cm] Not connecting to %s: %s", self._console_label(), error)
            return False
        self.password = self._late.get("password", self.password)
        self._api_key = self._late.get("api_key", self._api_key)
        return True

    def _not_logging_in(self, failure: str) -> None:
        """Record why no login was sent, in fixed text."""
        self._support_attempt = connection_attempt_failed(UniFiConnectionError(failure))
        self._last_connection_error = failure
        self._initialized = False
        self._last_attempt_at = time.monotonic()

    def _credentials_configured(self) -> bool:
        return self.authentication_status.configured(AuthMethod.API_KEY_ONLY) or self._login_configured

    @property
    def _login_configured(self) -> bool:
        """Whether a username and password are set, read or not."""
        return bool(self.username and (self.password or "password" in self._late))

    async def _connect_once(self) -> None:
        """Try every configured path once, bounded by the attempt timeout.

        Raises :class:`UniFiAuthError` when a path was rejected and none
        connected, and :class:`UniFiConnectionError` when none could be
        reached.
        """
        self._path_failures = []
        self._api_certificate_failure = None
        self._proxy_certificate_failure = None
        try:
            async with asyncio.timeout(_CONNECT_ATTEMPT_TIMEOUT_SECONDS):
                await self._try_api_client()
            await self._try_proxy_in_turn()
        except asyncio.CancelledError:
            await self._discard_unavailable_sessions()
            raise
        except TimeoutError:
            await self._discard_unavailable_sessions()
            raise UniFiConnectionError(
                f"Timed out after {_CONNECT_ATTEMPT_TIMEOUT_SECONDS:.0f}s connecting to UniFi Access. "
                "Check that the configured host is reachable."
            ) from None
        if self._api_client_available or self._proxy_available:
            note = self._certificate_failure_note()
            if note:
                logger.warning("[access-cm] %s", note)
            return
        if any(self._is_rejected_login(failure) for failure in self._path_failures):
            raise UniFiAuthError(self._rejected_message())
        if limit := self._sign_in_limit():
            raise limit
        raise UniFiConnectionError(self._unreachable_message())

    def _sign_in_limit(self) -> sign_ins.SignInLimitReached | None:
        return next((one for one in self._path_failures if isinstance(one, sign_ins.SignInLimitReached)), None)

    async def _try_proxy_in_turn(self) -> None:
        """Log in to the proxy path once the console takes another login.

        With the API client to serve meanwhile there is no wait: the login is regained later.
        """
        if not (self.username and self.password):
            await self._try_proxy_session()
            return
        # The caller confirmed the console just now; after a wait it must be confirmed again.
        confirmed_until = time.monotonic() + _CONNECT_ATTEMPT_TIMEOUT_SECONDS

        async def attempt() -> None:
            if time.monotonic() > confirmed_until and (failure := await self._check_console_identity()):
                self._path_failures.append(UniFiConnectionError(failure))
                return
            async with asyncio.timeout(_CONNECT_ATTEMPT_TIMEOUT_SECONDS):
                await self._try_proxy_session()

        patience = 0.0 if self._api_client_available else sign_ins.WHILE_CONNECTING
        try:
            await sign_ins.when_free(self.host, self.port, attempt, patience=patience)
        except sign_ins.SignInLimitReached as limit:
            self._path_failures.append(limit)
            logger.warning("[access-cm] Not logged in to %s: %s", self._console_label(), limit)

    @property
    def session_expected(self) -> bool:
        """Whether the API key serves alone only until the console takes the login again."""
        return self._regaining is not None and not self._regaining.done()

    def _start_regaining_proxy_session(self) -> None:
        if not self.session_expected:
            self._regaining = create_uncharged_task(self._regain_proxy_session(), name="access-regain-session")

    async def _regain_proxy_session(self) -> None:
        """Log in again while the API key serves, until that works or the console refuses the login."""
        pause = _RECONNECT_MIN_INTERVAL_SECONDS
        while True:
            await asyncio.sleep(sign_ins.seconds_until_free(self.host, self.port) or pause)
            async with self._auth_lock:
                if self._closed or self._proxy_available or not self._api_client_available:
                    return
                await self._try_proxy_beside_key()
                if self._proxy_available or any(self._is_rejected_login(one) for one in self._path_failures):
                    return
            pause = min(pause * 2, _RECONNECT_BLOCK_MAX_SECONDS)

    async def _try_proxy_beside_key(self) -> None:
        """Log in once while the API key serves. Caller holds ``_auth_lock``."""
        self._path_failures = []
        try:
            await self._late.settle("password")
        except SecretNotReadError as error:
            self._why_no_proxy = str(error)
            return
        self.password = self._late.get("password", self.password)
        if await self._check_console_identity() is None:
            try:
                async with asyncio.timeout(_CONNECT_ATTEMPT_TIMEOUT_SECONDS):
                    await self._try_proxy_session()
            except (sign_ins.SignInLimitReached, TimeoutError):
                await self._discard_unavailable_sessions()
        self._note_missing_proxy()
        if self._proxy_available:
            self._last_connection_error = None
            self._reconnect_block_until, self._reconnect_block_count = 0.0, 0
            logger.info("[access-cm] Logged in to %s again", self._console_label())

    @property
    def login_due(self) -> bool:
        """Whether the next call the API key cannot serve sends a login again that did not work."""
        return (
            self._login_failures > 0
            and not self.session_expected
            and not self._closed
            and self._api_client_available
            and not self._proxy_available
            and time.monotonic() >= self._login_again_at
        )

    async def log_in_when_due(self) -> None:
        """Send a login that did not work once more, for a call the API key cannot serve.

        Only a login the console had no room for is sent in the background. Any other may be wrong or ask a person
        for a second factor, and repeating it can lock the account.
        """
        async with self._auth_lock:
            if self.login_due:
                await self._try_proxy_beside_key()

    def _pause_login(self) -> None:
        pause = _RECONNECT_BLOCK_BASE_SECONDS * 2 ** min(self._login_failures, 10)
        self._login_failures += 1
        self._login_again_at = time.monotonic() + min(pause, _RECONNECT_BLOCK_MAX_SECONDS)

    def _note_missing_proxy(self) -> None:
        """Remember in fixed text why a configured login gave no proxy session."""
        if self._proxy_available or not (self.username and self.password):
            self._why_no_proxy = None
            self._login_failures = 0
            return
        self._pause_login()
        if any(isinstance(failure, UniFiAuthError) for failure in self._path_failures):
            self._late.refused("password")
            self._why_no_proxy = "the console rejected the configured username and password."
        else:
            self._why_no_proxy = "the console could not be logged in to."

    async def _discard_unavailable_sessions(self) -> None:
        """Close sessions left behind by a path cancelled mid-attempt."""
        if not self._api_client_available and self._api_session is not None:
            if not self._api_session.closed:
                await self._api_session.close()
            self._api_session = None
            self._api_client = None
        if not self._proxy_available and self._proxy_session is not None:
            if not self._proxy_session.closed:
                await self._proxy_session.close()
            self._proxy_session = None

    def _mark_connected(self) -> None:
        self._initialized = True
        self._last_connection_error = None
        self._reconnect_block_until = 0.0
        self._reconnect_block_count = 0
        self._support_attempt = connection_attempt_succeeded()
        self._note_missing_proxy()
        if not self._proxy_available and self._sign_in_limit():
            self._start_regaining_proxy_session()
        logger.info(
            "[access-cm] Connected to %s (api_client=%s, proxy=%s)",
            self._console_label(),
            self._api_client_available,
            self._proxy_available,
        )

    def _record_connect_failure(self, exc: Exception) -> None:
        self._support_attempt = connection_attempt_failed(exc)
        self._last_connection_error = str(exc)
        self._initialized = False
        if isinstance(exc, sign_ins.SignInLimitReached):
            logger.warning("[access-cm] Not connected to UniFi Access yet: %s", exc)
            return
        logger.error("[access-cm] Failed to connect to UniFi Access: %s", exc)
        if isinstance(exc, UniFiAuthError):
            self._block_automatic_reconnect()

    def _block_automatic_reconnect(self) -> None:
        """Open the auth circuit with an escalating cool-down (half-open after expiry)."""
        self._late.refused("password", "api_key")
        self._reconnect_block_count += 1
        cooldown = min(
            _RECONNECT_BLOCK_BASE_SECONDS * (2 ** (self._reconnect_block_count - 1)),
            _RECONNECT_BLOCK_MAX_SECONDS,
        )
        self._reconnect_block_until = time.monotonic() + cooldown
        logger.error(
            "[access-cm] Automatic reconnect blocked after the controller rejected the credentials; "
            "the next attempt is allowed in %.0f seconds.",
            cooldown,
        )

    @property
    def reconnect_blocked(self) -> bool:
        """Whether nothing connects since the console refused a login. The API key can go on working without one."""
        return self._reconnect_block_count > 0 and not self.is_connected

    def _reconnect_block_remaining(self) -> float:
        return max(0.0, self._reconnect_block_until - time.monotonic())

    def _reconnect_interval_remaining(self) -> float:
        if self._last_attempt_at is None:
            return 0.0
        return max(0.0, self._last_attempt_at + _RECONNECT_MIN_INTERVAL_SECONDS - time.monotonic())

    @staticmethod
    def _is_rejected_login(error: BaseException) -> bool:
        if isinstance(error, UniFiAuthError):
            return True
        try:
            from unifi_access_api import ApiAuthError, ApiForbiddenError, ApiRateLimitError
        except ImportError:  # pragma: no cover - the [access] extra ships the SDK
            return False
        return isinstance(error, (ApiAuthError, ApiForbiddenError, ApiRateLimitError))

    def _configured_paths(self) -> list[str]:
        paths = []
        if self.authentication_status.configured(AuthMethod.API_KEY_ONLY):
            paths.append(f"API key on port {self._api_port}")
        if self.username and self.password:
            paths.append(f"username/password on port {self.port}")
        return paths

    def _unreachable_message(self) -> str:
        # A rejected login has its own message; this one never blames the credentials.
        message = (
            "Could not connect to UniFi Access "
            f"(tried {' and '.join(self._configured_paths())}). Check that the configured host is reachable "
            "from this machine and that UniFi Access is running on it."
        )
        if any(is_certificate_error(failure) for failure in self._path_failures):
            note = self._certificate_failure_note()
            message += " " + (note or certificate_error_hint(env_prefix=self.tls_env_prefix))
        return message

    def _rejected_message(self) -> str:
        message = self._with_auth_failure_hint(
            "UniFi Access rejected the configured credentials "
            f"(tried {' and '.join(self._configured_paths())}). Check the username/password or API key."
        )
        note = self._certificate_failure_note()
        return f"{message} {note}" if note else message

    def _with_auth_failure_hint(self, message: str) -> str:
        """``message`` followed by the configured hint for a credential failure, if any."""
        return f"{message} {self.auth_failure_hint}" if self.auth_failure_hint else message

    @property
    def last_connection_error(self) -> str | None:
        """Why the last connection attempt failed, or ``None`` after a success."""
        return self._last_connection_error

    def _certificate_failure_note(self) -> str | None:
        """Which path failed its certificate check, and how to fix it. Each port has its own certificate."""
        failures = (
            (self._api_port, self._api_certificate_failure),
            (self.port, self._proxy_certificate_failure),
        )
        return " ".join(f"On port {port}: {text}" for port, text in failures if text) or None

    def unavailable_error(self, message: str) -> AccessUnavailableError:
        """Build the error a manager raises when its auth path is unavailable.

        When a connection attempt failed, the reason is appended so tool
        callers see why Access is unavailable, plus when the next automatic
        reconnect may run.
        """
        if self._attempt.in_progress or self.session_expected:
            if limit := sign_ins.limit_text(self.host, self.port):
                return AccessUnavailableError(f"{message}: {limit} This server then logs in by itself; try again.")
        if self._attempt.in_progress and self._late.reading:
            return AccessUnavailableError(f"{message}: {STILL_READING}")
        if self._attempt.in_progress:
            return AccessUnavailableError(
                f"{message}: still connecting to UniFi Access, which has not answered yet. "
                "Check that the controller is reachable from this machine; the attempt continues in the "
                "background and a later call uses the connection once it succeeds."
            )
        if not self._last_connection_error:
            note = self._certificate_failure_note() or self._why_no_proxy
            return AccessUnavailableError(f"{message}: {note}" if note else message)
        detail = f"{message}: {self._last_connection_error}"
        blocked = self._reconnect_block_remaining()
        if blocked > 0:
            detail += f" Automatic reconnect is paused for {blocked:.0f}s after the rejected login."
        elif not self._closed and not self.is_connected:
            detail += (
                f" The next automatic reconnect attempt is allowed in {self._reconnect_interval_remaining():.0f}s."
            )
        return AccessUnavailableError(detail)

    def _session_middlewares(self, *, pin_variable: str | None = None) -> tuple[aiohttp.ClientMiddlewareType, ...]:
        """Middlewares for both controller sessions.

        A failed certificate check is replaced with a fixed-text
        ``CertificateVerificationError`` before py-unifi-access or the proxy
        helpers see it: the aiohttp error names the controller and, for a pin
        mismatch, both fingerprints, and every tool returns ``str(e)``.
        """
        return (certificate_safe_middleware(env_prefix=self.tls_env_prefix, pin_variable=pin_variable),)

    async def _try_api_client(self) -> None:
        """Attempt to initialise the py-unifi-access API client."""
        if not self.authentication_status.configured(AuthMethod.API_KEY_ONLY):
            self._api_support_attempt = connection_attempt_not_configured()
            logger.debug("[access-cm] No API key configured; skipping API client path.")
            return

        self._api_support_attempt = connection_attempt_started()
        try:
            context = self._api_ssl_context
            if self._unpinned_beside_a_pin(context, self.ssl_fingerprint):
                raise self._unpinned_path_refusal(self._api_pin_variable)

            from unifi_access_api import UnifiAccessApiClient

            connector = aiohttp.TCPConnector(ssl=context)
            self._api_session = aiohttp.ClientSession(
                connector=connector, middlewares=self._session_middlewares(pin_variable=self._api_pin_variable)
            )
            self._api_client = UnifiAccessApiClient(
                host=f"{self._origin(self._api_port)}",
                api_token=self._api_key,
                session=self._api_session,
                # Pinned: the SDK sends ssl=True per request and the session's
                # connector applies the fingerprint (aiohttp checks a connector
                # pin even when the request asks for no verification).
                verify_ssl=not isinstance(context, ssl.SSLContext),
                # Unchecked: hand the SDK this unverified context. Building its own,
                # it logs a warning naming the host; startup has already warned without it.
                ssl_context=context if isinstance(context, ssl.SSLContext) else None,
            )
            # Tools return the SDK's error text to callers; keep the controller's
            # address out of it and keep the class.
            strip_origins_from_methods(
                self._api_client, _SDK_REQUEST_METHODS, self._hosts(), on_error=_hint_forbidden_api_token
            )
            # Every SDK call, door writes included, sends through ``_request``.
            self._api_client._request = _write_bounded(self._api_client._request)
            await self._api_client.authenticate()
            self._api_client_available = True
            self._api_support_attempt = connection_attempt_succeeded()
            logger.info("[access-cm] API client authenticated on port %s", self._api_port)
        except Exception as exc:
            self._path_failures.append(exc)
            self._api_certificate_failure = self._path_certificate_failure(exc, self._api_pin_variable)
            self._api_support_attempt = connection_attempt_failed(exc)
            # Class name only: a certificate failure's text carries the host,
            # port and both fingerprints. The fixed remediation is added by
            # _unreachable_message() once every path has failed.
            logger.warning(
                "[access-cm] API client auth failed (non-fatal, will try proxy): %s",
                failure_label(exc),
            )
            # Clean up the failed session
            if self._api_session and not self._api_session.closed:
                await self._api_session.close()
                self._api_session = None
            self._api_client = None
            self._api_client_available = False

    async def _try_proxy_session(self) -> None:
        """Attempt to establish a proxy session via UniFi OS Console login."""
        if not self.username or not self.password:
            self._proxy_support_attempt = connection_attempt_not_configured()
            logger.debug("[access-cm] No username/password configured; skipping proxy path.")
            return

        self._proxy_support_attempt = connection_attempt_started()
        try:
            context = self._ssl_context
            if self._unpinned_beside_a_pin(context, self.api_ssl_fingerprint):
                raise self._unpinned_path_refusal(
                    f"UNIFI_{self.tls_env_prefix}_SSL_FINGERPRINT" if self.tls_env_prefix else None
                )
            self._proxy_session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ssl=context),
                cookie_jar=LoginCookieJar(),
                middlewares=self._session_middlewares(),
            )
            await self._proxy_login()
            self._proxy_available = True
            self._proxy_support_attempt = connection_attempt_succeeded()
            logger.info("[access-cm] Proxy session established on port %s", self.port)
        except sign_ins.SignInLimitReached as limit:
            self._proxy_support_attempt = connection_attempt_failed(limit)
            await self._discard_unavailable_sessions()
            raise
        except Exception as exc:
            self._path_failures.append(exc)
            self._proxy_certificate_failure = self._path_certificate_failure(exc, None)
            self._proxy_support_attempt = connection_attempt_failed(exc)
            logger.warning(
                "[access-cm] Proxy login failed (non-fatal if API client available): %s",
                failure_label(exc),
            )
            if self._proxy_session and not self._proxy_session.closed:
                await self._proxy_session.close()
                self._proxy_session = None
            self._proxy_available = False

    async def _proxy_login(self) -> None:
        """Send the proxy login, in turn with everything else that signs in to the console."""
        await sign_ins.sign_in(
            self.host,
            self.port,
            self._send_proxy_login,
            is_limit=lambda error: isinstance(error, UniFiRateLimitError),
        )

    async def _send_proxy_login(self) -> None:
        """Authenticate to the UniFi OS Console and store the CSRF token.

        The session's cookie jar automatically stores the auth cookie.
        """
        url = f"{self._origin(self.port)}/api/auth/login"
        payload = {"username": self.username, "password": self.password}

        forget_login(self._proxy_session)
        async with self._proxy_session.post(url, json=payload) as resp:
            if resp.status != 200:
                body = ""
                try:
                    body = await resp.text()
                except Exception:
                    pass
                detail = f"Proxy login failed: HTTP {resp.status}{(' — ' + body[:200]) if body else ''}"
                if resp.status in _PROXY_REJECTED_STATUSES:
                    raise UniFiAuthError(detail)
                if resp.status == 429:
                    raise UniFiRateLimitError(detail)
                raise UniFiConnectionError(detail)
            self._csrf_token = resp.headers.get("x-updated-csrf-token", resp.headers.get("x-csrf-token", ""))
            logger.debug("[access-cm] Proxy login successful, CSRF token obtained.")

    # ------------------------------------------------------------------
    # Access Developer API request helper
    # ------------------------------------------------------------------

    async def developer_request(
        self,
        method: str,
        path: str,
        *,
        operation: str,
        json: Any = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Request the official Access Developer API with Bearer auth.

        The Access Developer API is served on ``api_port`` and uses
        ``Authorization: Bearer``. This differs from Network's public
        Integration API, which uses ``X-API-Key``.
        """
        remediation = access_api_token_remediation(self.tls_env_prefix)
        if not self._api_key:
            raise UniFiAuthError(f"{operation} requires a UniFi Access API token. {remediation}")
        if self._api_certificate_failure:
            raise CertificateVerificationError(
                f"{operation} needs the Developer API. On port {self._api_port}: {self._api_certificate_failure}"
            )
        if not self.has_api_client or self._api_session is None:
            raise UniFiAuthError(
                f"{operation} requires an authenticated UniFi Access Developer API session. "
                f"The configured token did not authenticate on port {self._api_port}. {remediation}"
            )

        check_request_path(path)
        url = f"{self._origin(self._api_port)}/api/v1/developer/{path.lstrip('/')}"
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }
        try:
            async with (
                write_request_bound(),
                self._api_session.request(
                    method,
                    url,
                    headers=headers,
                    json=json,
                    params=params,
                    ssl=self._api_ssl_context,
                    timeout=aiohttp.ClientTimeout(total=_DEVELOPER_REQUEST_TIMEOUT_SECONDS),
                ) as resp,
            ):
                try:
                    payload = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError) as exc:
                    body = await resp.text()
                    raise UniFiConnectionError(
                        self._safe_text(
                            f"{operation} failed: HTTP {resp.status} {method} {url} — "
                            f"invalid JSON response{(': ' + body[:200]) if body else ''}"
                        )
                    ) from exc

                message = ""
                if isinstance(payload, dict):
                    message = str(payload.get("msg") or payload.get("message") or payload.get("code") or "")
                if resp.status in (401, 403):
                    raise UniFiAuthError(
                        f"{operation} requires a valid UniFi Access API token with visitor access: "
                        f"HTTP {resp.status}{(' — ' + message) if message else ''}. {remediation}"
                    )
                if resp.status != 200:
                    detail = f" — {message}" if message else ""
                    raise UniFiConnectionError(
                        self._safe_text(f"{operation} failed: HTTP {resp.status} {method} {url}{detail}")
                    )
                if not isinstance(payload, dict):
                    raise UniFiConnectionError(f"{operation} failed: unexpected Access API response shape")
                if payload.get("code") != "SUCCESS":
                    raise UniFiConnectionError(
                        f"{operation} failed: Access API code {payload.get('code', 'UNKNOWN')}"
                        f"{(' — ' + message) if message else ''}"
                    )
                if "data" not in payload:
                    raise UniFiConnectionError(f"{operation} failed: Access API response is missing data")
                return payload["data"]
        except (UniFiAuthError, UniFiConnectionError):
            raise
        except TimeoutError as exc:
            # A timeout carries no message, so name it or the error ends at the colon.
            raise UniFiConnectionError(
                self._safe_text(
                    f"{operation} failed: timed out after {_DEVELOPER_REQUEST_TIMEOUT_SECONDS:.0f}s {method} {url}"
                )
            ) from exc
        except (aiohttp.ClientError, OSError) as exc:
            # aiohttp renders some errors from attributes rather than ``args``
            # ("Cannot connect to host <host>:<port>"), so strip the rendered text.
            self._safe_error(exc)
            raise UniFiConnectionError(self._safe_text(f"{operation} failed: {exc}")) from exc

    # ------------------------------------------------------------------
    # Proxy request helpers
    # ------------------------------------------------------------------

    async def _proxy_request_impl(self, method: str, url: str, label: str, **kwargs: Any) -> Dict[str, Any]:
        """Shared proxy request implementation with 401 re-auth.

        A rejected re-login drops the proxy session and opens the auth
        circuit, so later calls do not repeat the login against the account.
        """
        try:
            return await self._proxy_request_with_reauth(method, url, label, **kwargs)
        except sign_ins.SignInLimitReached as limit:
            await self._drop_limited_proxy_session(limit)
            raise self.unavailable_error(f"{label} re-authentication is waiting") from None
        except UniFiAuthError:
            await self._drop_rejected_proxy_session()
            raise self.unavailable_error(f"{label} re-authentication failed") from None

    async def _proxy_request_with_reauth(self, method: str, url: str, label: str, **kwargs: Any) -> Dict[str, Any]:
        """Send one proxy request, re-authenticating once on HTTP 401.

        The proxy session has no request timeout of its own. Inside a held
        write each request is bounded by what is left of the write's budget;
        the re-login between them is not, so a timeout never cuts a login off
        between its cookie and its CSRF token.

        Parameters
        ----------
        method:
            HTTP method (GET, POST, PUT, DELETE).
        url:
            Fully-qualified URL to request.
        label:
            Human-readable label for error messages (e.g. "Proxy" or "ULP proxy").
        **kwargs:
            Extra keyword arguments forwarded to ``aiohttp.ClientSession.request``.
        """
        headers = {"X-CSRF-Token": self._csrf_token}
        token_before = self._csrf_token

        async with write_request_bound():
            async with self._proxy_session.request(method, url, headers=headers, **kwargs) as resp:
                if resp.status != 401:
                    if resp.status != 200:
                        body = ""
                        try:
                            body = await resp.text()
                        except Exception:
                            pass
                        raise self._proxy_status_error(
                            f"{label} request failed: HTTP {resp.status} {method} {url}"
                            f"{(' — ' + body[:200]) if body else ''}",
                            resp.status,
                        )
                    payload = await resp.json()
                    self._raise_for_api_error(payload, method, self._safe_text(url), label)
                    return payload

        async with self._auth_lock:
            # Double-check: skip re-auth if another coroutine already refreshed
            if not self._proxy_available:
                raise self.unavailable_error(f"{label} re-authentication failed")
            if self._csrf_token == token_before:
                logger.info("[access-cm] %s session expired, re-authenticating...", label)

                async def confirmed_login() -> None:
                    if self._closed or self._proxy_session is None:
                        raise self.unavailable_error(f"{label} re-authentication failed: the connection was closed")
                    failure = await self._check_console_identity()
                    if failure is not None:
                        await self._drop_unconfirmed_proxy_session(failure)
                        raise self.unavailable_error(f"{label} re-authentication refused")
                    await self._proxy_login()

                await sign_ins.when_free(self.host, self.port, confirmed_login, patience=sign_ins.DURING_A_CALL)

        retry_headers = {"X-CSRF-Token": self._csrf_token}
        async with write_request_bound():
            async with self._proxy_session.request(method, url, headers=retry_headers, **kwargs) as retry_resp:
                if retry_resp.status != 200:
                    raise self._proxy_status_error(
                        f"{label} request failed after re-auth: HTTP {retry_resp.status} {method} {url}",
                        retry_resp.status,
                    )
                payload = await retry_resp.json()
                self._raise_for_api_error(payload, method, self._safe_text(url), label)
                return payload

    def _origin(self, port: int) -> str:
        """``https://<host>:<port>``, with an IPv6 address in brackets as a URL needs it."""
        host = self.host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"https://{host}:{port}"

    def _hosts(self) -> tuple[str, ...]:
        """The configured console address, as error text may quote it bare."""
        return (self.host,) if isinstance(self.host, str) and self.host else ()

    def _safe_text(self, text: str) -> str:
        """``text`` without the console's URL origin or address; the request path stays."""
        return strip_url_origins(text, self._hosts())

    def _safe_error(self, error: BaseException) -> BaseException:
        """Strip the console's address from ``error`` and its cause chain, in place."""
        return strip_exception_url_origins(error, self._hosts())

    def _proxy_status_error(self, message: str, status: int) -> UniFiConnectionError:
        """A non-200 proxy answer: path and status kept, address dropped, a 403 explained."""
        error = UniFiConnectionError(self._safe_text(message))
        if status == 403:
            append_exception_hint(error, _PROXY_FORBIDDEN_HINT)
        return error

    async def _drop_unconfirmed_proxy_session(self, failure: str) -> None:
        """The console could not be confirmed before a re-login: drop the proxy session, send nothing.

        No login was rejected, so the auth circuit stays closed; the next
        automatic reconnect confirms the console again.
        """
        self._proxy_available = False
        if self._proxy_session is not None and not self._proxy_session.closed:
            await self._proxy_session.close()
        self._proxy_session = None
        if self._api_client_available:
            self._pause_login()
        else:
            self._initialized = False
        self._last_connection_error = failure
        self._last_attempt_at = time.monotonic()

    async def _drop_limited_proxy_session(self, limit: sign_ins.SignInLimitReached) -> None:
        """The session expired while the console takes no more logins: log in again as soon as it does."""
        self._proxy_available = False
        if self._proxy_session is not None and not self._proxy_session.closed:
            await self._proxy_session.close()
        self._proxy_session = None
        if self._api_client_available:
            self._start_regaining_proxy_session()
        else:
            self._initialized = False
            self._last_connection_error = str(limit)

    async def _drop_rejected_proxy_session(self) -> None:
        self._proxy_available = False
        if self._proxy_session is not None and not self._proxy_session.closed:
            await self._proxy_session.close()
        self._proxy_session = None
        if self._api_client_available:
            self._pause_login()
        else:
            self._initialized = False
        self._last_connection_error = self._rejected_message()
        self._last_attempt_at = time.monotonic()
        logger.error("[access-cm] Proxy re-authentication was rejected; dropping the proxy session.")
        self._block_automatic_reconnect()

    @staticmethod
    def _raise_for_api_error(payload: Any, method: str, url: str, label: str) -> None:
        """Raise when Access returns an application-level error in a 200 response."""
        if not isinstance(payload, dict) or "code" not in payload:
            return

        code = payload.get("code")
        if code in (0, "0", 1, "1", None):
            return

        try:
            if int(code) >= 0:
                return
        except (TypeError, ValueError):
            pass

        code_s = payload.get("codeS") or payload.get("error") or "UNKNOWN"
        message = payload.get("msg") or payload.get("message") or payload.get("error") or "Access API error"
        raise UniFiConnectionError(f"{label} request failed: API code {code} {code_s} {method} {url} — {message}")

    async def proxy_request(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        """Make a request via the UniFi OS proxy path.

        Parameters
        ----------
        method:
            HTTP method (GET, POST, PUT, DELETE).
        path:
            API path relative to ``/proxy/access/api/v2/``.
        **kwargs:
            Extra keyword arguments forwarded to ``aiohttp.ClientSession.request``
            (e.g. ``json=``, ``params=``).

        Returns
        -------
        dict
            Parsed JSON response body.

        Raises
        ------
        UniFiConnectionError
            If the proxy session is not available.
        """
        if not self._proxy_available or self._proxy_session is None:
            raise self.unavailable_error("Proxy session is not available")

        check_request_path(path)
        url = f"{self._origin(self.port)}/proxy/access/api/v2/{path.lstrip('/')}"
        return await self._proxy_request_impl(method, url, "Proxy", **kwargs)

    async def proxy_request_ulp(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        """Make a request via the ULP-Go sub-proxy path.

        The UniFi Access user management API lives under a different
        sub-proxy: ``/proxy/access/ulp-go/api/v2/...`` rather than
        ``/proxy/access/api/v2/...``.

        Parameters
        ----------
        method:
            HTTP method (GET, POST, PUT, DELETE).
        path:
            API path relative to ``/proxy/access/ulp-go/api/v2/``.
        **kwargs:
            Extra keyword arguments forwarded to ``aiohttp.ClientSession.request``
            (e.g. ``json=``, ``params=``).

        Returns
        -------
        dict
            Parsed JSON response body.

        Raises
        ------
        UniFiConnectionError
            If the proxy session is not available.
        """
        if not self._proxy_available or self._proxy_session is None:
            raise self.unavailable_error("Proxy session is not available")

        check_request_path(path)
        url = f"{self._origin(self.port)}/proxy/access/ulp-go/api/v2/{path.lstrip('/')}"
        return await self._proxy_request_impl(method, url, "ULP proxy", **kwargs)

    async def proxy_request_users(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        """Make a request via the Users proxy path.

        User management on UniFi OS is handled by the dedicated Users
        application at ``/proxy/users/api/v2/...``, not the Access
        proxy.

        Parameters
        ----------
        method:
            HTTP method (GET, POST, PUT, DELETE).
        path:
            API path relative to ``/proxy/users/api/v2/``.
        **kwargs:
            Extra keyword arguments forwarded to ``aiohttp.ClientSession.request``.

        Returns
        -------
        dict
            Parsed JSON response body.

        Raises
        ------
        UniFiConnectionError
            If the proxy session is not available.
        """
        if not self._proxy_available or self._proxy_session is None:
            raise self.unavailable_error("Proxy session is not available")

        check_request_path(path)
        url = f"{self._origin(self.port)}/proxy/users/api/v2/{path.lstrip('/')}"
        return await self._proxy_request_impl(method, url, "Users proxy", **kwargs)

    # ------------------------------------------------------------------
    # Response helpers
    # ------------------------------------------------------------------

    @staticmethod
    def extract_data(response: Any) -> Any:
        """Unwrap the ``{"data": ...}`` envelope common in Access API responses.

        Returns ``response["data"]`` when present, otherwise ``response`` itself.
        """
        if isinstance(response, dict):
            return response.get("data", response)
        return response

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def api_port(self) -> int:
        """Return the Access API port."""
        return self._api_port

    @property
    def api_client(self) -> Any | None:
        """Return the :class:`UnifiAccessApiClient` instance, or ``None``."""
        return self._api_client

    @property
    def has_api_key(self) -> bool:
        """Return whether an Access Developer API token is configured."""
        return bool(self._api_key) or "api_key" in self._late

    @property
    def authentication_status(self) -> AuthenticationStatus:
        return AuthenticationStatus(
            session_configured=self._login_configured,
            api_key_configured=self.has_api_key,
            session_available=self.has_proxy,
            api_key_available=self.has_api_client,
        )

    @property
    def has_api_client(self) -> bool:
        """Return ``True`` if the API client path is available."""
        return self._api_client_available and self._api_client is not None

    @property
    def has_proxy(self) -> bool:
        """Return ``True`` if the proxy session path is available."""
        return self._proxy_available and self._proxy_session is not None

    @property
    def is_connected(self) -> bool:
        """Return ``True`` if at least one auth path is initialised."""
        return self._initialized and (self._api_client_available or self._proxy_available)

    def support_status(self) -> dict[str, Any]:
        """Return local connection facts safe for a community support bundle."""
        return {
            "initialized": self._initialized,
            "connected": self.is_connected,
            "tls_verification_enabled": not (
                isinstance(self._ssl_context, ssl.SSLContext) and isinstance(self._api_ssl_context, ssl.SSLContext)
            ),
            "last_attempt": dict(self._support_attempt),
            "developer_api_available": self.has_api_client,
            "proxy_session_available": self.has_proxy,
            "api_token_configured": self.has_api_key,
            "developer_api_attempt": dict(self._api_support_attempt),
            "proxy_session_attempt": dict(self._proxy_support_attempt),
        }

    async def support_connectivity_probe(self) -> ConnectivityProbe:
        """Perform one bounded request through one existing authenticated session."""
        request: tuple[aiohttp.ClientSession, str, dict[str, str]] | None = None
        if self.has_api_client and self._api_session is not None and not self._api_session.closed:
            # The emergency-status endpoint returns one fixed-size state object,
            # avoiding collection materialization for this connectivity check.
            request = (
                self._api_session,
                f"{self._origin(self._api_port)}/api/v1/developer/doors/settings/emergency",
                {"Authorization": f"Bearer {self._api_key}", "Accept": "application/json"},
            )
            path_context = self._api_ssl_context
        elif self.has_proxy and self._proxy_session is not None and not self._proxy_session.closed:
            path_context = self._ssl_context
            request = (
                self._proxy_session,
                f"{self._origin(self.port)}/proxy/access/api/v2/access/info",
                {"X-CSRF-Token": self._csrf_token},
            )
        if request is None:
            result = connectivity_probe_result("connection", None)
            logger.info(
                "Support connectivity audit product=access outcome=%s duration=%s",
                result.outcome,
                result.duration_bucket,
            )
            return result

        session, url, headers = request
        started = time.perf_counter()
        try:
            async with session.request(
                "GET",
                url,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
                ssl=path_context,
                allow_redirects=False,
                middlewares=(no_retry_support_request,),
            ) as response:
                outcome = connectivity_http_outcome(response.status)
        except TimeoutError:
            outcome = "timeout"
        except (aiohttp.ClientError, OSError):
            outcome = "connection"
        except Exception:
            outcome = "unknown"
        result = connectivity_probe_result(outcome, (time.perf_counter() - started) * 1000)
        logger.info(
            "Support connectivity audit product=access outcome=%s duration=%s",
            result.outcome,
            result.duration_bucket,
        )
        return result

    # ------------------------------------------------------------------
    # Websocket
    # ------------------------------------------------------------------

    def start_websocket(self, handlers: Dict[str, Any], **kwargs: Any) -> Any:
        """Start a websocket connection via the API client.

        Delegates to :meth:`UnifiAccessApiClient.start_websocket`.

        Raises :class:`UniFiConnectionError` if no API client is available.
        """
        if not self.has_api_client:
            raise UniFiConnectionError("Cannot start websocket — API client not available.")
        return self._api_client.start_websocket(handlers, **kwargs)

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    async def close(self) -> None:
        """Gracefully shut down both sessions and stop automatic reconnects."""
        self._closed = True
        regaining, self._regaining = self._regaining, None
        if regaining is not None:
            regaining.cancel()
            await asyncio.gather(regaining, return_exceptions=True)
        await self._attempt.cancel()
        if self._api_client is not None:
            try:
                await self._api_client.close()
            except Exception:
                logger.debug("[access-cm] Error closing API client", exc_info=True)
            self._api_client = None

        if self._api_session is not None and not self._api_session.closed:
            try:
                await self._api_session.close()
            except Exception:
                logger.debug("[access-cm] Error closing API session", exc_info=True)
            self._api_session = None

        if self._proxy_session is not None and not self._proxy_session.closed:
            try:
                await self._proxy_session.close()
            except Exception:
                logger.debug("[access-cm] Error closing proxy session", exc_info=True)
            self._proxy_session = None

        self._api_client_available = False
        self._proxy_available = False
        self._initialized = False
        logger.info("[access-cm] Connection closed.")


_ManagerT = TypeVar("_ManagerT", bound=type)


def reconnects_on_demand(cls: _ManagerT) -> _ManagerT:
    """Give an Access manager one automatic reconnect attempt per operation.

    Every public coroutine method first asks the manager's connection
    manager (``self._cm``) to reconnect when it has no auth path and an
    attempt is due, so a controller that was down at startup is picked up
    without restarting the server.  While an attempt is already running the
    method waits on it within the attempt's bound instead.  The attempt runs
    before the operation sends anything, so no request is ever replayed.

    While the API key serves, a login that did not work is sent again only for
    a method that turns out to need it, never for one the key can serve.
    """
    for name, member in list(vars(cls).items()):
        if name.startswith("_") or not inspect.iscoroutinefunction(member):
            continue
        setattr(cls, name, _with_reconnect(member))
    return cls


def _with_reconnect(method: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    @functools.wraps(method)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        cm = getattr(self, "_cm", None)
        # ``is True`` keeps test doubles, whose attributes are mocks, inert.
        if getattr(cm, "reconnect_due", None) is True or getattr(cm, "connect_in_progress", None) is True:
            await cm.reconnect()
        login_due = getattr(cm, "login_due", None) is True
        try:
            return await method(self, *args, **kwargs)
        except AccessUnavailableError:
            # Without a login, a method that needs one stops here before it sends anything.
            if not login_due:
                raise
        await cm.log_in_when_due()
        return await method(self, *args, **kwargs)

    return wrapper
