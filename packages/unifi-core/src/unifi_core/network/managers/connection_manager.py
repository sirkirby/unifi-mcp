import asyncio
import json
import logging
import re
import time as _time
from collections.abc import Iterable, Mapping
from typing import Any, Dict, Optional

import aiohttp
from aiounifi.controller import Controller
from aiounifi.errors import (
    AiounifiException,
    AuthenticationRateLimitError,
    Forbidden,
    LoginRequired,
    NoPermission,
    RequestError,
    ResponseError,
    TwoFaTokenRequired,
    Unauthorized,
)
from aiounifi.interfaces.api_handlers import APIHandler, ItemEvent
from aiounifi.models.api import ApiRequest, ApiRequestV2
from aiounifi.models.configuration import Configuration
from yarl import URL

from unifi_core import sign_ins
from unifi_core.auth import AuthenticationStatus, UniFiAuth, api_key_variables, session_credentials_remediation
from unifi_core.connect_attempt import ConnectAttempt
from unifi_core.connection_failure import ControllerAuthFailed, ControllerConnectionFailed, connection_failure
from unifi_core.exceptions import UniFiAuthError
from unifi_core.late_secrets import STILL_READING, LateSecrets, SecretNotReadError
from unifi_core.login_cookies import LoginCookieJar, forget_login
from unifi_core.mac import mask_exception_macs, mask_macs
from unifi_core.network import controller_type as _controller_type
from unifi_core.network.controller_type import VALID_CONTROLLER_TYPES
from unifi_core.operation_gate import ControllerBusyError, WriteRequestTimeout, write_request_bound
from unifi_core.redaction import (
    collect_secret_values,
    is_sensitive_key,
    sanitize_exception,
    scrub_secret_values,
    strip_exception_url_origins,
    strip_url_origins,
)
from unifi_core.request_budget import (
    RequestBudgetSpent,
    charge_request,
    charged_session_middleware,
    create_uncharged_task,
    prepaid_attempt,
)
from unifi_core.request_paths import check_request_path, is_safe_request_path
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
    safe_controller_version,
)
from unifi_core.support_transport import no_retry_support_request
from unifi_core.targeting.identity import confirm_console_identity, verify_console_identity
from unifi_core.targeting.model import ConsoleIdentity, url_host
from unifi_core.tls import (
    CertificateVerificationError,
    SslSetting,
    certificate_error_hint,
    certificate_safe_middleware,
    is_certificate_error,
    safe_error_text,
    ssl_setting,
    tls_mode,
)

# Cache ages use a monotonic clock so a wall-clock step (NTP, a restored VM)
# can neither stall eviction nor make an entry look fresh.
_cache_clock = _time.monotonic

logger = logging.getLogger("unifi-network-mcp")


def _silence_aiounifi_logs() -> None:
    """Prevent dependency records from exposing controller data.

    aiounifi logs raw event/message payloads and connection URLs.  Project-owned
    log records preserve safe operation context, so dependency records are
    discarded at their namespace boundary instead of being rendered.
    """
    dependency_logger = logging.getLogger("aiounifi")
    dependency_logger.handlers.clear()
    dependency_logger.addHandler(logging.NullHandler())
    dependency_logger.propagate = False

    # These current aiounifi loggers emit the known sensitive records. Disabling
    # them also prevents an application-supplied child handler from rendering
    # those records before they reach the namespace boundary above.
    for logger_name in (
        "aiounifi.interfaces.connectivity",
        "aiounifi.models.event",
        "aiounifi.models.message",
    ):
        logging.getLogger(logger_name).disabled = True


# Auth-circuit cool-down: first terminal failure blocks reconnects for the base
# interval, doubling per consecutive failure up to the cap. Rate-limit lockouts
# clear on the controller in minutes, so the circuit half-opens instead of
# requiring a process restart.
_RECONNECT_BLOCK_BASE_SECONDS = 60.0
_RECONNECT_BLOCK_MAX_SECONDS = 900.0
_REAUTHENTICATION_MIN_INTERVAL_SECONDS = 60.0

# Automatic reconnect after a failed connection attempt waits at least this
# long, so a controller that stays down costs one attempt per interval rather
# than one per call. The explicit start-up initialize() ignores it.
_RECONNECT_MIN_INTERVAL_SECONDS = 30.0

# How long reads that began with the API key may take to finish once the login is back.
_KEY_READS_FINISH_SECONDS = 60.0
# A try to get the login back must end before a call that waits for it gives up, because the key still works.
_REGAIN_TIMEOUT_SECONDS = 12.0

# aiounifi reports a transport failure as a RequestError with this prefix and
# drops the original exception.
_UNREACHABLE_REQUEST_PREFIX = "Error requesting data from "

# aiounifi's ResponseError carries no status attribute. Its message is built as
# ``Call <url> received <status>[ <reason>|: <body>]`` (interfaces/connectivity.py),
# and the URL contains no whitespace, so the status is the first three-digit
# token after the first whitespace-free run following "Call ". The URL and the
# body may contain any digits and are never consulted.
_RESPONSE_STATUS_RE = re.compile(r"^Call \S+ received (\d{3})(?!\d)")

# How much of a controller's own rejection message a raised error keeps.
_CONTROLLER_REASON_LIMIT = 200

# What a raised error carries instead of a reason it cannot vouch for.
CONTROLLER_REASON_WITHHELD = "controller reason withheld"

# A reason holding any of these quotes structure (a record, a list, a pair),
# which free-text redaction cannot reliably pick apart.
_STRUCTURED_REASON_MARKERS = ("{", "[", "=", '":')

# Every identifier-like token, quoted or not, checked against is_sensitive_key.
_REASON_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")

# The same message with the body aiounifi quotes after a 429 (``: b'...'``).
_STATUS_WITH_BODY_RE = re.compile(r"^(Call \S+ received \d{3})(?!\d):")

# aiounifi raises ``Forbidden`` for every 403 and its text names only the path,
# so a caller cannot tell a missing role from an outage. Fixed text: it never
# quotes the controller.
_FORBIDDEN_HINT = (
    "The Network account lacks permission for this operation; "
    "some operations, such as backups, need the Full Admin role."
)
_SETTINGS_PATH_PREFIXES = ("/get/setting/", "/set/setting/")

# Legacy site paths a Network API key reads with GET, each verified with the
# key alone against a live controller. Reads the controller serves through
# POST (stat/report, stat/session, stat/anomalies, ...) are not here, and every
# write needs the session: the key transport refuses any method but GET.
_KEY_READ_SITE_PATHS = frozenset(
    {
        "rest/networkconf",
        "rest/wlanconf",
        "rest/user",
        "rest/setting",
        "rest/routing",
        "rest/usergroup",
        "stat/device",
        "stat/sta",
        "stat/voucher",
        "stat/sysinfo",
        "get/setting",
        "get/setting/",
    }
)
# One settings section: get/setting/<section>.
_KEY_READ_SETTING_SECTION_RE = re.compile(r"get/setting/[^/]+")


class SettingsControllerRejection(RequestError):
    """Safe settings failure carrying only a validated controller error code."""

    def __init__(self, code: str):
        if not isinstance(code, str) or not code.startswith("api.err.") or not code.replace(".", "").isalnum():
            raise ValueError("Invalid controller error code")
        self.code = code
        super().__init__("Controller settings request rejected.")


def response_status(exc: BaseException) -> Optional[int]:
    """Return the HTTP status a :class:`ResponseError` reports, else ``None``.

    aiounifi raises the same class for 404 and 429 and does not expose the
    status, so this reads the status-bearing segment of its message and only
    that segment: a 429 from a host named ``controller404.example`` is 429.
    """
    if not isinstance(exc, ResponseError):
        return None
    match = _RESPONSE_STATUS_RE.match(str(exc))
    return int(match.group(1)) if match else None


def _reported_status(exc: BaseException) -> Optional[int]:
    """The HTTP status an aiounifi error reports in its own message, else ``None``.

    Wider than :func:`response_status`, which keeps its ``ResponseError``-only
    contract for callers: ``Forbidden`` is always 403, and the 502/503 classes
    (``RequestError`` subclasses) carry the same ``Call <url> received <status>``
    message.
    """
    if isinstance(exc, Forbidden):
        return 403
    if not isinstance(exc, AiounifiException):
        return None
    match = _RESPONSE_STATUS_RE.match(str(exc))
    return int(match.group(1)) if match else None


# Core errors that already carry fixed text, and whose class or attributes a
# caller acts on: a write cut off by its budget (``request_sent``, read back
# before retrying), a certificate failure (its remediation), a settings
# rejection (its code), the not-connected and authentication summaries (their
# category and status), a spent read budget and a busy controller. Re-raise
# these unchanged rather than through :func:`sanitized_controller_error`.
SANITIZED_CORE_ERRORS: tuple[type[BaseException], ...] = (
    WriteRequestTimeout,
    CertificateVerificationError,
    SettingsControllerRejection,
    ControllerConnectionFailed,
    UniFiAuthError,
    RequestBudgetSpent,
    ControllerBusyError,
)


def controller_failure_message(error: BaseException, what: str) -> str:
    """Fixed text for a failed controller request: exception class, HTTP status when known, 403 hint.

    Never quotes the exception: aiounifi's text carries the request URL, and with
    it the controller's address.
    """
    status = _reported_status(error)
    detail = type(error).__name__ if status is None else f"{type(error).__name__}, HTTP {status}"
    message = f"Controller {what} request failed ({detail})."
    return f"{message} {_FORBIDDEN_HINT}" if status == 403 else message


def sanitized_controller_error(error: BaseException, what: str) -> Exception:
    """A new exception with only :func:`controller_failure_message` text, for raising ``from None``.

    For an error from the controller, not one of :data:`SANITIZED_CORE_ERRORS`,
    which callers re-raise as they are. Keeps the aiounifi class when it can, so callers that map a class (a 503's
    ``ServiceUnavailable``, a 403's ``Forbidden``) still can; anything else
    becomes a ``RequestError``.
    """
    message = controller_failure_message(error, what)
    if isinstance(error, AiounifiException):
        try:
            return type(error)(message)
        except Exception:
            pass
    return RequestError(message)


def _add_forbidden_hint(error: BaseException) -> None:
    """Append the fixed permission hint to a 403's message, in place and once."""
    message = error.args[0] if error.args else ""
    if not isinstance(message, str) or _FORBIDDEN_HINT in message:
        return
    head = message.rstrip().rstrip(".") or "HTTP 403"
    error.args = (f"{head}. {_FORBIDDEN_HINT}", *error.args[1:])


def controller_error_code(exc: BaseException) -> Optional[str]:
    """Return the ``api.err.*`` code of a controller-reported error, else ``None``.

    aiounifi raises a bare :class:`AiounifiException` carrying the decoded body
    for any ``meta.rc == "error"`` it has no specific class for, e.g.
    ``{"meta": {"rc": "error", "mac": <input>, "msg": "api.err.UnknownUser"}, "data": []}``.
    Only a bare instance qualifies (the mapped auth errors are subclasses and
    keep their ERROR logging) and only a value shaped like a code is returned:
    the body can echo request values such as a MAC, so callers log the code,
    never ``str(exc)``.
    """
    if type(exc) is not AiounifiException or not exc.args:
        return None
    body = exc.args[0]
    meta = body.get("meta") if isinstance(body, dict) else None
    return _controller_code(meta.get("msg") if isinstance(meta, dict) else None)


def _controller_code(value: Any) -> Optional[str]:
    """``value`` when it is shaped like a controller ``api.err.*`` code, else ``None``."""
    if isinstance(value, str) and value.startswith("api.err.") and value.replace(".", "").isalnum():
        return value
    return None


def _controller_reason(value: Any) -> Optional[str]:
    """The controller's own explanation as one capped line, or a fixed note when it is unsafe.

    By the time this runs the text has already lost the configured credentials,
    the submitted secret values, MAC addresses and the controller's address.
    A code-shaped value is kept as it is. Anything else fails closed: a reason
    that quotes structure, or names any field ``is_sensitive_key`` flags, is
    replaced by :data:`CONTROLLER_REASON_WITHHELD` rather than redacted, since
    picking values out of free text cannot be made complete. Plain prose
    ("Name is already taken") is kept.
    """
    if not isinstance(value, str):
        return None
    if _controller_code(value) is not None:
        return value
    reason = " ".join(value.split())
    if not reason:
        return None
    if any(marker in reason for marker in _STRUCTURED_REASON_MARKERS) or any(
        is_sensitive_key(token) for token in _REASON_TOKEN_RE.findall(reason)
    ):
        return CONTROLLER_REASON_WITHHELD
    if len(reason) > _CONTROLLER_REASON_LIMIT:
        reason = reason[: _CONTROLLER_REASON_LIMIT - 1].rstrip() + "\u2026"
    return reason


