"""Opt-in Windows login with native MOVO session formats."""

import time
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response

from app.api.endpoints.auth import _create_admin_token, _create_session
from app.core.config import get_settings
from app.core.db import get_db
from app.services.end_user_session import extract_bearer_token
from app.services.mcp_login_credential import mcp_login_enabled
from app.services.end_user_tenant_access import load_tenant_candidates
from app.services.enterprise_identity import (
    SESSION_SOURCE,
    SESSION_TTL_SECONDS,
    IdentityDenied,
    IdentityUnavailable,
    is_enterprise_http_url,
    read_company_identity,
    refresh_admin_projection,
    resolve_ad_employee,
)

router = APIRouter(prefix="/auth/enterprise")


@router.get("/config")
async def enterprise_login_config(response: Response):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    url = settings.MOVO_ENTERPRISE_AD_LOGIN_URL
    enabled = settings.MOVO_ENTERPRISE_IDENTITY_ENABLED
    return {"enabled": enabled, "adLoginUrl": url if enabled and is_enterprise_http_url(url) else None}


@router.post("/login/{target}")
async def enterprise_login(target: Literal["user", "admin"], request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    if not settings.MOVO_ENTERPRISE_IDENTITY_ENABLED:
        raise HTTPException(404, "enterprise_login_disabled")
    token = extract_bearer_token(request.headers.get("authorization"))
    if not token or len(token) > 8192:
        raise HTTPException(401, "enterprise_identity_denied")
    main_id = settings.MOVO_ENTERPRISE_MAIN_ID
    if (
        not main_id or main_id == "default"
        or len(settings.END_USER_AUTH_SECRET.encode()) < 32
        or (target == "admin" and len(settings.ASKAI_ADMIN_JWT_SECRET.encode()) < 32)
    ):
        raise HTTPException(503, "enterprise_login_unavailable")

    try:
        identity = read_company_identity(settings, token)
        db = get_db()
        if not await db.system_bootstrap.find_one({"_id": "singleton", "completed": True, "main_id": main_id}):
            raise IdentityUnavailable
        user = await resolve_ad_employee(db, main_id, identity)
        account = await refresh_admin_projection(db, user, identity.is_admin)
    except IdentityDenied:
        raise HTTPException(403, "enterprise_identity_denied") from None
    except IdentityUnavailable:
        raise HTTPException(503, "enterprise_login_unavailable") from None

    candidates = await load_tenant_candidates(db, [user]) if target == "user" else []
    # The native employee session takes a relative TTL and uses subsecond time.
    ttl = min(SESSION_TTL_SECONDS, identity.expires_at - int(time.time()) - 1)
    if ttl <= 0:
        raise HTTPException(403, "enterprise_identity_denied")
    if target == "user":
        return {"data": await _create_session(
            user, candidates, max_age=ttl, company_jwt=token if mcp_login_enabled(settings) else None,
            enterprise_claim={
                "auth_source": SESSION_SOURCE, "enterprise_work_id": identity.work_id,
                "enterprise_binding_id": user["enterprise_binding_id"],
            },
        )}

    if not identity.is_admin or not account:
        raise HTTPException(403, "enterprise_admin_denied")
    now = datetime.now(timezone.utc)
    token, expiry, session_id = _create_admin_token({
        "username": account["username"], "main_id": main_id, "role_name": account["role_name"],
        "org_name": account["org_name"],
    }, settings.ASKAI_ADMIN_JWT_SECRET, ttl)
    await db.admin_sessions.insert_one({
        "session_id": session_id, "username": account["username"], "main_id": main_id,
        "auth_source": SESSION_SOURCE, "enterprise_work_id": identity.work_id,
        "enterprise_binding_id": user["enterprise_binding_id"],
        "enterprise_user_id": str(user["_id"]), "enterprise_revision": account["enterprise_revision"],
        "status": "active", "created_at": now, "updated_at": now,
        "expires_at": datetime.fromtimestamp(expiry, tz=timezone.utc),
    })
    return {"data": {"token": token, "profile": {
        "name": account["display_name"], "username": account["username"], "roleName": account["role_name"],
        "orgName": account["org_name"], "mainId": main_id, "groupCode": account["group_code"],
    }}}
