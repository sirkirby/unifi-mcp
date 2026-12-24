"""Catalog-driven REST action dispatch to per-controller Core managers."""

from __future__ import annotations

import inspect
import re
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, Iterable

from jsonschema import Draft202012Validator
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from unifi_core.confirmation import create_preview, delete_preview, preview_response
from unifi_core.core_model import describe_validation_failure
from unifi_core.network.managers.stats_manager import (
    AnomaliesUnavailableError,
    PortHistoryUnavailableError,
    StatsPermissionError,
    StatsWindowError,
)
from unifi_core.operation_gate import write_request_bound
from unifi_core.policy import PolicyGateChecker, resolve_read_only
from unifi_core.policy_gate import RISK_ERASES_DATA
from unifi_core.redaction import redaction_marker_paths
from unifi_core.targeting import TargetRefused, operation_for

from unifi_api.services.dispatch_overrides import (
    DISPATCH_ARG_TRANSLATORS,
    DISPATCH_DIRECT_RESULT_ADAPTERS,
    DISPATCH_RESULT_ADAPTERS,
    UNSUPPORTED_ACTION_PARAMETERS,
)
from unifi_api.services.managers import ManagerFactory
from unifi_api.services.manifest import ManifestRegistry, ToolEntry
from unifi_api.services.operation_gate import gate_for
from unifi_api.services.preview_tokens import PreviewTokenStore, request_digest
from unifi_api.services.risk_assessments import CORE_REFUSALS, RISK_ASSESSORS, value_free_reason

INCLUDE_SENSITIVE_UNSUPPORTED_ERROR = (
    "include_sensitive is not supported; set UNIFI_API_REDACT_SENSITIVE_FIELDS=false or "
    "policy.response.redact_sensitive_fields=false to allow raw sensitive fields for this API surface."
)


class CapabilityMismatch(Exception):
    """Raised when an action's product is not supported by the controller."""


class DispatchEntryMissing(Exception):
    """Raised when a catalog entry has no callable Core manager binding."""


class ReadOnlyModeDenied(Exception):
    """Raised when read-only mode is on for the action's product and the action is a mutation."""


class PolicyGateDenied(Exception):
    """Raised when a ``UNIFI_POLICY_*`` gate disables a mutation of a policy-gated product."""


class DestructiveGateDenied(Exception):
    """Raised when an action erases data and its server's destructive gate is closed."""


class CoreRefusal(Exception):
    """Raised when core refuses a request it can see is unsafe; the message is core's reason."""


class ReadUnavailable(Exception):
    """A lookup failed for a reason core states in text that is safe for the caller."""

    def __init__(self, message: str, *, cause: Exception) -> None:
        super().__init__(message)
        self.error_kind = type(cause).__name__


# What core raises when a lookup cannot be answered, with fixed text that says what to do.
_EXPLAINED_READ_ERRORS: tuple[type[Exception], ...] = (
    AnomaliesUnavailableError,
    PortHistoryUnavailableError,
    StatsPermissionError,
    StatsWindowError,
)


# Products whose catalog categories are their MCP server's policy-gate categories
# unchanged, so the API applies the ``UNIFI_POLICY_*`` gates exactly as that
# server does. The other products map categories through their own server's
# category map, which the API does not carry; they get read-only mode only.
POLICY_GATED_PRODUCTS = frozenset({"innerspace"})


@dataclass(frozen=True)
class MutationPreview:
    """Validated, non-executed mutation intent for the API response layer.

    ``confirmation`` holds what the API itself adds for confirming (the risk
    class and the preview token). It is not controller data, so the response
    layer adds it after redacting ``payload``.
    """

    payload: dict[str, Any]
    confirmation: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DispatchEntry:
    """Compatibility view used by focused tests; production binds from ToolEntry."""

    manager_attr: str
    method: str


def build_dispatch_table(
    products: Iterable[str] = ("network", "protect", "access", "innerspace", "drive"),
) -> dict[str, DispatchEntry]:
    """Return a catalog-derived binding view without inspecting sibling app source."""
    selected = set(products)
    registry = ManifestRegistry.load()
    return {
        name: DispatchEntry(entry.manager_attr, entry.manager_method)
        for name in registry.all_tools()
        if (entry := registry.resolve(name)).product in selected
    }