def _safe_controller_body(body: Mapping[str, Any]) -> dict[str, Any]:
    """The parts of a decoded controller error that say what failed: status, code and reason.

    A v1 body is ``{"meta": {"rc", "msg", ...}, "data": [...]}`` and a v2 body is
    ``{"errorCode", "code", "message", "details", ...}``. The echoed record
    (``data``, ``details`` and every other field) is dropped. Kept: the v2
    status (read by ``http_status``), a code-shaped ``code``, and the message
    (v2 ``message``, v1 ``meta.msg``) as the controller's reason, which a
    caller needs to see what to fix ("name already taken"), or a fixed note
    when the reason cannot be vouched for (see ``_controller_reason``); a
    code-shaped ``meta.msg`` is what ``controller_error_code`` reads.
    """
    if "errorCode" in body:
        safe: dict[str, Any] = {}
        if isinstance(body.get("errorCode"), int):
            safe["errorCode"] = body["errorCode"]
        code = _controller_code(body.get("code"))
        if code is not None:
            safe["code"] = code
        reason = _controller_reason(body.get("message"))
        if reason is not None:
            safe["message"] = reason
        return safe
    meta = body.get("meta")
    if not isinstance(meta, Mapping):
        return {}
    safe_meta: dict[str, Any] = {}
    if meta.get("rc") in ("ok", "error"):
        safe_meta["rc"] = meta["rc"]
    reason = _controller_reason(meta.get("msg"))
    if reason is not None:
        safe_meta["msg"] = reason
    return {"meta": safe_meta}


def _drop_controller_text(error: BaseException) -> None:
    """Reduce what the controller wrote inside ``error`` and its chain to class, status, code and reason.

    In place, keeping each exception's class and identity. A decoded error body
    keeps its status, code and capped message (see ``_safe_controller_body``); a 429 loses the raw body
    aiounifi quotes after the status; a transport failure keeps aiounifi's
    prefix and the request path but names only the aiohttp error class, since
    aiohttp's text quotes the addresses the controller's name resolved to. A
    JSON decode error drops the document it holds.
    """
    seen: set[int] = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if current.args:
            head = current.args[0]
            if isinstance(head, Mapping) and isinstance(current, AiounifiException):
                current.args = (_safe_controller_body(head), *current.args[1:])
            elif isinstance(head, str):
                current.args = (_safe_controller_message(current, head), *current.args[1:])
        if isinstance(current, json.JSONDecodeError):
            current.doc = ""
        current = current.__cause__ if current.__cause__ is not None else current.__context__


def _safe_controller_message(error: BaseException, message: str) -> str:
    match = _STATUS_WITH_BODY_RE.match(message)
    if match:
        return match.group(1)
    if isinstance(error, RequestError) and message.startswith(_UNREACHABLE_REQUEST_PREFIX):
        # aiounifi raises ``from None``; the transport error is still the context.
        # The path holds no whitespace; aiounifi puts ": " between it and aiohttp's text.
        path = message[len(_UNREACHABLE_REQUEST_PREFIX) :].split(" ", 1)[0].removesuffix(":")
        transport = error.__cause__ or error.__context__
        reason = type(transport).__name__ if transport is not None else "transport failure"
        return f"{_UNREACHABLE_REQUEST_PREFIX}{path}: {reason}"
    return message


async def detect_unifi_os_pre_login(
    session: aiohttp.ClientSession,
    base_url: str,
    timeout: int = 5,
    ssl: SslSetting = True,
) -> Optional[bool]:
    """
    Detect UniFi OS BEFORE authentication using unauthenticated probes.

    This detection determines which auth endpoint to use:
    - UniFi OS: /api/auth/login
    - Standalone: /api/login

    Strategy:
    1. GET base URL - UniFi OS returns 200 with HTML, standalone redirects or errors
    2. Check for UniFi OS specific headers/behavior

    Args:
        session: Active aiohttp.ClientSession
        base_url: Base URL of controller (e.g., 'https://192.168.1.1:443')
        timeout: Detection timeout in seconds (default: 5)
        ssl: The connection's TLS setting from :func:`unifi_core.tls.ssl_setting`.
             The probe runs before credentials are sent, but a probe answered by an
             impostor picks the login endpoint the credentials then go to.

    Returns:
        True: UniFi OS detected (use /api/auth/login)
        False: Standalone controller (use /api/login)
        None: Detection inconclusive
    """
    client_timeout = aiohttp.ClientTimeout(total=timeout)

    try:
        # Probe 1: GET base URL without following redirects
        # UniFi OS typically returns 200 OK with the web UI
        # Standalone controllers often redirect to /manage or return different status
        async with session.get(base_url, timeout=client_timeout, ssl=ssl, allow_redirects=False) as response:
            logger.debug("Pre-login probe %s: status=%s", base_url, response.status)

            if response.status == 200:
                # UniFi OS returns 200 at base URL
                logger.debug("Pre-login detection: UniFi OS (200 at base URL)")
                return True
            elif response.status in (301, 302, 303, 307, 308):
                # Redirect typically indicates standalone controller
                location = response.headers.get("Location", "")
                logger.debug("Pre-login detection: redirect to %s", location)
                # Could be standalone redirecting to /manage
                return False

    except asyncio.TimeoutError:
        logger.debug("Pre-login detection: timeout")
    except aiohttp.ClientError as e:
        logger.debug("Pre-login detection failed: %s", safe_error_text(e))
    except RequestBudgetSpent:
        raise
    except Exception as e:
        logger.debug("Pre-login detection unexpected error: %s", safe_error_text(e))

    return None


async def detect_with_retry(
    session: aiohttp.ClientSession,
    base_url: str,
    max_retries: int = 3,
    timeout: int = 5,
    pre_login: bool = False,
    ssl: SslSetting = True,
) -> Optional[bool]:
    """
    Detect UniFi OS with exponential backoff retry.

    Args:
        session: Active aiohttp.ClientSession
        base_url: Base URL of controller
        max_retries: Maximum retry attempts (default: 3)
        timeout: Detection timeout per attempt in seconds (default: 5)
        pre_login: If True, use unauthenticated detection for auth endpoint selection.
                   If False, use authenticated detection for API path verification.
        ssl: TLS setting passed to every probe (see :mod:`unifi_core.tls`).

    Returns:
        True: UniFi OS detected
        False: Standard controller detected
        None: Detection failed after all retries

    Implementation:
        - Retries up to max_retries times
        - Uses exponential backoff: 1s, 2s, 4s, ...
        - Logs retry attempts at debug level
        - Returns None if all attempts fail
    """
    detect_func = detect_unifi_os_pre_login if pre_login else detect_unifi_os_proactively

    for attempt in range(max_retries):
        try:
            result = await detect_func(session, base_url, timeout, ssl=ssl)
            if result is not None:
                return result
        except RequestBudgetSpent:
            raise
        except Exception as e:
            if attempt < max_retries - 1:
                delay = 2**attempt  # Exponential backoff: 1s, 2s, 4s
                logger.debug(
                    "Detection attempt %s/%s failed: %s. Retrying in %ss...", attempt + 1, max_retries, e, delay
                )
                await asyncio.sleep(delay)
            else:
                logger.warning("Detection failed after %s attempts: %s", max_retries, safe_error_text(e))

    return None


async def _probe_endpoint(
    session: aiohttp.ClientSession,
    url: str,
    timeout: aiohttp.ClientTimeout,
    endpoint_name: str,
    ssl: SslSetting = True,
) -> bool:
    """
    Probe a single UniFi endpoint to check if it responds successfully.

    Args:
        session: Active aiohttp.ClientSession for making requests
        url: Full URL to probe
        timeout: Request timeout configuration
        endpoint_name: Human-readable name for logging (e.g., "UniFi OS", "standard")
        ssl: TLS setting for the request (see :mod:`unifi_core.tls`)

    Returns:
        True if endpoint responds with 200 and valid JSON containing "data" key
        False otherwise
    """
    try:
        logger.debug("Probing %s endpoint: %s", endpoint_name, url)

        async with session.get(url, timeout=timeout, ssl=ssl) as response:
            if response.status == 200:
                try:
                    data = await response.json()
                    if "data" in data:
                        logger.debug("%s endpoint responded successfully", endpoint_name)
                        return True
                except Exception as e:
                    logger.debug("%s endpoint returned 200 but invalid JSON: %s", endpoint_name, e)
    except asyncio.TimeoutError:
        logger.debug("%s endpoint probe timed out", endpoint_name)
    except aiohttp.ClientError as e:
        logger.debug("%s endpoint probe failed: %s", endpoint_name, safe_error_text(e))
    except RequestBudgetSpent:
        raise
    except Exception as e:
        logger.debug("Unexpected error probing %s endpoint: %s", endpoint_name, safe_error_text(e))

    return False


async def detect_unifi_os_proactively(
    session: aiohttp.ClientSession, base_url: str, timeout: int = 5, ssl: SslSetting = True
) -> Optional[bool]:
    """
    Detect if controller is UniFi OS by testing endpoint variants.

    Probes both UniFi OS (/proxy/network/api/self/sites) and standard
    (/api/self/sites) endpoints to empirically determine path requirement.

    Args:
        session: Active aiohttp.ClientSession for making requests
        base_url: Base URL of controller (e.g., 'https://192.168.1.1:443')
        timeout: Detection timeout in seconds (default: 5)
        ssl: TLS setting for both probes (see :mod:`unifi_core.tls`)

    Returns:
        True: UniFi OS detected (requires /proxy/network prefix)
        False: Standard controller detected (uses /api paths)
        None: Detection failed, fall back to aiounifi's check_unifi_os()

    Implementation Notes:
        - Tries UniFi OS endpoint first (newer controllers)
        - Falls back to standard endpoint if UniFi OS fails
        - Returns None if both fail (timeout, network error, etc.)
        - Per FR-012: If both succeed, prefers direct (returns False)
    """
    client_timeout = aiohttp.ClientTimeout(total=timeout)

    # Probe both endpoints
    unifi_os_url = f"{base_url}/proxy/network/api/self/sites"
    standard_url = f"{base_url}/api/self/sites"

    unifi_os_result = await _probe_endpoint(session, unifi_os_url, client_timeout, "UniFi OS", ssl=ssl)
    standard_result = await _probe_endpoint(session, standard_url, client_timeout, "standard", ssl=ssl)

    # Determine result based on probe outcomes
    if unifi_os_result and standard_result:
        # FR-012: Both succeed, prefer direct (standard)
        logger.info("Both endpoints succeeded - preferring standard (direct) paths")
        return False
    elif unifi_os_result:
        logger.info("Detected UniFi OS controller (proxy paths required)")
        return True
    elif standard_result:
        logger.info("Detected standard controller (direct paths)")
        return False
    else:
        logger.warning("Auto-detection failed - both endpoints unsuccessful")
        return None


# Free-text marker for a credential masked inside a message. Shorter than
# ``redaction.REDACTED`` because it reads inside a sentence; the payload marker
# stays on structured values, where the write-back guards look for it.
_CREDENTIAL_MASK = "<redacted>"

# The controller caps GET /rest/user at this many rows; a client past the
# window is absent from the list scan although the controller has its record,
# so get_client_details falls back to the per-MAC GET /stat/user/<mac>.
REST_USER_ROW_CAP = 3000

# Reading the controller's versions never holds up a connection for longer than this.
_CONTROLLER_VERSION_READ_TIMEOUT_SECONDS = 5


