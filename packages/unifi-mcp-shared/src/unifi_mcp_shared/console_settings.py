"""Extra consoles for an MCP server, one settings file each.

The console a server has always used keeps its settings where they are (the
process environment, ``UNIFI_SETTINGS_FILE``, ``CONFIG_PATH``). Each further
console is a file named ``<console>.env`` in the product's console directory,
``~/.config/unifi-mcp/<product>.d/`` unless ``UNIFI_<PRODUCT>_CONSOLES_DIR``
names another. Setup writes these files; the file name is the console handle.

A console file holds only what differs between consoles: where it is, how to
reach it, its credentials and the identity recorded when it was added. Policy,
permission mode and every other server setting stay server-wide, so a console
file that sets anything else is refused rather than half-applied.

When any console file exists, the server's own console needs a handle
(``UNIFI_<PRODUCT>_CONSOLE_NAME``) and its recorded identity
(``UNIFI_<PRODUCT>_CONSOLE_IDENTITY``). A file that cannot be used stops the
server: with more than one console, silently dropping one would leave a caller
unable to reach a console it names, or reaching it with the wrong settings.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from unifi_core.late_secrets import LateSecrets
from unifi_core.targeting import ConsoleIdentity, ConsoleProfile, ConsoleRegistry, is_console_handle, is_valid_site

from unifi_mcp_shared.bootstrap import or_refuse_to_start, pointed_secret, vault_token
from unifi_mcp_shared.console_targeting import set_lone_console
from unifi_mcp_shared.secret_settings import (
    COMMAND,
    REFERENCE,
    PointedSecret,
    SecretUnresolved,
    Stop,
    check_reference,
    read_later,
)
from unifi_mcp_shared.settings_file import SettingsFileReport, _read, parse_settings

__all__ = [
    "CONSOLE_FILE_KEYS",
    "ConsoleSettings",
    "ConsoleSettingsError",
    "console_directory",
    "load_console_files",
    "load_console_registry",
]

_SECRET_KEYS = {"UNIFI_PASSWORD": "password", "UNIFI_API_KEY": "api_key"}
CONSOLE_FILE_KEYS = frozenset(
    {
        "UNIFI_HOST",
        "UNIFI_PORT",
        "UNIFI_USERNAME",
        "UNIFI_VERIFY_SSL",
        "UNIFI_SSL_FINGERPRINT",
        "UNIFI_SITE",
        "UNIFI_CONSOLE_IDENTITY",
        *(f"{key}{suffix}" for key in _SECRET_KEYS for suffix in ("", "_FILE", "_COMMAND", "_REF")),
    }
)


class ConsoleSettingsError(ValueError):
    """A console file, or the server's own console, cannot be used as configured. Never quotes a value."""


@dataclass(frozen=True)
class ConsoleSettings:
    """One extra console: its profile, plus the file's values for the connection to read."""

    profile: ConsoleProfile
    values: Mapping[str, str]
    path: Path

    def get(self, key: str) -> str | None:
        """A non-secret setting from the file (``UNIFI_HOST``, ``UNIFI_VERIFY_SSL``, ...)."""
        if key.startswith(tuple(_SECRET_KEYS)):
            raise KeyError("read credentials with secret()")
        value = self.values.get(key)
        return value or None

    def _given(self, key: str) -> str | PointedSecret | None:
        given = [suffix for suffix in ("", "_FILE", COMMAND, REFERENCE) if self.values.get(f"{key}{suffix}")]
        if len(given) > 1:
            names = " and ".join(f"{key}{suffix}" for suffix in given)
            raise ConsoleSettingsError(f"{self._where} sets {names}; keep one.")
        if not given:
            return None
        name = f"{key}{given[0]}"
        return self.values[name] if name == key else pointed_secret(given[0], name, self.values[name])

    @property
    def _where(self) -> str:
        return f"Console {self.profile.console!r} ({self.path.name})"

    def late_secrets(self, *, on_demand: bool) -> LateSecrets:
        """The credentials to read when connecting, for a server that connects *on_demand* or at startup."""
        late = {}
        for key, name in _SECRET_KEYS.items():
            given = self._given(key)
            if isinstance(given, PointedSecret) and given.is_late(on_demand):
                if given.suffix == REFERENCE and (problem := check_reference(given.var, given.raw, vault_token())):
                    raise ConsoleSettingsError(f"{self._where}: {problem}")
                late[name] = given
        return read_later(late, vault_token, where=f"{self._where}: ")

    def secret(self, key: str, logger: logging.Logger, late: LateSecrets | None = None) -> str | None:
        """``UNIFI_PASSWORD`` or ``UNIFI_API_KEY``, read from where it is kept unless it is one of *late*."""
        given = self._given(key)
        if late is not None and _SECRET_KEYS[key] in late:
            return None
        if not isinstance(given, PointedSecret):
            return given
        with or_refuse_to_start(logger):
            try:
                return given.read(logger, Stop())
            except SecretUnresolved:
                logger.error("[credentials] %s has that setting.", self._where)
                raise


