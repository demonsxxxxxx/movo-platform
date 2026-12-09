"""Authorize the approved Connector against the current ordinary chat turn."""

import time
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import HTTPException

from app.core.db import get_db
from app.dsh_runtime.bindings import KernelBindingRepository
from app.dsh_runtime.profile.plugins import MongoPluginCatalog
from app.dsh_runtime.session_access import SessionReadAuthorizer, SessionReadDeniedError
from app.services.end_user_session import resolve_session_by_id
from app.services.mcp_login_credential import (
    REDEEM_PATH,
    _key,
    approved_connector,
    mcp_login_enabled,
    open_company_jwt,
    session_expiry,
)


AUDIENCE = "movo-dsh-mcp-turn"
TURN_TOOLS = frozenset({
    "mcp_connector_gateway_guidance", "mcp_connector_server_list", "mcp_connector_tool_search",
    "mcp_connector_tool_detail", "mcp_connector_invoke_tool",
})
_SCOPE = ("sid", "identity", "tenant", "sub", "binding", "conversation", "request", "message",
          "session", "parent", "profile", "runtime", "plugin", "version", "digest")


@dataclass(frozen=True)
class McpTurnLogin:
    session_id: str = field(repr=False)
    identity_id: str
    tenant_id: str
    user_id: str
    expires_at: int

    @classmethod
    def from_session(cls, session: dict) -> "McpTurnLogin | None":
        if (session.get("auth_source") != "enterprise-ad" or not session.get("mcp_company_credential")
                or not all(session.get(key) for key in ("token_id", "enterprise_binding_id", "main_id", "user_id"))):
            return None
        try:
            expiry, _ = session_expiry(session)
        except HTTPException:
            return None
        return cls(session["token_id"], session["enterprise_binding_id"], session["main_id"], session["user_id"], expiry)


def issue_turn_handoff(settings: Any, login: McpTurnLogin, binding: dict, profile: Any,
                       request_id: str, message_id: str) -> dict | None:
    turn = binding.get("active_turn") or {}
    speaker = (turn.get("turn_metadata") or {}).get("initiator_user_id")
    if (not mcp_login_enabled(settings) or turn.get("request_id") != request_id or turn.get("message_id") != message_id
            or turn.get("status") != "running" or turn.get("credential_cancelled")
            or not speaker or speaker != profile.subject_user_id or binding.get("preset_id") != "askai-enterprise"
            or binding.get("execution_location") != "server" or login.user_id != speaker
            or login.tenant_id != binding["tenant_id"] or profile.profile_version != binding.get("profile_version")
            or profile.runtime_placement != "legacy" or not binding.get("current") or login.expires_at <= time.time()):
        return None
    # The chat subprocess can ask its parent to dispatch a Connector tool.
    # Do not expose that channel to a Runtime executing other bundles.
    if len(profile.plugins) != 1 or profile.deferred_plugins:
        return None
    plugin = profile.plugins[0]
    if (not approved_connector(settings, plugin) or plugin.get("source_scope") != "organization"
            or not plugin.get("archive_id") or not plugin.get("archive_digest")):
        return None
    tools = sorted(
        name for name in TURN_TOOLS.intersection(plugin.get("tool_names", ()))
        if not (plugin.get("tool_requirements") or {}).get(name)
        and not any(name == tool.name for tool in profile.tools)
    )
    if not tools:
        return None
    runtime = "mcp-turn:" + request_id
    claims = {
        "aud": AUDIENCE, "exp": login.expires_at, "sid": login.session_id, "identity": login.identity_id,
        "tenant": binding["tenant_id"], "sub": speaker, "binding": binding["binding_id"],
        "conversation": binding["conversation_id"], "request": request_id, "message": message_id,
        "session": binding["kernel_session_id"], "parent": binding["runtime_id"], "profile": profile.profile_version,
        "runtime": runtime, "plugin": plugin["installation_id"], "version": plugin["version"],
        "digest": plugin["archive_digest"], "tools": tools,
    }
    return {
        "url": settings.BACKEND_INTERNAL_BASE_URL.rstrip("/") + REDEEM_PATH,
        "grant": jwt.encode(claims, _key(settings, b"turn-grant"), algorithm="HS256"),
        "pluginId": claims["plugin"], "pluginVersion": claims["version"], "pluginDigest": claims["digest"],
        "parentRuntimeId": claims["parent"], "parentSessionId": claims["session"],
        "isolationKey": runtime, "expiresAt": login.expires_at, "tools": tools,
    }


