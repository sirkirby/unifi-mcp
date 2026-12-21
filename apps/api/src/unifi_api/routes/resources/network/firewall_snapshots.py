"""Firewall snapshots: save one, read its summary, compare two.

Snapshots stay in this process's memory, in one bounded store per controller,
and never go to disk: they hold private network details. A snapshot is found
only under the controller and site it was taken from.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.network.firewall_snapshot_store import FirewallSnapshotStore, StoredFirewallSnapshot
from unifi_core.network.models.firewall_snapshot import compact_firewall_diff, diff_firewall_snapshots
from unifi_core.redaction import redact_sensitive_fields

from unifi_api.auth.middleware import require_scope
from unifi_api.auth.scopes import Scope
from unifi_api.routes.resources._common import require_capability, resolve_controller
from unifi_api.services.pydantic_models import Detail

logger = logging.getLogger(__name__)

router = APIRouter()

_TAGS = ["network/firewall"]


def _store(request: Request, controller: Any) -> FirewallSnapshotStore:
    stores = getattr(request.app.state, "firewall_snapshot_stores", None)
    if stores is None:
        stores = request.app.state.firewall_snapshot_stores = {}
    return stores.setdefault(str(controller.id), FirewallSnapshotStore())


def _stored(request: Request, controller: Any, site_id: str, snapshot_id: str) -> StoredFirewallSnapshot:
    try:
        stored = _store(request, controller).get(snapshot_id)
    except UniFiNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    if stored.snapshot.site != site_id:
        raise HTTPException(status_code=404, detail=f"Firewall snapshot '{snapshot_id}' not found on site '{site_id}'.")
    return stored


def _summary(stored: StoredFirewallSnapshot) -> dict[str, Any]:
    snapshot = stored.snapshot
    summary: dict[str, Any] = {
        "snapshot_id": stored.snapshot_id,
        "site": snapshot.site,
        "engine": snapshot.engine,
        "captured_at": snapshot.captured_at.isoformat().replace("+00:00", "Z"),
        "kept_until": stored.kept_until.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "counts": snapshot.counts.model_dump(),
    }
    if snapshot.unmodeled_keys:
        summary["not_compared"] = snapshot.unmodeled_keys
    return summary


@router.post(
    "/sites/{site_id}/firewall/snapshots",
    status_code=201,
    response_model=Detail[dict],
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=_TAGS,
    description=(
        "Read the whole firewall fresh (policies, zones, firewall groups, legacy rules) and keep it in this "
        "server's memory as a snapshot. Returns its snapshot_id and counts, not the records. Snapshots last "
        "24 hours, up to 20 per controller, and none survive a restart."
    ),
)
async def save_firewall_snapshot(request: Request, site_id: str, controller=Depends(resolve_controller)) -> dict:
    require_capability(controller, "network")
    async with request.app.state.sessionmaker() as session:
        manager = await request.app.state.manager_factory.get_domain_manager(
            session, controller.id, "network", "firewall_manager", site=site_id
        )
        try:
            snapshot = await manager.get_firewall_snapshot()
        except Exception as exc:
            logger.error("Failed to snapshot the firewall: %s", type(exc).__name__)
            raise HTTPException(
                status_code=502, detail=f"Failed to read the firewall ({type(exc).__name__})."
            ) from None
    stored = _store(request, controller).save(snapshot)
    return {"data": _summary(stored), "render_hint": {"kind": "detail"}}


@router.get(
    "/sites/{site_id}/firewall/snapshots/{snapshot_id}",
    response_model=Detail[dict],
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=_TAGS,
    description="A saved firewall snapshot's ID, counts and lifetime. The records stay on the server.",
)
async def get_firewall_snapshot(
    request: Request, site_id: str, snapshot_id: str, controller=Depends(resolve_controller)
) -> dict:
    require_capability(controller, "network")
    return {"data": _summary(_stored(request, controller, site_id, snapshot_id)), "render_hint": {"kind": "detail"}}


@router.get(
    "/sites/{site_id}/firewall/snapshots/{snapshot_id}/changes",
    response_model=Detail[dict],
    dependencies=[Depends(require_scope(Scope.READ))],
    tags=_TAGS,
    description=(
        "What changed from the `since` snapshot to this one: records added and removed (whole), and for "
        "changed records just the fields that differ. Both snapshots must come from the same console and site."
    ),
)
async def compare_firewall_snapshots(
    request: Request,
    site_id: str,
    snapshot_id: str,
    since: str = Query(..., description="snapshot_id of the earlier snapshot"),
    controller=Depends(resolve_controller),
) -> dict:
    require_capability(controller, "network")
    before = _stored(request, controller, site_id, since)
    after = _stored(request, controller, site_id, snapshot_id)
    try:
        diff = compact_firewall_diff(diff_firewall_snapshots(before.snapshot, after.snapshot))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    data = {"before_snapshot_id": before.snapshot_id, "after_snapshot_id": after.snapshot_id, "site": site_id, **diff}
    data = redact_sensitive_fields(
        data, redact_sensitive=request.app.state.config.policy.response.redact_sensitive_fields
    )
    return {"data": data, "render_hint": {"kind": "detail"}}
