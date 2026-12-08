"""Policy gate checker and permission mode resolver.

Policy gates are hard boundaries that disable specific actions via env vars.
Three-level hierarchy (most specific wins):
    UNIFI_POLICY_<ACTION>                              - global
    UNIFI_POLICY_<SERVER>_<ACTION>                     - per-server
    UNIFI_POLICY_<SERVER>_<CATEGORY>_<ACTION>           - per-category

Permission mode controls mutation handling:
    UNIFI_TOOL_PERMISSION_MODE=confirm|bypass           - global
    UNIFI_<SERVER>_TOOL_PERMISSION_MODE=confirm|bypass  - per-server

Read-only mode denies every non-read action, whatever the policy gates say:
    UNIFI_READ_ONLY=true|false                          - global
    UNIFI_<SERVER>_READ_ONLY=true|false                 - per-server

Tools that erase data (risk class ``erases_data``) also need the destructive
gate, which is off unless set and has no global level:
    UNIFI_POLICY_<SERVER>_DESTRUCTIVE                  - per-server
    UNIFI_POLICY_<SERVER>_<CATEGORY>_DESTRUCTIVE       - per-category (wins)
"""

import difflib
import logging
import os
from collections.abc import Iterable

logger = logging.getLogger(__name__)

VALID_PERMISSION_MODES = ("confirm", "bypass")
_POLICY_PREFIX = "UNIFI_POLICY_"
# Servers that share the UNIFI_POLICY_ namespace; a variable whose first
# segment names another one of these is left to that server's own scan.
_SERVER_PREFIXES = frozenset({"NETWORK", "PROTECT", "ACCESS", "DRIVE", "INNERSPACE"})
_MAX_REPORTED_UNKNOWN = 20
_TRUTHY = frozenset(("true", "1", "yes", "on"))
_DESTRUCTIVE = "DESTRUCTIVE"
# The gate name policy_gates_from_manifest pairs with a category that holds a
# tool of risk class ``erases_data``.
DESTRUCTIVE_GATE_ACTION = "destructive"

# Risk classes a tool that can change state declares at registration.
RISK_ERASES_DATA = "erases_data"  # every confirmed call destroys data; needs the destructive gate
RISK_REACHABILITY = "reachability"  # a wrong call can cut a device off from the controller
RISK_NONE = "none"
RISK_CLASSES = frozenset({RISK_ERASES_DATA, RISK_REACHABILITY, RISK_NONE})
# Classes whose calls never skip the preview: no bypass, always a preview token, never in a batch.
FORCED_PREVIEW_RISKS = frozenset({RISK_ERASES_DATA, RISK_REACHABILITY})
_FALSY = frozenset(("false", "0", "no", "off"))
_AUTO_CONFIRM_BYPASS_WARNING = (
    "[permissions] UNIFI_AUTO_CONFIRM is deprecated but still enabled: unless a permission mode is set, it makes "
    "mutations bypass confirmation. Set UNIFI_TOOL_PERMISSION_MODE=bypass (or "
    "UNIFI_%s_TOOL_PERMISSION_MODE=bypass for this server only) instead, then remove UNIFI_AUTO_CONFIRM."
)