def console_directory(product: str, environ: Mapping[str, str] = os.environ) -> Path:
    """Where *product*'s extra console files live."""
    override = environ.get(f"UNIFI_{product.upper()}_CONSOLES_DIR", "").strip()
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            raise ConsoleSettingsError(f"UNIFI_{product.upper()}_CONSOLES_DIR must be an absolute path.")
        return path
    return Path.home() / ".config" / "unifi-mcp" / f"{product.lower()}.d"


def _message(note: tuple[int, str, tuple[object, ...]]) -> str:
    _level, message, args = note
    return (message % args).removeprefix("[settings] ")


def _check_directory(directory: Path, os_name: str) -> None:
    """The directory must be listable, and on POSIX owned by you and not writable by others.

    Anyone who can write it can add a console, so a directory that fails either
    check refuses startup instead of being skipped.
    """
    try:
        info = directory.stat()
        with os.scandir(directory):
            pass
    except OSError as error:
        raise ConsoleSettingsError(
            f"The console directory {directory} cannot be read ({error.strerror or type(error).__name__})."
        ) from None
    if os_name != "nt" and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise ConsoleSettingsError(
            f"The console directory {directory} must be owned by you and not writable by other users (chmod 700)."
        )


def load_console_files(
    directory: Path,
    *,
    os_name: str = os.name,
    logger: logging.Logger | None = None,
    default_site: str | None = None,
    extra_keys: frozenset[str] = frozenset(),
) -> list[ConsoleSettings]:
    """Every ``<console>.env`` in *directory*, in name order. A missing directory means none.

    Anything that would be skipped in the server's own settings file (a line
    that is not ``UNIFI_KEY=VALUE``, an unclosed quote) refuses the console
    file here, so a credential or setting is never silently dropped.
    *default_site* is the site of a console whose file names none.
    *extra_keys* are product settings a console file may also hold, such as
    Network's ``UNIFI_CONTROLLER_TYPE``; a server that would not apply a key
    must not list it, so the file is refused rather than half-applied.
    """
    log = logger or logging.getLogger(__name__)
    # Only a directory that is really absent means none: lexists() also answers
    # False when a parent cannot be searched, which would drop every console.
    try:
        directory.lstat()
    except FileNotFoundError:
        return []
    except OSError as error:
        raise ConsoleSettingsError(
            f"The console directory {directory} cannot be checked ({error.strerror or type(error).__name__})."
        ) from None
    if not directory.is_dir():
        raise ConsoleSettingsError(f"The console directory {directory} is not a directory.")
    _check_directory(directory, os_name)
    consoles = []
    for path in sorted(directory.glob("*.env")):
        handle = path.stem
        if not is_console_handle(handle):
            raise ConsoleSettingsError(
                f"{path.name} in {directory} is not named after a console handle (lower-case letters, digits and "
                "inner hyphens, starting with a letter)."
            )
        source = f"Console {handle!r}"
        report = SettingsFileReport(path=str(path))
        text = _read(path, report, os_name, source)
        if text is None:
            reasons = [_message(n) for n in report.messages if n[0] >= logging.ERROR]
            raise ConsoleSettingsError(reasons[0] if reasons else f"{source} ({path}) could not be read.")
        before = len(report.messages)
        values = parse_settings(text, report, source)
        skipped = [_message(n) for n in report.messages[before:] if n[0] >= logging.WARNING]
        if skipped:
            raise ConsoleSettingsError(skipped[0].replace("; ignored.", "; fix the file or re-run setup for it."))
        for level, message, args in report.messages[:before]:
            log.log(level, "[%s] " + message.removeprefix("[settings] "), "console-settings", *args)
        unknown = sorted(set(values) - CONSOLE_FILE_KEYS - extra_keys)
        if unknown:
            raise ConsoleSettingsError(
                f"Console {handle!r} ({path.name}) sets {', '.join(unknown)}, which a console file cannot set; "
                "server settings such as policy and permission mode apply to every console and belong in the "
                "server's own settings."
            )
        profile = _profile(handle, values, path, default_site)
        consoles.append(ConsoleSettings(profile=profile, values=values, path=path))
    return consoles