async def _replace_handler_items(handler: Any) -> bool:
    """Refresh an aiounifi handler so it holds what the controller listed, nothing more.

    Returns whether the reply was a list the collection can be trusted to reflect.
    After ``False`` the collection still holds whatever it held before.

    ``APIHandler.update()`` requests the full list and feeds it to
    ``process_raw()``, which only adds and replaces items. aiounifi drops an
    item only when a websocket remove message names it, and most handlers have
    none: ``ClientsAll`` and ``Devices`` declare no ``remove_messages``, and
    ``Clients`` removes only on a deleted user, never on a disconnect. So a
    long-running server kept forgotten client records, disconnected "online"
    clients, removed devices and deleted DPI entries until it restarted.

    This does what ``update()`` does (the handler's own request, then
    ``process_raw()``) and then removes, through ``remove_item()``, every item
    present before the refresh that the reply did not list. ``remove_item()``
    signals ``DELETED`` to subscribers.

    - Only a reply that carries a ``data`` list is a snapshot. aiounifi decodes
      a non-JSON reply (an HTML login or proxy page) to ``{}``, which ``update()``
      treated as an empty list; it changes nothing here. A JSON reply whose
      ``data`` is empty is the controller's answer and does empty the collection.
    - Rows of which none carries the handler's id key are a shape this code does
      not recognize, not an empty list, so they remove nothing.
    - A ``/rest/user`` reply of ``REST_USER_ROW_CAP`` rows or more may be a window
      of a longer list. Absence from it does not show a record is gone, so it
      removes nothing, and a list that large merges as ``update()`` does.
    - An item a websocket message adds or changes while the request is in
      flight is kept even if the reply predates it. The caller runs one refresh
      of a collection at a time, so only websocket messages signal during the
      request, not the reply of an overlapping refresh.

    Handlers that are not aiounifi ``APIHandler`` instances are refreshed with
    plain ``update()``.
    """
    if not isinstance(handler, APIHandler):
        await handler.update()
        return True

    before = dict(handler.items())
    websocket_refreshed: set[str] = set()

    def _seen(_event: ItemEvent, obj_id: str) -> None:
        websocket_refreshed.add(obj_id)

    unsubscribe = handler.subscribe(_seen, (ItemEvent.ADDED, ItemEvent.CHANGED))
    try:
        raw = await handler.controller.request(handler.api_request)
    finally:
        unsubscribe()

    rows = raw.get("data") if isinstance(raw, Mapping) else None
    if not isinstance(rows, list):
        return False

    handler.process_raw(rows)
    listed = {obj_id for row in rows if (obj_id := _handler_obj_id(handler, row)) is not None}
    if rows and not listed:
        return False
    if handler.api_request.path == "/rest/user" and len(rows) >= REST_USER_ROW_CAP:
        return True
    for obj_id, item in before.items():
        if obj_id in listed or obj_id in websocket_refreshed:
            continue
        if handler.get(obj_id) is item:
            handler.remove_item(item.raw)
    return True


def _handler_obj_id(handler: APIHandler, row: Any) -> Optional[str]:
    """The id ``process_item()`` files a raw row under: the first ``obj_id_key`` it carries."""
    if not isinstance(row, Mapping):
        return None
    keys = (handler.obj_id_key,) if isinstance(handler.obj_id_key, str) else handler.obj_id_key
    key = next((key for key in keys if key in row), None)
    return None if key is None else row[key]


_NO_CREDENTIALS = "no Network controller credentials are configured; set a username and password, or an API key."


