from __future__ import annotations

from bson import ObjectId
from fastapi import Header, HTTPException, Request, status

from app.core.config import settings
from app.core.db import get_db
from app.core.security import decode_access_token
from app.repositories.org_user_repository import find_account_by_username
from app.repositories.admin_session_repository import find_session


async def get_current_admin_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")

    token = authorization.replace("Bearer ", "", 1).strip()
    try:
        payload = decode_access_token(token)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    subject = payload.get("sub") or {}
    username = subject.get("username")
    session_id = subject.get("session_id")
    main_id = str(subject.get("main_id") or settings.bootstrap_main_id)
    if not username or not session_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token subject")

    session = await find_session(str(session_id))
    if session is None or session.get("status") != "active":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session is not active")

    user = await find_account_by_username(str(username), main_id)
    if user is None or user.get("status") != "active":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin user is not available")

    if session.get("auth_source") == "enterprise-ad":
        linked_id = session.get("enterprise_user_id")
        binding_id = session.get("enterprise_binding_id")
        if (
            not settings.enterprise_identity_enabled or main_id != settings.enterprise_main_id
            or session.get("main_id") != main_id or session.get("username") != username
            or user.get("group_code") != "movo_enterprise_admin" or user.get("enterprise_user_id") != linked_id
            or not session.get("enterprise_revision") or session["enterprise_revision"] != user.get("enterprise_revision")
            or not isinstance(linked_id, str) or not ObjectId.is_valid(linked_id)
            or not session.get("enterprise_work_id")
            or not isinstance(binding_id, str) or not ObjectId.is_valid(binding_id)
        ):
            raise HTTPException(401, "enterprise_admin_denied")
        db = get_db()
        if not await db.end_users.find_one({"_id": ObjectId(linked_id), "main_id": main_id, "status": "active"}, {"_id": 1}):
            raise HTTPException(401, "enterprise_admin_denied")
        if not await db.user_identities.find_one({
            "_id": ObjectId(binding_id),
            "main_id": main_id, "user_id": linked_id, "provider": "ad", "bind_status": "bound",
            "provider_user_id": session["enterprise_work_id"],
        }, {"_id": 1}):
            raise HTTPException(401, "enterprise_admin_denied")
    elif (settings.enterprise_identity_enabled and (
        main_id != settings.enterprise_main_id or user.get("group_code") != "system_admin"
    )) or user.get("enterprise_user_id"):
        raise HTTPException(401, "enterprise_login_required")

    role_name = user.get("role_name") or "组织管理员"
    org_name = user.get("org_name") or user.get("group_code") or "组织账户"
    return {
        **user,
        "main_id": main_id,
        "role_name": role_name,
        "org_name": org_name,
        "display_name": user.get("display_name") or user.get("username") or "",
    }


async def guard_enterprise_directory_write(request: Request) -> None:
    if not settings.enterprise_identity_enabled or request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    # Do not let the unauthenticated invitation exchange write pilot identities.
    if "/invite-links/" in request.url.path:
        raise HTTPException(403, "enterprise_directory_read_only")
    admin = await get_current_admin_user(request.headers.get("authorization"))
    if admin.get("group_code") != "system_admin":
        raise HTTPException(403, "enterprise_directory_read_only")