def _classify_action(entry: ToolEntry) -> str:
    """Return ``read`` or ``mutation`` by core's targeting rule, only when the read-only hint agrees.

    The declared action and risk class decide (:func:`unifi_core.targeting.operation_for`);
    a hint that says otherwise means the catalog is wrong, and the action is refused.
    """
    try:
        operation = operation_for(entry.permission_action, entry.risk)
    except TargetRefused:
        operation = None
    if operation == "write" and entry.read_only_hint is False:
        return "mutation"
    if operation == "read" and entry.read_only_hint is True:
        return "read"
    raise ValueError(
        f"tool '{entry.name}' has invalid safety metadata "
        f"(permission_action={entry.permission_action!r}, readOnlyHint={entry.read_only_hint!r})"
    )


async def _resolve_result(result: Any) -> Any:
    return await result if inspect.isawaitable(result) else result


def _preview_resource_id(args: dict[str, Any]) -> str:
    """Return the first public resource identifier in stable argument order."""
    for name, value in args.items():
        if (name in {"id", "mac", "mac_address"} or name.endswith("_id")) and value not in (None, ""):
            return str(value)
    return "(not yet assigned)"


def _build_mutation_preview(entry: ToolEntry, site: str, args: dict[str, Any]) -> MutationPreview:
    """Build a Core-standard preview without resolving or invoking a manager."""
    resource_name = args.get("name")
    if not isinstance(resource_name, str):
        resource_name = None

    if entry.permission_action == "create":
        payload = create_preview(
            resource_type=entry.category,
            resource_data=dict(args),
            resource_name=resource_name,
        )
    elif entry.permission_action == "delete":
        payload = delete_preview(
            resource_type=entry.category,
            resource_id=_preview_resource_id(args),
            resource_name=resource_name,
            resource_data=dict(args),
        )
    else:
        payload = preview_response(
            action=entry.permission_action,
            resource_type=entry.category,
            resource_id=_preview_resource_id(args),
            resource_name=resource_name,
            current_state={},
            proposed_changes=dict(args),
        )

    payload.update(
        {
            "tool": entry.name,
            "product": entry.product,
            "site": site,
        }
    )
    return MutationPreview(payload)


def _effective_preview_args(
    entry: ToolEntry,
    args: dict[str, Any],
    translated_kwargs: dict[str, Any],
) -> dict[str, Any]:
    """Overlay translated public fields so previews match confirmed execution."""
    effective = dict(args)
    public_fields = entry.input_schema.get("properties", {})
    directly_overlaid: set[str] = set()
    for key in public_fields:
        if key in translated_kwargs:
            effective[key] = translated_kwargs[key]
            directly_overlaid.add(key)

    # Some public tools wrap one free-form object under a friendly name while
    # the manager uses a different payload name (for example
    # port_forward_data -> rule_data). Preserve the public wrapper but preview
    # the validated, default-expanded controller payload that confirmation uses.
    public_dict_keys = [
        key for key in public_fields if key not in directly_overlaid and isinstance(args.get(key), dict)
    ]
    translated_dicts = [value for value in translated_kwargs.values() if isinstance(value, dict)]
    if len(public_dict_keys) == 1 and len(translated_dicts) == 1:
        effective[public_dict_keys[0]] = translated_dicts[0]
    return effective


# A constraint longer than this is a schema dump, not a diagnostic.
_CONSTRAINT_REPR_MAX = 120


