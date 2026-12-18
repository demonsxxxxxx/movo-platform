import asyncio
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import jwt
import httpx
import pytest
from bson import ObjectId
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

from app.api.endpoints import auth, enterprise_login, mcp_login_credential as redeem_api
from app.core.config import Settings
from app.core.end_user_auth import hash_password
from app.dsh_runtime.plugin_ui import service as plugin_ui
from app.dsh_runtime.profile.plugins import MongoPluginCatalog
from app.governance import position_policy
from app.product import enterprise_identity as identity_extension
from app.product.extensions import ProductExtension
from app.services import end_user_session, enterprise_identity
from app.services import mcp_login_credential as mcp_credential


class FakeDatabase(SimpleNamespace):
    def __getitem__(self, name):
        return getattr(self, name)


TEST_KEY = "company-test-key-" * 4


def company_config(**overrides):
    return Settings(**{
        "COMPANY_LOGIN_JWT_SECRET": TEST_KEY, "COMPANY_LOGIN_JWT_ISSUER": "company",
        "COMPANY_LOGIN_JWT_AUDIENCE": "win-ad", **overrides,
    })


def company_header(*, key=TEST_KEY, algorithm="HS256", omit=None, **overrides):
    now = int(time.time())
    claims = {"workid": "E01", "username": "Movo.Alice", "cnname": "Alice", "depart": "Engineering", "role": "user",
              "iss": "company", "aud": "win-ad", "iat": now - 1, "nbf": now - 1, "exp": now + 1800, **overrides}
    if omit:
        claims.pop(omit)
    return {"Authorization": "Bearer " + jwt.encode(claims, key, algorithm=algorithm)}


@pytest.mark.asyncio
async def test_ad_extension_preserves_installed_policy_and_indexes_only_when_enabled(monkeypatch):
    startup = AsyncMock()
    installed = ProductExtension(extension_id="test", edition="private", features={"billing": True},
                                 routers=(auth.router,), startup=(startup,), login_access_policy=object())
    disabled = identity_extension.with_enterprise_identity(installed, enabled=False)
    assert disabled.startup == installed.startup
    assert disabled.routers == (enterprise_login.router, auth.router)
    enabled = identity_extension.with_enterprise_identity(installed, enabled=True)
    assert enabled.capability_payload() == installed.capability_payload()
    assert enabled.login_access_policy is installed.login_access_policy
    assert enabled.routers == disabled.routers
    index = AsyncMock()
    db = FakeDatabase(user_identities=SimpleNamespace(create_index=index))
    monkeypatch.setattr(identity_extension, "get_db", lambda: db)
    for callback in enabled.startup:
        await callback()
    startup.assert_awaited_once()
    index.assert_awaited_once_with(
        [("main_id", 1), ("provider", 1), ("provider_user_id", 1)],
        unique=True, name="identity_provider_user_unique",
    )


@pytest.mark.parametrize(("roles", "admin_ids", "expected"), [
    ("ADMIN", "", True), ("User, Developer", "", True), ("user", "x, e01", True),
    ("user", "movo.alice", True), ("user", "e02", False), ("system_admin", "", False),
])
def test_matches_ai_platform_admin_semantics(roles, admin_ids, expected):
    token = company_header(role=roles)["Authorization"][7:]
    identity = enterprise_identity.read_company_identity(company_config(MOVO_ENTERPRISE_ADMIN_IDS=admin_ids), token)
    assert identity.work_id == "E01"
    assert identity.is_admin is expected


@pytest.mark.parametrize("url", [
    "ftp://company.invalid", "//company.invalid", "http://user:pass@company.invalid", "http://@company.invalid",
    "http://company.invalid?q=x", "http://company.invalid/#frag", "http://company.invalid:99999",
    "http://company.invalid/a\nb", "http://company.invalid\\path",
])
def test_invalid_enterprise_endpoint_is_rejected(url):
    assert not enterprise_identity.is_enterprise_http_url(url)


