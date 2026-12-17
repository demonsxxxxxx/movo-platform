"""Tenant- and membership-protected native DSH context measurements."""

from fastapi import APIRouter, Depends, HTTPException, Header

from app.api.principal import ApiPrincipal, require_end_user_principal
from app.core.db import get_db
from app.dsh_runtime.node_identity import MULTI_NODE
from app.dsh_runtime.application import dsh_runtime_application
from app.dsh_runtime.session_access import SessionReadAuthorizer, SessionReadDeniedError


router = APIRouter()


@router.get("/sessions/{session_id}/context")
async def context_usage(
    session_id: str, principal: ApiPrincipal = Depends(require_end_user_principal),
    authorization: str | None = Header(default=None), x_movo_target: str | None = Header(default=None),
):
    authorizer = SessionReadAuthorizer(get_db())
    try:
        await authorizer.authorize_read(session_id, tenant_id=principal.main_id, user_id=principal.user_id)
        if MULTI_NODE:
            from app.dsh_runtime.node_routing import relay, target_node

            target = await target_node(get_db(), principal.main_id, session_id, inbound=x_movo_target)
            response = await relay(target, "GET", f"/api/sessions/{session_id}/context", authorization)
            if response is not None:
                return response
        reader = dsh_runtime_application.context_usage
        if reader is None:
            raise HTTPException(status_code=503, detail="runtime_unavailable")
        result = await reader.read(session_id, tenant_id=principal.main_id, user_id=principal.user_id)
        await authorizer.authorize_read(session_id, tenant_id=principal.main_id, user_id=principal.user_id)
        return result
    except SessionReadDeniedError as exc:
        raise HTTPException(status_code=404, detail="session_not_found") from exc
