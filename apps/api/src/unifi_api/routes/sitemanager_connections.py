"""ADMIN-only account connection management; never implicitly probe the cloud."""

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from unifi_core.core_model import CoreModel

from unifi_api.auth.middleware import require_scope
from unifi_api.auth.scopes import Scope
from unifi_api.services.sitemanager_inputs import SiteManagerConnectionCreate, SiteManagerConnectionPatch
from unifi_api.services.sitemanager_management import manage_connection

_require_admin = require_scope(Scope.ADMIN)


class _AdminBeforeBodyRoute(APIRoute):
    """Authenticate before FastAPI reads or decodes management request bodies."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def authorized_handler(request: Request):
            await _require_admin(request)
            return await handler(request)

        return authorized_handler


router = APIRouter(
    prefix="/sitemanager/connection",
    tags=["Site Manager connection"],
    route_class=_AdminBeforeBodyRoute,
)


class SiteManagerConnectionOut(CoreModel):
    id: str
    name: str
    key_configured: bool
    revision: int
    created_at: str
    updated_at: str


class SiteManagerProbeOut(CoreModel):
    ok: bool
    latency_ms: int
    error_kind: str | None
    checked_at: str
    message: str | None = None


async def manage(request: Request, operation: str, payload=None):
    result = await manage_connection(
        request.app.state.sessionmaker,
        request.app.state.cipher,
        request.app.state.sitemanager_factory,
        operation,
        payload=payload,
        actor=request.state.api_key_prefix,
        login_vault=request.app.state.login_vault,
    )
    return result


@router.post("", status_code=201, response_model=SiteManagerConnectionOut)
async def create(request: Request, body: SiteManagerConnectionCreate):
    return (await manage(request, "create", body)).data


@router.get("", response_model=SiteManagerConnectionOut)
async def get(request: Request):
    return (await manage(request, "get")).data


@router.patch("", response_model=SiteManagerConnectionOut)
async def patch(request: Request, body: SiteManagerConnectionPatch):
    return (await manage(request, "update", body)).data


@router.delete("", status_code=204)
async def delete(request: Request):
    await manage(request, "delete")
    return Response(status_code=204)


@router.post("/probe", response_model=SiteManagerProbeOut)
async def probe(request: Request):
    result = await manage(request, "probe")
    return JSONResponse(result.data, status_code=result.status)
