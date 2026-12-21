"""Access events + activity-summary read endpoints.

Four endpoint families collected here:

- ``GET /access/events``               → ``access_list_events`` (EVENT_LOG)
- ``GET /access/events/{event_id}``    → ``access_get_event`` (DETAIL)
- ``GET /access/recent-events``        → ``access_recent_events`` (buffer
  snapshot — wraps the manager's in-memory ring buffer in the same shape
  as protect's ``/recent-events``)
- ``GET /access/activity-summary``     → ``access_get_activity_summary``
  (DETAIL — passes the histogram payload through ``ActivitySummarySerializer``)

The ``/access/...`` prefix is in the URL path, not a router prefix — so each
@router.get registers the full path. This disambiguates from network's
capability-aware ``/events`` dispatcher (PR2) and protect's ``/events``
(PR3 Cluster 2).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from unifi_core.exceptions import UniFiNotFoundError

from unifi_api.auth.middleware import require_scope
from unifi_api.auth.scopes import Scope
from unifi_api.routes.resources._common import (
    require_capability,
    resolve_controller,
)
from unifi_api.services.access_event_key import (
    InvalidAccessEventCursor,
    InvalidAccessEventTopic,
    event_sort_key,
    paginate_access_events,
    validate_access_event_topic,
)

router = APIRouter()


def _event_key(obj) -> tuple:
    """Sort by the canonical Access event key — newest first via the manifest's
    ``sort_default = "timestamp:desc"``.

    Uses the same key as the GraphQL resolver. Reading ``timestamp`` straight
    off the raw row put a bare ``0`` next to a string for system-log rows,
    which raises ``TypeError`` inside ``sorted()`` as soon as the two shapes
    meet and takes ``GET /access/events`` down.
    """
    # Do NOT fall back to {}: that keyed every non-dict, non-.raw row to the
    # same constant, so paginate()'s strict `<` window dropped all of them from
    # page 2 - the exact collapse this key exists to prevent. Passing the object
    # through lets event_sort_key read it via getattr, matching the GraphQL side.
    raw = obj
    if not isinstance(obj, dict):
        wrapped = getattr(obj, "raw", None)
        if isinstance(wrapped, dict):
            raw = wrapped
    return event_sort_key(raw)


async def _maybe_set_site(cm, site_id: str) -> None:
    """Access is single-controller-no-site; set_site is a no-op when absent."""
    set_site = getattr(cm, "set_site", None)
    if set_site is None:
        return
    if getattr(cm, "site", None) != site_id:
        await set_site(site_id)


@router.get(
    "/sites/{site_id}/access/events",
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=["access/events"],
)
async def list_access_events(
    request: Request,
    site_id: str,
    controller=Depends(resolve_controller),
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None),
    topic: str = Query(
        "admin",
        description=(
            "Access system-log topic: unlocks, access_denial, ring, updates, critical, "
            "admin, or admin_activity. Door history is under unlocks."
        ),
    ),
) -> dict:
    require_capability(controller, "access")
    try:
        topic = validate_access_event_topic(topic)
    except InvalidAccessEventTopic as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    factory = request.app.state.manager_factory
    sm = request.app.state.sessionmaker
    async with sm() as session:
        mgr = await factory.get_domain_manager(
            session,
            controller.id,
            "access",
            "event_manager",
        )
        cm = await factory.get_connection_manager(session, controller.id, "access")
        await _maybe_set_site(cm, site_id)
        all_events = await mgr.list_events(topic=topic, limit=max(limit, 100))

    try:
        page, next_cursor = paginate_access_events(
            list(all_events),
            limit=limit,
            cursor=cursor,
            key_fn=_event_key,
            topic=topic,
        )
    except InvalidAccessEventCursor as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    type_registry = request.app.state.type_registry
    tool_type = type_registry.lookup_tool("access_list_events")
    if tool_type is not None:
        type_class, kind = tool_type
        items = [type_class.from_manager_output(e).to_dict() for e in page]
        hint = type_class.render_hint(kind)
    else:
        registry = request.app.state.serializer_registry
        serializer = registry.serializer_for_tool("access_list_events")
        items = [serializer.serialize(e) for e in page]
        hint = registry.render_hint_for_tool("access_list_events")
    return {
        "items": items,
        "next_cursor": next_cursor,
        "render_hint": hint,
    }


@router.get(
    "/sites/{site_id}/access/events/{event_id}",
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=["access/events"],
)
async def get_access_event(
    request: Request,
    site_id: str,
    event_id: str,
    controller=Depends(resolve_controller),
) -> dict:
    require_capability(controller, "access")
    factory = request.app.state.manager_factory
    sm = request.app.state.sessionmaker
    try:
        async with sm() as session:
            mgr = await factory.get_domain_manager(
                session,
                controller.id,
                "access",
                "event_manager",
            )
            cm = await factory.get_connection_manager(session, controller.id, "access")
            await _maybe_set_site(cm, site_id)
            event = await mgr.get_event(event_id)
    except UniFiNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    type_registry = request.app.state.type_registry
    tool_type = type_registry.lookup_tool("access_get_event")
    if tool_type is not None:
        type_class, kind = tool_type
        data = type_class.from_manager_output(event).to_dict()
        hint = type_class.render_hint(kind)
    else:
        registry = request.app.state.serializer_registry
        serializer = registry.serializer_for_tool("access_get_event")
        data = serializer.serialize(event)
        hint = registry.render_hint_for_tool("access_get_event")
    return {
        "data": data,
        "render_hint": hint,
    }


@router.get(
    "/sites/{site_id}/access/recent-events",
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=["access/events"],
)
async def recent_access_events(
    request: Request,
    site_id: str,
    controller=Depends(resolve_controller),
    event_type: str | None = Query(None),
    door_id: str | None = Query(None),
    limit: int | None = Query(None, ge=1, le=500),
) -> dict:
    """Return a snapshot of the websocket ring buffer.

    Differs from the SSE stream at ``/v1/streams/access/events``: this is
    a buffer-snapshot REST surface, not a tailing stream. Mirrors PR3's
    protect ``/recent-events`` shape: ``{events, count, source, buffer_size}``.
    ``EventManager.get_recent_from_buffer`` is synchronous (in-memory ring
    buffer read).

    Only the Access API key feeds the buffer. Without that connection, and with
    nothing unexpired buffered, the answer is 501 ``api_key_required`` rather
    than an empty list that reads as no activity.
    """
    require_capability(controller, "access")
    factory = request.app.state.manager_factory
    sm = request.app.state.sessionmaker
    async with sm() as session:
        mgr = await factory.get_domain_manager(
            session,
            controller.id,
            "access",
            "event_manager",
        )
        cm = await factory.get_connection_manager(session, controller.id, "access")
        await _maybe_set_site(cm, site_id)
        if not cm.has_api_client and not mgr.get_recent_from_buffer(limit=1):
            raise HTTPException(
                status_code=501,
                detail={
                    "kind": "api_key_required",
                    "missing": "controller_api_token",
                    "controller": controller.id,
                    "hint": (
                        "Real-time Access events need a UniFi Access API token, and this controller has no "
                        "working one. Set it via PATCH /v1/controllers/{id} (or the Controllers tab in the "
                        "admin UI). Past events are at /v1/sites/{site_id}/access/events."
                    ),
                },
            )
        # synchronous (in-memory ring buffer read)
        events = mgr.get_recent_from_buffer(
            event_type=event_type,
            door_id=door_id,
            limit=limit,
        )

    buffer_size = getattr(mgr, "buffer_size", len(events) if isinstance(events, list) else 0)
    payload = {
        "events": list(events) if events is not None else [],
        "count": len(events) if events is not None else 0,
        "source": "buffer",
        "buffer_size": buffer_size,
    }

    # access_recent_events is registered as EVENT_LOG but the route surface
    # is a wrapper dict (matches protect's recent-events convention).
    # Return DETAIL kind in the render_hint so consumers render the wrapper
    # rather than treating it as a list.
    registry = request.app.state.serializer_registry
    list_hint = registry.render_hint_for_tool("access_recent_events")
    detail_hint = {**list_hint, "kind": "detail"}
    return {
        "data": payload,
        "render_hint": detail_hint,
    }


@router.get(
    "/sites/{site_id}/access/activity-summary",
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=["access/events"],
)
async def get_access_activity_summary(
    request: Request,
    site_id: str,
    controller=Depends(resolve_controller),
    door_id: str | None = Query(None),
    days: int = Query(7, ge=1, le=90),
) -> dict:
    require_capability(controller, "access")
    factory = request.app.state.manager_factory
    sm = request.app.state.sessionmaker
    try:
        async with sm() as session:
            mgr = await factory.get_domain_manager(
                session,
                controller.id,
                "access",
                "event_manager",
            )
            cm = await factory.get_connection_manager(session, controller.id, "access")
            await _maybe_set_site(cm, site_id)
            payload = await mgr.get_activity_summary(door_id=door_id, days=days)
    except UniFiNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    type_registry = request.app.state.type_registry
    tool_type = type_registry.lookup_tool("access_get_activity_summary")
    if tool_type is not None:
        type_class, kind = tool_type
        data = type_class.from_manager_output(payload).to_dict()
        hint = type_class.render_hint(kind)
    else:
        registry = request.app.state.serializer_registry
        serializer = registry.serializer_for_tool("access_get_activity_summary")
        data = serializer.serialize(payload)
        hint = registry.render_hint_for_tool("access_get_activity_summary")
    return {
        "data": data,
        "render_hint": hint,
    }
