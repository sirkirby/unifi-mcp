"""Permissioned FastMCP tool decorator.

Wraps ``@server.tool()`` with auth and policy enforcement from
``unifi_core.permission``.
"""

from __future__ import annotations

import inspect
from functools import wraps
from typing import Annotated, Any, Callable

from pydantic import Field
from unifi_core.jobs import current_job_id
from unifi_core.permission import _infer_input_schema
from unifi_core.policy_gate import (
    FORCED_PREVIEW_RISKS,
    RISK_CLASSES,
    RISK_ERASES_DATA,
    RISK_NONE,
    resolve_permission_mode,
)
from unifi_core.targeting import PreviewTokenStore as TargetedPreviewTokenStore
from unifi_core.targeting import TargetRefused, operation_for
from unifi_core.targeting import request_digest as targeted_request_digest

from unifi_mcp_shared.call_arguments import caller_supplied
from unifi_mcp_shared.console_targeting import (
    active_console_registry,
    add_console_property,
    current_target,
    targeting_tool_decorator,
)
from unifi_mcp_shared.effect_limit import (
    EFFECT_LIMIT_VAR,
    LIMIT_MEANING,
    OVER_LIMIT,
    effect_limit,
    limit_denial,
    within_limit,
)
from unifi_mcp_shared.metadata import tool_title_from_name
from unifi_mcp_shared.output_schema import apply_unifi_tool_response_signature, get_unifi_tool_response_output_schema
from unifi_mcp_shared.preview_token import (
    PREVIEW_REFUSAL_CODE,
    PREVIEW_TOKEN_ARGUMENT,
    PREVIEW_TOKEN_DESCRIPTION,
    PreviewTokenStore,
    add_preview_token_property,
    check_preview_token_settings,
    preview_token_required,
    preview_token_ttl_seconds,
    request_digest,
    set_preview_token_mode,
    takes_preview_token,
)
from unifi_mcp_shared.tool_effect import tool_effect
from unifi_mcp_shared.tool_gate import (
    MUTATING_ACTIONS,
    GateProvider,
    admission_tool_decorator,
    gating_tool_decorator,
    make_call_classifier,
)
from unifi_mcp_shared.tool_index import normalize_tool_annotations

# Registration kwargs this package understands and FastMCP does not.
_PROJECT_TOOL_KWARGS = (
    "permission_category",
    "permission_action",
    "risk",
    "destructive_inputs",
    "auth",
    "input_schema",
    "output_schema",
)

# Tools that accept ``preview_token`` in this process, for StrictKwargFastMCP.
_preview_token_tools: set[str] = set()


def preview_token_tools() -> frozenset[str]:
    """Names of the tools registered to take a ``preview_token`` argument."""
    return frozenset(_preview_token_tools)


def _add_preview_token_parameter(signature: inspect.Signature) -> inspect.Signature:
    """Return *signature* with an optional keyword-only ``preview_token`` parameter."""
    params = list(signature.parameters.values())
    token_param = inspect.Parameter(
        PREVIEW_TOKEN_ARGUMENT,
        inspect.Parameter.KEYWORD_ONLY,
        default=None,
        annotation=Annotated[str | None, Field(description=PREVIEW_TOKEN_DESCRIPTION)],
    )
    index = next((i for i, p in enumerate(params) if p.kind is inspect.Parameter.VAR_KEYWORD), len(params))
    params.insert(index, token_param)
    return signature.replace(parameters=params)


