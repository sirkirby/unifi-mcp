"""Action endpoint: POST /v1/actions/{tool_name}."""

from __future__ import annotations

import inspect
from functools import lru_cache

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, ValidationError
from unifi_core.core_model import CoreModel, describe_validation_failure
from unifi_core.drive.managers.connection_manager import DriveWriteNotSent, DriveWriteOutcomeUnknown
from unifi_core.late_secrets import SecretNotReadError
from unifi_core.operation_gate import ControllerBusyError, WriteRequestTimeout
from unifi_core.redaction import collect_secret_values, redact_sensitive_fields, scrub_secret_values
from unifi_core.targeting import PREVIEW_REFUSAL_CODE

from unifi_api.auth.middleware import require_scope
from unifi_api.auth.scopes import Scope
from unifi_api.serializers._base import SerializerContractError
from unifi_api.serializers._registry import SerializerRegistryError
from unifi_api.services import actions as actions_svc
from unifi_api.services.action_results import ShapedReadResult
from unifi_api.services.audit import write_audit
from unifi_api.services.console_identity import controller_count
from unifi_api.services.controllers import ControllerNotFound, get_controller
from unifi_api.services.managers import ControllerConsoleRefused, ControllerLoginNotRead
from unifi_api.services.manifest import ToolNotFound
from unifi_api.services.preview_tokens import PreviewTokenRejected
from unifi_api.services.read_errors import ReadUnavailable

router = APIRouter()


@lru_cache(maxsize=None)
def _type_accepts_redact_sensitive(type_class: type) -> bool:
    """Whether a Strawberry type's ``from_manager_output`` takes the redaction flag.

    Only the few types with secret fields (WLAN, SNMP, credentials) accept
    ``redact_sensitive``; the rest keep a single-arg signature. Cached per
    class so the reflection runs once, not per request.
    """
    return "redact_sensitive" in inspect.signature(type_class.from_manager_output).parameters


def _coerce_list_result(result: object, tool_name: str, kind: str) -> list:
    """Normalize a list-kind tool's manager output to a bare list.

    Most list tools return a bare list. The Protect recognition list tools
    (``protect_list_known_faces``, ``protect_list_known_license_plates``) return
    a dict envelope — ``{<items_key>: [...], "count": int, "links": {...}}`` —
    because their MCP surface carries pagination links. The GraphQL and REST
    surfaces unwrap that envelope themselves; the action path normalizes it here
    so all three behave the same. The envelope always holds exactly one
    list-valued key alongside scalar/dict metadata, so that single list is the
    item payload. Anything else (wrong shape, ambiguous multi-list dict) trips
    the same contract error as before.
    """
    if isinstance(result, list):
        return result
    if isinstance(result, dict):
        list_values = [value for value in result.values() if isinstance(value, list)]
        if len(list_values) == 1:
            return list_values[0]
    raise SerializerContractError(
        f"tool '{tool_name}' declared kind={kind} but manager returned {type(result).__name__}"
    )


