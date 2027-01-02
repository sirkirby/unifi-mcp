"""Connection management for UniFi Protect.

Handles authentication and communication with the UniFi Protect controller
via the ``uiprotect`` (pyunifiprotect) library.  This is a thin wrapper that
owns the :class:`ConsoleClient` lifecycle: creation, initial data fetch,
websocket subscription, and graceful shutdown.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import re
import time
import weakref
from typing import Any, Awaitable, Callable
from uuid import UUID

import aiohttp
from uiprotect.data import WSSubscriptionMessage
from uiprotect.exceptions import NotAuthorized, NvrError

from unifi_core import sign_ins
from unifi_core.auth import AuthenticationStatus, AuthMethod, api_key_variables
from unifi_core.connect_attempt import ConnectAttempt
from unifi_core.connection_failure import ControllerAuthFailed, ControllerConnectionFailed, connection_failure
from unifi_core.exceptions import UniFiAuthError, UniFiConnectionError
from unifi_core.late_secrets import STILL_READING, LateSecrets, SecretNotReadError
from unifi_core.login_cookies import LoginCookieJar
from unifi_core.protect.console_client import ConsoleClient
from unifi_core.protect.errors import nvr_status
from unifi_core.protect.managers.id_portability import IdPortabilityReport, compare_id_portability
from unifi_core.redaction import append_exception_hint, strip_origins_from_methods
from unifi_core.request_paths import check_sdk_request_path
from unifi_core.retry import RetryPolicy, retry_with_backoff
from unifi_core.support_bundle import (
    ConnectivityProbe,
    ErrorCategory,
    SafeConnectionAttempt,
    connection_attempt_failed,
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
    SslSetting,
    certificate_error_hint,
    certificate_safe_middleware,
    is_certificate_error,
    ssl_setting,
    tls_mode,
)

logger = logging.getLogger(__name__)

# How often the bootstrap is fetched again while the connection lives. The
# websocket keeps cameras and events current, but not every NVR field: without
# a re-fetch, firmware_version, is_updating and up_since stay at their values
# from connect time - across a UniFi OS update and reboot of the console.
# Home Assistant's Protect integration re-fetches on the same order.
BOOTSTRAP_REFRESH_SECONDS = 60.0

# Automatic reconnect: when a call finds no client (the controller was down or
# rejected the login at start-up), one connection attempt is made, without the
# start-up back-off. Attempts are spaced at least this far apart, so a
# controller that stays down costs one bounded wait per window rather than one
# per call. Every attempt, the start-up ones included, is cut off after the
# timeout: the SDK's own session would otherwise wait minutes on a controller
# that accepts the connection and never answers.
RECONNECT_MIN_INTERVAL_SECONDS = 30.0
RECONNECT_ATTEMPT_TIMEOUT_SECONDS = 30.0

# uiprotect resends any request, whatever its method, on 408/429/5xx. The
# Protect app answers 500 when its own 30 s timeout expires while the work it
# started keeps running, so a resent DELETE or PATCH repeats that work, and a
# resent login on 429 brings a lockout closer. A mutation's outcome is unknown
# after such an answer; the caller decides whether to try again.
SDK_MAX_RETRIES = 0

# Auth-circuit cool-down, as in Network: a rejected login or a rate limit
# blocks automatic reconnects for the base interval, doubling per consecutive
# failure up to the cap, so repeated calls cannot lock the account out. The
# circuit half-opens on the timer instead of requiring a process restart.
_RECONNECT_BLOCK_BASE_SECONDS = 60.0
_RECONNECT_BLOCK_MAX_SECONDS = 900.0

# uiprotect reports a rate-limited login as NvrError with the status in its
# message ("... - Status: 429 - Reason: ...").
_RATE_LIMITED_STATUS_RE = re.compile(r"Status: 429(?!\d)")


# A 403 from uiprotect names only the request; the caller cannot tell a missing
# role from an outage. Fixed text: it never quotes the controller.
_FORBIDDEN_HINT = (
    "The Protect account lacks permission for this operation; changes need a role with "
    "Full Management of Protect, and console-level APIs such as the Alarm Manager need SuperAdmin."
)

# Every uiprotect request, bootstrap and model save included, passes through
# these client methods: ``request`` raises transport failures as "Error
# requesting data from <host>", ``_raise_for_status`` raises status failures
# quoting the absolute request URL.
_SDK_REQUEST_METHODS = ("request", "_raise_for_status")

# How long requests may still run on a client that is given up.
_LAST_REQUESTS_SECONDS = 60.0

# A blank login tells the console nothing, and some answer it with 403.
_NO_CREDENTIALS = "no UniFi Protect credentials are configured; set a username and password, or an API key."

# The start-up identity check asks a console that did not answer on the same
# schedule as the start-up connection's own back-off.
_STARTUP_IDENTITY_ATTEMPTS = 4
_STARTUP_IDENTITY_RETRY_DELAY_SECONDS = 2.0


def _refuse_retargeted_requests(client: ConsoleClient) -> None:
    """Check every path the SDK sends, whichever manager built it.

    The SDK joins the path to the console's address, which resolves dot segments,
    so an id of ``../cameras/<id>`` would reach another resource family than the
    policy gate authorized. All of its HTTP calls go through ``request``.
    """
    send = client.request

    @functools.wraps(send)
    async def checked_request(method: str, url: str, *args: Any, **kwargs: Any) -> Any:
        check_sdk_request_path(url)
        return await send(method, url, *args, **kwargs)

    client.request = checked_request


class _Requests:
    """What runs on one SDK client, so that it can be given up without cutting a request off.

    The console can have applied a write whose answer is still on its way, and a caller who gets an error repeats it.
    """

    def __init__(self, client: ConsoleClient) -> None:
        self.refused: Exception | None = None
        """Set when the client is given up: what every later request on it gets."""
        self._running = 0
        # The SDK reads an answer's body after its request returned.
        self._answers: weakref.WeakSet[Any] = weakref.WeakSet()
        send = client.request

        @functools.wraps(send)
        async def request(*args: Any, **kwargs: Any) -> Any:
            if self.refused is not None:
                raise self.refused
            self._running += 1
            try:
                answer = await send(*args, **kwargs)
                self._answers.add(answer)
                return answer
            finally:
                self._running -= 1

        client.request = request

    @property
    def done(self) -> bool:
        return not self._running and all(answer.closed for answer in self._answers)


def protect_api_key_remediation(env_prefix: str | None) -> str:
    """Fixed text naming where a valid Protect API key goes."""
    variables = api_key_variables(env_prefix)
    if variables:
        return f"Set {variables} to a valid Protect API key with public API access."
    return "Add a valid Protect API key with public API access to this controller's configuration."


def _hint_forbidden(error: BaseException) -> None:
    if isinstance(error, NotAuthorized) and nvr_status(error) == 403:
        append_exception_hint(error, _FORBIDDEN_HINT)


def _is_uuid(value: Any) -> bool:
    """Whether ``value`` is text the SDK can parse as a UUID; a number or a list is not."""
    if not isinstance(value, str):
        return False
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _drop_malformed_anonymous_device_ids(client: ConsoleClient) -> None:
    """Drop each bootstrap device's ``anonymousDeviceId`` that is not a UUID before the SDK parses it.

    uiprotect types the field as a UUID and parses the bootstrap in one piece,
    so one device reporting another value (an Intercom Viewer does) fails the
    connection and every refresh. The field is read-only and nothing here
    reads it; a dropped one reads as ``None``.
    """
    fetch = getattr(client, "api_request_obj", None)
    if fetch is None:
        return

    async def cleaned_fetch(url: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        data = await fetch(url, *args, **kwargs)
        if url != "bootstrap":
            return data
        for value in data.values():
            for device in value if isinstance(value, list) else (value,):
                if not isinstance(device, dict) or not device.get("anonymousDeviceId"):
                    continue
                if _is_uuid(device["anonymousDeviceId"]):
                    continue
                del device["anonymousDeviceId"]
                logger.debug("[protect-cm] Ignored a malformed anonymousDeviceId on a %s", device.get("modelKey"))
        return data

    client.api_request_obj = cleaned_fetch


def _is_terminal_auth_error(error: BaseException) -> bool:
    """A login the controller rejected, or an answer that it gets too many requests; another login helps neither.

    A console that takes no more logins raises :class:`~unifi_core.sign_ins.SignInLimitReached` instead.
    """
    return isinstance(error, NotAuthorized) or _is_rate_limited(error)


def _is_rate_limited(error: BaseException) -> bool:
    return isinstance(error, NvrError) and _RATE_LIMITED_STATUS_RE.search(str(error)) is not None


class ProtectConnectionManager:
    """Manages the connection to the UniFi Protect controller.

    Parameters
    ----------
    host:
        IP or hostname of the UniFi OS Console running Protect.
    username:
        Local admin username.
    password:
        Local admin password.
    port:
        HTTPS port (default 443).
    site:
        UniFi site name (metadata only — Protect uses a single site).
    verify_ssl:
        Whether to verify the server's TLS certificate (default ``False``).
    ssl_fingerprint:
        SHA-256 fingerprint of the console certificate. When set, it is pinned
        and takes precedence over ``verify_ssl``; see :mod:`unifi_core.tls`.
    tls_env_prefix:
        Server-specific prefix naming the settings a certificate error points
        at, e.g. ``"PROTECT"``. Leave unset for a consumer that does not read
        those variables.
    api_key:
        Optional API key for official Protect API endpoints.
    bootstrap_refresh_seconds:
        How often the bootstrap is fetched again after :meth:`initialize`;
        ``0`` turns the re-fetch off.
    auth_failure_hint:
        Fixed text appended to the not-connected error when the controller
        rejected the credentials, and to no other failure. It is shown to
        callers verbatim, so it must not carry a secret.
    console_identity:
        The identity recorded when this console was set up. When given, every
        connection and every login the SDK makes on it first reads the console's
        identity (no credentials sent) and stops if it differs or cannot be
        read; see :mod:`unifi_core.targeting.identity`.
    console_name:
        The console's handle when a server reaches several; logs name the
        console by it and never by its address.
    """

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        port: int = 443,
        site: str = "default",
        verify_ssl: bool = False,
        api_key: str | None = None,
        bootstrap_refresh_seconds: float = BOOTSTRAP_REFRESH_SECONDS,
        ssl_fingerprint: str | None = None,
        tls_env_prefix: str | None = None,
        auth_failure_hint: str | None = None,
        *,
        console_identity: ConsoleIdentity | None = None,
        console_name: str | None = None,
        late_secrets: LateSecrets | None = None,
    ):
        self.host = host
        self.username = username
        self.password = password
        self.port = port
        self.site = site
        self.verify_ssl = verify_ssl
        self.ssl_fingerprint = ssl_fingerprint
        self.tls_env_prefix = tls_env_prefix
        self.auth_failure_hint = auth_failure_hint
        self.console_identity = console_identity
        self.console_name = console_name
        ssl_setting(verify_ssl, ssl_fingerprint)  # A malformed pin fails here, not on the first request.
        self._api_key = api_key
        # A password or key kept elsewhere, read when a connection is made.
        self._late = late_secrets or LateSecrets()

        self._client: ConsoleClient | None = None
        self._ws_unsub: Callable[[], None] | None = None
        self._initialized = False
        self._initialization_failure: ControllerConnectionFailed | None = None
        self._support_attempt = SafeConnectionAttempt().model_dump(mode="json")
        self._bootstrap_refresh_seconds = bootstrap_refresh_seconds
        self._refresh_task: asyncio.Task[None] | None = None

        self._connect_lock = asyncio.Lock()
        self._attempt = ConnectAttempt()
        self._connect_hooks: list[Callable[[], Awaitable[None]]] = []
        self._closed = False
        self._clock: Callable[[], float] = time.monotonic
        self._reconnect_min_interval = RECONNECT_MIN_INTERVAL_SECONDS
        self._reconnect_attempt_timeout = RECONNECT_ATTEMPT_TIMEOUT_SECONDS
        self._last_connect_attempt_at: float | None = None
        self._last_failure_class: str | None = None
        self._last_failure_was_certificate = False
        # Why the last attempt could not log in, when the console took no more logins (fixed text).
        self._sign_in_limit: str | None = None
        # Why no login was sent (fixed text): the console was not confirmed, or the login could not be read.
        self._why_not_logging_in: str | None = None
        self._disposing: set[asyncio.Task[None]] = set()
        self._reconnect_block_class: str | None = None
        self._reconnect_block_until = 0.0
        self._reconnect_block_count = 0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self) -> bool:
        """Create the :class:`ConsoleClient`, authenticate, and fetch bootstrap data.

        Uses ``retry_with_backoff`` from :mod:`unifi_core.retry` so transient
        network errors during startup are retried with exponential back-off.
        A login the controller rejects is not retried: it opens the auth
        circuit, which holds automatic reconnects back for the cool-down.

        This is an explicit start, so it ignores the reconnect window and the
        auth circuit; :meth:`ensure_connected` is the automatic path. It runs
        as the manager's one connection attempt, so a server can call it in
        the background and tool calls wait on it within a bound.

        Returns ``True`` on success, ``False`` on failure.
        """
        if self._initialized and self._client is not None:
            return True
        if self._attempt.in_progress:
            # Let an on-demand attempt finish rather than run a second one.
            if await self._attempt.join():
                return True
        self._attempt.start(self._initialize_with_retries, name="protect-connect")
        return await self._attempt.join()

    async def _initialize_with_retries(self) -> bool:
        policy = RetryPolicy(
            max_retries=3,
            base_delay=2.0,
            max_delay=30.0,
            retryable_exceptions=(Exception,),
        )
        rejected: list[Exception] = []
        refused = False
        attempts = 0

        async def _connect() -> None:
            # Every attempt confirms the console first: the address can reach
            # another console during the back-off, and a new client logs in
            # during its bootstrap. The first is asked on the start-up
            # schedule; a refusal is final and ends the back-off.
            nonlocal refused, attempts
            attempts += 1
            schedule = (
                {"attempts": _STARTUP_IDENTITY_ATTEMPTS, "retry_delay": _STARTUP_IDENTITY_RETRY_DELAY_SECONDS}
                if attempts == 1
                else {}
            )
            try:
                refused = not await self._connect_in_turn(**schedule)
            except Exception as exc:
                if _is_terminal_auth_error(exc) or isinstance(exc, sign_ins.SignInLimitReached):
                    # Returning ends the back-off: retrying a rejected login
                    # only brings a controller lockout closer.
                    rejected.append(exc)
                    return
                raise

        async with self._connect_lock:
            if self._initialized and self._client is not None:
                return True
            self._closed = False
            self._support_attempt = connection_attempt_started()
            if not self._credentials_configured():
                self._fail_without_credentials()
                return False
            if not await self._read_secrets():
                return False
            try:
                await retry_with_backoff(_connect, policy=policy)
            except Exception as exc:
                self._connection_failed(exc)
                # Class only: SDK and transport messages can carry controller text.
                logger.error("[protect-cm] Failed to connect to %s: %s", self._console_label(), failure_label(exc))
                return False
            if refused:
                # Recorded by the check; no login was attempted.
                return False
            if rejected:
                self._connection_failed(rejected[-1])
                return False
            await self._connection_succeeded()
            logger.info("[protect-cm] Connected to %s", self._console_label())
            return True

    async def ensure_connected(self) -> bool:
        """Make one connection attempt when no client is available.

        The automatic counterpart of :meth:`initialize`, for callers that find
        no client because the controller was unreachable or rejected the
        login when the server started. It makes a single attempt with no
        back-off, at most once per reconnect window, and none at all while
        the auth circuit's cool-down runs or after :meth:`close`. Concurrent
        callers share one attempt, including a start-up :meth:`initialize`
        still running, and wait for it only within the attempt's wait window;
        the attempt itself continues in the background.

        Returns ``True`` when a client is available afterwards.
        """
        if self._initialized and self._client is not None:
            return True
        if not self._attempt.in_progress:
            if not self._reconnect_allowed():
                return False
            self._attempt.start(self._reconnect_once, name="protect-reconnect")
        await self._attempt.wait()
        return self._initialized and self._client is not None

    async def _reconnect_once(self) -> bool:
        async with self._connect_lock:
            if self._initialized and self._client is not None:
                return True
            if not self._reconnect_allowed():
                return False
            logger.info("[protect-cm] Not connected to UniFi Protect; attempting to reconnect.")
            self._support_attempt = connection_attempt_started()
            if not self._credentials_configured():
                self._fail_without_credentials()
                return False
            if not await self._read_secrets():
                return False
            try:
                if not await self._connect_in_turn():
                    return False
            except Exception as exc:
                self._connection_failed(exc)
                if not _is_terminal_auth_error(exc):
                    logger.warning(
                        "[protect-cm] Reconnect to UniFi Protect failed: %s. "
                        "The next attempt is allowed in %.0f seconds.",
                        failure_label(exc),
                        self._reconnect_min_interval,
                    )
                return False
            if self._closed:
                # close() ran while the attempt was in flight.
                client, self._client = self._client, None
                if client is not None:
                    await self._dispose_client(client)
                return False
            await self._connection_succeeded()
            logger.info("[protect-cm] Reconnected to %s", self._console_label())
            return True

    def add_connect_hook(self, hook: Callable[[], Awaitable[None]]) -> None:
        """Run ``hook`` after every successful connect, at start-up or on reconnect.

        For what a normal start brings up beyond the connection itself, such
        as the event websocket listener. A failing hook is logged and does
        not undo the connection.
        """
        self._connect_hooks.append(hook)

    @property
    def ssl(self) -> SslSetting:
        """The aiohttp ``ssl=`` value for controller requests (see :mod:`unifi_core.tls`)."""
        return ssl_setting(self.verify_ssl, self.ssl_fingerprint)

    def _client_tls_options(self) -> dict[str, Any]:
        """ConsoleClient arguments for the configured TLS settings.

        uiprotect only takes a ``verify_ssl`` flag, so a pin is applied through
        the sessions it is handed: their connector carries the fingerprint, and
        aiohttp checks a connector pin on every request and websocket that
        session opens. ``verify_ssl=True`` keeps uiprotect from overriding it
        with a per-request ``ssl=False``. A fresh client is built per connect
        attempt and ``close_session`` closes both sessions with it.

        The sessions are supplied whenever certificates are checked, pinned or
        not, so their middleware can replace a failed check before uiprotect
        wraps it as ``NvrError("Error requesting data from <host>: <error>")``.
        """
        setting = self.ssl
        if setting is False:
            return {"verify_ssl": False}
        middlewares = (certificate_safe_middleware(env_prefix=self.tls_env_prefix),)
        return {
            "verify_ssl": True,
            # Same cookie jar uiprotect builds for its own private session.
            "session": aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ssl=setting),
                cookie_jar=LoginCookieJar(),
                middlewares=middlewares,
            ),
            "public_api_session": aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ssl=setting), middlewares=middlewares
            ),
        }

    async def _connect_in_turn(self, **identity_schedule: Any) -> bool:
        """Connect once the console takes a login. ``False`` when the console could not be confirmed."""

        async def confirmed_connect() -> bool:
            if not await self._confirm_console_identity(**identity_schedule):
                return False
            async with asyncio.timeout(self._reconnect_attempt_timeout):
                await self._connect_once()
            return True

        if not (self.username and self.password):
            return await confirmed_connect()
        return await sign_ins.when_free(self.host, self.port, confirmed_connect, patience=sign_ins.WHILE_CONNECTING)

    async def _connect_once(self) -> None:
        tls_options = self._client_tls_options()
        try:
            client = ConsoleClient(
                host=self.host,
                port=self.port,
                username=self.username,
                password=self.password,
                api_key=self._api_key,
                max_retries=SDK_MAX_RETRIES,
                # The SDK would otherwise save the console session cookie to a
                # world-readable file under the user's config directory and reuse
                # it across processes. Keep it in memory: one login per start.
                store_sessions=False,
                **tls_options,
            )
        except BaseException:
            for name in ("session", "public_api_session"):
                if name in tls_options:
                    await tls_options[name].close()
            raise
        _refuse_retargeted_requests(client)
        # Tools return the SDK's error text to callers; keep the controller's
        # address out of it and keep the path, the status and the class.
        strip_origins_from_methods(client, _SDK_REQUEST_METHODS, (self.host,), on_error=_hint_forbidden)
        _drop_malformed_anonymous_device_ids(client)
        self._sign_in_in_turn(client)
        # update() authenticates + fetches the full bootstrap (NVR, cameras, etc.)
        try:
            await client.update()
        except BaseException:
            # A failed, timed-out or cancelled bootstrap must not orphan the
            # SDK's session when a later attempt creates another client.
            await self._dispose_client(client)
            raise
        self._client = client

    def _console_label(self) -> str:
        """How logs name this console: its handle when it has one, never its address."""
        return f"UniFi Protect on console {self.console_name!r}" if self.console_name else "UniFi Protect"

    async def _check_console_identity(
        self, attempts: int | None = None, retry_delay: float | None = None
    ) -> str | None:
        """``None`` when the console is confirmed (or has no recorded identity), else the fixed failure text."""
        return await confirm_console_identity(
            self.host,
            self.port,
            self.console_identity,
            verify_ssl=self.verify_ssl,
            ssl_fingerprint=self.ssl_fingerprint,
            attempts=attempts,
            retry_delay=retry_delay,
            product="protect",
            console_name=self.console_name,
        )

    async def _confirm_console_identity(
        self,
        *,
        attempts: int | None = None,
        retry_delay: float | None = None,
    ) -> bool:
        """Whether a connection may log in: the console is still the one recorded for it.

        Sends no credentials. A failure is recorded as the connection failure,
        without opening the auth circuit (no login was rejected), and spaces the
        next automatic reconnect like any failed attempt.
        """
        failure = await self._check_console_identity(attempts, retry_delay)
        if failure is None:
            return True
        self._not_logging_in(failure)
        return False

    async def _read_secrets(self) -> bool:
        """Read a login that is kept elsewhere. A failure is recorded as the connection failure."""
        try:
            await self._late.settle("password", "api_key")
        except SecretNotReadError as error:
            self._not_logging_in(str(error))
            logger.error("[protect-cm] Not connecting to %s: %s", self._console_label(), error)
            return False
        self.password = self._late.get("password", self.password)
        self._api_key = self._late.get("api_key", self._api_key)
        return True

    def _not_logging_in(self, failure: str) -> None:
        """Record why no login was sent, in fixed text."""
        self._initialized = False
        self._last_failure_class = None
        self._last_failure_was_certificate = False
        self._why_not_logging_in = failure
        self._initialization_failure = ControllerConnectionFailed(failure)
        self._support_attempt = connection_attempt_failed(self._initialization_failure)
        self._last_connect_attempt_at = self._clock()

    def _sign_in_in_turn(self, client: ConsoleClient) -> None:
        """Make every login the SDK sends take a turn, and confirm the console first on a live connection.

        uiprotect logs in again on its own (an expired session, a refused
        request, the websocket), always through ``authenticate``. A connection's
        first login was confirmed by the caller before the client existed, so
        only a login on the connected client checks here. A console that is not
        confirmed gets no credentials: the login raises with the fixed text,
        and the next one asks again.
        """
        login = client.authenticate
        # The SDK merges logins that overlap, but not those that wait for a turn, and each would use one.
        one_at_a_time, done = asyncio.Lock(), 0
        requests = _Requests(client)

        async def login_in_turn() -> None:
            await sign_ins.sign_in(self.host, self.port, login, is_limit=_is_rate_limited)

        async def confirmed_login() -> None:
            if self._client is not client:
                raise UniFiConnectionError("UniFi Protect did not log in again: the connection was closed.")
            failure = await self._check_console_identity()
            self._why_not_logging_in = failure
            if failure is not None:
                raise UniFiConnectionError(f"UniFi Protect did not log in again: {failure}")
            await login_in_turn()

        async def authenticate() -> None:
            nonlocal done
            before = done
            async with one_at_a_time:
                if done != before:
                    return
                if requests.refused is not None:
                    raise requests.refused
                if self._client is client:
                    try:
                        await sign_ins.when_free(self.host, self.port, confirmed_login, patience=sign_ins.DURING_A_CALL)
                    except NotAuthorized as error:
                        requests.refused = error
                        self._drop_refused_client(client, requests, error)
                        raise
                else:
                    # The attempt that makes this connection waits for a turn before its own time starts.
                    await login_in_turn()
                done += 1

        client.authenticate = authenticate

    def _drop_refused_client(self, client: ConsoleClient, requests: _Requests, error: NotAuthorized) -> None:
        """Give up a client whose login the console no longer takes.

        It would send the same login with every request. The next connection starts with the pause that follows a
        refused login, and reads the login again where it is kept.
        """
        self._client = None
        self._connection_failed(error)

        async def dispose_when_done() -> None:
            # The call that found out still runs on it, and others may.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(_LAST_REQUESTS_SECONDS):
                    while not requests.done and not self._closed:
                        await asyncio.sleep(0.05)
            await self._dispose_client(client)

        disposing = asyncio.get_running_loop().create_task(dispose_when_done())
        self._disposing.add(disposing)
        disposing.add_done_callback(self._disposing.discard)

    async def _connection_succeeded(self) -> None:
        self._initialized = True
        self._why_not_logging_in = None
        self._initialization_failure = None
        self._support_attempt = connection_attempt_succeeded()
        self._last_failure_class = None
        self._last_failure_was_certificate = False
        self._clear_reconnect_block()
        self._start_bootstrap_refresh()
        for hook in list(self._connect_hooks):
            try:
                await hook()
            except Exception as exc:
                logger.error("[protect-cm] Post-connect step failed: %s", type(exc).__name__)

    def _connection_failed(self, error: BaseException) -> None:
        self._initialized = False
        self._why_not_logging_in = None
        self._sign_in_limit = str(error) if isinstance(error, sign_ins.SignInLimitReached) else None
        self._last_failure_class = type(error).__name__
        self._last_failure_was_certificate = is_certificate_error(error)
        # The exception can quote NVR responses: keep its category and status only.
        # uiprotect wraps a timed-out request in NvrError; classify it by its cause.
        cause = error.__cause__ if isinstance(error.__cause__, TimeoutError) else error
        self._initialization_failure = connection_failure(
            "Connecting to UniFi Protect failed.", cause, status=nvr_status(error)
        )
        self._support_attempt = connection_attempt_failed(
            self._initialization_failure,
            **({"category": ErrorCategory.RATE_LIMITED, "http_status": 429} if self._sign_in_limit else {}),
        )
        if is_certificate_error(error):
            logger.warning("%s", certificate_error_hint(env_prefix=self.tls_env_prefix))
        self._last_connect_attempt_at = self._clock()
        if _is_terminal_auth_error(error):
            self._block_automatic_reconnect(error)

    def _credentials_configured(self) -> bool:
        return self._login_configured or self.has_api_key

    @property
    def _login_configured(self) -> bool:
        """Whether a username and password are set, read or not."""
        return bool(self.username and (self.password or "password" in self._late))

    def _fail_without_credentials(self) -> None:
        """Fail as a rejected login would, without sending one."""
        self._connection_failed(UniFiAuthError(_NO_CREDENTIALS))
        logger.error("[protect-cm] Not connecting to UniFi Protect: %s", _NO_CREDENTIALS)

    def _reconnect_allowed(self) -> bool:
        if self._closed or self._reconnect_block_active():
            return False
        last = self._last_connect_attempt_at
        return last is None or self._clock() - last >= self._reconnect_min_interval

    def _block_automatic_reconnect(self, error: BaseException) -> None:
        """Open the auth circuit with an escalating cool-down (half-open after expiry)."""
        self._late.refused("password", "api_key")
        self._reconnect_block_class = type(error).__name__
        self._reconnect_block_count += 1
        cooldown = min(
            _RECONNECT_BLOCK_BASE_SECONDS * (2 ** (self._reconnect_block_count - 1)),
            _RECONNECT_BLOCK_MAX_SECONDS,
        )
        self._reconnect_block_until = self._clock() + cooldown
        logger.error(
            "[protect-cm] Automatic reconnect blocked after the UniFi Protect login was rejected: %s. "
            "Correct the credentials or wait for the controller lockout to clear; "
            "the next reconnect attempt is allowed in %.0f seconds.",
            type(error).__name__,
            cooldown,
        )

    def _reconnect_block_active(self) -> bool:
        return self._reconnect_block_class is not None and self._clock() < self._reconnect_block_until

    def _clear_reconnect_block(self) -> None:
        self._reconnect_block_class = None
        self._reconnect_block_until = 0.0
        self._reconnect_block_count = 0

    @property
    def reconnect_cooldown_active(self) -> bool:
        """True while the auth circuit holds automatic reconnects back."""
        return self._reconnect_block_active()

    @property
    def reconnect_blocked(self) -> bool:
        """Whether the console refused the last login with no success since."""
        return self._reconnect_block_class is not None

    def _not_connected_message(self) -> str:
        """Why no client is available: exception class and fixed guidance only."""
        if self._closed:
            return "UniFi Protect connection is not initialized: the connection was closed."
        if self._attempt.in_progress:
            if limit := sign_ins.limit_text(self.host, self.port):
                return f"UniFi Protect connection is not ready: {limit} This server then logs in by itself; try again."
            if self._late.reading:
                return f"UniFi Protect connection is not ready: {STILL_READING}"
            return (
                "UniFi Protect connection is not ready: still connecting to the controller, "
                "which has not answered yet. Check that the controller is reachable from this machine; "
                "the attempt continues in the background and a later call uses the connection once it succeeds."
            )
        return self.last_connection_error or "ProtectConnectionManager is not initialized. Call initialize() first."

    @property
    def last_connection_error(self) -> str | None:
        """Why the last connection attempt failed, or ``None`` after a success; fixed text only."""
        if self._closed:
            return None
        if self._why_not_logging_in is not None:
            return f"UniFi Protect is not logged in: {self._why_not_logging_in}"
        if self._last_failure_class is None:
            return None
        message = self._failure_reason()
        if self.auth_failure_hint and isinstance(self._initialization_failure, ControllerAuthFailed):
            return f"{message} {self.auth_failure_hint}"
        return message

    def _failure_reason(self) -> str:
        if not self._credentials_configured():
            return f"UniFi Protect connection is not initialized: {_NO_CREDENTIALS}"
        if self._reconnect_block_active():
            remaining = max(0.0, self._reconnect_block_until - self._clock())
            return (
                "UniFi Protect connection is not initialized: the controller rejected the login "
                f"({self._reconnect_block_class}). Automatic reconnect is paused for about {remaining:.0f} seconds; "
                "check the Protect username and password, or wait for a login lockout to clear."
            )
        if self._sign_in_limit is not None:
            return f"UniFi Protect connection is not initialized: {self._sign_in_limit}"
        if self._last_failure_was_certificate:
            return (
                "UniFi Protect connection is not initialized: the last connection attempt failed "
                f"({self._last_failure_class}). {certificate_error_hint(env_prefix=self.tls_env_prefix)} "
                "A later call tries to connect again."
            )
        return (
            "UniFi Protect connection is not initialized: the last connection attempt failed "
            f"({self._last_failure_class}). Check that the controller is reachable; "
            "a later call tries to connect again."
        )

    @property
    def initialization_failure(self) -> ControllerConnectionFailed | None:
        """Why the last connection attempt failed, as a fixed-text error keeping its category and status."""
        return self._initialization_failure

    @staticmethod
    async def _dispose_client(client: ConsoleClient) -> None:
        for operation in ("async_disconnect_ws", "close_session"):
            try:
                await getattr(client, operation)()
            except Exception as exc:
                logger.debug("[protect-cm] %s failed: %s", operation, type(exc).__name__)

    def _start_bootstrap_refresh(self) -> None:
        if self._bootstrap_refresh_seconds <= 0 or self._refresh_task is not None:
            return
        self._refresh_task = asyncio.get_running_loop().create_task(self._refresh_bootstrap_forever())

    async def refresh_bootstrap(self) -> bool:
        """Fetch the bootstrap again. Returns ``True`` on success.

        A failure (the console rebooting, a dropped session) is logged and
        leaves the last bootstrap in place; the next attempt follows on the
        interval. ``client.update()`` re-authenticates as it needs to.
        """
        if self._client is None:
            return False
        try:
            await self._client.update()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[protect-cm] Bootstrap refresh failed: %s", type(exc).__name__)
            return False
        return True

    async def _refresh_bootstrap_forever(self) -> None:
        while True:
            await asyncio.sleep(self._bootstrap_refresh_seconds)
            if self._client is not None:
                await self.refresh_bootstrap()
            elif not self._late.waits_for_a_call("password", "api_key"):
                # Events come through this connection, also when no tool is called.
                await self.ensure_connected()

    async def close(self) -> None:
        """Gracefully shut down websocket, client session, and API session."""
        await self._attempt.cancel()
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except (asyncio.CancelledError, Exception):
                pass
            self._refresh_task = None
        if self._ws_unsub is not None:
            try:
                self._ws_unsub()
            except Exception:
                logger.debug("[protect-cm] Error unsubscribing websocket", exc_info=True)
            self._ws_unsub = None

        if self._client is not None:
            await self._dispose_client(self._client)
            self._client = None

        self._initialized = False
        self._closed = True
        if self._disposing:
            await asyncio.gather(*self._disposing, return_exceptions=True)
        self._last_connect_attempt_at = None
        self._last_failure_class = None
        self._last_failure_was_certificate = False
        self._why_not_logging_in = None
        self._clear_reconnect_block()
        logger.info("[protect-cm] Connection closed.")

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def has_api_key(self) -> bool:
        """Return ``True`` when a non-empty Protect public API key is configured."""
        return bool(self._api_key and self._api_key.strip()) or "api_key" in self._late

    def support_status(self) -> dict[str, Any]:
        """Return local connection facts safe for a community support bundle."""
        client_available = self._initialized and self._client is not None
        bootstrap_available = bool(client_available and getattr(self._client, "bootstrap", None) is not None)
        return {
            "initialized": self._initialized,
            "connected": self.is_connected,
            "tls_verification_enabled": tls_mode(self.ssl) != "disabled",
            "last_attempt": dict(self._support_attempt),
            "session_available": client_available,
            "bootstrap_available": bootstrap_available,
            "public_api_key_configured": self.has_api_key,
            "websocket_state": (
                "connected" if self._ws_unsub is not None else "disconnected" if client_available else "unknown"
            ),
        }

    async def support_connectivity_probe(self) -> ConnectivityProbe:
        """Perform one bounded request through the existing private session."""
        client = self._client
        session = getattr(client, "_session", None) if client is not None else None
        if not self._initialized or client is None or session is None or session.closed:
            result = connectivity_probe_result("connection", None)
            logger.info(
                "Support connectivity audit product=protect outcome=%s duration=%s",
                result.outcome,
                result.duration_bucket,
            )
            return result

        started = time.perf_counter()
        try:
            url = client._url.with_path("/proxy/protect/api/nvr")
            async with session.request(
                "GET",
                url,
                headers=client.headers or {},
                timeout=aiohttp.ClientTimeout(total=10),
                ssl=self.ssl,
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
            "Support connectivity audit product=protect outcome=%s duration=%s",
            result.outcome,
            result.duration_bucket,
        )
        return result

    @property
    def authentication_status(self) -> AuthenticationStatus:
        return AuthenticationStatus(
            session_configured=self._login_configured,
            api_key_configured=self.has_api_key,
            session_available=self.is_connected,
            # Bootstrap success does not verify the independently authenticated
            # public API. Public methods enforce/validate it when called.
            api_key_available=None,
        )

    def require_public_api_key(self, operation: str) -> None:
        """Raise an actionable error when a public Integration API call lacks an API key."""
        if self.authentication_status.configured(AuthMethod.API_KEY_ONLY):
            return
        variables = api_key_variables(self.tls_env_prefix)
        where = (
            f"Set {variables} and restart the server." if variables else "Add one to this controller's configuration."
        )
        raise ValueError(
            f"Cannot {operation}: UniFi Protect public Integration API access requires an API key. {where}"
        )

    async def validate_public_id_portability(
        self,
        *,
        resource_type: str,
        bootstrap_collection: str,
        public_list_method: str,
    ) -> IdPortabilityReport:
        """Validate that bootstrap IDs match IDs returned by a public API list call."""
        self.require_public_api_key(f"validate {resource_type} public API ID portability")
        bootstrap_items = getattr(self.client.bootstrap, bootstrap_collection, None) or {}
        public_method = getattr(self.client, public_list_method)
        public_items = await public_method()
        return compare_id_portability(
            resource_type=resource_type,
            bootstrap_items=bootstrap_items,
            public_items=public_items,
            raise_on_mismatch=True,
        )

    @property
    def client(self) -> ConsoleClient:
        """Return the underlying :class:`ConsoleClient`.

        Raises :class:`UniFiConnectionError` if not yet initialized.
        """
        if self._client is None or not self._initialized:
            failure = self._initialization_failure
            if failure is None or self._closed or self._attempt.in_progress:
                raise UniFiConnectionError(self._not_connected_message())
            # The same guidance, typed by the failure's category (auth, permission, timeout) and status.
            error = type(failure)(self._not_connected_message())
            error.status = failure.status
            raise error from None
        return self._client

    @property
    def is_connected(self) -> bool:
        """Return ``True`` if the client is initialized and authenticated."""
        if not self._initialized or self._client is None:
            return False
        try:
            return self._client.is_authenticated()
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Websocket
    # ------------------------------------------------------------------

    async def start_websocket(
        self,
        callback: Callable[[WSSubscriptionMessage], Any] | None = None,
    ) -> None:
        """Start the pyunifiprotect websocket subscription for real-time events.

        Parameters
        ----------
        callback:
            Optional callback invoked for every websocket message.  If ``None``,
            a default no-op logger is used.
        """
        if self._client is None:
            raise UniFiConnectionError("Cannot start websocket — client not initialized.")

        def _default_callback(msg: WSSubscriptionMessage) -> None:
            logger.debug("[protect-ws] %s", msg)

        self._ws_unsub = self._client.subscribe_websocket(callback or _default_callback)
        logger.info("[protect-cm] Websocket subscription started.")