class PolicyGateChecker:
    """Check policy gates via 3-level env var hierarchy."""

    def __init__(
        self,
        server_prefix: str,
        category_map: dict[str, str] | None = None,
    ):
        self.server_prefix = server_prefix.upper()
        self.category_map = category_map or {}

    def _resolve_category(self, category: str) -> str:
        """Resolve category shorthand to config key."""
        return self.category_map.get(category, category)

    def env_var_names(self, category: str, action: str) -> list[str]:
        """Env vars that gate *action* on *category*, most specific first."""
        config_key = self._resolve_category(category).upper()
        action_upper = action.upper()
        return [
            f"{_POLICY_PREFIX}{self.server_prefix}_{config_key}_{action_upper}",
            f"{_POLICY_PREFIX}{self.server_prefix}_{action_upper}",
            f"{_POLICY_PREFIX}{action_upper}",
        ]

    def destructive_env_var_names(self, category: str) -> list[str]:
        """Env vars that enable the destructive gate for *category*, most specific first.

        There is no global level: each server opts in on its own.
        """
        config_key = self._resolve_category(category).upper()
        return [
            f"{_POLICY_PREFIX}{self.server_prefix}_{config_key}_{_DESTRUCTIVE}",
            f"{_POLICY_PREFIX}{self.server_prefix}_{_DESTRUCTIVE}",
        ]

    def check_destructive(self, category: str) -> bool:
        """Whether tools that erase data are enabled for *category*.

        Denied unless a destructive variable is set to a true value. Read-only
        mode wins. An empty value counts as unset; an unrecognized value denies.
        The action gates, ``UNIFI_POLICY_<ACTION>`` and the legacy
        ``UNIFI_PERMISSIONS_*`` names never enable it.
        """
        if resolve_read_only(self.server_prefix):
            return False
        for var in self.destructive_env_var_names(category):
            value = os.environ.get(var)
            if value is None or not value.strip():
                continue
            normalized = value.strip().lower()
            if normalized in _TRUTHY:
                logger.info("[policy] %s=%s -> data-erasing tools allowed", var, value)
                return True
            if normalized not in _FALSY:
                logger.warning("[policy] Unrecognized value for %s=%s, treating as denied", var, value)
            return False
        return False

    def destructive_denial_message(self, category: str) -> str:
        """Why a data-erasing tool was refused, naming the variable that enables it."""
        if _read_only_setting(self.server_prefix)[0]:
            return (
                f"This tool erases data and is disabled for {category}: the {self.server_prefix.lower()} server "
                "is in read-only mode, which no policy gate overrides."
            )
        category_var, server_var = self.destructive_env_var_names(category)
        return (
            f"This tool permanently erases data and is off by default for {category}. "
            f"Set {server_var}=true to enable data-erasing tools on this server, or {category_var}=true "
            "for this category only. Create, update and delete gates do not enable it."
        )

    def check(self, category: str, action: str) -> bool:
        """Check if an action is allowed by policy gates.

        Returns True if allowed, False if denied.
        Read-only mode denies every non-read action, before any gate is read.
        If no gate is set, the action is allowed.
        Read actions always return True (not gateable).
        """
        if action.lower() == "read":
            return True

        if resolve_read_only(self.server_prefix):
            return False

        for var in self.env_var_names(category, action):
            value = os.environ.get(var)
            if value is not None:
                normalized = value.strip().lower()
                result = normalized in _TRUTHY
                if not result and normalized not in _FALSY:
                    logger.warning("[policy] Unrecognized value for %s=%s, treating as denied", var, value)
                    result = False
                logger.info("[policy] %s=%s -> %s", var, value, "allowed" if result else "denied")
                return result

        # 4. Backwards compat: old UNIFI_PERMISSIONS_ format
        old_var = f"UNIFI_PERMISSIONS_{self._resolve_category(category).upper()}_{action.upper()}"
        old_value = os.environ.get(old_var)
        if old_value is not None:
            normalized = old_value.strip().lower()
            result = normalized in _TRUTHY
            return result

        return True  # No gate set = allowed

    def denial_message(self, category: str, action: str) -> str:
        """Build a user-friendly denial message with enable hint."""
        # check() runs first on every call and has already warned about an
        # unrecognized read-only value, so this lookup stays silent.
        if action.lower() != "read" and _read_only_setting(self.server_prefix)[0]:
            return (
                f"{action.capitalize()} is disabled for {category}: the {self.server_prefix.lower()} server "
                "is in read-only mode, which no policy gate overrides."
            )
        enable_var = self.env_var_names(category, action)[0]
        return f"{action.capitalize()} is disabled by policy for {category}. Set {enable_var}=true to enable."


def read_only_env_var_names(server_prefix: str) -> list[str]:
    """Env vars that turn on read-only mode for a server, most specific first."""
    return [f"UNIFI_{server_prefix.upper()}_READ_ONLY", "UNIFI_READ_ONLY"]


def _read_only_setting(server_prefix: str) -> tuple[bool, str | None]:
    """Resolve read-only mode without logging.

    Returns the mode and, when an unrecognized value decided it, that
    variable's name.
    """
    for var in read_only_env_var_names(server_prefix):
        value = os.environ.get(var)
        if value is None or not value.strip():
            continue
        normalized = value.strip().lower()
        if normalized in _TRUTHY:
            return True, None
        if normalized in _FALSY:
            return False, None
        return True, var
    return False, None


def resolve_read_only(server_prefix: str) -> bool:
    """Return True when the server runs in read-only mode.

    Priority: server-specific > global > default (off). An unrecognized value
    turns read-only mode on: a misspelt attempt to enable it must not leave
    mutations allowed.
    """
    read_only, unrecognized_var = _read_only_setting(server_prefix)
    if unrecognized_var is not None:
        logger.warning("[policy] Unrecognized value for %s, treating as read-only", unrecognized_var)
    return read_only


def log_read_only_mode(server_prefix: str, logger) -> bool:
    """Log at startup that read-only mode is on. Returns whether it is."""
    if not resolve_read_only(server_prefix):
        return False
    logger.info(
        "[policy] Read-only mode is on for %s: every tool stays listed, but calls to non-read actions are "
        "denied whatever the UNIFI_POLICY_* gates say.",
        server_prefix.lower(),
    )
    return True


def log_destructive_gates(server_prefix: str, categories: Iterable[str], logger, category_map=None) -> list[str]:
    """Log at startup which categories have data-erasing tools enabled. Returns those categories."""
    checker = PolicyGateChecker(server_prefix, category_map)
    enabled = sorted({category for category in categories if checker.check_destructive(category)})
    if enabled:
        logger.info(
            "[policy] Data-erasing tools are enabled for %s (%s): their confirmed calls permanently erase data.",
            server_prefix.lower(),
            ", ".join(enabled),
        )
    return enabled


