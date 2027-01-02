"""GET /v1/sites/{site_id}/visitors[/{visitor_id}] — access visitors.

VisitorManager.get_visitor raises UniFiNotFoundError on miss → 404.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from unifi_core.exceptions import UniFiAuthError, UniFiNotFoundError

from unifi_api.auth.middleware import require_scope
from unifi_api.auth.scopes import Scope
from unifi_api.routes.resources._common import (
    require_capability,
    resolve_controller,
)
from unifi_api.routes.resources.access.doors import _maybe_set_site
from unifi_api.services.managers import ControllerLoginRefused
from unifi_api.services.pagination import Cursor, InvalidCursor, paginate
from unifi_api.services.read_errors import ACCESS_TOKEN_NEEDED

router = APIRouter()


def _visitor_key(obj) -> tuple:
    """Sort by (created_at, id) — visitor lists are time-oriented."""
    raw = obj if isinstance(obj, dict) else getattr(obj, "raw", {}) or {}
    return (raw.get("created_at") or 0, raw.get("id") or raw.get("unique_id") or raw.get("_id") or "")


def _decode_cursor(cursor: str | None) -> Cursor | None:
    if not cursor:
        return None
    try:
        return Cursor.decode(cursor)
    except InvalidCursor:
        raise HTTPException(status_code=400, detail="invalid cursor")


@asynccontextmanager
async def _needs_token(controller_id: str) -> AsyncIterator[None]:
    """Around a visitor read, which only an Access API token can do, and around the connection it needs."""
    try:
        yield
    except (UniFiAuthError, ControllerLoginRefused):
        raise HTTPException(
            status_code=501,
            detail={
                "kind": "api_key_required",
                "missing": "controller_access_api_token",
                "controller": controller_id,
                "hint": ACCESS_TOKEN_NEEDED,
            },
        ) from None


@router.get(
    "/sites/{site_id}/visitors",
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=["access/visitors"],
    description=(
        "List UniFi Access Developer API visitors. Returned UUIDs are scoped to the Access Developer API "
        "visitor family and must not be passed to other Access user or credential operations."
    ),
)
async def list_visitors(
    request: Request,
    site_id: str,
    controller=Depends(resolve_controller),
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None),
) -> dict:
    require_capability(controller, "access")
    factory = request.app.state.manager_factory
    sm = request.app.state.sessionmaker
    async with _needs_token(controller.id), sm() as session:
        mgr = await factory.get_domain_manager(
            session,
            controller.id,
            "access",
            "visitor_manager",
        )
        cm = await factory.get_connection_manager(session, controller.id, "access")
        await _maybe_set_site(cm, site_id)
        items = await mgr.list_visitors()

    cursor_obj = _decode_cursor(cursor)
    page, next_cursor = paginate(
        list(items),
        limit=limit,
        cursor=cursor_obj,
        key_fn=_visitor_key,
    )
    type_registry = request.app.state.type_registry
    tool_type = type_registry.lookup_tool("access_list_visitors")
    if tool_type is not None:
        type_class, kind = tool_type
        items = [type_class.from_manager_output(v).to_dict() for v in page]
        hint = type_class.render_hint(kind)
    else:
        registry = request.app.state.serializer_registry
        serializer = registry.serializer_for_tool("access_list_visitors")
        items = [serializer.serialize(v) for v in page]
        hint = registry.render_hint_for_tool("access_list_visitors")
    return {
        "items": items,
        "next_cursor": next_cursor.encode() if next_cursor else None,
        "render_hint": hint,
    }


@router.get(
    "/sites/{site_id}/visitors/{visitor_id}",
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=["access/visitors"],
    description=(
        "Get a UniFi Access Developer API visitor by a UUID returned from the visitor family. "
        "Do not pass IDs from other Access user or credential operations."
    ),
)
async def get_visitor(
    request: Request,
    site_id: str,
    visitor_id: str,
    controller=Depends(resolve_controller),
) -> dict:
    require_capability(controller, "access")
    factory = request.app.state.manager_factory
    sm = request.app.state.sessionmaker
    try:
        async with _needs_token(controller.id), sm() as session:
            mgr = await factory.get_domain_manager(
                session,
                controller.id,
                "access",
                "visitor_manager",
            )
            cm = await factory.get_connection_manager(session, controller.id, "access")
            await _maybe_set_site(cm, site_id)
            visitor = await mgr.get_visitor(visitor_id)
    except UniFiNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    type_registry = request.app.state.type_registry
    tool_type = type_registry.lookup_tool("access_get_visitor")
    if tool_type is not None:
        type_class, kind = tool_type
        data = type_class.from_manager_output(visitor).to_dict()
        hint = type_class.render_hint(kind)
    else:
        registry = request.app.state.serializer_registry
        serializer = registry.serializer_for_tool("access_get_visitor")
        data = serializer.serialize(visitor)
        hint = registry.render_hint_for_tool("access_get_visitor")
    return {
        "data": data,
        "render_hint": hint,
    }
