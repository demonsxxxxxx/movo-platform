"""Authorize organization plugins against the current ordinary chat turn."""

import time
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import HTTPException

from app.core.db import get_db
from app.dsh_runtime.bindings import KernelBindingRepository
from app.dsh_runtime.plugin_management.invocation import plugin_for_tool
from app.dsh_runtime.profile.plugin_placement import RESERVED_TOOL_NAMES, deferred_tool_contracts
from app.dsh_runtime.profile.plugins import MongoPluginCatalog
from app.dsh_runtime.session_access import SessionReadAuthorizer, SessionReadDeniedError
from app.services.end_user_session import resolve_session_by_id
from app.services.mcp_login_credential import (
    REDEEM_PATH,
    _key,
    authorized_plugin,
    credential_for_grant,
    mcp_login_enabled,
    open_company_jwt,
    plugin_binding,
    require_login_session,
)


AUDIENCE = "movo-dsh-mcp-turn"
_SCOPE = ("sid", "identity", "tenant", "sub", "binding", "conversation", "request", "message",
          "session", "parent", "profile", "runtime", "package")


@dataclass(frozen=True)
class McpTurnLogin:
    session_id: str = field(repr=False)
    identity_id: str
    tenant_id: str
    user_id: str
    expires_at: int

    @classmethod
    def from_session(cls, session: dict) -> "McpTurnLogin | None":
        if not session.get("enterprise_binding_id"):
            return None
        try:
            expiry, _ = require_login_session(session)
        except HTTPException:
            return None
        return cls(session["token_id"], session["enterprise_binding_id"], session["main_id"], session["user_id"], expiry)


def _session_tool(plugin: dict, name: str) -> bool:
    return (name in plugin.get("session_tools", ()) and name not in RESERVED_TOOL_NAMES
            and not (plugin.get("tool_requirements") or {}).get(name))


def issue_turn_handoff(settings: Any, login: McpTurnLogin, binding: dict, profile: Any,
                       request_id: str, message_id: str) -> dict | None:
    turn = binding.get("active_turn") or {}
    speaker = (turn.get("turn_metadata") or {}).get("initiator_user_id")
    if (not mcp_login_enabled(settings) or turn.get("request_id") != request_id or turn.get("message_id") != message_id
            or turn.get("status") != "running" or turn.get("credential_cancelled")
            or not speaker or speaker != profile.subject_user_id or binding.get("preset_id") != "askai-enterprise"
            or binding.get("execution_location") != "server" or login.user_id != speaker
            or login.tenant_id != binding["tenant_id"] or profile.profile_version != binding.get("profile_version")
            or not binding.get("current") or login.expires_at <= time.time()):
        return None
    deferred = profile.runtime_placement == "enterprise-host"
    if deferred and not profile.plugins:
        plugins = profile.deferred_plugins
    elif profile.runtime_placement == "legacy" and not profile.deferred_plugins:
        # Any code in the shared chat subprocess can send IPC messages to its parent.
        plugins = profile.plugins
        if not all(authorized_plugin(settings, p) for p in plugins):
            return None
    else:
        return None
    blocked = {tool.name for tool in profile.tools}
    targets = []
    for plugin in plugins:
        names = plugin.get("tool_names", ())
        if deferred:
            # Deferred plugins run separately, but conflicting owners still block a name.
            if not authorized_plugin(settings, plugin):
                continue
            contracts = deferred_tool_contracts(
                {"toolContracts": plugin.get("deferred_tool_contracts")}, names, plugin.get("tool_requirements", {}),
            )
            names = [contract["name"] for contract in contracts]
        tools = sorted(name for name in names
                       if name not in blocked and _session_tool(plugin, name)
                       and plugin_for_tool(plugins, name) is plugin)
        if not tools:
            continue
        runtime = f"mcp-turn:{request_id}:{len(targets)}"
        package = plugin_binding(plugin)
        claims = {
            "aud": AUDIENCE, "exp": login.expires_at, "sid": login.session_id, "identity": login.identity_id,
            "tenant": binding["tenant_id"], "sub": speaker, "binding": binding["binding_id"],
            "conversation": binding["conversation_id"], "request": request_id, "message": message_id,
            "session": binding["kernel_session_id"], "parent": binding["runtime_id"], "profile": profile.profile_version,
            "runtime": runtime, "package": package, "tools": tools,
        }
        targets.append({
            "url": settings.BACKEND_INTERNAL_BASE_URL.rstrip("/") + REDEEM_PATH,
            "grant": jwt.encode(claims, _key(settings, b"turn-grant"), algorithm="HS256"),
            "pluginBinding": package, "isolationKey": runtime, "expiresAt": login.expires_at, "tools": tools,
        })
    if not targets:
        return None
    return {"parentRuntimeId": binding["runtime_id"], "parentSessionId": binding["kernel_session_id"],
            "targets": targets}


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


async def _require_plugin(settings: Any, claims: dict, tool: str) -> None:
    plugins = await MongoPluginCatalog().list_enabled(claims["tenant"], claims["sub"])
    plugin = plugin_for_tool(plugins, tool)
    if (not plugin or not authorized_plugin(settings, plugin) or plugin_binding(plugin) != claims["package"]
            or not _session_tool(plugin, tool)):
        raise HTTPException(403, "mcp_login_plugin_denied")


async def redeem_turn_credential(settings: Any, grant: str, runtime: str, tool: str) -> str:
    try:
        claims = jwt.decode(grant, _key(settings, b"turn-grant"), algorithms=["HS256"], audience=AUDIENCE,
                            options={"require": ["aud", "exp", "tools", *_SCOPE]})
        if (not all(isinstance(claims[k], str) and claims[k] for k in _SCOPE)
                or claims["runtime"] != runtime or not tool
                or not isinstance(claims["tools"], list) or tool not in claims["tools"]):
            raise ValueError
    except (jwt.PyJWTError, ValueError, TypeError, RecursionError, OverflowError):
        raise HTTPException(401, "mcp_login_required") from None

    db = get_db()
    await _require_active_turn(db, claims)
    await _require_plugin(settings, claims, tool)
    resolved = await resolve_session_by_id(claims["sid"])
    encrypted = credential_for_grant(resolved, claims)
    token = open_company_jwt(settings, claims["sid"], encrypted)
    await _require_plugin(settings, claims, tool)
    await _require_active_turn(db, claims)
    if not await db.end_user_sessions.find_one({
        "token_id": claims["sid"], "status": "active", "mcp_company_credential": encrypted,
        "enterprise_binding_id": claims["identity"], "main_id": claims["tenant"], "user_id": claims["sub"],
    }, {"_id": 1}):
        raise HTTPException(401, "mcp_login_required")
    if claims["exp"] <= time.time():
        raise HTTPException(401, "mcp_login_required")
    require_login_session(resolved["session"])
    return token
