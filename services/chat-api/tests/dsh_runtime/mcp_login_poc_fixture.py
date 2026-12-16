"""Loopback-only POC driver. Uses synthetic JWTs and an in-memory directory."""

import importlib.util
from pathlib import Path
import secrets
from unittest.mock import AsyncMock

import jwt
import pytest
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response


spec = importlib.util.spec_from_file_location(
    "identity_test_fixtures", Path(__file__).parents[1] / "test_enterprise_identity_pilot.py",
)
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)

api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
db = fixtures.FakeDatabase(
    end_users=fixtures.Collection(("main_id", "login_name")),
    user_identities=fixtures.Collection(("main_id", "provider", "provider_user_id")),
    end_user_sessions=fixtures.Collection(),
    admin_accounts=fixtures.Collection(("main_id", "username")),
    admin_sessions=fixtures.Collection(),
    organizations=fixtures.SimpleNamespace(find_one=AsyncMock(return_value={"org_name": "Fixture", "edition": "community"})),
    system_bootstrap=fixtures.SimpleNamespace(find_one=AsyncMock(return_value={"completed": True})),
)
cfg = fixtures.company_config(
    MOVO_ENTERPRISE_IDENTITY_ENABLED=True, MOVO_ENTERPRISE_MCP_POC_ENABLED=True,
    MOVO_ENTERPRISE_MAIN_ID="fixture-tenant", COMPANY_LOGIN_JWT_ISSUER=fixtures.mcp_credential.FIXTURE_ISSUER,
    BACKEND_INTERNAL_BASE_URL="http://127.0.0.1:18827", END_USER_AUTH_SECRET=secrets.token_urlsafe(48),
    COMPANY_LOGIN_JWT_SECRET=secrets.token_urlsafe(48),
)
connector = {"source_scope": "organization", "name": fixtures.mcp_credential.CONNECTOR_NAME, "installation_id": "fixture-connector", "version": "1.0.4"}
tools_by_user = {"demo-a": "inventory.lookup", "demo-b": "quality.lookup"}


@api.get("/fixture/ready")
def ready():
    return {"ready": True}


@api.get("/fixture/company-login/{employee}")
def company_login(employee: str):
    if employee not in tools_by_user:
        raise HTTPException(404)
    return {"access_token": fixtures.company_header(key=cfg.COMPANY_LOGIN_JWT_SECRET.get_secret_value(),
                                                   workid=employee, username=employee,
                                                   iss=cfg.COMPANY_LOGIN_JWT_ISSUER)["Authorization"][7:]}


@api.post("/fixture/start-runtime")
async def start_runtime(request: Request):
    # The product UI launch path calls the same grant issuer; its routing is
    # checked separately with the plugin UI regression test.
    resolved = await fixtures.end_user_session.resolve_session_user(request.headers.get("authorization"))
    session = resolved["session"]
    isolation, handoff, _ = fixtures.mcp_credential.issue_runtime_credential(cfg, session, connector, "fixture-profile")
    return {"isolationKey": isolation, "handoff": handoff,
            "profile": {"subjectUserId": session["user_id"], "plugins": [connector]}}


@api.post("/")
async def mock_mcp_gateway(request: Request):
    token = fixtures.end_user_session.extract_bearer_token(request.headers.get("authorization"))
    try:
        claims = jwt.decode(token, cfg.COMPANY_LOGIN_JWT_SECRET.get_secret_value(), algorithms=["HS256"], audience=cfg.COMPANY_LOGIN_JWT_AUDIENCE,
                            issuer=cfg.COMPANY_LOGIN_JWT_ISSUER, options={"require": ["workid", "exp"]})
        tool_name = tools_by_user[claims["workid"]]
    except (jwt.PyJWTError, KeyError):
        raise HTTPException(401, "Invalid fixture credential") from None
    payload = await request.json()
    method = payload.get("method")
    if method == "initialize":
        result = {"protocolVersion": payload["params"]["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "fixture-gateway", "version": "1.0.0"}}
    elif method == "notifications/initialized":
        return Response(status_code=202)
    elif method == "tools/list":
        result = {"tools": [{"name": tool_name, "inputSchema": {"type": "object"}}]}
    else:
        raise HTTPException(400, "Unsupported fixture method")
    return {"jsonrpc": "2.0", "id": payload["id"], "result": result}


if __name__ == "__main__":
    with pytest.MonkeyPatch.context() as patch:
        for module in (fixtures.auth, fixtures.enterprise_login, fixtures.end_user_session, fixtures.redeem_api):
            patch.setattr(module, "get_settings", lambda: cfg)
            if hasattr(module, "get_db"):
                patch.setattr(module, "get_db", lambda: db)
        patch.setattr(fixtures.MongoPluginCatalog, "list_enabled", AsyncMock(return_value=[connector]))
        patch.setattr(fixtures.enterprise_login, "load_tenant_candidates", AsyncMock(return_value=[]))
        patch.setattr(fixtures.auth, "_profile_with_policy", AsyncMock(return_value={}))
        for module in (fixtures.enterprise_login, fixtures.redeem_api, fixtures.auth):
            api.include_router(module.router)
        uvicorn.run(api, host="127.0.0.1", port=18827, access_log=False)
