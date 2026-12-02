from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api import deps
from app.api.routes import auth, directory
from app.core.security import create_access_token


@pytest.fixture
def pilot(monkeypatch):
    settings = deps.settings
    monkeypatch.setattr(settings, "enterprise_identity_enabled", True)
    monkeypatch.setattr(settings, "enterprise_main_id", "tenant-a")
    monkeypatch.setattr(settings, "jwt_secret", "s" * 40)
    user_id, binding_id = str(ObjectId()), str(ObjectId())
    account = {"username": "alice", "status": "active", "group_code": "movo_enterprise_admin",
               "enterprise_user_id": user_id, "enterprise_revision": "revision-1"}
    token, _, session_id = create_access_token({"username": "alice", "main_id": "tenant-a"})
    session = {
        "session_id": session_id, "username": "alice", "status": "active", "main_id": "tenant-a",
        "auth_source": "enterprise-ad", "enterprise_user_id": user_id, "enterprise_binding_id": binding_id,
        "enterprise_revision": "revision-1", "enterprise_work_id": "E01",
    }
    db = SimpleNamespace(
        end_users=SimpleNamespace(find_one=AsyncMock(return_value={"_id": ObjectId(user_id)})),
        user_identities=SimpleNamespace(find_one=AsyncMock(return_value={"_id": ObjectId(binding_id)})),
        end_user_sessions=SimpleNamespace(update_many=AsyncMock()),
        admin_sessions=SimpleNamespace(update_many=AsyncMock()),
    )
    account_lookup = AsyncMock(return_value=account)
    monkeypatch.setattr(deps, "find_account_by_username", account_lookup)
    monkeypatch.setattr(auth, "find_account_by_username", account_lookup)
    monkeypatch.setattr(deps, "find_session", AsyncMock(return_value=session))
    monkeypatch.setattr(deps, "get_db", lambda: db)
    return f"Bearer {token}", account, session, db


def test_admin_routes_respect_pilot_access(pilot):
    authorization, _, _, _ = pilot
    api = FastAPI()
    api.include_router(auth.router)
    client = TestClient(api)
    assert client.get("/me", headers={"Authorization": authorization}).status_code == 200
    assert client.post("/login", json={"username": "alice", "password": "local"}).status_code == 403


@pytest.mark.asyncio
async def test_demoted_or_unbound_admin_cannot_use_existing_session(pilot):
    authorization, account, session, db = pilot
    assert (await deps.get_current_admin_user(authorization))["group_code"] == "movo_enterprise_admin"
    assert db.user_identities.find_one.await_args.args[0]["provider"] == "ad"
    account["enterprise_revision"] = "revision-2"
    with pytest.raises(HTTPException, match="enterprise_admin_denied"):
        await deps.get_current_admin_user(authorization)
    session["enterprise_revision"] = "revision-2"
    db.user_identities.find_one.return_value = None
    with pytest.raises(HTTPException, match="enterprise_admin_denied"):
        await deps.get_current_admin_user(authorization)


@pytest.mark.asyncio
async def test_directory_guard_and_local_suspension_revoke_both_sessions(pilot):
    authorization, account, _, db = pilot
    request = SimpleNamespace(method="POST", url=SimpleNamespace(path="/api/directory/users"), headers={"authorization": authorization})
    with pytest.raises(HTTPException, match="enterprise_directory_read_only"):
        await deps.guard_enterprise_directory_write(request)
    request.url.path = "/api/directory/invite-links/invite/accept"
    with pytest.raises(HTTPException, match="enterprise_directory_read_only"):
        await deps.guard_enterprise_directory_write(request)

    await directory._revoke_enterprise_employee_sessions(db, "tenant-a", account["enterprise_user_id"])
    for collection, key in ((db.end_user_sessions, "user_id"), (db.admin_sessions, "enterprise_user_id")):
        scope, update = collection.update_many.await_args.args
        assert scope[key] == account["enterprise_user_id"]
        assert scope["main_id"] == "tenant-a"
        assert update["$set"]["status"] == "revoked"