def _shape_shared_read_result(
    result: ShapedReadResult,
    *,
    tool_name: str,
    type_registry: object,
    redact_sensitive: bool,
) -> dict:
    """Preserve the action envelope while returning a Core-shaped read view."""
    payload = redact_sensitive_fields(result.payload, redact_sensitive=redact_sensitive)
    if payload.get("success") is False:
        return payload
    if result.data_key not in payload:
        raise SerializerContractError(f"tool '{tool_name}' shared read view omitted primary field '{result.data_key}'")
    tool_type = type_registry.lookup_tool(tool_name)
    if tool_type is None:
        raise SerializerContractError(f"tool '{tool_name}' shared read view has no registered render type")
    _, kind = tool_type
    data = payload[result.data_key]
    if kind in ("list", "timeseries", "event_log"):
        if not isinstance(data, list):
            raise SerializerContractError(
                f"tool '{tool_name}' declared kind={kind} but shared read view returned {type(data).__name__}"
            )
    elif not isinstance(data, dict):
        raise SerializerContractError(
            f"tool '{tool_name}' declared kind={kind} but shared read view returned {type(data).__name__}"
        )

    hint = {"kind": kind, **result.render_hint}
    projected_fields = payload.get("fields")
    if isinstance(projected_fields, str) and projected_fields.strip():
        selected = {field.strip() for field in projected_fields.split(",")}
        if hint.get("primary_key") not in selected:
            hint.pop("primary_key", None)
        if isinstance(hint.get("display_columns"), list):
            hint["display_columns"] = [field for field in hint["display_columns"] if field in selected]
        sort_field = str(hint.get("sort_default", "")).partition(":")[0]
        if sort_field and sort_field not in selected:
            hint.pop("sort_default", None)

    if isinstance(data, list) and data:
        # No rows show which fields exist, so an empty page keeps the full hint.
        item_fields = [set(item) for item in data if isinstance(item, dict)]
        available = set().union(*item_fields) if item_fields else set()
        guaranteed = set.intersection(*item_fields) if item_fields else set()
        if hint.get("primary_key") not in guaranteed:
            hint.pop("primary_key", None)
        if isinstance(hint.get("display_columns"), list):
            hint["display_columns"] = [field for field in hint["display_columns"] if field in available]
        sort_field = str(hint.get("sort_default", "")).partition(":")[0]
        if sort_field and sort_field not in available:
            hint.pop("sort_default", None)

    metadata = {key: value for key, value in payload.items() if key not in {"success", result.data_key}}
    shaped = {
        "success": True,
        "data": data,
        "render_hint": hint,
    }
    if metadata:
        shaped["meta"] = metadata
    return shaped


def _audit_detail(error: BaseException, args: dict) -> str:
    """Return ``str(error)`` with every secret-keyed request value scrubbed.

    The audit row is a durable sink. Core managers already scrub controller and
    transport errors, and ``_validate_action_args`` keeps the submitted value
    out of its own message, so nothing on either path is expected to carry a
    credential here. This stays as the last barrier for a translator or
    serializer message built somewhere else. A pydantic failure is described
    by field and problem, never by its ``str``, which quotes the input.
    """
    text = describe_validation_failure(error) if isinstance(error, ValidationError) else str(error)
    return scrub_secret_values(text, collect_secret_values(args))


async def _write_audit_row(sm, **fields) -> None:
    """Write one audit row in a short session of its own."""
    async with sm() as session:
        await write_audit(session, **fields)
        await session.commit()


class ActionIn(CoreModel):
    site: str = Field(description="Controller site to use for this action.")
    controller: str = Field(description="Registered controller identifier.")
    args: dict = Field(default_factory=dict, description="Arguments from the catalog entry's input schema.")
    confirm: bool = Field(
        default=False,
        description=(
            "For mutations, false validates and returns a non-mutating preview; true executes the action. "
            "Read actions execute regardless of this value."
        ),
    )
    preview_token: str | None = Field(
        default=None,
        description=(
            "Token from this action's preview. Required with confirm=true for actions whose catalog risk is "
            "erases_data or reachability; the controller, site and args must match the preview. Single use, "
            "expires after preview_token_expires_in_seconds. Ignored for other actions."
        ),
    )


