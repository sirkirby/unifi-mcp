"""The consoles a surface may reach, and the one way a request names one.

Every surface (the MCP servers, the API server, and the cloud worker through its
relay) builds the same three things from its own configuration source:

* a :class:`ConsoleProfile` per console, whose ``console`` handle is the only
  name a caller ever uses for it;
* one :class:`ConsoleRegistry`, the closed set of those profiles. Its
  :attr:`~ConsoleRegistry.mode` is ``single`` when one console is configured
  and ``multi`` otherwise, derived from the count alone;
* :class:`Target` values, a console handle plus a site, produced only by
  :func:`unifi_core.targeting.rules.resolve_targets`.

A console's :class:`ConsoleIdentity` is recorded when the console is added and
checked on every connection, so a profile whose host now answers as another
console fails closed instead of reaching it. In multi mode every profile must
carry one.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal

from pydantic import ConfigDict, Field, field_validator

from unifi_core.core_model import CoreModel
from unifi_core.mac import canonical_mac

__all__ = [
    "CONSOLE_HANDLE_PATTERN",
    "ConsoleConfigurationError",
    "RESERVED_CONSOLE_HANDLES",
    "ConsoleIdentity",
    "ConsoleProfile",
    "ConsoleRegistry",
    "Target",
    "TargetingMode",
    "is_console_handle",
    "is_valid_site",
    "normalize_console_host",
    "url_host",
]

# Lower-case letters, digits and inner hyphens, starting with a letter, at most
# 32 characters. A handle is typed by people and agents and shown in previews,
# so it is short, unambiguous and safe in a file name and a URL path segment.
CONSOLE_HANDLE_PATTERN = r"^[a-z](?:[a-z0-9-]{0,30}[a-z0-9])?$"
_HANDLE_RE = re.compile(CONSOLE_HANDLE_PATTERN)

# Words an agent could plausibly send to mean "whichever" or "every console".
# They can never name a console, so they can never be resolved as one.
RESERVED_CONSOLE_HANDLES = frozenset({"all", "any", "default", "none"})

TargetingMode = Literal["single", "multi"]


def is_console_handle(value: object) -> bool:
    """Whether *value* is a well-formed, unreserved console handle."""
    return isinstance(value, str) and bool(_HANDLE_RE.fullmatch(value)) and value not in RESERVED_CONSOLE_HANDLES


def is_valid_site(site: object) -> bool:
    """A site name: 1-128 Unicode code points, no control characters, no space at either end.

    Nothing is trimmed, so every runtime reads a site the same way. Length is
    counted in code points, not UTF-16 units.
    """
    return (
        isinstance(site, str)
        and 0 < len(site) <= 128
        and not any(ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in site)
        and site[0] != " "
        and site[-1] != " "
    )


_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOSTNAME_RE = re.compile(rf"{_LABEL}(?:\.{_LABEL})*")


def normalize_console_host(value: object) -> str:
    """A console's host in one canonical form, so two spellings of one address compare equal.

    Accepts a DNS name (ASCII; a trailing dot and case are dropped) or an IP
    literal (IPv6 with or without brackets, written compressed and unbracketed).
    Refuses anything else: surrounding or inner whitespace, a scheme, user
    information, a path, an embedded port, an IPv6 zone, or a name whose last
    label is all digits or starts with ``0x`` (other spellings of an IPv4
    address). The error never quotes the value.
    """
    if not isinstance(value, str):
        raise ValueError("host must be text")
    text = value
    if text != text.strip() or "%" in text:
        raise ValueError("host must have no surrounding whitespace and no IPv6 zone")
    if text.startswith("[") and text.endswith("]"):
        try:
            return ipaddress.IPv6Address(text[1:-1]).compressed
        except ValueError:
            pass
        # Raised outside the handler so the parser's error, which quotes the
        # value, is not kept as this one's context.
        raise ValueError("a bracketed host must be an IPv6 address")
    try:
        return ipaddress.ip_address(text).compressed
    except ValueError:
        pass
    name = text[:-1] if text.endswith(".") else text
    name = name.lower() if name.isascii() else name
    last_label = name.rsplit(".", 1)[-1]
    # An all-digit or 0x-prefixed last label reads as an IPv4 address in another form.
    if (
        not name
        or len(name) > 253
        or not _HOSTNAME_RE.fullmatch(name)
        or last_label.isdigit()
        or last_label.startswith("0x")
    ):
        raise ValueError(
            "host must be a hostname or IP address only: no scheme, user, port or path, and an IPv4 address "
            "without leading zeros"
        )
    return name


def url_host(host: str) -> str:
    """*host* as it appears in a URL: an IPv6 literal in brackets (already bracketed stays as is)."""
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


class ConsoleConfigurationError(ValueError):
    """A set of consoles cannot be used as configured. ``code`` is stable and part of the contract."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ConsoleIdentity(CoreModel):
    """Who a console is, as the console itself reports it before login.

    ``mac`` is a UniFi OS console's own address (``GET /api/system``);
    ``controller`` is a self-hosted Network application's ``meta.uuid``
    (``GET /status``). Neither is a secret and neither is proof against a
    hostile responder: the TLS pin is the cryptographic binding. The identity
    catches the ordinary failure, a profile whose host now reaches a different
    console.
    """

    model_config = ConfigDict(frozen=True)

    kind: Literal["mac", "controller"]
    value: str = Field(min_length=1, max_length=64)

    @field_validator("value")
    @classmethod
    def _canonical(cls, value: str, info) -> str:
        if value != value.strip() or not value:
            raise ValueError("identity must not be blank or have surrounding whitespace")
        if info.data.get("kind") == "mac":
            mac = canonical_mac(value)
            if mac is None or mac in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
                raise ValueError("a mac identity must be a device's own MAC address")
            return mac
        return value.lower()

    @property
    def token(self) -> str:
        """The stored text form, ``<kind>:<value>``."""
        return f"{self.kind}:{self.value}"

    @classmethod
    def parse(cls, text: str) -> ConsoleIdentity:
        """Read the stored ``<kind>:<value>`` form back."""
        if not isinstance(text, str) or ":" not in text:
            raise ValueError("identity must be written as <kind>:<value>")
        kind, _, value = text.partition(":")
        return cls(kind=kind, value=value)  # type: ignore[arg-type]