async def _require_active_turn(db: Any, claims: dict) -> None:
    try:
        lease = await SessionReadAuthorizer(db).authorize_read(
            claims["conversation"], tenant_id=claims["tenant"], user_id=claims["sub"],
        )
    except SessionReadDeniedError:
        raise HTTPException(403, "mcp_turn_inactive") from None
    run = lease.session.get("active_run") or {}
    if (run.get("run_id"), run.get("message_id"), run.get("initiator_user_id"), run.get("status")) != (
        claims["request"], claims["message"], claims["sub"], "running",
    ) or not await db[KernelBindingRepository.COLLECTION].find_one({
        "binding_id": claims["binding"], "conversation_id": claims["conversation"], "tenant_id": claims["tenant"],
        "current": True, "runtime_id": claims["parent"], "kernel_session_id": claims["session"],
        "profile_version": claims["profile"], "execution_location": "server", "preset_id": "askai-enterprise",
        "active_turn.request_id": claims["request"], "active_turn.message_id": claims["message"],
        "active_turn.status": "running", "active_turn.credential_cancelled": {"$ne": True},
        "active_turn.turn_metadata.initiator_user_id": claims["sub"],
    }, {"_id": 1}):
        raise HTTPException(403, "mcp_turn_inactive")


async def _require_connector(settings: Any, claims: dict, tool: str) -> None:
    plugins = await MongoPluginCatalog().list_enabled(claims["tenant"], claims["sub"])
    if not any(approved_connector(settings, p) and p.get("source_scope") == "organization"
               and p.get("archive_id") and p.get("archive_digest") == claims["digest"]
               and p["installation_id"] == claims["plugin"] and p["version"] == claims["version"]
               and tool in p.get("tool_names", ()) for p in plugins):
        raise HTTPException(403, "mcp_login_plugin_denied")


async def redeem_turn_credential(settings: Any, grant: str, runtime: str, tool: str) -> str:
    try:
        claims = jwt.decode(grant, _key(settings, b"turn-grant"), algorithms=["HS256"], audience=AUDIENCE,
                            options={"require": ["aud", "exp", "tools", *_SCOPE]})
        if (not all(isinstance(claims[k], str) and claims[k] for k in _SCOPE)
                or claims["runtime"] != runtime or tool not in TURN_TOOLS
                or not isinstance(claims["tools"], list) or tool not in claims["tools"]):
            raise ValueError
    except (jwt.PyJWTError, ValueError, TypeError, RecursionError, OverflowError):
        raise HTTPException(401, "mcp_login_required") from None

    db = get_db()
    await _require_active_turn(db, claims)
    await _require_connector(settings, claims, tool)
    resolved = await resolve_session_by_id(claims["sid"])
    session = resolved["session"]
    if (resolved["main_id"] != claims["tenant"] or session.get("user_id") != claims["sub"]
            or session.get("auth_source") != "enterprise-ad" or session.get("enterprise_binding_id") != claims["identity"]):
        raise HTTPException(401, "mcp_login_required")
    encrypted = session.get("mcp_company_credential")
    token = open_company_jwt(settings, claims["sid"], encrypted)
    await _require_connector(settings, claims, tool)
    await _require_active_turn(db, claims)
    if not await db.end_user_sessions.find_one({
        "token_id": claims["sid"], "status": "active", "mcp_company_credential": encrypted,
        "enterprise_binding_id": claims["identity"], "main_id": claims["tenant"], "user_id": claims["sub"],
    }, {"_id": 1}):
        raise HTTPException(401, "mcp_login_required")
    if claims["exp"] <= time.time():
        raise HTTPException(401, "mcp_login_required")
    session_expiry(session)
    return token