class Collection:
    """Emulate the scoped upserts and unique indexes used in the sign-in path."""

    def __init__(self, *unique_keys):
        self.rows = []
        self.unique_keys = (("_id",), *unique_keys)

    def _match(self, query):
        return next((row for row in self.rows if all(row.get(k) == v for k, v in query.items())), None)

    async def find_one(self, query, *_):
        await asyncio.sleep(0)
        row = self._match(query)
        return dict(row) if row else None

    def _insert(self, value):
        row = {"_id": ObjectId(), **value}
        for keys in self.unique_keys:
            if all(key in row for key in keys) and self._match({key: row[key] for key in keys}):
                raise DuplicateKeyError("unique index")
        self.rows.append(row)
        return row

    async def insert_one(self, value):
        return SimpleNamespace(inserted_id=self._insert(value)["_id"])

    async def find_one_and_update(self, query, operation, *, upsert, return_document):
        await asyncio.sleep(0)
        return dict(self._match(query) or self._insert({**query, **operation["$setOnInsert"]}))

    async def update_one(self, query, operation, *, upsert=False):
        await asyncio.sleep(0)
        if (row := self._match(query)) is not None:
            row.update(operation.get("$set", {}))
        elif upsert:
            self._insert({**query, **operation["$setOnInsert"]})

    async def update_many(self, query, operation):
        for row in self.rows:
            if all(row.get(k) == v for k, v in query.items()):
                row.update(operation["$set"])

    async def count_documents(self, query):
        return sum(all(row.get(k) == v for k, v in query.items()) for row in self.rows)


@pytest.fixture
def directory_db():
    return FakeDatabase(
        end_users=Collection(("main_id", "login_name")),
        user_identities=Collection(("main_id", "provider", "provider_user_id")),
        organizations=SimpleNamespace(find_one=AsyncMock(return_value={"org_name": "Test company", "edition": "community"})),
        admin_accounts=Collection(("main_id", "username")),
        system_bootstrap=SimpleNamespace(find_one=AsyncMock(return_value={"completed": True})),
        admin_sessions=Collection(), end_user_sessions=Collection(),
    )


def test_first_sign_in_provisions_one_account_and_reuses_even_after_alias_change(monkeypatch, directory_db):
    cfg = company_config(MOVO_ENTERPRISE_IDENTITY_ENABLED=True, MOVO_ENTERPRISE_MAIN_ID="tenant-a",
                         END_USER_AUTH_SECRET="u" * 40, ASKAI_ADMIN_JWT_SECRET="a" * 40)
    for module in (enterprise_login, auth):
        monkeypatch.setattr(module, "get_settings", lambda: cfg)
        monkeypatch.setattr(module, "get_db", lambda: directory_db)
    monkeypatch.setattr(enterprise_login, "load_tenant_candidates", AsyncMock(return_value=[]))
    monkeypatch.setattr(auth, "_profile_with_policy", AsyncMock(return_value={}))
    api = FastAPI()
    api.include_router(enterprise_login.router)
    client = TestClient(api)
    user_url, admin_url = "/auth/enterprise/login/user", "/auth/enterprise/login/admin"
    for overrides in ({"aud": "wrong"}, {"iss": "wrong"}, {"exp": 1}, {"workid": "../bad"}, {"omit": "depart"},
                      {"key": "other-test-key-" * 5}, {"algorithm": "HS512"}, {"nbf": int(time.time()) + 60}):
        assert client.post(user_url, headers=company_header(**overrides)).status_code == 403
    assert directory_db.user_identities.rows == directory_db.end_users.rows == []
    cfg.COMPANY_LOGIN_JWT_ISSUER = ""
    assert client.post(user_url, headers=company_header()).status_code == 503
    cfg.COMPANY_LOGIN_JWT_ISSUER = "company"
    assert client.post(user_url, headers=company_header(exp=int(time.time()) + 60)).status_code == 200
    assert client.post(user_url, headers=company_header(username="changed.alias")).status_code == 200
    assert len(directory_db.end_users.rows) == len(directory_db.user_identities.rows) == 1
    employee = directory_db.end_users.rows[0]
    binding = directory_db.user_identities.rows[0]
    assert employee["source"] == "ad" and employee["source_user_id"] == "E01"
    assert "password_hash" not in employee
    assert binding["bind_status"] == "bound"
    first, second = directory_db.end_user_sessions.rows
    assert {first["user_id"], second["user_id"]} == {str(employee["_id"])}
    assert first["enterprise_binding_id"] == str(binding["_id"])
    assert (first["expires_at"] - first["created_at"]).total_seconds() == enterprise_identity.SESSION_TTL_SECONDS
    assert client.post(admin_url, headers=company_header()).status_code == 403
    assert directory_db.admin_accounts.rows == []
    result = client.post(admin_url, headers=company_header(role="developer"))
    assert result.status_code == 200
    assert result.json()["data"]["profile"]["groupCode"] == enterprise_identity.ADMIN_GROUP
    assert client.post(admin_url, headers=company_header(role="user")).status_code == 403
    assert directory_db.admin_sessions.rows[0]["status"] == "revoked"
    employee["status"] = "disabled"
    assert client.post(user_url, headers=company_header()).status_code == 403
    assert employee["status"] == "disabled"