def _profile(handle: str, values: Mapping[str, str], path: Path, default_site: str | None) -> ConsoleProfile:
    host = values.get("UNIFI_HOST", "")
    identity_text = values.get("UNIFI_CONSOLE_IDENTITY", "")
    port_text = values.get("UNIFI_PORT", "") or "443"
    if not host:
        raise ConsoleSettingsError(f"Console {handle!r} ({path.name}) has no UNIFI_HOST.")
    if not identity_text:
        raise ConsoleSettingsError(
            f"Console {handle!r} ({path.name}) has no UNIFI_CONSOLE_IDENTITY; re-run setup for it to record one."
        )
    try:
        port = int(port_text)
        identity = ConsoleIdentity.parse(identity_text)
        return ConsoleProfile(
            console=handle,
            host=host,
            port=port,
            identity=identity,
            default_site=values.get("UNIFI_SITE") or default_site,
        )
    except ValueError:
        raise ConsoleSettingsError(
            f"Console {handle!r} ({path.name}) has an invalid UNIFI_HOST, UNIFI_PORT, UNIFI_SITE or "
            "UNIFI_CONSOLE_IDENTITY; re-run setup for it."
        ) from None


def load_console_registry(
    product: str,
    *,
    host: str,
    port: int | str | None,
    site: str | None,
    environ: Mapping[str, str] = os.environ,
    os_name: str = os.name,
    logger: logging.Logger | None = None,
    default_site: str | None = None,
    extra_keys: frozenset[str] = frozenset(),
) -> tuple[ConsoleRegistry | None, list[ConsoleSettings]]:
    """The server's own console plus every console file, as a registry.

    With no console files there is no registry: the server keeps the one
    console it has always had, configured and validated exactly as before.
    *default_site* is the site of any console, this server's own included,
    whose settings name none; *extra_keys* as in :func:`load_console_files`.

    Raises:
        ConsoleSettingsError: A console file, or the server's own console in a
            multi-console setup, is not usable. Nothing is quoted.
    """
    prefix = f"UNIFI_{product.upper()}"
    extras = load_console_files(
        console_directory(product, environ),
        os_name=os_name,
        logger=logger,
        default_site=default_site,
        extra_keys=extra_keys,
    )
    name = environ.get(f"{prefix}_CONSOLE_NAME", "").strip()
    identity_text = environ.get(f"{prefix}_CONSOLE_IDENTITY", "").strip()
    if not extras:
        _record_lone_console(prefix, name, identity_text, site or default_site, logger)
        return None, []
    set_lone_console(None)
    if not name:
        raise ConsoleSettingsError(
            f"Console files exist for {', '.join(c.profile.console for c in extras)}, so this server's own console "
            f"needs a name too: set {prefix}_CONSOLE_NAME (setup does this when it adds a console)."
        )
    try:
        own = ConsoleProfile(
            console=name,
            host=host,
            port=int(port or 443),
            identity=ConsoleIdentity.parse(identity_text) if identity_text else None,
            default_site=site or default_site,
        )
    except ValueError:
        raise ConsoleSettingsError(
            f"This server's own console has an invalid {prefix}_CONSOLE_NAME, {prefix}_CONSOLE_IDENTITY, host, "
            "port or site."
        ) from None
    try:
        registry = ConsoleRegistry([own, *(c.profile for c in extras)])
    except ValueError as error:
        raise ConsoleSettingsError(f"The configured consoles cannot be used together: {error}") from None
    return registry, extras


def _record_lone_console(
    prefix: str, name: str, identity_text: str, site: str | None, logger: logging.Logger | None
) -> None:
    """Publish a lone console's handle and identity when setup has recorded both; otherwise publish nothing.

    A gateway that routes to several servers needs a name and an identity for
    every console it reaches, a lone one included. The server still runs as a
    single-console server, and confirms that recorded identity before every
    login, since gateways route by it.
    """
    set_lone_console(None)
    if not name or not identity_text:
        return
    try:
        identity = ConsoleIdentity.parse(identity_text)
    except ValueError:
        identity = None
    if not is_console_handle(name) or identity is None:
        if logger is not None:
            logger.warning(
                "[console] %s_CONSOLE_NAME or %s_CONSOLE_IDENTITY is not valid, so this console is not published "
                "for gateways. Re-run setup to name it.",
                prefix,
                prefix,
            )
        return
    set_lone_console(name, identity.token, site if is_valid_site(site) else None)
