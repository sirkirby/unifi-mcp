"""Read-only Network 11+ Matter and Thread REST resources."""

from __future__ import annotations

import logging
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from unifi_core.exceptions import UniFiAuthError, UniFiOperationError

from unifi_api.auth.middleware import require_scope
from unifi_api.auth.scopes import Scope
from unifi_api.graphql.pydantic_export import to_pydantic_model
from unifi_api.graphql.types.network.matter import MatterNode, ThreadNetwork
from unifi_api.routes.resources._common import require_capability, resolve_controller
from unifi_api.services.pagination import Cursor, InvalidCursor, paginate
from unifi_api.services.pydantic_models import Page

logger = logging.getLogger(__name__)
router = APIRouter()


def _thread_network_key(obj: dict[str, Any]) -> tuple[int, str]:
    return (0, str(obj.get("extended_pan_id") or obj.get("name") or ""))


def _matter_node_key(obj: dict[str, Any]) -> tuple[int, str]:
    node_id = obj.get("node_id")
    ident = str(node_id) if node_id is not None else str(obj.get("client_id") or "")
    return (0, ident)


def _decode_cursor(cursor: str | None) -> Cursor | None:
    if not cursor:
        return None
    try:
        return Cursor.decode(cursor)
    except InvalidCursor:
        raise HTTPException(status_code=400, detail="invalid cursor") from None


async def _fetch_matter_list(
    request: Request,
    controller: Any,
    site_id: str,
    method_name: str,
    label: str,
) -> list[dict[str, Any]]:
    require_capability(controller, "network")
    try:
        async with request.app.state.sessionmaker() as session:
            mgr = await request.app.state.manager_factory.get_domain_manager(
                session, controller.id, "network", "matter_manager", site=site_id
            )
            return list(await getattr(mgr, method_name)())
    except (UniFiAuthError, UniFiOperationError) as exc:
        logger.error("Failed to list %s: %s", label, type(exc).__name__)
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except Exception as exc:
        logger.error("Failed to list %s: %s", label, type(exc).__name__)
        raise HTTPException(status_code=502, detail=f"Failed to list {label} ({type(exc).__name__}).") from None


def _build_page(
    request: Request,
    records: list[dict[str, Any]],
    *,
    limit: int,
    cursor_obj: Cursor | None,
    key_fn: Callable[[dict[str, Any]], tuple[int, str]],
    model_cls: type[ThreadNetwork] | type[MatterNode],
) -> dict[str, Any]:
    page, next_cursor = paginate(records, limit=limit, cursor=cursor_obj, key_fn=key_fn)
    redact_sensitive = request.app.state.config.policy.response.redact_sensitive_fields
    return {
        "items": [model_cls.from_manager_output(item, redact_sensitive=redact_sensitive).to_dict() for item in page],
        "next_cursor": next_cursor.encode() if next_cursor else None,
        "render_hint": model_cls.render_hint("list"),
    }


@router.get(
    "/sites/{site_id}/thread-networks",
    response_model=Page[to_pydantic_model(ThreadNetwork)],
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=["network/matter"],
    description=(
        "List Thread networks detected by the Network 11+ console (session auth required). "
        "Commissioned Matter nodes link to Thread client records via thread_client_id "
        "(unifi_list_clients(filter_type='thread'))."
    ),
)
async def list_thread_networks(
    request: Request,
    site_id: str,
    controller=Depends(resolve_controller),
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None),
) -> dict[str, Any]:
    cursor_obj = _decode_cursor(cursor)
    records = await _fetch_matter_list(request, controller, site_id, "list_thread_networks", "Thread networks")
    return _build_page(
        request,
        records,
        limit=limit,
        cursor_obj=cursor_obj,
        key_fn=_thread_network_key,
        model_cls=ThreadNetwork,
    )


@router.get(
    "/sites/{site_id}/matter/nodes",
    response_model=Page[to_pydantic_model(MatterNode)],
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=["network/matter"],
    description=(
        "List Matter nodes commissioned through the Network 11+ console (session auth required; "
        "setup/pairing codes are never returned). thread_client_id links to the matching client "
        "record retrieved via unifi_list_clients(filter_type='thread')."
    ),
)
async def list_matter_nodes(
    request: Request,
    site_id: str,
    controller=Depends(resolve_controller),
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None),
) -> dict[str, Any]:
    cursor_obj = _decode_cursor(cursor)
    records = await _fetch_matter_list(request, controller, site_id, "list_matter_nodes", "Matter nodes")
    return _build_page(
        request,
        records,
        limit=limit,
        cursor_obj=cursor_obj,
        key_fn=_matter_node_key,
        model_cls=MatterNode,
    )