def test_connector_handoff_has_login_instance_scope_and_denies_revoked_credentials(monkeypatch, directory_db):
    cfg = company_config(
        MOVO_ENTERPRISE_IDENTITY_ENABLED=True, MOVO_ENTERPRISE_MCP_POC_ENABLED=True,
        MOVO_ENTERPRISE_MAIN_ID="tenant-a", COMPANY_LOGIN_JWT_ISSUER=mcp_credential.FIXTURE_ISSUER,
        END_USER_AUTH_SECRET="u" * 40, ASKAI_ADMIN_JWT_SECRET="a" * 40,
    )
    for module in (enterprise_login, auth, end_user_session, redeem_api):
        monkeypatch.setattr(module, "get_settings", lambda: cfg)
        if hasattr(module, "get_db"):
            monkeypatch.setattr(module, "get_db", lambda: directory_db)
    monkeypatch.setattr(enterprise_login, "load_tenant_candidates", AsyncMock(return_value=[]))
    monkeypatch.setattr(auth, "_profile_with_policy", AsyncMock(return_value={}))
    connector = {"source_scope": "organization", "name": mcp_credential.CONNECTOR_NAME, "installation_id": "connector-id", "version": "1.0.4",
                 "client_modules": [{"id": "connector"}]}
    catalog = AsyncMock(return_value=[connector])
    monkeypatch.setattr(MongoPluginCatalog, "list_enabled", catalog)
    monkeypatch.setattr(plugin_ui, "get_settings", lambda: cfg)
    hydrate_history = AsyncMock()
    monkeypatch.setattr(plugin_ui, "hydrate_owned_history", hydrate_history)
    api = FastAPI()
    for module in (enterprise_login, auth, redeem_api):
        api.include_router(module.router)
    client = TestClient(api)

    async def launch_connector(session):
        runtime = SimpleNamespace(runtime_id="connector-runtime")
        publisher = SimpleNamespace(publish_model_profile=AsyncMock(return_value=SimpleNamespace(profile_version="profile-a")))
        coordinator = SimpleNamespace(ensure_runtime=AsyncMock(), ensure_mcp_runtime=AsyncMock(return_value=runtime),
                                      find_mcp_runtime=AsyncMock(return_value=runtime))
        service = plugin_ui.PluginUiService(publisher=publisher, coordinator=coordinator,
                                            runtime_host_url="http://runtime-host", runtime_host_token="",
                                            signing_secret="test-signing-secret-with-at-least-32-characters")
        await service.close()
        service._http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={
            "bundles": [{"name": connector["name"], "version": connector["version"], "enabled": True}],
        })))
        try:
            launch_args = dict(tenant_id=session["main_id"], user_id=session["user_id"], plugin_id=connector["installation_id"])
            with pytest.raises(HTTPException) as wrong_user:
                await service.launch(**{**launch_args, "user_id": "other-employee"}, login_session=session)
            assert wrong_user.value.status_code == 401
            before_launch = int(time.time())
            ticket, _ = await service.launch(**launch_args, login_session=session)
            scope = coordinator.ensure_mcp_runtime.await_args.kwargs
            verified = service.tickets.verify(ticket)
            assert verified.mcp_isolation == scope["isolation_key"]
            assert before_launch + 7200 <= verified.expires_at <= int(time.time()) + 7200
            assert verified.expires_at <= int(scope["credential"]["expiresAt"])
            assert await service.runtime_for_ticket(verified) is runtime
            coordinator.find_mcp_runtime.assert_awaited_once_with(
                tenant_id=verified.tenant_id, profile_version=verified.profile_version, isolation_key=verified.mcp_isolation,
            )
            coordinator.ensure_runtime.assert_not_awaited()
            hydrate_history.assert_not_awaited()
            coordinator.find_mcp_runtime.return_value = None
            with pytest.raises(HTTPException) as missing_runtime:
                await service.runtime_for_ticket(verified)
            assert missing_runtime.value.status_code == 410
            return verified.mcp_isolation, scope["credential"]
        finally:
            await service.close()

    def sign_in(work_id, username):
        company = company_header(workid=work_id, username=username, iss=cfg.COMPANY_LOGIN_JWT_ISSUER)
        reply = client.post("/auth/enterprise/login/user", headers=company)
        assert reply.status_code == 200
        assert company["Authorization"][7:] not in reply.text
        session = directory_db.end_user_sessions.rows[-1]
        assert company["Authorization"][7:] not in repr(session)
        scope, handoff = asyncio.run(launch_connector(session))
        assert company["Authorization"][7:] not in repr(handoff)
        return company["Authorization"][7:], reply.json()["data"]["token"], scope, handoff

    alice, alice_session, alice_runtime, alice_grant = sign_in("E01", "alice")
    bob, bob_session, bob_runtime, bob_grant = sign_in("E02", "bob")

    def redeem(runtime, token):
        return client.post(mcp_credential.REDEEM_PATH, json={"runtime": runtime}, headers={"Authorization": f"Bearer {token}"})

    assert alice_runtime != bob_runtime
    valid = redeem(alice_runtime, alice_grant["grant"])
    assert valid.json() == {"access_token": alice}
    assert valid.headers["Cache-Control"] == "no-store"
    assert redeem(bob_runtime, bob_grant["grant"]).json() == {"access_token": bob}
    assert redeem(bob_runtime, alice_grant["grant"]).status_code == 401
    assert redeem(bob_runtime, bob_session).status_code == 401
    assert client.post("/auth/logout", headers={"Authorization": f"Bearer {alice_session}"}).status_code == 200
    _, _, relogin_runtime, _ = sign_in("E01", "alice")
    assert relogin_runtime != alice_runtime
    assert redeem(alice_runtime, alice_grant["grant"]).status_code == 401
    catalog.return_value = []
    assert redeem(bob_runtime, bob_grant["grant"]).status_code == 403
    cfg.COMPANY_LOGIN_JWT_ISSUER = "production-company-issuer"
    assert redeem(bob_runtime, bob_grant["grant"]).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [False, True])