def resolve_permission_mode(server_prefix: str) -> str:
    """Resolve the permission mode for a server.

    Priority: server-specific > global > UNIFI_AUTO_CONFIRM compat > default.
    """
    prefix_upper = server_prefix.upper()

    # 1. Server-specific mode
    server_var = f"UNIFI_{prefix_upper}_TOOL_PERMISSION_MODE"
    server_val = os.environ.get(server_var)
    if server_val and server_val.strip().lower() in VALID_PERMISSION_MODES:
        return server_val.strip().lower()

    # 2. Global mode
    global_val = os.environ.get("UNIFI_TOOL_PERMISSION_MODE")
    if global_val and global_val.strip().lower() in VALID_PERMISSION_MODES:
        return global_val.strip().lower()

    # 3. Backwards compat: UNIFI_AUTO_CONFIRM=true -> bypass
    auto_confirm = os.environ.get("UNIFI_AUTO_CONFIRM", "").strip().lower()
    if auto_confirm in _TRUTHY:
        logger.warning(_AUTO_CONFIRM_BYPASS_WARNING, prefix_upper)
        return "bypass"

    # 4. Default
    return "confirm"


def check_deprecated_env_vars(server_prefix: str, logger) -> None:
    """Log deprecation warnings for old-format permission env vars at startup."""
    old_prefix = "UNIFI_PERMISSIONS_"
    prefix_upper = server_prefix.upper()
    for key, value in os.environ.items():
        if key.startswith(old_prefix):
            category_action = key[len(old_prefix) :]
            new_key = f"UNIFI_POLICY_{prefix_upper}_{category_action}"
            logger.warning(
                "[permissions] Deprecated env var %s=%s detected. "
                "Use %s=%s instead. Old format will be removed in a future release.",
                key,
                value,
                new_key,
                value,
            )
    # Also check UNIFI_AUTO_CONFIRM. The value is never logged.
    auto_confirm = os.environ.get("UNIFI_AUTO_CONFIRM", "").strip().lower()
    if auto_confirm in _TRUTHY:
        logger.warning(_AUTO_CONFIRM_BYPASS_WARNING, prefix_upper)
    elif os.environ.get("UNIFI_AUTO_CONFIRM", "").strip():
        logger.warning(
            "[permissions] UNIFI_AUTO_CONFIRM is deprecated and its value does not enable bypass, so it has "
            "no effect. It can be removed."
        )


def check_unknown_policy_env_vars(
    server_prefix: str,
    logger,
    gates: Iterable[tuple[str, str]],
    category_map: dict[str, str] | None = None,
) -> list[str]:
    """Warn at startup about UNIFI_POLICY_* env vars no registered gate matches.

    *gates* are the ``(permission_category, permission_action)`` pairs the
    server's tools register, as the manifest records them; *category_map* is
    the server's shorthand-to-config-key map, so valid names are built exactly
    as :class:`PolicyGateChecker` builds them. Read actions are never gated.
    A ``(category, "destructive")`` pair marks a category where something needs
    the destructive gate (a data-erasing tool, or a routine tool with inputs
    that need it): its destructive variables are valid, and an enabled one is
    logged.

    A variable is reported when it matches no registered gate, unless its first
    segment names another known server. Variable names are logged, values are
    not. Warns only; returns the unrecognized names.
    """
    checker = PolicyGateChecker(server_prefix, category_map)
    gates = list(gates)
    destructive_categories = {category for category, action in gates if action.lower() == DESTRUCTIVE_GATE_ACTION}
    valid = {
        name
        for category, action in gates
        if action.lower() not in ("read", DESTRUCTIVE_GATE_ACTION)
        for name in checker.env_var_names(category, action)
    }
    valid.update(name for category in destructive_categories for name in checker.destructive_env_var_names(category))
    log_destructive_gates(server_prefix, destructive_categories, logger, category_map)
    if not valid:
        logger.warning("[policy] No policy gates registered for %s; skipping the UNIFI_POLICY_* scan", server_prefix)
        return []
    other_servers = _SERVER_PREFIXES - {checker.server_prefix}
    unknown = [
        name
        for name in sorted(os.environ)
        if name.startswith(_POLICY_PREFIX)
        and name not in valid
        and name[len(_POLICY_PREFIX) :].split("_", 1)[0] not in other_servers
    ]
    valid_sorted = sorted(valid)
    for name in unknown[:_MAX_REPORTED_UNKNOWN]:
        suggestions = difflib.get_close_matches(name, valid_sorted, n=3, cutoff=0.6)
        hint = (
            f"Did you mean {', '.join(suggestions)}?"
            if suggestions
            else "Valid names are listed in the server's permissions documentation."
        )
        logger.warning(
            "[policy] Unrecognized env var %s: no gate in the %s tool manifest matches it. %s",
            name.replace("\n", "\\n").replace("\r", "\\r"),
            server_prefix.lower(),
            hint,
        )
    if len(unknown) > _MAX_REPORTED_UNKNOWN:
        logger.warning(
            "[policy] %d more unrecognized UNIFI_POLICY_* variables not listed",
            len(unknown) - _MAX_REPORTED_UNKNOWN,
        )
    return unknown