def require_policy_check_for_mutating_tool(
    tool_name: str,
    category: str | None,
    action: str | None,
    annotations: dict[str, Any] | None,
) -> bool:
    """Refuse to register a tool that could change state without a policy check.

    A tool is policy-checked only when it declares both ``permission_category``
    and ``permission_action``. Any other tool is only allowed when it is
    annotated ``readOnlyHint=True``; a missing annotation counts as not
    read-only, matching the MCP default. Such a tool may still declare
    ``permission_action="read"`` on its own, which is what console targeting
    reads; no other action is accepted without a category.

    Returns:
        True if the tool is policy-checked.

    Raises:
        ValueError: If the tool is not policy-checked and not annotated read-only.
    """
    if category and action:
        return True
    if action is not None and str(action).lower() != "read":
        raise ValueError(
            f"Tool {tool_name!r} declares permission_action={action!r} without a permission_category; "
            "a tool that can change state declares both"
        )
    if (annotations or {}).get("readOnlyHint") is not True:
        raise ValueError(
            f"Tool {tool_name!r} is not annotated readOnlyHint=True, so it must declare both "
            "permission_category and permission_action"
        )
    return False


def validate_destructive_inputs(tool_name: str, destructive_inputs: Any, risk: str | None) -> bool:
    """Refuse ``destructive_inputs`` where it cannot mean anything. Returns the flag.

    ``destructive_inputs=True`` marks a routine (``risk="none"``) write tool whose
    core refuses some inputs unless the category's destructive gate is open, such
    as a retention change that would prune backups. The tool itself is never
    gated; the flag only makes the gate's variables valid at startup and lists
    them on the tool's index entry. An ``erases_data`` tool already carries the
    gate, and a ``reachability`` tool does not use it.

    Raises:
        ValueError: If the flag is not a bool or the tool does not declare ``risk="none"``.
    """
    if destructive_inputs is None or destructive_inputs is False:
        return False
    if destructive_inputs is not True:
        raise ValueError(f"Tool {tool_name!r} declares destructive_inputs={destructive_inputs!r}; use True or omit it")
    if risk != RISK_NONE:
        raise ValueError(
            f"Tool {tool_name!r} declares destructive_inputs=True, so it must declare risk={RISK_NONE!r} (got {risk!r})"
        )
    return True


def validate_risk_declaration(
    tool_name: str,
    risk: str | None,
    action: str | None,
    annotations: dict[str, Any] | None,
    parameter_names: Any,
) -> str | None:
    """Refuse a risk class the tool cannot honor. Returns the risk, or None when none is declared.

    Risk classes describe write tools, so any declared class, ``none``
    included, needs a ``create``, ``update`` or ``delete`` permission_action.
    Anything else (a typo such as ``udpate``) would be scheduled as a read and
    skip exclusive write scheduling. ``erases_data`` and ``reachability`` also
    force a preview before every confirmed call, so the tool must take
    ``confirm`` and be annotated ``destructiveHint=True``.

    Raises:
        ValueError: If the risk class is unknown or the tool lacks what it requires.
    """
    if risk is None:
        return None
    if risk not in RISK_CLASSES:
        raise ValueError(f"Tool {tool_name!r} declares unknown risk {risk!r}; use one of {sorted(RISK_CLASSES)}")
    is_write = isinstance(action, str) and action.lower() in MUTATING_ACTIONS
    if risk == RISK_NONE:
        if not is_write:
            raise ValueError(
                f"Tool {tool_name!r} declares risk={risk!r}, so it must declare a create, update or delete "
                f"permission_action (got {action!r})"
            )
        return risk
    problems = []
    if not is_write:
        problems.append(f"declare a create, update or delete permission_action (got {action!r})")
    if "confirm" not in parameter_names:
        problems.append("take a confirm parameter")
    if (annotations or {}).get("destructiveHint") is not True:
        problems.append("be annotated destructiveHint=True")
    if problems:
        raise ValueError(f"Tool {tool_name!r} declares risk={risk!r}, so it must {', '.join(problems)}")
    return risk