async def test_enterprise_plugins_follow_the_effective_installation_without_configuration(monkeypatch, sandbox):
    if sandbox:
        monkeypatch.setenv("MOVO_SANDBOX_MANAGER_URL", "http://sandbox-manager")
    else:
        monkeypatch.delenv("MOVO_SANDBOX_MANAGER_URL", raising=False)
    cfg = company_config(MOVO_ENTERPRISE_IDENTITY_ENABLED=True, END_USER_AUTH_SECRET="u" * 40)
    plugin = {"name": "directory", "source_scope": "organization", "installation_id": "directory-id",
              "version": "1.0.0", "archive_id": "archive", "archive_digest": "f" * 64}
    session = {"token_id": "session", "auth_source": "enterprise-ad", "main_id": "tenant", "user_id": "employee",
               "mcp_company_credential": mcp_credential.seal_company_jwt(cfg, "session", "synthetic"),
               "expires_at": datetime.fromtimestamp(time.time() + 300, timezone.utc)}
    resolve_login = AsyncMock(return_value={"main_id": "tenant", "session": session})
    monkeypatch.setattr(mcp_credential, "resolve_session_by_id", resolve_login)
    catalog = AsyncMock(return_value=[plugin])
    monkeypatch.setattr(MongoPluginCatalog, "list_enabled", catalog)
    runtime, handoff, _ = mcp_credential.issue_runtime_credential(cfg, session, plugin, "profile")
    assert handoff["expiresAt"] == str(int(session["expires_at"].timestamp()))
    assert await mcp_credential.redeem_runtime_credential(cfg, handoff["grant"], runtime) == "synthetic"
    resolve_login.assert_awaited_once_with("session", record_activity=False)
    catalog.assert_awaited_once_with("tenant", "employee")
    for changes in ({"user_id": "other"}, {"main_id": "other"}, {"token_id": "other-login"},
                    {"mcp_company_credential": None}, {"expires_at": datetime.fromtimestamp(1, timezone.utc)}):
        with monkeypatch.context() as patch:
            patch.setattr(mcp_credential, "resolve_session_by_id", AsyncMock(return_value={
                "main_id": "tenant", "session": {**session, **changes},
            }))
            with pytest.raises(HTTPException) as stale:
                await mcp_credential.redeem_runtime_credential(cfg, handoff["grant"], runtime)
            assert stale.value.status_code == 401
    for changes in ({"source_scope": "personal"}, {"archive_digest": "a" * 64}, {"archive_id": "replacement"},
                    {"installation_id": "new"}, {"version": "1.0.1"}):
        catalog.return_value = [{**plugin, **changes}]
        with pytest.raises(HTTPException) as denied:
            await mcp_credential.redeem_runtime_credential(cfg, handoff["grant"], runtime)
        assert denied.value.status_code == 403
    assert not mcp_credential.authorized_plugin(cfg, {**plugin, "source_scope": "personal"})
    assert mcp_credential.authorized_plugin(cfg, {"source_scope": "organization", "spec": "directory@1.0.0"})
    assert mcp_credential.mcp_login_enabled(cfg)
    cfg.MOVO_ENTERPRISE_IDENTITY_ENABLED = False
    assert not mcp_credential.mcp_login_enabled(cfg)
    assert not mcp_credential.authorized_plugin(cfg, plugin)