class ConsoleProfile(CoreModel):
    """One console a surface is configured to reach.

    Credentials are not part of the profile: each surface keeps its own source
    (a settings file, an encrypted database row) and looks them up by handle.
    """

    model_config = ConfigDict(frozen=True)

    console: str = Field(description="The handle callers use to name this console")
    host: str = Field(min_length=1)
    port: int = Field(default=443, ge=1, le=65535)
    identity: ConsoleIdentity | None = Field(
        default=None, description="Recorded when the console was added; required when more than one is configured"
    )
    default_site: str | None = Field(default=None, description="Site used when a request names none")

    @field_validator("console")
    @classmethod
    def _handle(cls, value: str) -> str:
        if not is_console_handle(value):
            raise ValueError(
                "a console handle is 1-32 lower-case letters, digits and inner hyphens, starting with a letter, "
                f"and is not one of {sorted(RESERVED_CONSOLE_HANDLES)}"
            )
        return value

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        return normalize_console_host(value)

    @field_validator("default_site")
    @classmethod
    def _site(cls, value: str | None) -> str | None:
        if value is not None and not is_valid_site(value):
            raise ValueError("default_site must be 1-128 characters with no control characters or surrounding spaces")
        return value


@dataclass(frozen=True)
class Target:
    """One console and site a request runs against.

    ``site`` is the site as requested, or the console's default; ``None`` means
    the product's own default (and is the only value for products without
    sites). A surface canonicalizes it to the controller's internal key before
    any request that depends on it.
    """

    console: str
    site: str | None = None

    def label(self) -> dict[str, str | None]:
        """The fields every result row carries so a reader can see where it ran."""
        return {"console": self.console, "site": self.site}


class ConsoleRegistry:
    """The closed set of consoles one surface may reach.

    Construction refuses an empty set, duplicate handles, two profiles for the
    same console (by identity, or by host and port), and, in multi mode, any
    profile without an identity. Nothing outside the set can be resolved.
    """

    __slots__ = ("_profiles",)

    def __init__(self, profiles: Iterable[ConsoleProfile]) -> None:
        ordered = list(profiles)
        if not ordered:
            raise ConsoleConfigurationError("no_consoles", "at least one console must be configured")
        by_handle: dict[str, ConsoleProfile] = {}
        seen_endpoints: dict[tuple[str, int], str] = {}
        seen_identities: dict[str, str] = {}
        for profile in ordered:
            if not isinstance(profile, ConsoleProfile):
                raise TypeError("ConsoleRegistry takes ConsoleProfile values")
            if profile.console in by_handle:
                raise ConsoleConfigurationError("duplicate_console", f"console {profile.console!r} is configured twice")
            endpoint = (profile.host, profile.port)
            if endpoint in seen_endpoints:
                raise ConsoleConfigurationError(
                    "duplicate_endpoint",
                    f"consoles {seen_endpoints[endpoint]!r} and {profile.console!r} point at the same host and port",
                )
            seen_endpoints[endpoint] = profile.console
            if profile.identity is not None:
                token = profile.identity.token
                if token in seen_identities:
                    raise ConsoleConfigurationError(
                        "duplicate_identity",
                        f"consoles {seen_identities[token]!r} and {profile.console!r} are the same console",
                    )
                seen_identities[token] = profile.console
            by_handle[profile.console] = profile
        if len(by_handle) > 1:
            missing = sorted(handle for handle, profile in by_handle.items() if profile.identity is None)
            if missing:
                raise ConsoleConfigurationError(
                    "identity_required",
                    "with more than one console configured, each needs the identity recorded when it was added; "
                    f"missing for {missing}. Re-run setup for those consoles.",
                )
        self._profiles = by_handle

    @property
    def mode(self) -> TargetingMode:
        return "single" if len(self._profiles) == 1 else "multi"

    def handles(self) -> tuple[str, ...]:
        """Every configured handle, in configuration order."""
        return tuple(self._profiles)

    def get(self, handle: str) -> ConsoleProfile | None:
        """The profile for *handle*, or None. Prefer :func:`resolve_targets` for requests."""
        return self._profiles.get(handle) if isinstance(handle, str) else None

    def only(self) -> ConsoleProfile:
        """The single configured console. Raises in multi mode."""
        if self.mode != "single":
            raise LookupError("more than one console is configured")
        return next(iter(self._profiles.values()))

    def __iter__(self) -> Iterator[ConsoleProfile]:
        return iter(self._profiles.values())

    def __len__(self) -> int:
        return len(self._profiles)

    def __contains__(self, handle: object) -> bool:
        return isinstance(handle, str) and handle in self._profiles