def _validate_action_args(entry: ToolEntry, args: dict[str, Any]) -> None:
    """Validate raw REST args against the generated MCP input contract."""
    errors = sorted(
        Draft202012Validator(entry.input_schema).iter_errors(args),
        key=lambda error: tuple(str(part) for part in error.absolute_path),
    )
    if not errors:
        return
    error = errors[0]
    if entry.name in {
        "unifi_create_nat_rule",
        "unifi_update_nat_rule",
        "unifi_delete_nat_rule",
        "unifi_toggle_nat_rule",
    }:
        from unifi_core.network.models.nat import NatFilterWriteInput, NatRuleWriteInput

        allowed = (
            set(NatRuleWriteInput.model_fields)
            | set(NatFilterWriteInput.model_fields)
            | {"rule_data", "update_data", "rule_id", "enabled"}
        )
        path = ".".join(str(part) for part in error.absolute_path if str(part) in allowed)
        location = f" at args.{path}" if path else ""
        raise ValueError(f"Invalid NAT action arguments{location}: field is missing, invalid or unsupported.")
    path = ".".join(str(part) for part in error.absolute_path)
    location = f" at args.{path}" if path else ""
    # ``error.message`` embeds the submitted instance, so an operator value —
    # a credential in the worst case — would enter every sink this message
    # reaches: the HTTP body, the log and the durable audit row. The
    # schema-side facts identify the same failure and carry nothing the caller
    # sent.
    if error.validator == "required" and isinstance(error.instance, Mapping):
        # ``required`` carries no path, so it sorts first and is often the only
        # diagnostic the caller sees. The names come from the schema.
        missing = [name for name in error.validator_value if name not in error.instance]
        raise ValueError(f"Invalid action arguments for '{entry.name}': missing argument(s) {', '.join(missing)}")
    if error.validator == "additionalProperties" and isinstance(error.instance, Mapping):
        # jsonschema puts the offending key only in ``message``. A key is not
        # a value: the MCP side names it the same way in its unknown-argument
        # error.
        declared = error.schema.get("properties", {}) if isinstance(error.schema, Mapping) else {}
        patterned = error.schema.get("patternProperties", {}) if isinstance(error.schema, Mapping) else {}
        unexpected = sorted(
            key
            for key in set(error.instance) - set(declared)
            # A schema can also admit keys by pattern; those are declared, just
            # not by name, and naming them as unknown would send the caller
            # after the wrong argument.
            if not any(re.search(pattern, key) for pattern in patterned)
        )
        if unexpected:
            raise ValueError(
                f"Invalid action arguments for '{entry.name}'{location}: unknown argument(s) {', '.join(unexpected)}"
            )
    # A composite validator's value is the whole subschema tree, which is noise
    # in a durable audit row; the validator name alone says what failed.
    constraint = repr(error.validator_value)
    if error.validator in {"anyOf", "oneOf", "allOf", "not"} or len(constraint) > _CONSTRAINT_REPR_MAX:
        constraint = ""
    named = f"{error.validator or 'schema'}"
    detail = f"does not satisfy {named!r}" + (f": {constraint}" if constraint else "")
    raise ValueError(f"Invalid action arguments for '{entry.name}'{location}: {detail}")


def _value_free_validation_error(tool_name: str, error: ValidationError) -> ValueError:
    """Restate a pydantic validation failure without the caller's data.

    ``str(ValidationError)`` embeds ``input_value=``, truncated at about fifty
    characters — so a long credential survives as fragments that no
    value-matching scrub can find, all the way into the durable audit row.
    ``errors()`` without input, url or context carries the same diagnostic: the
    field and the failure. One residue remains — a custom validator writes its
    own text into ``msg`` as ``Value error, ...`` — which is why the audit
    sink's scrub stays behind this as a barrier.
    """
    return ValueError(f"Invalid action arguments for '{tool_name}': {describe_validation_failure(error)}")


async def _manager_for(
    factory: ManagerFactory,
    session: AsyncSession | None,
    session_factory: Any,
    controller_id: str,
    entry: ToolEntry,
    binding: DispatchEntry,
    site: str,
) -> Any:
    lookup = session_factory() if session_factory is not None else nullcontext(session)
    async with lookup as lookup_session:
        return await factory.get_domain_manager(
            session=lookup_session,
            controller_id=controller_id,
            product=entry.product,
            attr_name=binding.manager_attr,
            site=site,
        )


async def _assess(
    assessor: Any, manager: Any, keyword: dict[str, Any], entry: ToolEntry, args: dict[str, Any]
) -> dict[str, Any]:
    """Run core's check for this request; a refusal becomes :class:`CoreRefusal` carrying core's reason.

    The reason names the fields it quotes instead of the submitted values.
    """
    try:
        return await assessor(manager, dict(keyword))
    except CORE_REFUSALS as e:
        raise CoreRefusal(value_free_reason(str(e), entry.input_schema, args)) from None