def create_import_time_tool_decorator(original_tool_decorator: Callable, *, logger: Any) -> Callable:
    """Create the stand-in ``server.tool`` used until main.py installs ``permissioned_tool``.

    Tool modules can be imported without main.py (tests, tooling), so this accepts
    the project-level kwargs FastMCP does not understand (the permission kwargs,
    ``input_schema`` and ``output_schema``) and drops them before registering. It cannot check a policy
    gate, so a tool that declares ``permission_category`` and ``permission_action``
    is registered with MCP fail-closed: calls return a denial instead of running
    ungated. The function is returned undecorated, so direct calls from tests are
    unaffected.
    """

    def placeholder_tool(*d_args, **d_kwargs):
        category = d_kwargs.get("permission_category")
        action = d_kwargs.get("permission_action")
        for key in _PROJECT_TOOL_KWARGS:
            d_kwargs.pop(key, None)

        def decorator(func):
            tool_name = d_kwargs.get("name") or (d_args[0] if d_args else None) or getattr(func, "__name__", "<tool>")
            annotations = normalize_tool_annotations(d_kwargs.get("annotations"))
            if not require_policy_check_for_mutating_tool(str(tool_name), category, action, annotations):
                return original_tool_decorator(*d_args, **d_kwargs)(func)

            logger.warning(
                "Tool %s was registered before the permission system was initialized; it will deny every call",
                tool_name,
            )

            @wraps(func)
            async def denied_func(*args, **kwargs):
                return {
                    "success": False,
                    "error": f"Tool {tool_name} is unavailable: it was registered before permissions were initialized.",
                }

            original_tool_decorator(*d_args, **d_kwargs)(denied_func)
            return func

        return decorator

    return placeholder_tool


def setup_permissioned_tool(
    *,
    server: Any,
    category_map: dict[str, str],
    server_prefix: str,
    register_tool_fn: Callable,
    diagnostics_enabled_fn: Callable[[], bool],
    wrap_tool_fn: Callable,
    logger: Any,
    gate_provider: GateProvider | None = None,
    connection_decorator: Callable[[Callable], Callable] | None = None,
) -> Callable:
    """One-call setup: create a permissioned_tool decorator and install it on *server*.

    This is a convenience wrapper around :func:`create_permissioned_tool` that also
    creates the ``PolicyGateChecker`` and replaces ``server.tool``.

    Returns the permissioned_tool decorator (also installed as ``server.tool``).
    """
    from unifi_core.policy_gate import PolicyGateChecker

    original = getattr(server, "_original_tool", server.tool)
    checker = PolicyGateChecker(server_prefix=server_prefix, category_map=category_map)
    pt = create_permissioned_tool(
        original_tool_decorator=original,
        policy_gate_checker=checker,
        server_prefix=server_prefix,
        register_tool_fn=register_tool_fn,
        diagnostics_enabled_fn=diagnostics_enabled_fn,
        wrap_tool_fn=wrap_tool_fn,
        logger=logger,
        gate_provider=gate_provider,
        connection_decorator=connection_decorator,
    )
    server.tool = pt  # type: ignore[assignment]
    return pt


def _deprecation(description: str) -> dict[str, str]:
    """What every answer of a deprecated tool carries, so nobody works around a refusal of a tool on its way out."""
    marker = "Deprecated: "
    if not description.startswith(marker):
        return {}
    return {"deprecated": " ".join(description.removeprefix(marker).split())}


