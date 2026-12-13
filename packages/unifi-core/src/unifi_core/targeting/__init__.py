"""Console targeting: which console and site a request runs on, decided before any I/O.

One model for every surface. See :mod:`unifi_core.targeting.model` for the
profiles and registry, :mod:`unifi_core.targeting.rules` for the rules,
:mod:`unifi_core.targeting.identity` for the identity check on connect
(:mod:`unifi_core.targeting.read_identity` prints it for setup),
:mod:`unifi_core.targeting.preview` for target-bound preview tokens,
:mod:`unifi_core.targeting.resources` for the console a resource URI names, and
:mod:`unifi_core.targeting.contract` for the contract other runtimes implement.
"""

from unifi_core.targeting.contract import TARGETING_CONTRACT_VERSION, load_targeting_contract
from unifi_core.targeting.identity import (
    IDENTITY_ATTEMPTS,
    IDENTITY_RETRY_DELAY_SECONDS,
    ConsoleIdentityMismatch,
    ConsoleIdentityUnavailable,
    ConsoleIdentityUnreachable,
    confirm_console_identity,
    identity_from_status,
    identity_from_system,
    read_console_identity,
    verify_console_identity,
)
from unifi_core.targeting.model import (
    CONSOLE_HANDLE_PATTERN,
    RESERVED_CONSOLE_HANDLES,
    ConsoleConfigurationError,
    ConsoleIdentity,
    ConsoleProfile,
    ConsoleRegistry,
    Target,
    TargetingMode,
    is_console_handle,
    is_valid_site,
    normalize_console_host,
    url_host,
)
from unifi_core.targeting.preview import PreviewTokenStore, request_digest
from unifi_core.targeting.resources import (
    CONSOLE_URI_VARIABLE,
    RESOURCE_CONSOLE_SEGMENT,
    console_resource_uri,
    resolve_resource_console,
    resolve_resource_target,
    resource_uri_served,
    resource_uris_from_console,
    split_console_resource_uri,
)
from unifi_core.targeting.rules import (
    FAN_OUT,
    PREVIEW_REFUSAL_CODE,
    READ_ACTION,
    WRITE_ACTIONS,
    Operation,
    TargetRefused,
    operation_for,
    resolve_targets,
)

__all__ = [
    "CONSOLE_HANDLE_PATTERN",
    "CONSOLE_URI_VARIABLE",
    "FAN_OUT",
    "IDENTITY_ATTEMPTS",
    "IDENTITY_RETRY_DELAY_SECONDS",
    "PREVIEW_REFUSAL_CODE",
    "READ_ACTION",
    "RESERVED_CONSOLE_HANDLES",
    "RESOURCE_CONSOLE_SEGMENT",
    "TARGETING_CONTRACT_VERSION",
    "WRITE_ACTIONS",
    "ConsoleIdentity",
    "ConsoleIdentityMismatch",
    "ConsoleIdentityUnavailable",
    "ConsoleIdentityUnreachable",
    "ConsoleProfile",
    "ConsoleRegistry",
    "Operation",
    "PreviewTokenStore",
    "Target",
    "TargetRefused",
    "TargetingMode",
    "ConsoleConfigurationError",
    "confirm_console_identity",
    "console_resource_uri",
    "identity_from_status",
    "identity_from_system",
    "is_console_handle",
    "is_valid_site",
    "normalize_console_host",
    "url_host",
    "load_targeting_contract",
    "operation_for",
    "read_console_identity",
    "request_digest",
    "resolve_resource_console",
    "resolve_resource_target",
    "resource_uri_served",
    "resource_uris_from_console",
    "resolve_targets",
    "split_console_resource_uri",
    "verify_console_identity",
]