@router.post(
    "/actions/{tool_name}",
    dependencies=[Depends(require_scope(Scope.WRITE))],
    summary="Preview or execute a catalog action",
    description=(
        "Read actions execute immediately. Mutations with `confirm=false` validate the request and return a "
        "non-mutating partial request preview with `requires_confirmation=true`; no mutation manager is invoked. "
        "It does not show freshly merged controller state. Send the same request with `confirm=true` to execute it; "
        "Manager-level validation runs during execution. Capability and argument checks apply to both paths.\n\n"
        "Actions with a catalog `risk` of `erases_data` or `reachability` must be previewed first: the preview "
        "returns a single-use `preview_token`, bound to the action, controller, site, args and API key, that the "
        "`confirm=true` request must send (428 without a valid one). A `reachability` preview reads the "
        "controller and carries core's `reachability` block; actions whose inputs core checks (a "
        "`destructive_gate` on a `none` action) run that check in the preview. Core's refusal returns 409 with its "
        "reason. An `erases_data` action is refused with 403, preview included, until its destructive gate is "
        "open: the first variable set among its catalog `destructive_gate` names "
        "(`UNIFI_POLICY_<SERVER>_<CATEGORY>_DESTRUCTIVE`, then `UNIFI_POLICY_<SERVER>_DESTRUCTIVE`) must be true."
    ),
)
async def post_action(request: Request, tool_name: str, body: ActionIn) -> dict:
    sm = request.app.state.sessionmaker
    factory = request.app.state.manager_factory
    registry = request.app.state.manifest_registry
    serializer_registry = request.app.state.serializer_registry
    type_registry = request.app.state.type_registry
    key_prefix = getattr(request.state, "api_key_prefix", "(unknown)")

    if registry.has(tool_name) and registry.resolve(tool_name).connection_kind != "controller":
        async with sm() as session:
            await write_audit(
                session,
                key_id_prefix=key_prefix,
                controller=None,
                target=tool_name,
                outcome="error",
                error_kind="account_target_required",
            )
            await session.commit()
        raise HTTPException(status_code=409, detail="Use the Site Manager account action endpoint for this operation.")

    if "include_sensitive" in body.args:
        return {"success": False, "error": actions_svc.INCLUDE_SENSITIVE_UNSUPPORTED_ERROR}

    async with sm() as session:
        # With more than one controller, every change confirms only with the
        # token from its own preview, so a preview for one controller is never
        # confirmed on another.
        several_controllers = await controller_count(session) > 1
        try:
            controller = await get_controller(session, body.controller)
        except ControllerNotFound:
            await write_audit(
                session,
                key_id_prefix=key_prefix,
                controller=None,
                target=tool_name,
                outcome="error",
                error_kind="controller_not_found",
            )
            await session.commit()
            raise HTTPException(status_code=404, detail="controller not found")

    # The session closes before the action waits for its gate turn: a queued
    # action holds no database connection. The manager lookup and the audit
    # row each open their own.
    controller_products = [p for p in controller.product_kinds.split(",") if p]
    try:
        result = await actions_svc.dispatch_action(
            registry=registry,
            factory=factory,
            session=None,
            session_factory=sm,
            tool_name=tool_name,
            controller_id=body.controller,
            controller_products=controller_products,
            site=body.site,
            args=body.args,
            confirm=body.confirm,
            preview_tokens=request.app.state.preview_tokens,
            preview_token=body.preview_token,
            key_id=key_prefix,
            every_change_needs_preview=several_controllers,
        )
        redact_sensitive = request.app.state.config.policy.response.redact_sensitive_fields
        if isinstance(result, actions_svc.MutationPreview):
            shaped = {
                **redact_sensitive_fields(result.payload, redact_sensitive=redact_sensitive),
                **result.confirmation,
            }
        elif isinstance(result, ShapedReadResult):
            shaped = _shape_shared_read_result(
                result,
                tool_name=tool_name,
                type_registry=type_registry,
                redact_sensitive=redact_sensitive,
            )
        elif (tool_type := type_registry.lookup_tool(tool_name)) is not None:
            # Phase 6 PR2 — read tool migrated to a Strawberry type. Shape
            # the manager output through Type.from_manager_output().to_dict()
            # and wrap with the same {"success", "data", "render_hint"}
            # envelope the dict-serializer used to produce.
            type_class, kind = tool_type
            hint = type_class.render_hint(kind)
            shape_kwargs = {"redact_sensitive": redact_sensitive} if _type_accepts_redact_sensitive(type_class) else {}
            if kind in ("list", "timeseries", "event_log"):
                items = _coerce_list_result(result, tool_name, kind)
                data = [type_class.from_manager_output(x, **shape_kwargs).to_dict() for x in items]
            else:
                data = type_class.from_manager_output(result, **shape_kwargs).to_dict()
            shaped = {"success": True, "data": data, "render_hint": hint}
        else:
            serializer = serializer_registry.serializer_for_tool(tool_name)
            shaped = serializer.serialize_action(result, tool_name=tool_name, redact_sensitive=redact_sensitive)
        outcome = "success" if shaped.get("success", True) else "error"
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome=outcome,
        )
        return shaped
    except ToolNotFound:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind="unknown_tool",
        )
        return {"success": False, "error": f"unknown tool: {tool_name}"}
    except actions_svc.ReadOnlyModeDenied as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="denied",
            error_kind="read_only_mode",
        )
        raise HTTPException(status_code=403, detail=str(e))
    except actions_svc.PolicyGateDenied as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="denied",
            error_kind="policy_gate",
        )
        raise HTTPException(status_code=403, detail=str(e))
    except actions_svc.DestructiveGateDenied as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="denied",
            error_kind="destructive_gate",
        )
        raise HTTPException(status_code=403, detail=str(e))
    except PreviewTokenRejected as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="denied",
            error_kind="preview_token",
        )
        # The targeting contract's refusal: nothing was sent, so nothing changed.
        raise HTTPException(
            status_code=428,
            detail={
                "kind": PREVIEW_REFUSAL_CODE,
                "refused": PREVIEW_REFUSAL_CODE,
                "mutation_applied": False,
                "message": str(e),
            },
        )
    except actions_svc.CoreRefusal as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="denied",
            error_kind="core_refusal",
            detail=_audit_detail(e, body.args),
        )
        raise HTTPException(status_code=409, detail={"kind": "core_refusal", "message": str(e)})
    except ControllerConsoleRefused as e:
        # Nothing was sent: the console is not the one recorded for this controller.
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind="console_not_confirmed",
        )
        raise HTTPException(status_code=409, detail={"kind": "console_not_confirmed", "message": str(e)})
    except (ControllerLoginNotRead, SecretNotReadError) as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind="login_not_read",
        )
        raise HTTPException(status_code=503, detail={"kind": "login_not_read", "message": str(e)})
    except ControllerBusyError as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind="controller_busy",
        )
        raise HTTPException(
            status_code=503,
            detail={"kind": "controller_busy", "reason": e.reason, "message": str(e)},
            headers={"Retry-After": str(e.retry_after)},
        )
    except WriteRequestTimeout as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind="write_request_timeout",
        )
        # Fixed text. Refused before sending, the change certainly was not
        # applied; cut off mid-flight, it may or may not have reached the controller.
        return {
            "success": False,
            "error": f"Failed to execute action: {e}",
            "mutation_applied": None if e.request_sent else False,
        }
    except (DriveWriteNotSent, DriveWriteOutcomeUnknown) as e:
        not_sent = isinstance(e, DriveWriteNotSent)
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind="write_not_sent" if not_sent else "write_outcome_unknown",
        )
        # Drive's text is fixed: method, request path and the outcome, never the NAS
        # address or the request body. Not sent, nothing changed; sent and never
        # answered, the change may be live, so it is never reported as a success.
        return {
            "success": False,
            "error": f"Failed to execute action: {e}",
            "mutation_applied": False if not_sent else None,
        }
    except ReadUnavailable as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind=e.error_kind,
            detail=_audit_detail(e, body.args),
        )
        return {"success": False, "error": f"Failed to execute action: {e}"}
    except actions_svc.CapabilityMismatch:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind="capability_mismatch",
        )
        return {
            "success": False,
            "error": "Failed to execute action: controller does not support this tool product.",
        }
    except SerializerContractError as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind="serializer_contract",
            detail=_audit_detail(e, body.args),
        )
        raise HTTPException(
            status_code=500,
            detail={
                "kind": "serializer_contract_error",
                "tool": tool_name,
                "detail": "Failed to serialize action result. Contact the server administrator.",
            },
        )
    except SerializerRegistryError as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind="serializer_missing",
            detail=_audit_detail(e, body.args),
        )
        raise HTTPException(
            status_code=500,
            detail={
                "kind": "serializer_missing",
                "tool": tool_name,
                "detail": "Action serializer is unavailable. Contact the server administrator.",
            },
        )
    except Exception as e:
        await _write_audit_row(
            sm,
            key_id_prefix=key_prefix,
            controller=body.controller,
            target=tool_name,
            outcome="error",
            error_kind=type(e).__name__,
            detail=_audit_detail(e, body.args),
        )
        return {"success": False, "error": "Failed to execute action. Check the server audit log for details."}