def test_sandbox_does_not_bypass_fixture_restrictions(monkeypatch):
    monkeypatch.setenv("MOVO_SANDBOX_MANAGER_URL", "http://sandbox-manager")
    cfg = company_config(MOVO_ENTERPRISE_IDENTITY_ENABLED=True, MOVO_ENTERPRISE_MCP_POC_ENABLED=True)
    connector = {"source_scope": "organization", "name": mcp_credential.CONNECTOR_NAME}
    assert not mcp_credential.mcp_login_enabled(cfg)
    cfg.COMPANY_LOGIN_JWT_ISSUER = mcp_credential.FIXTURE_ISSUER
    assert mcp_credential.authorized_plugin(cfg, connector)
    assert not mcp_credential.authorized_plugin(cfg, {**connector, "source_scope": "personal"})
    assert not mcp_credential.authorized_plugin(cfg, {**connector, "name": "other", "spec": "other@1.0.0"})
    cfg.MOVO_ENTERPRISE_IDENTITY_ENABLED = False
    assert not mcp_credential.authorized_plugin(cfg, connector)


@pytest.mark.asyncio
async def test_concurrent_provisioning_never_adopts_a_matching_local_login(directory_db):
    identity = enterprise_identity.read_company_identity(company_config(), company_header()["Authorization"][7:])
    local = await directory_db.end_users.insert_one({"main_id": "tenant-a", "login_name": identity.username,
                                                    "name": identity.display_name, "status": "active"})
    employees = await asyncio.gather(*(enterprise_identity.resolve_ad_employee(directory_db, "tenant-a", identity) for _ in range(6)))
    assert len({row["_id"] for row in employees}) == 1
    assert employees[0]["_id"] != local.inserted_id
    assert employees[0]["login_name"] != identity.username
    assert len(directory_db.end_users.rows) == 2 and len(directory_db.user_identities.rows) == 1