async def dispatch_action(
    *,
    registry: ManifestRegistry,
    factory: ManagerFactory,
    session: AsyncSession | None,
    tool_name: str,
    controller_id: str,
    controller_products: list[str],
    site: str,
    args: dict,
    confirm: bool,
    dispatch_table: dict[str, DispatchEntry] | None = None,
    session_factory: Any = None,
    preview_tokens: PreviewTokenStore | None = None,
    preview_token: str | None = None,
    key_id: str = "",
    every_change_needs_preview: bool = False,
) -> Any:
    """Resolve one validated catalog action and invoke its Core manager binding.

    ``dispatch_table`` remains only as an explicit unit-test seam for narrow
    translator tests. Production calls always use the binding packaged on the
    resolved catalog entry.

    With ``session_factory``, the manager lookup opens a session of its own
    inside the gate turn, so the caller need hold none while the action waits
    for it; otherwise ``session`` is used.

    Risk classes are enforced as the MCP server enforces them. An
    ``erases_data`` action is refused, preview included, unless its server's
    destructive gate is open. An ``erases_data`` or ``reachability`` action's
    preview issues a token from ``preview_tokens`` bound to this request and
    ``key_id``, and its confirmed call must redeem it. With
    ``every_change_needs_preview`` (more than one controller configured) every
    mutation does, so a preview for one controller is never confirmed on
    another. An action with a core
    check (:data:`RISK_ASSESSORS`) runs it for the preview, adding what it
    returns, and again before the confirmed write.
    """
    entry = registry.resolve(tool_name)
    if entry.connection_kind != "controller":
        raise CapabilityMismatch("Use the Site Manager account action endpoint for this operation.")
    if entry.product not in controller_products:
        raise CapabilityMismatch(
            f"tool '{tool_name}' requires product '{entry.product}', controller supports {controller_products!r}"
        )

    action_kind = _classify_action(entry)

    # Read-only mode is resolved per product, exactly as the MCP server for that
    # product resolves it, and refuses previews as well as confirmed calls; so do
    # the policy gates of a policy-gated product.
    if action_kind == "mutation" and resolve_read_only(entry.product):
        message = PolicyGateChecker(entry.product).denial_message(entry.category, entry.permission_action)
        raise ReadOnlyModeDenied(message)
    if action_kind == "mutation" and entry.product in POLICY_GATED_PRODUCTS:
        gate = PolicyGateChecker(entry.product)
        if not gate.check(entry.category, entry.permission_action):
            raise PolicyGateDenied(gate.denial_message(entry.category, entry.permission_action))
    # The destructive gate applies to every product: its variables come from
    # the catalog, resolved by each server's own category map at generation.
    if action_kind == "mutation" and entry.risk == RISK_ERASES_DATA:
        destructive = entry.destructive_gate_checker()
        if not destructive.check_destructive(entry.category):
            raise DestructiveGateDenied(destructive.destructive_denial_message(entry.category))

    if dispatch_table is None:
        binding = DispatchEntry(entry.manager_attr, entry.manager_method)
    else:
        binding = dispatch_table.get(tool_name)
    if binding is None or not binding.manager_attr or not binding.method:
        raise DispatchEntryMissing(f"no Core manager binding for tool '{tool_name}'")

    _validate_action_args(entry, args)

    if "include_sensitive" in args:
        raise ValueError(INCLUDE_SENSITIVE_UNSUPPORTED_ERROR)
    marker_paths = redaction_marker_paths(args)
    if marker_paths:
        field = marker_paths[0]
        raise ValueError(
            f"Failed to dispatch {tool_name}: omit {field} to keep the current value; do not pass the redaction marker."
        )

    unsupported = sorted(set(args) & UNSUPPORTED_ACTION_PARAMETERS.get(tool_name, frozenset()))
    if unsupported:
        names = ", ".join(unsupported)
        raise ValueError(
            f"Action parameter(s) {names} are not supported by the typed API action endpoint; "
            "omit them or use the dedicated resource endpoint."
        )

    manager_args = dict(args)
    translator = DISPATCH_ARG_TRANSLATORS.get(tool_name)
    if translator is not None:
        try:
            positional, keyword = translator(manager_args)
        except ValidationError as e:
            raise _value_free_validation_error(tool_name, e) from None
    else:
        positional, keyword = (), manager_args

    assessor = RISK_ASSESSORS.get(tool_name) if action_kind == "mutation" else None
    forced_preview = action_kind == "mutation" and (entry.forced_preview or every_change_needs_preview)
    if forced_preview and preview_tokens is None:
        raise DispatchEntryMissing(f"tool '{tool_name}' needs a preview token store and none is configured")
    if assessor is not None and positional:
        raise DispatchEntryMissing(f"tool '{tool_name}' has a core check but its translator passes positional args")
    digest = (
        request_digest(tool_name=tool_name, controller_id=controller_id, site=site, key_id=key_id, args=args)
        if forced_preview
        else ""
    )

    if action_kind == "mutation" and not confirm:
        preview_args = (
            dict(args)
            if translator is not None and translator.preserve_public_preview
            else _effective_preview_args(entry, args, keyword)
        )
        preview = _build_mutation_preview(entry, site, preview_args)
        if assessor is not None:
            # The check reads the controller, so it takes a read slot like any read.
            gate = gate_for(controller_id, entry.product)
            async with gate.read(wait_budget=gate.settings.direct_call_wait_seconds, label=tool_name):
                manager = await _manager_for(factory, session, session_factory, controller_id, entry, binding, site)
                preview.payload.update(await _assess(assessor, manager, keyword, entry, args))
        if forced_preview:
            preview.confirmation["risk"] = entry.risk
            if entry.risk == RISK_ERASES_DATA:
                preview.confirmation["erases"] = True
            preview.confirmation["preview_token"] = preview_tokens.issue(
                digest, key_id=key_id, controller_id=controller_id
            )
            preview.confirmation["preview_token_expires_in_seconds"] = preview_tokens.ttl_seconds
        return preview

    bound = None
    if forced_preview:
        # Spent whatever happens next, so a refused or failed confirm needs a fresh preview.
        bound = preview_tokens.redeem(preview_token, digest, key_id=key_id)

    direct_adapter = DISPATCH_DIRECT_RESULT_ADAPTERS.get(tool_name)
    if direct_adapter is not None:
        handled, direct_result = direct_adapter(dict(args))
        if handled:
            return direct_result

    # The controller operation gate, outermost: a confirmed mutation holds the
    # controller application's write turn (one at a time, in request order),
    # anything else takes a read slot. Raises ControllerBusyError, with nothing
    # sent, when the turn does not come in time.
    gate = gate_for(controller_id, entry.product)
    enter = gate.write if action_kind == "mutation" else gate.read
    async with enter(wait_budget=gate.settings.direct_call_wait_seconds, label=tool_name):
        # Inside a held write the whole operation is bounded by what is left of
        # the write's hold budget; a no-op for reads.
        async with write_request_bound():
            manager = await _manager_for(factory, session, session_factory, controller_id, entry, binding, site)
            # The controller may have changed while this confirm waited for its turn;
            # a manager resolved after that change could reach another console.
            if bound is not None:
                preview_tokens.confirm_unchanged(bound)

            method = getattr(manager, binding.method, None)
            if method is None or not callable(method):
                raise DispatchEntryMissing(
                    f"manager '{binding.manager_attr}' has no callable method '{binding.method}' for tool '{tool_name}'"
                )

            if assessor is not None:
                await _assess(assessor, manager, keyword, entry, args)
            try:
                result = await _resolve_result(method(*positional, **keyword))
            except (*CORE_REFUSALS, *_EXPLAINED_READ_ERRORS) as e:
                if action_kind == "read":
                    raise ReadUnavailable(value_free_reason(str(e), entry.input_schema, args), cause=e) from None
                if assessor is None or not isinstance(e, CORE_REFUSALS):
                    raise
                # Core's own recheck refused: the controller changed after the check above.
                raise CoreRefusal(value_free_reason(str(e), entry.input_schema, args)) from None
            result_adapter = DISPATCH_RESULT_ADAPTERS.get(tool_name)
            if result_adapter is not None:
                result = result_adapter(result, dict(args), manager)
                result = await _resolve_result(result)
    if action_kind == "mutation" and (result is None or result is False):
        returned = "None" if result is None else "False"
        raise ValueError(f"tool '{tool_name}' reported failure (Core manager returned {returned})")
    return result
