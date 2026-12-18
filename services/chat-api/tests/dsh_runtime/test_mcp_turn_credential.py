from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from bson import ObjectId
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.endpoints import dsh_chat, mcp_login_credential as endpoint
from app.services import mcp_turn_credential as service
from app.services.mcp_login_credential import seal_company_jwt


LIST = "mcp_connector_server_list"
INVOKE = "mcp_connector_invoke_tool"


class Collection:
    def __init__(self, row):
        self.row = row

    async def find_one(self, query, *_):
        for key, expected in query.items():
            value = self.row
            for part in key.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            if isinstance(expected, dict) and "$ne" in expected:
                if value == expected["$ne"]:
                    return None
            elif value != expected:
                return None
        return self.row.copy()


class Database(dict):
    __getattr__ = dict.__getitem__


@pytest.mark.parametrize("placement", ["legacy", "enterprise-host"])
def test_callback_is_reusable_only_while_the_original_speaker_and_turn_are_authorized(monkeypatch, placement):
    digest = "a" * 64
    cfg = SimpleNamespace(MOVO_ENTERPRISE_IDENTITY_ENABLED=True, MOVO_ENTERPRISE_MCP_POC_ENABLED=False,
                          END_USER_AUTH_SECRET="fixture-key" * 4,
                          BACKEND_INTERNAL_BASE_URL="http://chat-api:8000")
    approved = {"name": "dsh-mcp-connector", "version": "1.0.6", "installation_id": "approved",
                "source_scope": "organization", "archive_id": "a" * 32, "archive_digest": digest,
                "tool_names": [LIST, INVOKE, "mcp_connector_configure"], "session_tools": [LIST, INVOKE]}
    request, message, thread = f"turn-{uuid4()}", "message", ObjectId()
    active = {"request_id": request, "message_id": message, "status": "running",
              "turn_metadata": {"initiator_user_id": "speaker"}}
    binding = {"binding_id": "binding", "conversation_id": str(thread), "tenant_id": "tenant",
               "user_id": "owner", "current": True, "runtime_id": "parent", "kernel_session_id": "dsh-session",
               "profile_version": "profile", "execution_location": "server", "preset_id": "askai-enterprise",
               "active_turn": active}
    profile = SimpleNamespace(subject_user_id="speaker", profile_version="profile", runtime_placement="legacy",
                              plugins=[approved], deferred_plugins=[], tools=[])
    session = {"token_id": "original-session", "status": "active", "main_id": "tenant", "user_id": "speaker",
               "auth_source": "enterprise-ad", "enterprise_binding_id": "identity",
               "expires_at": datetime.now(timezone.utc) + timedelta(minutes=10),
               "mcp_company_credential": seal_company_jwt(cfg, "original-session", "fixture-company-token")}
    db = Database(chat_sessions=Collection({"_id": thread, "main_id": "tenant", "user_id": "owner",
                      "active_run": {"run_id": request, "message_id": message, "status": "running",
                                     "initiator_user_id": "speaker"}}),
                  session_participants=Collection({}), end_user_sessions=Collection(session),
                  agent_kernel_bindings=Collection(binding))
    login = service.McpTurnLogin.from_session(session)
    assert service.issue_turn_handoff(cfg, replace(login, user_id="owner"), binding, profile, request, message) is None
    assert service.issue_turn_handoff(cfg, replace(login, tenant_id="other"), binding, profile, request, message) is None
    mixed = SimpleNamespace(**{**vars(profile), "plugins": [approved, {"name": "other-plugin"}]})
    assert service.issue_turn_handoff(cfg, login, binding, mixed, request, message) is None
    other = {**approved, "name": "directory", "installation_id": "directory-id",
             "tool_names": ["people", "bash", "local", "conflict"], "tool_requirements": {"local": ["workspace"]},
             "session_tools": ["people", "bash", "local", "conflict"]}
    mixed.plugins = [approved, {**other, "source_scope": "personal"}]
    assert service.issue_turn_handoff(cfg, login, binding, mixed, request, message) is None
    profile.plugins.append(other)
    profile.tools.append(SimpleNamespace(name="conflict"))
    if placement == "enterprise-host":
        monkeypatch.setenv("MOVO_SANDBOX_MANAGER_URL", "http://sandbox-manager")
        personal = {**other, "name": "personal", "source_scope": "personal", "installation_id": "personal-id",
                    "tool_names": ["private", "ambiguous"], "session_tools": ["private", "ambiguous"]}
        other["tool_names"].extend(["ambiguous", "duplicate", "missing"])
        other["session_tools"].extend(["ambiguous", "duplicate", "missing"])
        for plugin in (approved, other, personal):
            plugin["deferred_tool_contracts"] = [
                {"name": name, "description": name, "schema": {}} for name in plugin["tool_names"] if name != "missing"
            ]
        other["deferred_tool_contracts"].append({"name": "duplicate", "description": "duplicate", "schema": {}})
        profile.deferred_plugins = [approved, other, personal]
        profile.plugins = []
        assert service.issue_turn_handoff(cfg, login, binding, profile, request, message) is None
        profile.runtime_placement = placement
        mixed = SimpleNamespace(**{**vars(profile), "plugins": [approved]})
        assert service.issue_turn_handoff(cfg, login, binding, mixed, request, message) is None
    handoff, second = service.issue_turn_handoff(cfg, login, binding, profile, request, message)["targets"]
    assert handoff["tools"] == sorted([LIST, INVOKE])
    assert handoff["expiresAt"] == login.expires_at
    assert second["tools"] == ["people"]
    assert handoff["isolationKey"] != second["isolationKey"]
    assert "fixture-company-token" not in str(handoff)
    app = FastAPI()
    app.include_router(endpoint.router)
    membership = AsyncMock(return_value=True)
    plugins = AsyncMock(return_value=[approved, other])

    async def original_login(sid):
        assert sid == "original-session"
        if session["status"] != "active":
            raise HTTPException(401, "session_not_found")
        return {"main_id": "tenant", "session": session.copy()}

    with (patch.object(service, "get_db", return_value=db), patch.object(endpoint, "get_settings", return_value=cfg),
          patch.object(service, "resolve_session_by_id", side_effect=original_login),
          patch.object(service.MongoPluginCatalog, "list_enabled", plugins),
          patch("app.dsh_runtime.session_access.SessionParticipantsRepository.is_member", membership), TestClient(app) as client):
        def redeem(tool=LIST, *, runtime=handoff["isolationKey"], grant=handoff["grant"]):
            return client.post(service.REDEEM_PATH, json={"runtime": runtime, "tool": tool},
                               headers={"Authorization": f"Bearer {grant}"})

        for tool in (LIST, INVOKE, LIST):
            response = redeem(tool)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert response.json() == {"access_token": "fixture-company-token"}
        assert redeem("people", runtime=second["isolationKey"], grant=second["grant"]).status_code == 200
        assert redeem("people").status_code == 401
        plugins.return_value = [approved, {**other, "tool_names": [LIST]}]
        assert redeem().status_code == 403
        plugins.return_value = [{**approved, "session_tools": []}]
        assert redeem().status_code == 403
        plugins.return_value = [{**approved, "source_scope": "personal"}]
        assert redeem().status_code == 403
        plugins.return_value = [approved]
        assert redeem("mcp_connector_configure").status_code == 401
        assert redeem(runtime=f"mcp-turn:turn-{uuid4()}:0").status_code == 401
        assert redeem(grant="browser-token").status_code == 401
        plugins.return_value = [{**approved, "archive_digest": "b" * 64}]
        assert redeem().status_code == 403
        plugins.return_value = [approved]
        membership.return_value = False
        assert redeem().status_code == 403
        membership.return_value = True
        active["credential_cancelled"] = True
        assert redeem().status_code == 403
        active.pop("credential_cancelled")
        active["request_id"] = f"turn-{uuid4()}"
        assert redeem().status_code == 403
        active["request_id"] = request
        session["enterprise_binding_id"] = "rebound"
        assert redeem().status_code == 401
        session["enterprise_binding_id"] = "identity"
        session["status"] = "revoked"
        assert redeem().status_code == 401
        session["status"] = "active"
        session["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        assert redeem().status_code == 401
        session["expires_at"] = datetime.now(timezone.utc) + timedelta(minutes=1)

        async def cancel_during_lookup(sid):
            result = await original_login(sid)
            active["credential_cancelled"] = True
            return result

        with patch.object(service, "resolve_session_by_id", side_effect=cancel_during_lookup):
            assert redeem().status_code == 403


def test_chat_takes_only_the_authenticated_sessions_reference():
    expected = {"auth_source": "enterprise-ad", "token_id": "signed-in", "enterprise_binding_id": "identity",
                "main_id": "tenant", "user_id": "speaker", "mcp_company_credential": "sealed",
                "expires_at": datetime.now(timezone.utc) + timedelta(minutes=10)}
    turn = SimpleNamespace(conversation_id="conversation", message_id="message", user_message_id="user-message")
    chat = SimpleNamespace(prepare_turn=AsyncMock(return_value=turn), stream=lambda *_a, **_k: iter(["{}\n"]))
    app = FastAPI()
    app.include_router(dsh_chat.router)
    selection = SimpleNamespace(selected_skill_id=None, selected_command_id=None, selected_writing_skill_id=None)
    with (patch.object(dsh_chat, "_resolve_session_user", new=AsyncMock(return_value={
              "user": {"_id": "speaker"}, "main_id": "tenant", "session": expected,
          })), patch.object(dsh_chat, "assert_quota_available", new=AsyncMock()),
          patch.object(dsh_chat, "admit_skill_selection", new=AsyncMock(return_value=selection)),
          patch.object(dsh_chat.dsh_runtime_application, "require_chat", return_value=chat), TestClient(app) as client):
        response = client.post("/chat", json={"messages": [{"role": "user", "content": "list services"}],
                               "mcpTurn": {"grant": "forged"}, "output_spec": {"mcp_login": "forged"}},
                               headers={"Authorization": "Bearer fixture"})
    assert response.status_code == 200
    received = chat.prepare_turn.await_args.kwargs
    assert received["mcp_login"].session_id == "signed-in"
    assert "sealed" not in repr(received)
    assert "forged" not in repr(received)
    assert "signed-in" not in response.text