@pytest.mark.asyncio
async def test_signed_work_ids_preserve_case_and_leading_zeroes(directory_db):
    users = []
    for work_id in ("E01", "e01", "E1"):
        token = company_header(workid=work_id)["Authorization"][7:]
        identity = enterprise_identity.read_company_identity(company_config(), token)
        user = await enterprise_identity.resolve_ad_employee(directory_db, "tenant-a", identity)
        assert user["source_user_id"] == work_id
        users.append(user["_id"])
    assert len(set(users)) == 3


@pytest.mark.asyncio
async def test_partial_provisioning_retries_same_id_and_existing_pending_link_is_not_replaced(directory_db):
    identity = enterprise_identity.read_company_identity(company_config(), company_header()["Authorization"][7:])
    scope = {"main_id": "tenant-a", "provider": "ad", "provider_user_id": identity.work_id}
    user_id = ObjectId()
    link = await directory_db.user_identities.insert_one({**scope, "user_id": str(user_id), "bind_status": "pending"})
    with pytest.raises(enterprise_identity.IdentityDenied):
        await enterprise_identity.resolve_ad_employee(directory_db, "tenant-a", identity)
    assert directory_db.end_users.rows == []
    await directory_db.user_identities.update_one(scope, {"$set": {"bind_status": "provisioning"}})
    employee = await enterprise_identity.resolve_ad_employee(directory_db, "tenant-a", identity)
    assert employee["_id"] == user_id
    assert employee["enterprise_binding_id"] == str(link.inserted_id)


@pytest.fixture
def pilot(monkeypatch):
    cfg = company_config(
        MOVO_ENTERPRISE_IDENTITY_ENABLED=True, MOVO_ENTERPRISE_MAIN_ID="tenant-a",
        END_USER_AUTH_SECRET="u" * 40, ASKAI_ADMIN_JWT_SECRET="a" * 40,
    )
    employee_id, binding_id = ObjectId(), ObjectId()
    employee = {"_id": employee_id, "main_id": "tenant-a", "login_name": "local-employee", "status": "active"}
    db = FakeDatabase(
        system_bootstrap=SimpleNamespace(find_one=AsyncMock(return_value={"completed": True})),
        end_users=SimpleNamespace(find_one=AsyncMock(return_value=employee), update_one=AsyncMock()),
        user_identities=SimpleNamespace(find_one=AsyncMock(return_value={"_id": binding_id, "user_id": str(employee_id), "bind_status": "bound"})),
        organizations=SimpleNamespace(find_one=AsyncMock(return_value={"org_name": "Test company"})),
        admin_sessions=SimpleNamespace(insert_one=AsyncMock()),
        end_user_sessions=SimpleNamespace(insert_one=AsyncMock(), find_one=AsyncMock(), update_one=AsyncMock()),
    )
    for module in (enterprise_login, auth, position_policy, end_user_session):
        monkeypatch.setattr(module, "get_settings", lambda: cfg)
        monkeypatch.setattr(module, "get_db", lambda: db)
    monkeypatch.setattr(enterprise_login, "refresh_admin_projection", AsyncMock(return_value=None))
    monkeypatch.setattr(enterprise_login, "load_tenant_candidates", AsyncMock(return_value=[]))
    monkeypatch.setattr(auth, "_profile_with_policy", AsyncMock(return_value={"username": "local-employee"}))
    app = FastAPI()
    app.include_router(enterprise_login.router)
    app.include_router(auth.router)
    return TestClient(app), cfg, db, employee, binding_id


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_discovery_preserves_configured_scheme(pilot, scheme):
    client, cfg, *_ = pilot
    cfg.MOVO_ENTERPRISE_AD_LOGIN_URL = f"{scheme}://company.invalid:7263/api/login/GetADName"
    assert client.get("/auth/enterprise/config").json() == {
        "enabled": True, "adLoginUrl": cfg.MOVO_ENTERPRISE_AD_LOGIN_URL,
    }
    cfg.MOVO_ENTERPRISE_IDENTITY_ENABLED = False
    assert client.get("/auth/enterprise/config").json() == {"enabled": False, "adLoginUrl": None}