def create_permissioned_tool(
    *,
    original_tool_decorator: Callable,
    policy_gate_checker: Any,
    server_prefix: str,
    register_tool_fn: Callable,
    diagnostics_enabled_fn: Callable[[], bool],
    wrap_tool_fn: Callable,
    logger: Any,
    gate_provider: GateProvider | None = None,
    connection_decorator: Callable[[Callable], Callable] | None = None,
) -> Callable:
    """Create a permissioned_tool decorator for a specific MCP server.

    Args:
        original_tool_decorator: The original FastMCP ``server.tool`` decorator.
        policy_gate_checker: A ``PolicyGateChecker`` instance for this server.
        server_prefix: The server prefix for permission mode resolution (e.g. "NETWORK").
        register_tool_fn: Function to register tool metadata in the tool index.
        diagnostics_enabled_fn: Callable returning whether diagnostics are enabled.
        wrap_tool_fn: Function to wrap a tool with diagnostics logging.
        logger: Logger instance for permission messages.
        gate_provider: Returns the controller's ``OperationGate`` (or ``None``
            while there is none, e.g. in setup mode). Every tool call then
            enters the gate as its outermost layer, as a write or a read (see
            ``unifi_mcp_shared.tool_gate``). Omitted, no tool is gated and
            calls behave as before; each still signals batch admission.
        connection_decorator: A ``tool(...)`` decorator transformer to apply
            inside the gate, such as an app's ``reconnecting_tool_decorator``
            (``lambda d: reconnecting_tool_decorator(d, connection_manager)``).
            Pass it here instead of pre-applying it to
            ``original_tool_decorator``, so a call takes its gate turn before
            it waits for the controller connection. A tool with a policy check
            connects only after that check and its preview-token check pass.

    Returns:
        A ``permissioned_tool`` decorator function that acts like ``@server.tool``.

    When preview tokens are enabled for *server_prefix* (see
    ``unifi_mcp_shared.preview_token``), every mutating tool with a ``confirm``
    parameter gains an optional ``preview_token`` argument, its preview
    responses carry a token, and ``confirm=true`` is refused without a token
    issued for the same arguments. The setting is read once, here, and logged at startup.

    A tool registered with ``risk="erases_data"`` or ``risk="reachability"``
    always takes a ``preview_token``, whatever that setting says: bypass mode
    never confirms it, ``confirm=true`` needs a token from its own preview,
    and a batch job cannot run it. ``erases_data`` also needs the destructive
    gate (``PolicyGateChecker.check_destructive``), checked before the preview.

    A policy-checked tool whose effect is over ``UNIFI_MAX_EFFECT`` is refused
    before its preview (see ``unifi_mcp_shared.effect_limit``). Every other tool
    must be annotated read-only to register at all, so none can be over it.
    """
    limit = effect_limit()
    if limit != "disrupt":
        logger.info("[policy] %s=%s: this server is set to %s", EFFECT_LIMIT_VAR, limit, LIMIT_MEANING[limit])
    check_preview_token_settings(server_prefix, logger)
    preview_tokens = PreviewTokenStore(preview_token_ttl_seconds()) if preview_token_required(server_prefix) else None
    set_preview_token_mode(preview_tokens is not None)
    # Tokens for risky tools: the server-wide store, or one of their own when that mode is off.
    token_store = preview_tokens if preview_tokens is not None else PreviewTokenStore(preview_token_ttl_seconds())
    # More than one console: every tool takes ``console``, resolved before anything else runs.
    console_registry = active_console_registry()
    multi_console = console_registry is not None and console_registry.mode == "multi"
    if multi_console:
        # Core's store, whose digests bind the console and site.
        token_store = TargetedPreviewTokenStore(preview_token_ttl_seconds())

    def tool_operation(tool_name: str, action: str | None, risk: str | None) -> str:
        """Read or write, from the declared classification. Refuses an undeclared tool when targeting."""
        declared = action.lower() if isinstance(action, str) else action
        if not multi_console:
            # One console: classification is unchanged, and nothing is targeted.
            return "write" if isinstance(declared, str) and declared in MUTATING_ACTIONS else "read"
        try:
            return operation_for(declared, risk)
        except TargetRefused:
            raise ValueError(
                f"Tool {tool_name!r} declares no read, create, update or delete permission_action; with more "
                "than one console configured every tool must declare one (permission_action='read' for a tool "
                "that only reads)"
            ) from None

    def registrar(
        tool_name: str, classify: Callable[[dict[str, Any]], Any], operation: str, *, connect: bool = True
    ) -> Callable:
        """The ``tool(...)`` decorator one tool registers through: target, gate, connection, then MCP.

        With no gate provider the tool still signals batch admission, or a
        batch's chained jobs would each wait for the one before to finish.
        Applied first, the targeting transformer runs outermost, so the gate
        and the connection wait see the call's console.
        """
        tool_decorator = original_tool_decorator
        if multi_console:
            tool_decorator = targeting_tool_decorator(
                tool_decorator,
                tool_name=tool_name,
                operation=operation,  # type: ignore[arg-type]
                registry=console_registry,  # type: ignore[arg-type]
            )
        if gate_provider is not None:
            tool_decorator = gating_tool_decorator(
                tool_decorator, tool_name=tool_name, gate_provider=gate_provider, classify=classify
            )
        else:
            tool_decorator = admission_tool_decorator(tool_decorator, tool_name=tool_name)
        if connect and connection_decorator is not None:
            tool_decorator = connection_decorator(tool_decorator)
        return tool_decorator

    def connected(func: Callable, d_args: tuple, d_kwargs: dict) -> Callable:
        """*func* behind the connection transformer, for a gated tool to call once its own checks pass.

        A policy, batch or preview-token refusal then never waits for, or
        opens, a connection to the console.
        """
        if connection_decorator is None:
            return func
        wrapped: list[Callable] = []

        def capture(*_args: Any, **_kwargs: Any) -> Callable:
            def register(target: Callable) -> Callable:
                wrapped.append(target)
                return target

            return register

        connection_decorator(capture)(*d_args, **d_kwargs)(func)
        return wrapped[0]

    def permissioned_tool(*d_args, **d_kwargs):
        """Decorator that registers the tool and checks policy gates at call time."""

        tool_name = d_kwargs.get("name") if d_kwargs.get("name") else (d_args[0] if d_args else None)

        category = d_kwargs.pop("permission_category", None)
        action = d_kwargs.pop("permission_action", None)
        risk = d_kwargs.pop("risk", None)
        destructive_inputs = d_kwargs.pop("destructive_inputs", None)
        auth_method = d_kwargs.pop("auth", None)

        # Default to local_only when auth is not specified (backward compatible)
        resolved_auth = auth_method if auth_method else "local_only"
        if resolved_auth not in {"local_only", "api_key_only", "either", "both"}:
            raise ValueError("Invalid tool authentication requirement")

        def decorator(func):
            """Inner decorator that always registers the tool with MCP."""
            nonlocal category, action, tool_name

            if not tool_name:
                tool_name = getattr(func, "__name__", "<unknown>")

            description = d_kwargs.get("description", "")
            title = d_kwargs.get("title") or tool_title_from_name(str(tool_name))
            d_kwargs["title"] = title
            input_schema = d_kwargs.pop("input_schema", None)
            output_schema = d_kwargs.pop("output_schema", None)
            annotations = normalize_tool_annotations(d_kwargs.get("annotations"))
            if output_schema is None:
                output_schema = get_unifi_tool_response_output_schema()
            if d_kwargs.get("structured_output") is None:
                d_kwargs["structured_output"] = True

            # If no explicit input_schema, try to infer from function annotations
            if input_schema is None:
                input_schema = _infer_input_schema(func, tool_name, logger)

            # Fast path: read-only tool with no permission category, just register.
            if not require_policy_check_for_mutating_tool(str(tool_name), category, action, annotations):
                validate_risk_declaration(str(tool_name), risk, None, annotations, ())
                validate_destructive_inputs(str(tool_name), destructive_inputs, risk)
                operation = tool_operation(str(tool_name), action, None)
                declared = {"permission_action": action} if action is not None else {}
                if multi_console:
                    input_schema = add_console_property(input_schema, console_registry, operation)  # type: ignore[arg-type]
                register_tool_fn(
                    name=tool_name,
                    title=title,
                    description=description,
                    input_schema=input_schema,
                    output_schema=output_schema,
                    auth_method=resolved_auth,
                    annotations=annotations,
                    **declared,
                )
                wrapped = (
                    wrap_tool_fn(func, tool_name or getattr(func, "__name__", "<tool>"))
                    if diagnostics_enabled_fn()
                    else func
                )
                wrapped = apply_unifi_tool_response_signature(wrapped)
                read_only = make_call_classifier(action=None, parameters=None, bypass_mode=lambda: False)
                return registrar(str(tool_name), read_only, operation)(*d_args, **d_kwargs)(wrapped)

            func_sig = inspect.signature(func)
            validate_risk_declaration(str(tool_name), risk, action, annotations, func_sig.parameters)
            run = connected(func, d_args, d_kwargs)
            gated_inputs = validate_destructive_inputs(str(tool_name), destructive_inputs, risk)
            operation = tool_operation(str(tool_name), action, risk)
            if multi_console and operation == "write" and "confirm" not in func_sig.parameters:
                # Without confirm there is no preview to bind to a console, so it could not be forced.
                raise ValueError(
                    f"Tool {tool_name!r} declares permission_action={action!r} but takes no confirm parameter; "
                    "with more than one console every write must preview first."
                )
            # With more than one console, every write follows its own preview, so the
            # confirmed call lands on the console and site the preview showed.
            forced_preview = risk in FORCED_PREVIEW_RISKS or (
                multi_console and operation == "write" and "confirm" in func_sig.parameters
            )
            erases_data = risk == RISK_ERASES_DATA
            uses_preview_token = forced_preview or (
                preview_tokens is not None and takes_preview_token(action, func_sig.parameters)
            )
            if uses_preview_token:
                _preview_token_tools.add(str(tool_name))
                input_schema = add_preview_token_property(input_schema)
            if multi_console:
                input_schema = add_console_property(input_schema, console_registry, operation)  # type: ignore[arg-type]
            risk_metadata: dict[str, Any] = {}
            if risk is not None:
                risk_metadata["risk"] = risk
            if erases_data or gated_inputs:
                risk_metadata["destructive_gate"] = policy_gate_checker.destructive_env_var_names(category)

            deprecation = _deprecation(description)
            effect = tool_effect(annotations, action, risk)
            over_limit = not within_limit(effect, limit)

            def allowed() -> bool:
                if over_limit or not policy_gate_checker.check(category, action):
                    return False
                return not erases_data or policy_gate_checker.check_destructive(category)

            # ALWAYS register in tool index (for discovery)
            register_tool_fn(
                name=tool_name,
                title=title,
                description=description,
                input_schema=input_schema,
                output_schema=output_schema,
                auth_method=resolved_auth,
                annotations=annotations,
                permission_category=category,
                permission_action=action,
                **risk_metadata,
            )

            # Wrap function with policy gate + bypass injection
            @wraps(func)
            async def gated_func(*args, **kwargs):
                answer = await checked_call(*args, **kwargs)
                return {**deprecation, **answer} if deprecation and isinstance(answer, dict) else answer

            async def checked_call(*args, **kwargs):
                # 1. The server's limit, then the policy gates, at call time
                if over_limit:
                    return {
                        "success": False,
                        "refused": OVER_LIMIT,
                        "error": limit_denial(str(tool_name), effect, limit),
                        **({} if effect == "read" else {"mutation_applied": False}),
                    }
                if not policy_gate_checker.check(category, action):
                    return {
                        "success": False,
                        "error": policy_gate_checker.denial_message(category, action),
                    }
                # A data-erasing tool also needs the destructive gate, before its preview.
                if erases_data and not policy_gate_checker.check_destructive(category):
                    return {
                        "success": False,
                        "error": policy_gate_checker.destructive_denial_message(category),
                    }
                # A batch job cannot carry a token from the tool's own preview.
                if forced_preview and current_job_id() is not None:
                    return {
                        "success": False,
                        "error": (
                            f"{tool_name} cannot run in a batch: it needs a preview_token from its own preview. "
                            "Call it directly with confirm=false, then repeat the same arguments with "
                            "confirm=true and the preview_token from that response."
                        ),
                    }

                token = kwargs.pop(PREVIEW_TOKEN_ARGUMENT, None) if uses_preview_token else None

                # 2. Bypass injection — only for mutation actions with confirm param,
                #    and never for a tool whose risk class forces a preview.
                #    Only inject if the caller didn't provide confirm. Over MCP the
                #    kwargs always carry confirm (FastMCP fills defaults), so ask
                #    which arguments the caller actually sent.
                mode = None
                if action.lower() != "read":
                    mode = resolve_permission_mode(server_prefix)
                    if mode == "bypass" and not forced_preview:
                        if "confirm" in func_sig.parameters and not caller_supplied("confirm", kwargs):
                            kwargs["confirm"] = True

                # 3. Preview tokens. Bypass mode skips previews by design, so it skips tokens too,
                #    except for a tool whose risk class forces a preview.
                if uses_preview_token and (mode != "bypass" or forced_preview):
                    return await _call_with_preview_token(args, kwargs, token)

                return await run(*args, **kwargs)

            async def _call_with_preview_token(args: tuple, kwargs: dict, token: Any) -> Any:
                try:
                    bound = func_sig.bind(*args, **kwargs)
                except TypeError:
                    return {"success": False, "error": f"Failed to run {tool_name}: invalid arguments."}
                bound.apply_defaults()
                if multi_console:
                    # Bound to the console and site this call resolved to.
                    if current_target() is None:
                        return {"success": False, "error": f"Failed to run {tool_name}: no console was resolved."}
                    try:
                        digest = targeted_request_digest(str(tool_name), bound.arguments, target=current_target())
                    except ValueError:
                        return {"success": False, "error": f"Failed to run {tool_name}: invalid arguments."}
                else:
                    digest = request_digest(str(tool_name), bound.arguments)

                if bound.arguments.get("confirm"):
                    if not isinstance(token, str) or not token:
                        return {
                            "success": False,
                            "error": (
                                f"Failed to execute {tool_name}: "
                                + ("this tool" if forced_preview else "this server")
                                + " requires a preview_token. "
                                "Call it with confirm=false first, then repeat the same arguments with "
                                "confirm=true and the preview_token from that response."
                            ),
                            "refused": PREVIEW_REFUSAL_CODE,
                            "mutation_applied": False,
                        }
                    reason = token_store.redeem(token, digest)
                    if reason is not None:
                        return {
                            "success": False,
                            "error": (
                                f"Failed to execute {tool_name}: the preview_token was refused because {reason}. "
                                "Request a new preview with confirm=false."
                            ),
                            "refused": PREVIEW_REFUSAL_CODE,
                            "mutation_applied": False,
                        }
                    return await run(*args, **kwargs)

                result = await run(*args, **kwargs)
                if isinstance(result, dict) and result.get("success") is True and result.get("requires_confirmation"):
                    result = {
                        **result,
                        PREVIEW_TOKEN_ARGUMENT: token_store.issue(digest),
                        "preview_token_expires_in": token_store.ttl_seconds,
                    }
                    if isinstance(result.get("message"), str):
                        result["message"] += " Send the preview_token from this response with confirm=true."
                return result

            if uses_preview_token:
                gated_func.__signature__ = _add_preview_token_parameter(func_sig)  # type: ignore[attr-defined]

            # Apply diagnostics wrapping if enabled
            wrapped = (
                wrap_tool_fn(gated_func, tool_name or getattr(func, "__name__", "<tool>"))
                if diagnostics_enabled_fn()
                else gated_func
            )
            wrapped = apply_unifi_tool_response_signature(wrapped)
            classify = make_call_classifier(
                action=action,
                parameters=func_sig.parameters,
                bypass_mode=lambda: not forced_preview and resolve_permission_mode(server_prefix) == "bypass",
                policy_allows=allowed,
            )

            # ALWAYS register with MCP
            return registrar(str(tool_name), classify, operation, connect=False)(*d_args, **d_kwargs)(wrapped)

        return decorator

    return permissioned_tool