class ConnectionManager:
    """Manages the connection and session with the Unifi Network Controller."""

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        port: int = 443,
        site: str = "default",
        verify_ssl: bool = False,
        cache_timeout: int = 30,
        max_retries: int = 3,
        retry_delay: int = 5,
        auth: UniFiAuth | None = None,
        ssl_fingerprint: str | None = None,
        tls_env_prefix: str | None = None,
        auth_failure_hint: str | None = None,
        console_identity: ConsoleIdentity | None = None,
        controller_type: str | None = None,
        console_name: str | None = None,
        late_secrets: LateSecrets | None = None,
    ):
        """Initialize the Connection Manager.

        ``ssl_fingerprint`` pins the controller certificate by SHA-256 and takes
        precedence over ``verify_ssl``; see :mod:`unifi_core.tls`. ``tls_env_prefix``
        names the settings a certificate error points at, e.g. ``"NETWORK"``; leave
        it unset for a consumer that does not read those variables.
        ``auth_failure_hint`` is fixed text appended to the stored failure when the
        controller rejects the credentials, and to no other failure; it is shown
        to callers verbatim, so it must not carry a secret.
        ``console_identity`` is the identity recorded when this console was set
        up. When given, every connection, reconnection and re-login first reads
        the console's identity (no credentials sent) and stops if it differs or
        cannot be read; see :mod:`unifi_core.targeting.identity`.
        ``controller_type`` (``auto``, ``proxy`` or ``direct``) fixes how this
        console's API paths are found; left unset, ``UNIFI_CONTROLLER_TYPE`` is
        read at each login, as before. ``console_name`` is the console's handle
        when a server reaches several; logs name the console by it and never
        by its address. ``late_secrets`` holds a ``password`` or ``api_key`` that is
        read when a connection is made; give the same object to ``auth``.

        Raises:
            ValueError: ``ssl_fingerprint`` is set but malformed, or
                ``controller_type`` is not one of the three types.
        """
        _silence_aiounifi_logs()
        self.host = host
        self.username = username
        self.password = password
        self._late = late_secrets or LateSecrets()
        self.port = port
        self.site = site
        self.verify_ssl = verify_ssl
        self.ssl_fingerprint = ssl_fingerprint
        self.tls_env_prefix = tls_env_prefix
        self.auth_failure_hint = auth_failure_hint
        self.console_identity = console_identity
        if controller_type is not None and controller_type not in VALID_CONTROLLER_TYPES:
            raise ValueError("controller_type must be auto, proxy or direct")
        self._controller_type = controller_type
        self.console_name = console_name
        ssl_setting(verify_ssl, ssl_fingerprint)  # A malformed pin fails here, not on the first request.
        self.cache_timeout = cache_timeout
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self.unifi_auth = auth or UniFiAuth()
        # Older callers attach unifi_auth for operation-specific Integration API
        # access. Only constructor injection opts inventory into key negotiation;
        # those callers also understand the public inventory response contract.
        self._key_inventory_enabled = auth is not None
        self._key_mode = False
        self._key_retry_until = 0.0
        self._integration_prefix: str | None = None
        self._initialize_lock = asyncio.Lock()
        self._connected_event = asyncio.Event()
        self._attempt = ConnectAttempt()
        self._last_failed_connect_at: float | None = None
        # Gets the console login back while the API key serves; see _regain_session().
        self._regaining: asyncio.Task[None] | None = None
        self._finishing_reads: set[asyncio.Task[None]] = set()
        # Cleared while the API key serves in place of a login.
        self._key_not_needed = asyncio.Event()
        self._key_not_needed.set()
        # Why the last login did not work, kept while the API key serves in its place.
        self._sign_in_limited = False
        self._why_key_only: str | None = None
        self.controller: Optional[Controller] = None
        self._aiohttp_session: Optional[aiohttp.ClientSession] = None
        self._initialized = False
        self._connect_lock = asyncio.Lock()
        self._collection_refresh_locks: Dict[str, asyncio.Lock] = {}
        self._cache: Dict[str, Any] = {}
        self._last_cache_update: Dict[str, float] = {}
        # Seconds each entry stays useful: the longest TTL its writer or any reader used.
        self._cache_retention: Dict[str, float] = {}
        self._last_cache_sweep = _cache_clock()
        self._cache_generations: Dict[str, int] = {}
        self._last_connection_error: Optional[str] = None
        # The category of the failure behind _last_connection_error, with fixed text only.
        self._last_connection_failure: Optional[tuple[str, ControllerConnectionFailed]] = None
        self._reconnect_block_error: Optional[str] = None
        self._last_reauthentication_attempt_at: float | None = None
        self._reauthentication_clock = _time.monotonic
        self._reconnect_block_until: float = 0.0
        self._reconnect_block_count: int = 0
        self._auth_generation = 0
        self._support_attempt = SafeConnectionAttempt().model_dump(mode="json")
        self._application_version: Optional[str] = None
        self._unifi_os_version: Optional[str] = None

        # Path detection state
        self._unifi_os_override: Optional[bool] = None
        """
        Override for is_unifi_os flag:
        - None: Use aiounifi's detection (no override)
        - True: Force UniFi OS paths (/proxy/network)
        - False: Force standard paths (/api)
        """

    @property
    def ssl(self) -> SslSetting:
        """The aiohttp ``ssl=`` value for every controller request (see :mod:`unifi_core.tls`)."""
        return ssl_setting(self.verify_ssl, self.ssl_fingerprint)

    def _new_session(self) -> aiohttp.ClientSession:
        """The shared controller session, carrying this manager's TLS setting.

        The charge middleware bills every non-login request this session sends
        from a bounded read's own task; a no-op elsewhere, including the shared
        connect attempt. The certificate middleware replaces a failed check
        before aiounifi wraps it as ``RequestError("Error requesting data from
        <url>: <error>")``, whose text names the controller and both pinned
        fingerprints.
        """
        return aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=self.ssl),
            cookie_jar=LoginCookieJar(),
            middlewares=(charged_session_middleware, certificate_safe_middleware(env_prefix=self.tls_env_prefix)),
        )

    @property
    def url_base(self) -> str:
        proto = "https"
        return f"{proto}://{url_host(self.host)}:{self.port}"

    def _sanitize_connection_error(self, error: BaseException) -> str:
        """Return safe failure context for later callers, which may log it verbatim."""
        name = type(error).__name__
        if self._is_terminal_auth_error(error):
            return f"{name}: check credentials and MFA/TOTP configuration."
        if is_certificate_error(error):
            return f"{name}: {certificate_error_hint(env_prefix=self.tls_env_prefix)}"
        if self._is_unreachable_error(error):
            return (
                f"{name}: cannot reach the controller; "
                "check the configured host and port and that the controller is reachable."
            )
        return f"{name}: check controller connectivity, credentials, and MFA/TOTP configuration."

    @staticmethod
    def _is_unreachable_error(error: BaseException) -> bool:
        """True when the error, or anything it was raised from, is a transport failure."""
        seen: set[int] = set()
        current: BaseException | None = error
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if isinstance(current, (aiohttp.ClientConnectionError, asyncio.TimeoutError, OSError)):
                return True
            # aiounifi wraps a transport failure in a RequestError raised ``from None``.
            if isinstance(current, RequestError) and str(current).startswith(_UNREACHABLE_REQUEST_PREFIX):
                return True
            current = current.__cause__ or current.__context__
        return False

    def _sanitize_text(self, text: str, extra_secrets: Mapping[str, bool] | Iterable[str] = ()) -> str:
        """Mask MAC addresses, the configured credentials and *extra_secrets* in *text*.

        The login is matched on token boundaries (see :meth:`_secret_rules`);
        a credential written directly against ``-`` or ``_`` is not covered by
        that rule. ``extra_secrets`` — the values the request itself submitted
        — are matched literally. Both cover the escaped forms a message can
        quote a value with. This only covers known secrets; authentication
        summaries and settings failure logs omit controller text entirely.
        """
        rules = self._secret_rules()
        if isinstance(extra_secrets, Mapping):
            rules.update(extra_secrets)
        else:
            rules.update(dict.fromkeys(extra_secrets, False))
        return strip_url_origins(
            scrub_secret_values(mask_macs(text), rules, marker=_CREDENTIAL_MASK),
            self._controller_hosts(),
        )

    def _controller_hosts(self) -> tuple[str, ...]:
        """The configured controller address, as error text may quote it bare."""
        return (self.host,) if isinstance(self.host, str) and self.host else ()

    def _scrub_error(self, error: BaseException, api_request: Any = None) -> set[str]:
        """Strip credential values out of ``error`` in place before it is logged or re-raised.

        A controller error can quote the request it rejected, and a transport
        error can quote the login. Both would otherwise reach the manager log,
        any caller that formats ``str(e)`` and the API audit sink.
        Scrubs the configured login plus every value held under a sensitive
        key in the request payload, following the exception's cause chain, and
        marks them the way this manager's own credential masking does.

        MAC addresses are masked as well, and the controller's address is
        removed: aiounifi quotes the full request URL, so ``scheme://host:port``
        is dropped and the path kept. What the controller wrote is then cut down
        to the class, the status, any ``api.err.*`` code and the controller's
        capped reason (see ``_drop_controller_text``). A 403 gains a fixed permission hint.
        Returns the secret set so the log sink can scrub the text it is about
        to write: an exception whose ``__str__`` ignores ``args`` (pydantic's
        ValidationError) passes through the rewrite untouched.
        """
        # Classified before the rewrite, like every other status read here.
        forbidden = _reported_status(error) == 403
        secrets = self._secret_rules(api_request)
        sanitize_exception(error, secrets, marker=_CREDENTIAL_MASK)
        # A MAC is not a secret-keyed value, so credential scrubbing leaves it in
        # place, and the record a controller quotes back carries one for every
        # client-targeting policy, ACL rule, block and rename. The log sink already
        # masks the text it writes; this brings the re-raised exception in line.
        mask_exception_macs(error)
        # After the credential pass, never before: a submitted value can itself
        # be a URL, and stripping its origin first would leave the rest of it
        # unrecognisable to the secret match.
        strip_exception_url_origins(error, self._controller_hosts())
        # Last: the passes above may still need the full text to find what they mask.
        _drop_controller_text(error)
        if forbidden:
            _add_forbidden_hint(error)
        return secrets

    def _secret_rules(self, api_request: Any = None) -> dict[str, bool]:
        """Every value to mask, mapped to whether it is matched on token boundaries.

        The login is word-like, so it is boundary-matched: masking "admin" as a
        substring would shred "administrator". A submitted value is opaque and
        matched wherever it appears — including when it equals the login, since
        a reused password is still the caller's value. One mapping rather than
        two passes: masking the login first would chop a longer submitted value
        that starts with it and leave the tail beside a mask the reader can
        identify.
        """
        rules = {secret: True for secret in (self.password, self.username) if secret}
        payload = None
        if api_request is not None:
            payload = getattr(api_request, "json", None) or getattr(api_request, "data", None)
        if payload is not None:
            rules.update(dict.fromkeys(collect_secret_values(payload), False))
        return rules

    @staticmethod
    def _has_timeout_in_chain(error: BaseException) -> bool:
        """True when ``error`` or any chained exception is a ``TimeoutError``."""
        seen: set[int] = set()
        current: BaseException | None = error
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if isinstance(current, TimeoutError):
                return True
            current = current.__cause__ or current.__context__
        return False

    def _connection_error_classification(self, error: BaseException) -> tuple[ErrorCategory | None, int | None]:
        """Classify a controller connection error and extract its reported HTTP status."""
        status = _reported_status(error)
        if self._is_mfa_required_error(error):
            return ErrorCategory.AUTHENTICATION, status
        if is_certificate_error(error):
            return ErrorCategory.CONNECTION, status
        if self._is_unreachable_error(error):
            category = ErrorCategory.TIMEOUT if self._has_timeout_in_chain(error) else ErrorCategory.CONNECTION
            return category, status
        if status is not None:
            if status == 401:
                return ErrorCategory.AUTHENTICATION, status
            if status == 403:
                return ErrorCategory.PERMISSION, status
            if status == 429:
                return ErrorCategory.RATE_LIMITED, status
            if 500 <= status <= 599:
                return ErrorCategory.CONNECTION, status
            if 400 <= status <= 499:
                return ErrorCategory.INVALID_RESPONSE, status
        return None, status

    def _record_connection_error(self, error: BaseException) -> str:
        category, status = self._connection_error_classification(error)
        self._support_attempt = connection_attempt_failed(error, category=category, http_status=status)
        failure = connection_failure(
            "Connecting to the Network controller failed.", error, status=status, category=category
        )
        message = self._sanitize_connection_error(error)
        if isinstance(failure, ControllerAuthFailed):
            message = self._with_auth_failure_hint(message)
        self._last_connection_error = message
        if is_certificate_error(error):
            logger.warning("%s", certificate_error_hint(env_prefix=self.tls_env_prefix))
        self._last_connection_failure = (message, failure)
        return message

    def _fail_without_credentials(self) -> None:
        """Fail as a rejected login would, without sending one.

        A blank login tells the controller nothing, and UniFi OS answers it with
        403, which reads as a permission failure rather than missing credentials.
        """
        error = UniFiAuthError(_NO_CREDENTIALS)
        self._support_attempt = connection_attempt_failed(error)
        message = self._with_auth_failure_hint(_NO_CREDENTIALS)
        self._last_connection_error = message
        self._last_connection_failure = (
            message,
            connection_failure("Connecting to the Network controller failed.", error),
        )
        logger.error("Not connecting to the Unifi controller: %s", _NO_CREDENTIALS)

    def _with_auth_failure_hint(self, message: str) -> str:
        """``message`` followed by the configured hint for a rejected login, if any."""
        return f"{message} {self.auth_failure_hint}" if self.auth_failure_hint else message

    @property
    def last_connection_error(self) -> Optional[str]:
        """Return the latest connection failure class and fixed guidance, if any."""
        return self._last_connection_error

    @property
    def initialization_failure(self) -> Optional[ConnectionError]:
        """Why the last connection attempt failed, as a fixed-text error keeping its category."""
        return self._not_connected_error() if self._last_connection_error else None

    def _not_connected_error(self) -> ConnectionError:
        """Fixed text, keeping the last failure's category (auth, permission, timeout) and status."""
        message = self.not_connected_message()
        recorded = self._last_connection_failure
        if self._attempt.in_progress or recorded is None or recorded[0] != self._last_connection_error:
            return ConnectionError(message)
        error = type(recorded[1])(message)
        error.status = recorded[1].status
        return error

    def not_connected_message(self) -> str:
        """Why no controller connection is available: fixed text and exception class only."""
        if self._attempt.in_progress:
            if limit := sign_ins.limit_text(self.host, self.port):
                return f"Not connected to controller: {limit} This server then logs in by itself; try again."
            if self._late.reading:
                return f"Not connected to controller: {STILL_READING}"
            return (
                "Not connected to controller: still connecting, and the controller has not answered yet. "
                "Check the configured host and port and that the controller is reachable; the attempt "
                "continues in the background and a later call uses the connection once it succeeds."
            )
        if self._last_connection_error:
            message = f"Not connected to controller: last connection attempt failed: {self._last_connection_error}"
            blocked = self._reconnect_block_active() is not None
            remaining = self._reconnect_interval_remaining()
            if not blocked and remaining > 0:
                message += f" The next connection attempt is allowed in {remaining:.0f}s."
            return message
        return "Not connected to controller"

    def _reconnect_interval_remaining(self) -> float:
        if self._last_failed_connect_at is None:
            return 0.0
        return max(0.0, self._last_failed_connect_at + _RECONNECT_MIN_INTERVAL_SECONDS - _time.monotonic())

    @staticmethod
    def _is_terminal_auth_error(error: BaseException) -> bool:
        if isinstance(
            error,
            (
                Forbidden,
                LoginRequired,
                NoPermission,
                TwoFaTokenRequired,
                Unauthorized,
            ),
        ):
            return True
        return ConnectionManager._is_mfa_required_error(error)

    @staticmethod
    def _is_sign_in_limit(error: BaseException) -> bool:
        """The console takes no more logins for now, which says nothing about this one."""
        if isinstance(error, AuthenticationRateLimitError):
            return True
        return isinstance(error, ResponseError) and response_status(error) == 429

    async def _sign_in(self) -> None:
        """Send this controller's login, in turn with everything else that signs in to the console."""
        forget_login(self._aiohttp_session)
        await sign_ins.sign_in(self.host, self.port, self.controller.login, is_limit=self._is_sign_in_limit)

    def _record_sign_in_limit(self, limit: sign_ins.SignInLimitReached) -> None:
        self._support_attempt = connection_attempt_failed(limit, category=ErrorCategory.RATE_LIMITED, http_status=429)
        self._last_connection_error = str(limit)
        self._last_connection_failure = (
            str(limit),
            connection_failure(
                "Connecting to the Network controller failed.", limit, status=429, category=ErrorCategory.RATE_LIMITED
            ),
        )
        self._sign_in_limited = True
        logger.warning("Not logged in to %s: %s", self._console_label(), limit)

    @staticmethod
    def _is_mfa_required_error(error: BaseException) -> bool:
        """aiounifi reports an MFA challenge it cannot answer as a plain ``RequestError``."""
        if not isinstance(error, RequestError):
            return False
        message = str(error).lower()
        return "mfa" in message or "totp" in message

    def _block_automatic_reconnect(self, error: BaseException) -> str:
        """Open the auth circuit with an escalating cool-down (half-open after expiry).

        Terminal auth failures (bad credentials, 2FA required) must not trigger
        per-request login retries — that is the retry-storm this circuit exists
        to prevent — but proxy-boot 403s clear on their own, so the block expires
        and the next caller gets one half-open attempt instead of requiring a
        process restart. A console that takes no more logins for now is not one
        of them: :mod:`unifi_core.sign_ins` keeps those apart.
        """
        connection_error = self._record_connection_error(error)
        self._late.refused("password")
        self._reconnect_block_error = connection_error
        self._reconnect_block_count += 1
        cooldown = self._reconnect_block_pause()
        self._reconnect_block_until = _time.monotonic() + cooldown
        self._initialized = False
        self._invalidate_cache()
        logger.error(
            "Automatic reconnect blocked after terminal authentication failure: %s. "
            "Correct the credentials or wait for the controller lockout to clear; "
            "the next reconnect attempt is allowed in %.0f seconds.",
            type(error).__name__,
            cooldown,
        )
        return connection_error

    def _reconnect_block_pause(self) -> float:
        """How long logins pause after as many refusals in a row as there were."""
        return min(_RECONNECT_BLOCK_BASE_SECONDS * 2 ** (self._reconnect_block_count - 1), _RECONNECT_BLOCK_MAX_SECONDS)

    def _reconnect_block_active(self) -> Optional[str]:
        """Return the block error while the cool-down is running, else None."""
        if self._reconnect_block_error and _time.monotonic() < self._reconnect_block_until:
            return self._reconnect_block_error
        return None

    def _clear_reconnect_block(self) -> None:
        self._reconnect_block_error = None
        self._reconnect_block_until = 0.0
        self._reconnect_block_count = 0

    @property
    def reconnect_cooldown_active(self) -> bool:
        """True while the auth circuit's cool-down is running.

        Unlike :attr:`reconnect_blocked`, which stays latched until a login
        succeeds, this half-opens on the timer: a caller that retries on its
        own (the event websocket) consults this and gets one attempt after
        expiry instead of waiting for a process restart.
        """
        return self._reconnect_block_active() is not None

    @property
    def reconnect_blocked(self) -> bool:
        """Whether the last authentication attempt failed terminally with no success since."""
        return self._reconnect_block_error is not None

    def support_status(self) -> dict[str, Any]:
        """Return local connection facts safe for a community support bundle."""
        session_available = bool(self._aiohttp_session and not self._aiohttp_session.closed)
        controller_type = "unknown"
        if self._unifi_os_override is True:
            controller_type = "proxy"
        elif self._unifi_os_override is False:
            controller_type = "direct"
        return {
            "initialized": self._initialized,
            "connected": bool(self._initialized and self.controller and session_available),
            "tls_verification_enabled": tls_mode(self.ssl) != "disabled",
            "last_attempt": dict(self._support_attempt),
            "session_available": session_available,
            "controller_type": controller_type,
            "reconnect_circuit": "open" if self.reconnect_blocked else "closed",
            "application_version": self._application_version,
            "unifi_os_version": self._unifi_os_version,
        }

    def remember_controller_versions(self, sysinfo: Mapping[str, Any]) -> None:
        """Keep the versions from a ``/stat/sysinfo`` record for the support bundle."""
        self._application_version = safe_controller_version(sysinfo.get("version"))
        self._unifi_os_version = safe_controller_version(sysinfo.get("console_display_version"))

    async def _read_controller_versions(self) -> None:
        """Read the controller's versions once on connecting, without ever failing the connection.

        The support bundle reports them from memory: its summary probe never
        contacts the controller, and its connectivity probe returns only a fixed
        outcome. The old versions are cleared first, because the controller may have
        been upgraded while the connection was down.
        """
        self._application_version = None
        self._unifi_os_version = None
        try:
            # Post-login detection may have corrected the controller type; this
            # request does not go through request(), which applies it per call.
            if self._unifi_os_override is not None:
                self.controller.connectivity.is_unifi_os = self._unifi_os_override
            reply = await asyncio.wait_for(
                self.controller.request(ApiRequest(method="get", path="/stat/sysinfo")),
                timeout=_CONTROLLER_VERSION_READ_TIMEOUT_SECONDS,
            )
            data = reply.get("data")
            row = data[0] if isinstance(data, list) and data else data
            if isinstance(row, Mapping):
                self.remember_controller_versions(row)
        except Exception as error:
            logger.debug("Could not read controller versions: %s", type(error).__name__)

    async def support_connectivity_probe(self) -> ConnectivityProbe:
        """Perform one bounded request through the existing authenticated session."""
        session = self._aiohttp_session
        controller = self.controller
        if not self._initialized or controller is None or session is None or session.closed:
            result = connectivity_probe_result("connection", None)
            logger.info(
                "Support connectivity audit product=network outcome=%s duration=%s",
                result.outcome,
                result.duration_bucket,
            )
            return result

        is_unifi_os = self._unifi_os_override
        if is_unifi_os is None:
            is_unifi_os = bool(getattr(controller.connectivity, "is_unifi_os", False))
        path = "/proxy/network/api/self/sites" if is_unifi_os else "/api/self/sites"
        started = _time.perf_counter()
        try:
            async with session.request(
                "GET",
                f"{self.url_base}{path}",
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
        result = connectivity_probe_result(outcome, (_time.perf_counter() - started) * 1000)
        logger.info(
            "Support connectivity audit product=network outcome=%s duration=%s",
            result.outcome,
            result.duration_bucket,
        )
        return result

    def _route_available(self) -> bool:
        return self.integration_inventory_only or bool(
            self._initialized and self.controller and self._aiohttp_session and not self._aiohttp_session.closed
        )

    async def _discard_connection(self) -> None:
        self._connected_event.clear()
        if self._aiohttp_session and not self._aiohttp_session.closed:
            await self._aiohttp_session.close()
        self._aiohttp_session = None
        self.controller = None
        self._initialized = False
        self._application_version = None
        self._unifi_os_version = None

    async def initialize(self) -> bool:
        """Initialize an independent session or API-key route.

        Preserve session behavior when it works. Only negotiate a key route at
        initialization, never as a retry of an operation that may have mutated.

        This is the explicit start, so it ignores the reconnect interval. It
        runs as the manager's one connection attempt, so a server can call it
        in the background while tool calls wait on it within a bound.
        """
        if self._route_available():
            self._connected_event.set()
            return True
        if self._attempt.in_progress:
            # Let an automatic reconnect finish rather than run a second attempt.
            if await self._attempt.join():
                return True
        self._attempt.start(self._connect_attempt, name="network-connect")
        return await self._attempt.join()

    def _resolved_controller_type(self) -> str:
        """This console's controller type: its own when set, else ``UNIFI_CONTROLLER_TYPE`` as read now."""
        return self._controller_type or _controller_type.resolve_controller_type()

    def _console_label(self) -> str:
        """How logs name this console: its handle when it has one, never its address."""
        return f"console {self.console_name!r}" if self.console_name else "the UniFi Network controller"

    async def _confirm_console_identity(self) -> bool:
        """Whether the console at this address is still the one recorded for it. Sends no credentials.

        Without a recorded identity there is nothing to check. A mismatch or an
        unreadable identity is recorded as the connection error and refuses the
        login, so credentials are never sent to a console that cannot be confirmed.
        """
        failure = await confirm_console_identity(
            self.host,
            self.port,
            self.console_identity,
            verify_ssl=self.verify_ssl,
            ssl_fingerprint=self.ssl_fingerprint,
            # A console that could not be reached is asked again on the login's own retry schedule.
            attempts=self._max_retries,
            retry_delay=self._retry_delay,
            product="network",
            console_name=self.console_name,
            # Resolved here, so the check stays replaceable at this module's boundary.
            verify=verify_console_identity,
        )
        if failure is None:
            return True
        self._last_connection_error = failure
        return False

    async def _connect_attempt(self) -> bool:
        connected = await self._read_secrets() and await self._initialize_routes()
        self._last_failed_connect_at = None if connected else _time.monotonic()
        return connected

    @property
    def _login_configured(self) -> bool:
        """Whether a username and password are set, read or not."""
        return bool(self.username and (self.password or "password" in self._late))

    @property
    def login_waits_for_a_call(self) -> bool:
        """Whether logging in could ask a person for the login, which only a tool call should do."""
        return self._late.waits_for_a_call("password")

    async def _read_secrets(self) -> bool:
        """Read a login that is kept elsewhere. A failure is recorded as the connection error."""
        if self._reconnect_block_active():
            return True  # No login is sent now. What is read then would be old when one is.
        try:
            await self._late.settle("password")
        except SecretNotReadError as error:
            message = str(error)
            self._support_attempt = connection_attempt_failed(error)
            self._last_connection_error = message
            self._last_connection_failure = (
                message,
                connection_failure("Connecting to the Network controller failed.", error),
            )
            logger.error("Not connecting to the Unifi controller: %s", message)
            return False
        self.password = self._late.get("password", self.password)
        return True

    async def _initialize_routes(self) -> bool:
        if not self._key_inventory_enabled or not self.unifi_auth.has_api_key:
            connected = await self._initialize_session()
            if connected:
                self._connected_event.set()
            return connected
        async with self._initialize_lock:
            if self.integration_inventory_only or (
                self._initialized and self._aiohttp_session and not self._aiohttp_session.closed
            ):
                self._connected_event.set()
                return True
            session_attempted = bool(self.username and self.password)
            # The key serves while the console takes no more logins, so there is no need to wait here.
            if session_attempted and await self._initialize_session(patience=0.0):
                self._key_mode = False
                self._connected_event.set()
                return True
            if await self._connect_with_key(session_attempted):
                return True
            if not self._sign_in_limited:
                return False
        # The key does not serve either, so only the login is left. Not under the lock, as without a key.
        connected = await self._initialize_session()
        if connected:
            self._key_mode = False
            self._connected_event.set()
        return connected

    async def _connect_with_key(self, session_attempted: bool) -> bool:
        """Connect with the API key after the login did not work. Caller holds the initialization lock."""
        if _time.monotonic() < self._key_retry_until:
            return False
        session_state = (
            (dict(self._support_attempt), self._last_connection_error, self._last_connection_failure)
            if session_attempted and self._last_connection_error is not None
            else None
        )
        async with self._connect_lock:
            succeeded = await self._initialize_key()
            self._key_retry_until = 0.0 if succeeded else _time.monotonic() + _RECONNECT_BLOCK_BASE_SECONDS
            if succeeded:
                self._connected_event.set()
                self._key_not_needed.clear()
                self._why_key_only = session_state[1] if session_state is not None else None
                if session_attempted and self._reconnect_block_error is None:
                    self._start_regaining_session()
            elif session_state is not None:
                self._restore_session_failure(session_state)
            return succeeded

    def _restore_session_failure(
        self,
        session_state: tuple[dict, Optional[str], Optional[tuple[str, ControllerConnectionFailed]]],
    ) -> None:
        """After both login and API key failed, report both causes.

        The login failure keeps the category and typed failure (it ran first and
        drives the remediation); the key probe's fixed-text cause is appended so
        its exception class is not lost.
        """
        key_message = self._last_connection_error
        support_attempt, session_message, session_failure = session_state
        self._support_attempt = support_attempt
        if not key_message or not session_message:
            self._last_connection_error = session_message
            self._last_connection_failure = session_failure
            return
        hint = self.auth_failure_hint
        if hint and hint in session_message:
            key_message = key_message.removesuffix(f" {hint}")
        message = f"{session_message} API-key fallback also failed: {key_message}"
        self._last_connection_error = message
        self._last_connection_failure = (message, session_failure[1]) if session_failure is not None else None

    @property
    def has_api_key(self) -> bool:
        return self.unifi_auth.has_api_key

    @property
    def authentication_status(self) -> AuthenticationStatus:
        available = self.integration_inventory_only or bool(
            self._initialized and self.controller and self._aiohttp_session and not self._aiohttp_session.closed
        )
        return AuthenticationStatus(
            session_configured=self._login_configured,
            api_key_configured=self.unifi_auth.has_api_key,
            session_available=available and not self._key_mode,
            api_key_available=available if self._key_mode else None,
        )

    @property
    def integration_inventory_only(self) -> bool:
        return self._initialized and self._key_mode and self.controller is None

    def _key_read_allowed(self, path: str) -> bool:
        """Whether a Network API key may GET this controller path."""
        for prefix in ("", "/proxy/network"):
            if path == f"{prefix}/api/self/sites":
                return True
            site_path = f"{prefix}/api/s/{self.site}/"
            if path.startswith(site_path):
                suffix = path[len(site_path) :]
                return suffix in _KEY_READ_SITE_PATHS or bool(_KEY_READ_SETTING_SECTION_RE.fullmatch(suffix))
            # Every v2 site read the managers make was verified with the key
            # alone, so the whole site-scoped v2 GET surface is admitted.
            v2_site_path = f"{prefix}/v2/api/site/{self.site}/"
            if path.startswith(v2_site_path) and len(path) > len(v2_site_path):
                return True
        return False

    def _how_to_get_a_session(self) -> str:
        """What stands between this API key route and a login: a wait, a refused login, or no login configured."""
        if not self._login_configured:
            return session_credentials_remediation(self.tls_env_prefix)
        if self.session_expected:
            limit = sign_ins.limit_text(self.host, self.port)
            return f"{limit or 'The login could not be sent yet.'} This server then logs in by itself; try again."
        reason = f"The configured login did not work: {self._why_key_only or 'no reason is known'}"
        if self._reconnect_block_active():
            wait = self._reconnect_block_until - _time.monotonic()
            reason += f" A call that needs the login tries it again in {wait:.0f}s at the earliest."
        return reason

    async def _key_read_transport(self, request, handler):
        """Bound even direct SDK calls to verified GET reads and this host."""
        target = URL(self.url_base)
        if (request.url.scheme, request.url.host, request.url.port) != (target.scheme, target.host, target.port):
            raise UniFiAuthError("API-key inventory requests cannot leave the configured controller.")
        if request.method != "GET" or not self._key_read_allowed(request.url.path):
            raise UniFiAuthError(
                "This operation requires Network session authentication; "
                f"API-key legacy access supports verified GET reads only. {self._how_to_get_a_session()}"
            )
        return await handler(request)

    async def _initialize_key(self) -> bool:
        await self._discard_connection()
        if not await self._confirm_console_identity():
            return False
        mode = self._resolved_controller_type()
        prefixes = ["/proxy/network"] if mode == "proxy" else [""] if mode == "direct" else ["/proxy/network", ""]
        session = await self._new_api_key_session(self._key_read_transport)
        try:
            for prefix in prefixes:
                async with session.get(
                    f"{self.url_base}{prefix}/api/self/sites", ssl=self.ssl, allow_redirects=False
                ) as response:
                    if response.status == 429:
                        raise AuthenticationRateLimitError("API-key capability probe rate limited; retry later.")
                    if response.status != 200:
                        continue
                    try:
                        body = await response.json()
                    except (aiohttp.ContentTypeError, ValueError):
                        # Login HTML is not authenticated inventory. The public
                        # API may still be available on the same controller.
                        continue
                    if (
                        not isinstance(body, dict)
                        or not isinstance(body.get("meta"), dict)
                        or body["meta"].get("rc") != "ok"
                        or not isinstance(body.get("data"), list)
                    ):
                        continue
                config = Configuration(
                    session=session,
                    host=url_host(self.host),  # aiounifi writes it into a URL as is
                    username="",
                    password="",
                    port=self.port,
                    site=self.site,
                    ssl_context=self.ssl,
                )
                self.controller = Controller(config=config)
                self.controller.connectivity.is_unifi_os = bool(prefix)
                self.controller.connectivity.can_retry_login = False
                self._unifi_os_override = bool(prefix)
                self._integration_prefix = prefix
                self._aiohttp_session = session
                self._key_mode = True
                self._initialized = True
                self._auth_generation += 1
                self._last_connection_error = None
                self._last_connection_failure = None
                self._support_attempt = connection_attempt_succeeded()
                self._connected_event.set()
                return True
        except AuthenticationRateLimitError as error:
            self._record_key_failure(
                error,
                "API-key capability probe rate limited; retry later.",
                category=ErrorCategory.RATE_LIMITED,
                status=429,
            )
            return False
        except Exception as error:
            logger.warning("API-key legacy capability probe failed: %s", type(error).__name__)
            if is_certificate_error(error):
                # The Integration API is on the same TLS endpoint; it would fail the same check.
                self._record_key_certificate_failure(error)
            else:
                self._record_key_failure(
                    error,
                    f"API-key capability probe failed ({type(error).__name__}); "
                    "verify controller connectivity and API key.",
                )
            return False
        finally:
            if self._aiohttp_session is not session:
                await session.close()
        # A controller can support public Integration API keys without supporting
        # them on legacy paths. Keep that route independent from the login circuit.
        for prefix in prefixes:
            try:
                self._integration_prefix = prefix
                body = await self.request_integration("/v1/sites", params={"limit": 1, "offset": 0})
                if not isinstance(body.get("data"), list) or type(body.get("totalCount")) is not int:
                    continue
                if body["totalCount"] < len(body["data"]):
                    continue
                self._key_mode = True
                self._initialized = True
                self._last_connection_error = None
                self._last_connection_failure = None
                self._support_attempt = connection_attempt_succeeded()
                self._connected_event.set()
                return True
            except AuthenticationRateLimitError as error:
                self._record_key_failure(
                    error,
                    "API-key capability probe rate limited; retry later.",
                    category=ErrorCategory.RATE_LIMITED,
                    status=429,
                )
                return False
            except CertificateVerificationError as error:
                self._record_key_certificate_failure(error)
                return False
            except UniFiAuthError:
                continue
        self._integration_prefix = None
        auth_error = UniFiAuthError("No usable Network authentication path. Verify the API key or session credentials.")
        self._record_key_failure(
            auth_error,
            self._with_auth_failure_hint(str(auth_error)),
            category=ErrorCategory.AUTHENTICATION,
        )
        return False

    async def _new_api_key_session(self, *middlewares) -> aiohttp.ClientSession:
        """An API-key controller session with the certificate middleware outermost.

        aiounifi keeps the legacy key session as its own and wraps a transport
        failure as ``RequestError("Error requesting data from <url>: <error>")``;
        the middleware replaces a failed certificate check before that happens.
        """
        return await self.unifi_auth.get_api_key_session(
            self.url_base,
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=10),
            middlewares=(certificate_safe_middleware(env_prefix=self.tls_env_prefix), *middlewares),
        )

    def _record_key_failure(
        self,
        error: BaseException,
        message: str,
        *,
        category: ErrorCategory | None = None,
        status: int | None = None,
    ) -> None:
        """Record an API-key capability probe failure across error text, support status, and typed failure."""
        if category is None:
            category, status = self._connection_error_classification(error)
        self._support_attempt = connection_attempt_failed(error, category=category, http_status=status)
        self._last_connection_error = message
        self._last_connection_failure = (
            message,
            connection_failure("Connecting to the Network controller failed.", error, status=status, category=category),
        )

    def _record_key_certificate_failure(self, error: BaseException) -> None:
        hint = certificate_error_hint(env_prefix=self.tls_env_prefix)
        self._record_key_failure(error, f"{type(error).__name__}: {hint}", category=ErrorCategory.CONNECTION)
        logger.warning("%s", hint)

    async def request_integration(self, path: str, params: dict | None = None) -> dict:
        """Bounded public inventory GET; never reuse cookies or forward redirects."""
        if not self.unifi_auth.has_api_key:
            variables = api_key_variables(self.tls_env_prefix)
            where = f"Set {variables}." if variables else "Add one to this controller's configuration."
            raise UniFiAuthError(f"Network Integration API requires an API key. {where}")
        if not path.startswith("/v1/") or "?" in path or not is_safe_request_path(path):
            raise ValueError("Invalid Network Integration API path")
        prefix = self._integration_prefix if self._integration_prefix is not None else "/proxy/network"
        try:
            async with await self._new_api_key_session() as session:
                async with session.get(
                    f"{self.url_base}{prefix}/integration{path}",
                    params=params,
                    ssl=self.ssl,
                    allow_redirects=False,
                ) as response:
                    if response.status == 429:
                        raise AuthenticationRateLimitError("Network Integration API rate limited; retry later.")
                    if response.status != 200:
                        raise UniFiAuthError(
                            f"Network Integration API read failed (HTTP {response.status}); "
                            "verify API-key permissions and controller support."
                        )
                    body = await response.json()
                    if not isinstance(body, dict):
                        raise UniFiAuthError("Network Integration API returned an invalid response.")
                    return body
        except (UniFiAuthError, AuthenticationRateLimitError, CertificateVerificationError):
            raise
        except Exception as error:
            raise UniFiAuthError(
                f"Network Integration API read failed ({type(error).__name__}); verify controller connectivity."
            ) from None

    async def integration_pages(self, path: str) -> list[dict]:
        """Retrieve complete bounded pages, rejecting duplicate/truncated results."""
        rows: list[dict] = []
        seen: set[str] = set()
        expected_total: int | None = None
        for _ in range(100):
            body = await self.request_integration(path, {"limit": 200, "offset": len(rows)})
            page, total = body.get("data"), body.get("totalCount")
            if not isinstance(page, list) or type(total) is not int or total < 0:
                raise UniFiAuthError("Network Integration API returned invalid inventory pagination.")
            if expected_total is not None and total != expected_total:
                raise UniFiAuthError("Network inventory changed during pagination; retry the read.")
            expected_total = total
            for row in page:
                if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in seen:
                    raise UniFiAuthError("Network Integration API returned invalid or duplicate inventory IDs.")
                seen.add(row["id"])
                rows.append(row)
            if len(rows) == total:
                return rows
            if not page or len(rows) > total:
                break
        raise UniFiAuthError("Network Integration API inventory is incomplete; narrow the controller/site scope.")

    async def public_inventory(self, domain: str) -> list[dict]:
        """Public-only inventory fallback with explicit source and ID provenance."""
        from unifi_core.network.models.integration import PublicInventory, PublicInventoryItem, PublicSite

        suffixes = {"devices": "devices", "clients": "clients", "networks": "networks", "wlans": "wifi/broadcasts"}
        if domain not in suffixes:
            raise ValueError("Unsupported public inventory resource")
        try:
            sites = [PublicSite.model_validate(row) for row in await self.integration_pages("/v1/sites")]
            matches = [site for site in sites if self.site in {site.internalReference, str(site.id)}]
            if len(matches) != 1:
                raise UniFiAuthError(
                    "Cannot resolve Network site: use its internal site key or Integration UUID, not a display name."
                )
            rows = await self.integration_pages(f"/v1/sites/{matches[0].id}/{suffixes[domain]}")
            return PublicInventory(PublicInventoryItem.model_validate(row).inventory_record(domain) for row in rows)
        except (UniFiAuthError, CertificateVerificationError):
            raise
        except Exception as error:
            raise UniFiAuthError(f"Invalid Network public inventory ({type(error).__name__}).") from None

    def _reauthentication_deferred(self) -> bool:
        """Whether a listener-triggered login must wait for its safety floor."""
        if self._last_reauthentication_attempt_at is None:
            return False
        return (
            self._reauthentication_clock() - self._last_reauthentication_attempt_at
            < _REAUTHENTICATION_MIN_INTERVAL_SECONDS
        )

    def _claim_reauthentication_attempt(self) -> bool:
        """Reserve one controller login in the current reauthentication window."""
        now = self._reauthentication_clock()
        if (
            self._last_reauthentication_attempt_at is not None
            and now - self._last_reauthentication_attempt_at < _REAUTHENTICATION_MIN_INTERVAL_SECONDS
        ):
            return False
        self._last_reauthentication_attempt_at = now
        return True

    async def _initialize_session(
        self, *, rate_limit_login: bool = False, tries: int | None = None, patience: float | None = None
    ) -> bool:
        """Log in to the controller, once the console takes another sign-in."""
        self._sign_in_limited = False
        patience = sign_ins.WHILE_CONNECTING if patience is None else patience
        try:
            return await sign_ins.when_free(
                self.host,
                self.port,
                lambda: self._initialize_session_now(
                    rate_limit_login=rate_limit_login, tries=self._max_retries if tries is None else tries
                ),
                patience=patience,
            )
        except sign_ins.SignInLimitReached as limit:
            self._record_sign_in_limit(limit)
            return False

    async def _initialize_session_now(self, *, rate_limit_login: bool, tries: int) -> bool:
        """Initialize the controller connection (correct for attached aiounifi version)."""
        if not (self.username and self.password) and not self.unifi_auth.has_api_key:
            self._fail_without_credentials()
            return False
        blocked = self._reconnect_block_active()
        if blocked:
            logger.error("Automatic reconnect remains blocked after authentication failure; waiting for cooldown.")
            return False
        if rate_limit_login and self._reauthentication_deferred():
            return False
        if self._initialized and self.controller and self._aiohttp_session and not self._aiohttp_session.closed:
            return True

        async with self._connect_lock:
            if self._reconnect_block_active():
                return False
            if rate_limit_login and self._reauthentication_deferred():
                return False
            if self._initialized and self.controller and self._aiohttp_session and not self._aiohttp_session.closed:
                return True

            logger.info("Attempting to connect to %s...", self._console_label())
            for attempt in range(tries):
                # Every attempt confirms the console first: the address can reach
                # another console between attempts.
                if not await self._confirm_console_identity():
                    return False
                self._support_attempt = connection_attempt_started()
                try:
                    if self.controller:
                        self.controller = None
                    if self._aiohttp_session and not self._aiohttp_session.closed:
                        await self._aiohttp_session.close()
                        self._aiohttp_session = None

                    self._aiohttp_session = self._new_session()

                    # Controller type detection/override configuration
                    # Two-phase detection:
                    # 1. Pre-login: Determines auth endpoint (/api/auth/login vs /api/login)
                    # 2. Post-login: Verifies API path prefix (/proxy/network/api vs /api)
                    # See: https://github.com/sirkirby/unifi-network-mcp/issues/33
                    UNIFI_CONTROLLER_TYPE = self._resolved_controller_type()

                    if UNIFI_CONTROLLER_TYPE == "proxy":
                        self._unifi_os_override = True
                        logger.info("Controller type forced to UniFi OS (proxy) via config")
                    elif UNIFI_CONTROLLER_TYPE == "direct":
                        self._unifi_os_override = False
                        logger.info("Controller type forced to standard (direct) via config")
                    elif UNIFI_CONTROLLER_TYPE == "auto":
                        # Phase 1: Pre-login detection (unauthenticated)
                        # Determines which auth endpoint to use
                        if self._unifi_os_override is None:
                            detected = await detect_with_retry(
                                self._aiohttp_session,
                                self.url_base,
                                max_retries=3,
                                timeout=5,
                                pre_login=True,  # Use unauthenticated detection
                                ssl=self.ssl,
                            )
                            if detected is not None:
                                self._unifi_os_override = detected
                                mode = "UniFi OS (proxy)" if detected else "standard (direct)"
                                logger.info("Pre-login auto-detected controller type: %s", mode)
                            else:
                                # Pre-login detection inconclusive - aiounifi will try its own detection
                                # Show helpful message for troubleshooting
                                logger.warning(
                                    "Pre-login detection inconclusive, deferring to aiounifi. "
                                    "If login fails, try setting UNIFI_CONTROLLER_TYPE=proxy for UniFi OS devices."
                                )
                        else:
                            logger.debug("Using cached detection result: %s", self._unifi_os_override)

                    config = Configuration(
                        session=self._aiohttp_session,
                        host=url_host(self.host),  # aiounifi writes it into a URL as is
                        username=self.username,
                        password=self.password,
                        port=self.port,
                        site=self.site,
                        ssl_context=self.ssl,
                    )

                    self.controller = Controller(config=config)

                    # Apply pre-login detection result BEFORE login to ensure correct auth endpoint
                    # aiounifi uses /api/auth/login for UniFi OS, /api/login for standalone
                    if self._unifi_os_override is not None:
                        self.controller.connectivity.is_unifi_os = self._unifi_os_override
                        logger.debug("Pre-login is_unifi_os set to: %s", self._unifi_os_override)

                    if rate_limit_login and not self._claim_reauthentication_attempt():
                        await self._discard_connection()
                        return False
                    await self._sign_in()
                    # Core owns session-expiry retries so concurrent requests share
                    # the generation-locked _reauthenticate() path below.
                    self.controller.connectivity.can_retry_login = False

                    # Phase 2: Post-login verification (authenticated)
                    # Verify API path prefix works correctly after successful login
                    if UNIFI_CONTROLLER_TYPE == "auto" and self._unifi_os_override is not None:
                        post_login_detected = await detect_with_retry(
                            self._aiohttp_session,
                            self.url_base,
                            max_retries=2,
                            timeout=5,
                            pre_login=False,  # Use authenticated detection
                            ssl=self.ssl,
                        )
                        if post_login_detected is not None and post_login_detected != self._unifi_os_override:
                            # Post-login detection differs - update override
                            logger.warning(
                                "Post-login detection differs from pre-login: pre=%s, post=%s. "
                                "Using post-login result.",
                                self._unifi_os_override,
                                post_login_detected,
                            )
                            self._unifi_os_override = post_login_detected
                        elif post_login_detected is not None:
                            logger.debug("Post-login detection confirmed pre-login result")

                    self._initialized = True
                    self._auth_generation += 1
                    self._last_connection_error = None
                    self._support_attempt = connection_attempt_succeeded()
                    self._clear_reconnect_block()
                    self._key_not_needed.set()
                    logger.info("Connected to %s for site '%s'", self._console_label(), self.site)
                    self._invalidate_cache()
                    await self._read_controller_versions()
                    self._connected_event.set()
                    return True

                except (RequestBudgetSpent, sign_ins.SignInLimitReached):
                    # A bounded read could not pay for the next request, or the console takes
                    # no more logins for now: not a controller fault.
                    await self._discard_connection()
                    raise
                except (
                    LoginRequired,
                    RequestError,
                    ResponseError,
                    asyncio.TimeoutError,
                    aiohttp.ClientError,
                ) as e:
                    if self._is_terminal_auth_error(e):
                        self._block_automatic_reconnect(e)
                        await self._discard_connection()
                        return False
                    self._record_connection_error(e)
                    logger.warning("Connection attempt %s failed: %s", attempt + 1, failure_label(e))
                    await self._discard_connection()
                    if attempt < tries - 1:
                        await asyncio.sleep(self._retry_delay)
                    else:
                        logger.error(
                            "Failed to initialize Unifi controller after %s attempts: %s",
                            tries,
                            failure_label(e),
                        )
                        self._initialized = False
                        return False
                except Exception as e:
                    if self._is_terminal_auth_error(e):
                        self._block_automatic_reconnect(e)
                    else:
                        self._record_connection_error(e)
                        logger.error(
                            "Unexpected error during controller initialization: %s",
                            failure_label(e),
                        )
                    await self._discard_connection()
                    return False
            return False

    async def ensure_connected(self) -> bool:
        """Ensure the controller is connected, attempting to reconnect if necessary."""

        if self.integration_inventory_only:
            await self._log_in_for_this_call()
        if self.integration_inventory_only:
            raise UniFiAuthError(
                "This operation requires Network session authentication on this controller. "
                f"API-key-only access is limited to public inventory. {self._how_to_get_a_session()}"
            )

        if not self._initialized or not self.controller or not self._aiohttp_session or self._aiohttp_session.closed:
            connected = await self._reconnect()
            if self.integration_inventory_only:
                return await self.ensure_connected()
            return connected

        try:
            internal_session = self.controller.connectivity.config.session
            if internal_session.closed:
                logger.warning(
                    "Controller session found closed (via connectivity.config.session), attempting to reconnect..."
                )
                return await self._reconnect()
        except AttributeError:
            logger.debug("connectivity.config.session attribute not found – skipping additional session check.")

        return True

    async def _reconnect(self) -> bool:
        """Join or start the one connection attempt and wait for it within its bound.

        A new attempt starts only once the reconnect interval after a failed
        attempt has passed; the auth circuit is enforced inside the attempt.
        """
        if not self._attempt.in_progress:
            if self._reconnect_interval_remaining() > 0:
                return False
            logger.warning("Controller not initialized or session lost/closed, attempting to reconnect...")
            self._attempt.start(self._connect_attempt, name="network-reconnect")
        await self._attempt.wait()
        return self._route_available()

    async def wait_until_connected(self) -> None:
        """Wait until a controller authentication route initializes successfully."""
        await self._connected_event.wait()

    async def ensure_session_connected(self) -> bool:
        """Ensure a session-authenticated controller is available.

        Event websockets are session-only. Retry the configured username and
        password route after a failed boot connection, but leave an active
        API-key inventory fallback intact when the login still does not work.
        """
        await self._log_in_for_this_call()
        auth_status = self.authentication_status
        if not auth_status.session_configured or auth_status.api_key_available:
            return False
        if auth_status.session_available:
            return await self.ensure_connected()
        if self._last_reauthentication_attempt_at is not None and self._reauthentication_deferred():
            return False

        async with self._initialize_lock:
            auth_status = self.authentication_status
            if auth_status.api_key_available:
                return False
            if auth_status.session_available:
                return True
            rate_limit_login = self._last_reauthentication_attempt_at is not None
            if rate_limit_login and self._reauthentication_deferred():
                return False
            if not await self._read_secrets():
                return False
            # Calls wait for this one directly, without the bound of a connection attempt.
            return await self._initialize_session(rate_limit_login=rate_limit_login, patience=sign_ins.DURING_A_CALL)

    async def reauthenticate(self) -> bool:
        """Refresh the controller login for the current session generation.

        For callers outside ``request()`` that learn the session is stale on
        their own, such as the event websocket after a rejected handshake.
        Honours the reconnect circuit like every other login path.
        """
        return await self._reauthenticate(self._auth_generation, rate_limit_login=True)

    async def _reauthenticate(self, expected_generation: int, *, rate_limit_login: bool = False) -> bool:
        """Refresh an expired controller login once, deduplicating concurrent attempts."""
        if self._key_mode:
            variables = api_key_variables(self.tls_env_prefix)
            where = variables or "the API key in this controller's configuration"
            self._last_connection_error = f"API-key request rejected; verify {where} and controller permissions."
            return False
        if self._reconnect_block_active():
            return False

        async with self._connect_lock:
            if self._reconnect_block_active():
                return False
            if (
                self._auth_generation != expected_generation
                and self._initialized
                and self.controller
                and self._aiohttp_session
                and not self._aiohttp_session.closed
            ):
                return True
            if not self.controller or not self._aiohttp_session or self._aiohttp_session.closed:
                return False
            if rate_limit_login and not self._claim_reauthentication_attempt():
                return False

            async def confirmed_sign_in() -> bool:
                if not await self._confirm_console_identity():
                    return False
                await self._sign_in()
                return True

            try:
                confirmed = await sign_ins.when_free(
                    self.host, self.port, confirmed_sign_in, patience=sign_ins.DURING_A_CALL
                )
                if not confirmed:
                    await self._discard_connection()
                    return False
            except sign_ins.SignInLimitReached as limit:
                self._record_sign_in_limit(limit)
                await self._discard_connection()
                return False
            except Exception as error:
                if self._is_terminal_auth_error(error):
                    self._block_automatic_reconnect(error)
                else:
                    self._record_connection_error(error)
                    logger.error("Controller re-authentication failed: %s", type(error).__name__)
                await self._discard_connection()
                return False

            self.controller.connectivity.can_retry_login = False
            self._initialized = True
            self._auth_generation += 1
            self._last_connection_error = None
            self._support_attempt = connection_attempt_succeeded()
            self._clear_reconnect_block()
            self._connected_event.set()
            logger.info("Controller session re-authenticated successfully")
            return True

    @property
    def session_expected(self) -> bool:
        """Whether the API key serves only until the console takes the login again."""
        return self._regaining is not None and not self._regaining.done()

    async def wait_until_regained(self) -> None:
        """Wait while the API key serves in place of the login; returns at once when it does not."""
        await self._key_not_needed.wait()

    def _key_serves(self, api_request: ApiRequest | ApiRequestV2) -> bool:
        """Whether the API key is enough for this request."""
        if api_request.method.lower() != "get":
            return False
        return self._key_read_allowed(URL(self.url_base + api_request.full_path(self.site, False)).path)

    async def _log_in_for_this_call(self) -> None:
        """Try a login the console refused once more, for a call the API key cannot serve.

        A refused login is never sent in the background: it may be wrong, and repeating it can lock the account.
        A call sends it once the pause after the refusal is over, as it does when no key is configured.
        """
        if not self._key_mode:
            return
        if not self._attempt.in_progress:
            if self._reconnect_block_error is None or self._reconnect_block_active():
                return
            self._attempt.start(self._trade_key_for_session, name="network-login-for-call")
        await self._attempt.wait()

    def _start_regaining_session(self) -> None:
        if not self.session_expected:
            self._regaining = create_uncharged_task(self._regain_session(), name="network-regain-session")

    async def _regain_session(self) -> None:
        """Log in again while the API key serves, until that works or the console refuses the login.

        A key can do much less than a login: it reads, and only some of what there is. Calls made during a try wait
        for it as they do for any connection attempt.
        """
        pause = _RECONNECT_MIN_INTERVAL_SECONDS
        while True:
            # When the console was full only by its own count, there is a turn again by now.
            await asyncio.sleep(sign_ins.seconds_until_free(self.host, self.port) or pause)
            if not (self._key_mode and self._initialized):
                return
            if self._attempt.in_progress:
                continue
            self._attempt.start(self._trade_key_for_session, name="network-regain")
            if await self._attempt.join() and not self._key_mode:
                logger.info("Logged in to %s again; the API key alone is no longer used", self._console_label())
                return
            if self._reconnect_block_error is not None:
                return
            pause = min(pause * 2, _RECONNECT_BLOCK_MAX_SECONDS)

    async def _trade_key_for_session(self) -> bool:
        """Replace the API key route by a login, or keep it when that does not work."""
        async with self._initialize_lock:
            if not (self._key_mode and self._initialized):
                return self._route_available()
            controller, session, prefix = self.controller, self._aiohttp_session, self._integration_prefix
            override, attempt = self._unifi_os_override, dict(self._support_attempt)
            versions = self._application_version, self._unifi_os_version
            self.controller = self._aiohttp_session = None
            self._key_mode = self._initialized = False
            regained = False
            try:
                async with asyncio.timeout(_REGAIN_TIMEOUT_SECONDS):
                    regained = await self._read_secrets() and await self._initialize_session(tries=1, patience=0.0)
            except TimeoutError as error:
                self._record_connection_error(error)
            finally:
                if not regained:
                    await self._discard_connection()
                    self.controller, self._aiohttp_session, self._integration_prefix = controller, session, prefix
                    self._unifi_os_override, self._support_attempt = override, attempt
                    self._application_version, self._unifi_os_version = versions
                    # Kept for the calls a key cannot make; the connection itself is fine.
                    self._why_key_only = self._last_connection_error
                    self._last_connection_error = self._last_connection_failure = None
                    self._key_mode = self._initialized = True
                    self._connected_event.set()
                    if self._reconnect_block_error and not self._reconnect_block_active():
                        # Refused before and not answered now: the next call waits as long as after the refusal.
                        self._reconnect_block_until = _time.monotonic() + self._reconnect_block_pause()
            if regained and session is not None:
                finishing = create_uncharged_task(self._close_after_reads(session), name="network-key-reads")
                self._finishing_reads.add(finishing)
                finishing.add_done_callback(self._finishing_reads.discard)
            return True

    @staticmethod
    async def _close_after_reads(session: aiohttp.ClientSession) -> None:
        """Close the API key's session once the reads that began with it had time to finish."""
        try:
            await asyncio.sleep(_KEY_READS_FINISH_SECONDS)
        finally:
            await session.close()

    async def cleanup(self):
        """Clean up resources without racing initialization or reauthentication."""
        regaining, self._regaining = self._regaining, None
        background = [*self._finishing_reads, *([regaining] if regaining is not None else [])]
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        await self._attempt.cancel()
        self._last_failed_connect_at = None
        async with self._initialize_lock, self._connect_lock:
            had_open_session = bool(self._aiohttp_session and not self._aiohttp_session.closed)
            await self._discard_connection()
            if had_open_session:
                logger.info("aiohttp session closed.")
            self._invalidate_cache()
            self._last_connection_error = None
            self._clear_reconnect_block()
            self._auth_generation = 0
            self._last_reauthentication_attempt_at = None
            self._key_mode = False
            self._key_retry_until = 0.0
            self._integration_prefix = None
            logger.info("Unifi connection manager resources cleared.")

    async def close(self) -> None:
        """Close the connection using the common manager lifecycle contract."""
        await self.cleanup()

    async def refresh_handler(self, name: str) -> bool:
        """Refresh a collection while exposing only safe failure context to callers.

        Returns ``False`` when the reply was not a list, such as a login page, and
        the collection keeps what it held before.
        """
        try:
            return await self._refresh_handler_with_reauthentication(name)
        except CertificateVerificationError:
            raise
        except Exception as error:
            logger.error("Controller collection refresh failed: %s", type(error).__name__)
            raise RequestError(f"Controller collection refresh failed ({type(error).__name__}).") from None

    async def _replace_collection(self, name: str) -> bool:
        """Refresh one collection at a time, so overlapping replies cannot undo each other's pruning.

        Without this, an older reply can shield a record from a newer reply that
        omits it, or bring it back after that reply removed it. Each collection
        has its own lock, so a slow refresh does not hold up the others.
        """
        async with self._collection_refresh_locks.setdefault(name, asyncio.Lock()):
            return await _replace_handler_items(getattr(self.controller, name))

    async def _refresh_handler_with_reauthentication(self, name: str) -> bool:
        """Refresh an aiounifi handler collection, recovering an expired session.

        ``request()`` is not the only way this project reaches the controller:
        the device, client and DPI collections are refreshed through their
        aiounifi handler's own ``update()``, which builds and issues its request
        internally. ``LoginRequired`` therefore propagates past ``request()``'s
        recovery entirely, and an expired session surfaced to the caller as a
        bare 401 with no login ever attempted.

        The handler is resolved by *name* rather than passed in, so the retry
        reads it off ``self.controller`` again — the same reason ``request()``
        re-derives its request method after re-authenticating.

        A refresh replaces the collection rather than merging into it; see
        ``_replace_handler_items``.
        """
        if not await self.ensure_connected() or not self.controller:
            raise self._not_connected_error()

        auth_generation = self._auth_generation
        try:
            return await self._replace_collection(name)
        except LoginRequired:
            logger.warning("Login required detected during %s refresh, attempting explicit re-authentication...", name)
            if not await self._reauthenticate(auth_generation):
                raise
            if not self.controller:
                raise ConnectionError("Re-authentication failed, controller not available.")
            logger.info("Re-authentication successful, retrying %s refresh...", name)
            try:
                return await self._replace_collection(name)
            except LoginRequired as retry_error:
                # Same terminal treatment ``request()`` applies: a second
                # LoginRequired means the refreshed session was rejected, so
                # stop here rather than let every later tool call start another
                # controller login.
                self._scrub_error(retry_error)
                logger.error(
                    "%s refresh failed even after re-authentication: %s",
                    name,
                    type(retry_error).__name__,
                )
                self._block_automatic_reconnect(retry_error)
                await self._discard_connection()
                raise

    def _log_request_failure(
        self,
        level: int,
        what: str,
        api_request: ApiRequest | ApiRequestV2,
        error: BaseException,
    ) -> None:
        """Log operation context and exception class without controller data."""
        if not logger.isEnabledFor(level):
            return
        logger.log(level, "%s: %s request failed: %s", what, api_request.method.upper(), type(error).__name__)

    @staticmethod
    def _rejection_level(api_request: ApiRequest | ApiRequestV2) -> int:
        """A controller's negative answer is routine on a read, worth a warning on a write."""
        return logging.INFO if api_request.method.lower() == "get" else logging.WARNING

    async def request(self, api_request: ApiRequest | ApiRequestV2) -> Any:
        """Request controller data, keeping settings failures safe for every caller."""
        # Every Network manager reaches the controller through here, so this is
        # the one place a re-targeting path can be refused for all of them.
        check_request_path(api_request.path)
        try:
            return await self._request_with_reauthentication(api_request)
        except Exception as error:
            # A write-budget timeout carries fixed text only, and its guidance
            # (read back before retrying) must reach the caller intact.
            if isinstance(error, (SettingsControllerRejection, CertificateVerificationError, WriteRequestTimeout)):
                raise
            if api_request.path.startswith(_SETTINGS_PATH_PREFIXES):
                # Domain managers and tools may log the returned error and its
                # traceback. An opaque exception cannot reliably be rewritten,
                # so expose a new safe error without its original cause/context.
                # Only the class, the status and fixed text survive.
                raise RequestError(self._settings_failure_message(error)) from None
            raise

    @staticmethod
    def _settings_failure_message(error: BaseException) -> str:
        """Fixed settings-failure text: exception class, HTTP status when known, 403 hint."""
        return controller_failure_message(error, "settings")

    async def _request_with_reauthentication(self, api_request: ApiRequest | ApiRequestV2) -> Any:
        """Make a request to the controller API, re-authenticating once on LoginRequired."""
        if self._key_mode and not self._key_serves(api_request):
            await self._log_in_for_this_call()
        if not await self.ensure_connected() or not self.controller:
            raise self._not_connected_error()
        # A bounded read charges (or refuses) each attempt before it is sent.
        charge_request()

        # Apply override if we have better detection (FR-003: use cached detection)
        original_controller = self.controller
        original_is_unifi_os = None
        if self._unifi_os_override is not None:
            original_is_unifi_os = original_controller.connectivity.is_unifi_os
            if original_is_unifi_os != self._unifi_os_override:
                logger.debug(
                    "Overriding is_unifi_os from %s to %s for this request",
                    original_is_unifi_os,
                    self._unifi_os_override,
                )
                original_controller.connectivity.is_unifi_os = self._unifi_os_override

        auth_generation = self._auth_generation
        request_method = self.controller.request
        safe_rejection: SettingsControllerRejection | None = None

        try:
            # Diagnostics: capture timing and payloads without leaking secrets
            start_ts = _time.perf_counter()
            # Inside a held write, bounded by what is left of its hold budget.
            with prepaid_attempt():
                async with write_request_bound():
                    response = await request_method(api_request)
            duration_ms = (_time.perf_counter() - start_ts) * 1000.0
            try:
                from unifi_core.diagnostics import diagnostics_enabled, log_api_request

                if diagnostics_enabled():
                    payload = getattr(api_request, "json", None) or getattr(api_request, "data", None)
                    log_api_request(
                        api_request.method,
                        api_request.path,
                        payload,
                        response,
                        duration_ms,
                        True,
                    )
            except Exception:
                pass
            return response.get("data")

        except LoginRequired as e:
            # Bound and scrubbed even though this branch does not re-raise it:
            # both exits below leave it as ``__context__`` of the error the
            # caller receives, and every ``exc_info=True`` caller renders that
            # chain in full. ``args[0]`` is the decoded response, which echoes
            # the submitted record on a rejected write.
            self._scrub_error(e, api_request)
            logger.warning("Login required detected during request, attempting explicit re-authentication...")
            if await self._reauthenticate(auth_generation):
                if not self.controller:
                    raise ConnectionError("Re-authentication failed, controller not available.")
                logger.info("Re-authentication successful, retrying original request...")
                request_method = self.controller.request
                charge_request()
                try:
                    start_ts = _time.perf_counter()
                    with prepaid_attempt():
                        async with write_request_bound():
                            retry_response = await request_method(api_request)
                    duration_ms = (_time.perf_counter() - start_ts) * 1000.0
                    try:
                        from unifi_core.diagnostics import diagnostics_enabled, log_api_request

                        if diagnostics_enabled():
                            payload = getattr(api_request, "json", None) or getattr(api_request, "data", None)
                            log_api_request(
                                api_request.method,
                                api_request.path,
                                payload,
                                retry_response,
                                duration_ms,
                                True,
                            )
                    except Exception:
                        pass
                    return retry_response.get("data")
                except Exception as retry_e:
                    retry_code = controller_error_code(retry_e)
                    self._scrub_error(retry_e, api_request)
                    self._log_request_failure(
                        logging.ERROR,
                        "API request failed even after re-authentication",
                        api_request,
                        retry_e,
                    )
                    # A second LoginRequired means the refreshed session was not
                    # accepted. Treat it as terminal so later tool calls cannot
                    # generate another controller-login storm. Other endpoint
                    # permission/rate-limit failures remain scoped to that endpoint.
                    if isinstance(retry_e, LoginRequired):
                        self._block_automatic_reconnect(retry_e)
                        await self._discard_connection()
                    if retry_code is not None and api_request.path.startswith(_SETTINGS_PATH_PREFIXES):
                        safe_rejection = SettingsControllerRejection(retry_code)
                    else:
                        raise retry_e from None
            else:
                # The original LoginRequired may quote controller-only secrets.
                # Callers that log tracebacks must see only the safe auth summary.
                raise self._not_connected_error() from None
        except (RequestError, ResponseError, aiohttp.ClientError) as e:
            # Classify before scrubbing: the scrub rewrites the message in
            # place, and a submitted value that collides with the status text
            # would otherwise change how the reply is read.
            status = response_status(e)
            self._scrub_error(e, api_request)
            if status == 404:
                # The controller answered: it does not serve this path. That is
                # a negative reply the caller interprets, not a transport fault.
                self._log_request_failure(self._rejection_level(api_request), "Controller answered 404", api_request, e)
            else:
                self._log_request_failure(logging.ERROR, "API request error", api_request, e)
            try:
                from unifi_core.diagnostics import diagnostics_enabled, log_api_request

                if diagnostics_enabled():
                    payload = getattr(api_request, "json", None) or getattr(api_request, "data", None)
                    log_api_request(
                        api_request.method,
                        api_request.path,
                        payload,
                        {"error": str(e)},
                        0.0,
                        False,
                    )
            except Exception:
                pass
            raise
        except Exception as e:
            # Classified before the scrub, for the same reason as above.
            code = controller_error_code(e)
            self._scrub_error(e, api_request)
            if code is not None:
                # A controller-reported api.err.* is a negative reply, not an
                # operator event: routine on a read (an unknown MAC on a
                # per-MAC lookup), worth a warning on a write. The body can
                # echo request values, so the log keeps only operation context
                # and the exception class.
                self._log_request_failure(
                    self._rejection_level(api_request),
                    "Controller rejected request",
                    api_request,
                    e,
                )
            else:
                self._log_request_failure(
                    logging.ERROR,
                    "Unexpected error during API request",
                    api_request,
                    e,
                )
            try:
                from unifi_core.diagnostics import diagnostics_enabled, log_api_request

                if diagnostics_enabled():
                    payload = getattr(api_request, "json", None) or getattr(api_request, "data", None)
                    log_api_request(
                        api_request.method,
                        api_request.path,
                        payload,
                        {"error": str(e)},
                        0.0,
                        False,
                    )
            except Exception:
                pass
            if code is not None and api_request.path.startswith(_SETTINGS_PATH_PREFIXES):
                safe_rejection = SettingsControllerRejection(code)
            else:
                raise
        finally:
            # Always restore original value (FR-003: maintain session state)
            if (
                original_is_unifi_os is not None
                and self.controller is original_controller
                and self.controller is not None
            ):
                original_controller.connectivity.is_unifi_os = original_is_unifi_os
        if safe_rejection is not None:
            # This runs outside the exception handler, leaving no controller
            # exception as the new error's cause or context.
            raise safe_rejection

    # --- Cache Management ---

    def _update_cache(self, key: str, data: Any, timeout: Optional[int] = None):
        """Update the cache with new data, then drop entries no reader can still use.

        Keys that embed a query (a time window, a page) are rarely read again, so an
        entry is kept only for the longest TTL its writer asked for or a reader has
        already read it with, and never less than cache_timeout.
        """
        now = _cache_clock()
        ttl = timeout if timeout is not None else self.cache_timeout
        self._cache[key] = data
        self._last_cache_update[key] = now
        self._cache_retention[key] = max(ttl, self.cache_timeout, self._cache_retention.get(key, 0))
        logger.debug("Cache entry updated with timeout %ss", ttl)
        self._sweep_expired_cache(now)

    def _sweep_expired_cache(self, now: float) -> None:
        """Drop expired entries, at most once per cache_timeout so writes stay cheap."""
        if now - self._last_cache_sweep < self.cache_timeout:
            return
        self._last_cache_sweep = now
        expired = [
            key
            for key, written in self._last_cache_update.items()
            if now - written >= self._cache_retention.get(key, self.cache_timeout)
        ]
        for key in expired:
            self._cache.pop(key, None)
            self._last_cache_update.pop(key, None)
            self._cache_retention.pop(key, None)
        if expired:
            logger.debug("Evicted %s expired cache entries", len(expired))

    def _get_cache_generation(self, key: str) -> int:
        """Return the generation that identifies the current contents of a cache key."""
        return self._cache_generations.setdefault(key, 0)

    def _update_cache_if_current(
        self,
        key: str,
        data: Any,
        generation: int,
        timeout: Optional[int] = None,
    ) -> bool:
        """Store data only when no invalidation occurred since its fetch began."""
        if self._get_cache_generation(key) != generation:
            logger.debug("Discarded stale cache update")
            return False
        self._update_cache(key, data, timeout)
        return True

    def _is_cache_valid(self, key: str, timeout: Optional[int] = None) -> bool:
        """Check if the cache for a given key is still valid."""
        if key not in self._cache or key not in self._last_cache_update:
            return False

        effective_timeout = timeout if timeout is not None else self.cache_timeout
        if effective_timeout > self._cache_retention.get(key, 0):
            self._cache_retention[key] = effective_timeout
        current_time = _cache_clock()
        last_update = self._last_cache_update[key]

        is_valid = (current_time - last_update) < effective_timeout
        logger.debug("Cache check: %s (Timeout: %ss)", "Valid" if is_valid else "Expired", effective_timeout)
        return is_valid

    def get_cached(self, key: str, timeout: Optional[int] = None) -> Optional[Any]:
        """Get data from cache if valid."""
        if self._is_cache_valid(key, timeout):
            logger.debug("Cache hit")
            return self._cache[key]
        logger.debug("Cache miss")
        return None

    def _invalidate_cache(self, prefix: Optional[str] = None):
        """Invalidate cache entries, optionally by prefix."""
        if prefix:
            keys_to_remove = {key for key in self._cache | self._last_cache_update if key.startswith(prefix)}
            generation_keys = {key for key in self._cache_generations if key.startswith(prefix)}
            logger.debug("Invalidated matching cache entries")
        else:
            keys_to_remove = self._cache.keys() | self._last_cache_update.keys()
            generation_keys = self._cache_generations.keys()
            logger.debug("Invalidated entire cache")

        for key in keys_to_remove:
            self._cache.pop(key, None)
            self._last_cache_update.pop(key, None)
            self._cache_retention.pop(key, None)
        for key in generation_keys:
            self._cache_generations[key] = self._cache_generations[key] + 1

    async def set_site(self, site: str):
        """Update the target site and invalidate relevant cache.

        Note: This attempts a dynamic switch. Full stability might require
        re-initializing the connection manager or restarting the server.
        """
        if self.controller and hasattr(self.controller.connectivity, "config"):
            self.controller.connectivity.config.site = site
            self.site = site
            self._invalidate_cache()
            logger.info("Switched target site to '%s'. Cache invalidated. Re-login might occur on next request.", site)
        else:
            logger.warning("Cannot set site dynamically, controller or config not available.")