def test_disabled_ad_keeps_native_password_login_and_session(pilot, monkeypatch):
    client, cfg, db, employee, _ = pilot
    cfg.MOVO_ENTERPRISE_IDENTITY_ENABLED = False
    employee["password_hash"], employee["password_salt"] = hash_password("test-password")
    db.end_users.find = lambda _: SimpleNamespace(to_list=AsyncMock(return_value=[employee]))
    monkeypatch.setattr(auth, "load_tenant_candidates", AsyncMock(return_value=[{"mainId": employee["main_id"]}]))
    result = client.post("/auth/login", json={"username": employee["login_name"], "password": "test-password"})
    assert result.json()["code"] == 0
    session = db.end_user_sessions.insert_one.await_args.args[0]
    assert session["user_id"] == str(employee["_id"])
    assert {"auth_source", "enterprise_binding_id", "mcp_company_credential"}.isdisjoint(session)
    db.user_identities.find_one.assert_not_awaited()


def test_flag_tenant_employee_binding_and_native_user_session(pilot):
    client, cfg, db, employee, binding_id = pilot
    headers = company_header()
    cfg.MOVO_ENTERPRISE_IDENTITY_ENABLED = False
    assert client.post("/auth/enterprise/login/user", headers=headers).status_code == 404
    cfg.MOVO_ENTERPRISE_IDENTITY_ENABLED = True
    assert client.post("/auth/login", json={"username": "legacy", "password": "legacy"}).status_code == 403
    assert client.post("/auth/login/select-tenant", json={"challengeToken": "challenge", "mainId": "tenant-a"}).status_code == 403
    assert client.post("/auth/admin-sso").status_code == 403
    assert client.post("/auth/enterprise/login/admin", headers=headers).status_code == 403
    response = client.post("/auth/enterprise/login/user", headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    session = db.end_user_sessions.insert_one.await_args.args[0]
    assert session["user_id"] == str(employee["_id"])
    assert session["enterprise_binding_id"] == str(binding_id)
    assert session["enterprise_work_id"] == "E01"
    assert db.user_identities.find_one.await_args.args[0]["provider"] == "ad"
    assert session["main_id"] == cfg.MOVO_ENTERPRISE_MAIN_ID
    assert (session["expires_at"] - session["created_at"]).total_seconds() == enterprise_identity.SESSION_TTL_SECONDS
    db.end_users.find_one.return_value = None
    assert client.post("/auth/enterprise/login/user", headers=headers).status_code == 403


def test_directory_login_cannot_rotate_linked_local_password(pilot):
    client, _, db, *_ = pilot
    data = client.post("/auth/enterprise/login/user", headers=company_header()).json()["data"]
    db.end_user_sessions.find_one.return_value = {"_id": ObjectId(), **db.end_user_sessions.insert_one.await_args.args[0]}
    db.end_users.update_one.assert_awaited_once()
    assert set(db.end_users.update_one.await_args.args[1]["$set"]) == {"last_login_at", "updated_at"}
    db.end_users.update_one.reset_mock()
    response = client.post(
        "/auth/password/change", headers={"Authorization": f"Bearer {data['token']}"},
        json={"currentPassword": "old-password", "newPassword": "new-password"},
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "enterprise_directory_read_only"
    db.end_users.update_one.assert_not_called()


@pytest.mark.asyncio
async def test_user_session_rechecks_exact_binding(pilot):
    client, _, db, _, binding_id = pilot
    data = client.post("/auth/enterprise/login/user", headers=company_header()).json()["data"]
    session = {"_id": ObjectId(), **db.end_user_sessions.insert_one.await_args.args[0]}
    db.end_user_sessions.find_one.return_value = session
    assert (await end_user_session.resolve_session_user(f"Bearer {data['token']}"))["main_id"] == "tenant-a"
    assert db.user_identities.find_one.await_args.args[0]["_id"] == binding_id
    db.user_identities.find_one.return_value = None
    with pytest.raises(HTTPException, match="enterprise_identity_unbound"):
        await end_user_session.resolve_session_user(f"Bearer {data['token']}")


def test_native_admin_session_is_tenant_and_binding_scoped(pilot):
    client, _, db, employee, binding_id = pilot
    enterprise_login.refresh_admin_projection.return_value = {
        "username": "local-employee", "role_name": "Organization Administrator", "org_name": "Company",
        "display_name": "Employee", "enterprise_revision": "rev-1", "group_code": enterprise_identity.ADMIN_GROUP,
    }
    response = client.post("/auth/enterprise/login/admin", headers=company_header(role="admin"))
    assert response.status_code == 200
    assert response.json()["data"]["profile"]["groupCode"] == enterprise_identity.ADMIN_GROUP
    stored = db.admin_sessions.insert_one.await_args.args[0]
    assert stored["enterprise_user_id"] == str(employee["_id"])
    assert stored["enterprise_binding_id"] == str(binding_id)
    assert stored["enterprise_revision"] == "rev-1"
    remaining = (stored["expires_at"] - datetime.now(timezone.utc)).total_seconds()
    assert enterprise_identity.SESSION_TTL_SECONDS - 5 < remaining <= enterprise_identity.SESSION_TTL_SECONDS


@pytest.mark.asyncio
async def test_demotion_revokes_only_managed_admin_sessions(pilot):
    _, _, db, employee, _ = pilot
    db.admin_accounts = SimpleNamespace(update_one=AsyncMock(), find_one=AsyncMock(return_value={"group_code": "system_admin"}))
    db.admin_sessions.update_many = AsyncMock()
    assert await enterprise_identity.refresh_admin_projection(db, employee, True) is None
    db.admin_accounts.update_one.assert_not_awaited()
    assert await enterprise_identity.refresh_admin_projection(db, employee, False) is None
    account_filter, _ = db.admin_accounts.update_one.await_args.args
    session_filter, update = db.admin_sessions.update_many.await_args.args
    assert account_filter["group_code"] == enterprise_identity.ADMIN_GROUP
    assert session_filter["main_id"] == employee["main_id"]
    assert session_filter["enterprise_user_id"] == str(employee["_id"])
    assert update["$set"]["status"] == "revoked"


@pytest.mark.asyncio
async def test_pilot_employee_without_role_is_denied_before_native_migration(pilot):
    _, cfg, db, employee, _ = pilot
    rows = SimpleNamespace(to_list=AsyncMock(return_value=[]))
    db.end_user_position_roles = SimpleNamespace(find=lambda _: rows)
    db.end_user_capability_overrides = SimpleNamespace(find=lambda _: SimpleNamespace(sort=lambda *_: rows))
    db.position_role_migrations = SimpleNamespace(find_one=AsyncMock(return_value=None))
    resolver = position_policy.MongoEmployeePolicyResolver()
    pilot_policy = await resolver.resolve("tenant-a", str(employee["_id"]))
    assert not any(pilot_policy.capabilities.values())
    cfg.MOVO_ENTERPRISE_IDENTITY_ENABLED = False
    legacy = await resolver.resolve("tenant-a", str(employee["_id"]))
    assert all(legacy.capabilities.values())
