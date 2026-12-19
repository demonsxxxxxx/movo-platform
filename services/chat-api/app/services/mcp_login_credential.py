"""Session-bound credential handoff to an authorized organization plugin."""

from __future__ import annotations

import base64
import binascii
from datetime import timezone
import hmac
import json
import re
import secrets
import time
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
import jwt

from app.dsh_runtime.plugin_management.source_policy import is_supported_plugin_source
from app.services.end_user_session import resolve_session_by_id
from app.services.enterprise_identity import SESSION_SOURCE


CONNECTOR_NAME = "dsh-mcp-connector"
REDEEM_PATH = "/internal/dsh/mcp-login-credential"
GRANT_AUDIENCE = "movo-dsh-mcp-login"
FIXTURE_ISSUER = "movo-mcp-poc-fixture"


def fixture_poc_enabled(settings: Any) -> bool:
    return (settings.MOVO_ENTERPRISE_IDENTITY_ENABLED and settings.MOVO_ENTERPRISE_MCP_POC_ENABLED
            and settings.COMPANY_LOGIN_JWT_ISSUER == FIXTURE_ISSUER)


def mcp_login_enabled(settings: Any) -> bool:
    if settings.MOVO_ENTERPRISE_MCP_POC_ENABLED:
        return fixture_poc_enabled(settings)
    return settings.MOVO_ENTERPRISE_IDENTITY_ENABLED


def authorized_plugin(settings: Any, plugin: dict) -> bool:
    if not mcp_login_enabled(settings) or plugin.get("source_scope") != "organization":
        return False
    if fixture_poc_enabled(settings):
        return plugin.get("name") == CONNECTOR_NAME
    if plugin.get("archive_id") or plugin.get("archive_digest"):
        return bool(plugin.get("archive_id") and re.fullmatch(r"[0-9a-f]{64}", plugin.get("archive_digest", "")))
    return is_supported_plugin_source(plugin.get("spec", ""))


def plugin_binding(plugin: dict) -> str:
    # Include the installed source, not just the version: an admin can replace a package in place.
    # Runtime Host materializes archive specs as local paths before loading them.
    source = (plugin["archive_id"], plugin["archive_digest"]) if plugin.get("archive_id") else (
        plugin.get("spec", ""), plugin.get("registry", ""),
    )
    return json.dumps([plugin["installation_id"], plugin["name"], plugin["version"], *source],
                      ensure_ascii=False, separators=(",", ":"))


def _key(settings: Any, purpose: bytes) -> bytes:
    secret = settings.END_USER_AUTH_SECRET.encode("utf-8")
    if len(secret) < 32:
        raise HTTPException(503, "mcp_login_unavailable")
    return hmac.digest(secret, b"movo-mcp-login/v1/" + purpose, "sha256")


def seal_company_jwt(settings: Any, session_id: str, company_jwt: str) -> str:
    nonce = secrets.token_bytes(12)
    encrypted = AESGCM(_key(settings, b"storage")).encrypt(nonce, company_jwt.encode(), session_id.encode())
    return base64.urlsafe_b64encode(nonce + encrypted).decode("ascii")


def issue_runtime_credential(settings: Any, session: dict, plugin: dict, profile_version: str) -> tuple[str, dict, int]:
    if not authorized_plugin(settings, plugin):
        raise HTTPException(401, "mcp_login_required")
    expiry, ttl = require_login_session(session)
    session_id = session["token_id"]
    package = plugin_binding(plugin)
    scope = f"{session_id}:{package}:{profile_version}"
    isolation = "mcp-login:" + hmac.digest(_key(settings, b"isolation"), scope.encode(), "sha256").hex()
    grant = jwt.encode({
        "aud": GRANT_AUDIENCE, "exp": expiry, "sid": session_id,
        "tenant": session["main_id"], "sub": session["user_id"], "package": package,
        "profile": profile_version, "runtime": isolation,
    }, _key(settings, b"grant"), algorithm="HS256")
    return isolation, {
        "url": settings.BACKEND_INTERNAL_BASE_URL.rstrip("/") + REDEEM_PATH,
        "grant": grant, "pluginBinding": package, "expiresAt": str(expiry),
    }, ttl


def require_login_session(session: dict) -> tuple[int, int]:
    """Both handoffs use the same signed-in employee and MOVO session lifetime."""
    expiry = session.get("expires_at")
    if (session.get("auth_source") != SESSION_SOURCE or not session.get("mcp_company_credential")
            or not all(session.get(key) for key in ("token_id", "main_id", "user_id")) or expiry is None):
        raise HTTPException(401, "mcp_login_required")
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    expires_at = int(expiry.timestamp())
    ttl = expires_at - int(time.time())
    if ttl <= 0:
        raise HTTPException(401, "mcp_login_required")
    return expires_at, ttl


def credential_for_grant(resolved: dict, claims: dict) -> str:
    """Check a freshly resolved login, including the binding carried by turn grants."""
    session = resolved["session"]
    require_login_session(session)
    if (session["token_id"] != claims["sid"] or resolved["main_id"] != claims["tenant"]
            or session["main_id"] != claims["tenant"] or session["user_id"] != claims["sub"]
            or ("identity" in claims and session.get("enterprise_binding_id") != claims["identity"])):
        raise HTTPException(401, "mcp_login_required")
    return session["mcp_company_credential"]


def open_company_jwt(settings: Any, sid: str, encrypted: str | None) -> str:
    try:
        packed = base64.urlsafe_b64decode(encrypted)
        return AESGCM(_key(settings, b"storage")).decrypt(packed[:12], packed[12:], sid.encode()).decode()
    except (InvalidTag, binascii.Error, ValueError, TypeError):
        raise HTTPException(401, "mcp_login_required") from None


async def redeem_runtime_credential(settings: Any, grant: str, isolation: str) -> str:
    try:
        claims = jwt.decode(grant, _key(settings, b"grant"), algorithms=["HS256"], audience=GRANT_AUDIENCE,
                            options={"require": ["aud", "exp", "sid", "tenant", "sub", "package", "profile", "runtime"]})
        if not all(isinstance(claims[k], str) and claims[k] for k in ("sid", "tenant", "sub", "package", "profile", "runtime")):
            raise ValueError
        if claims["runtime"] != isolation:
            raise ValueError
    except (jwt.PyJWTError, ValueError, TypeError, RecursionError, OverflowError):
        raise HTTPException(401, "mcp_login_required") from None

    # A plugin can poll without an open page. Revalidate without marking the user active.
    resolved = await resolve_session_by_id(claims["sid"], record_activity=False)
    encrypted = credential_for_grant(resolved, claims)
    # A disabled/uninstalled plugin must not redeem credentials already granted at launch.
    from app.dsh_runtime.profile.plugins import MongoPluginCatalog

    plugins = await MongoPluginCatalog().list_enabled(claims["tenant"], claims["sub"])
    if not any(authorized_plugin(settings, p) and plugin_binding(p) == claims["package"] for p in plugins):
        raise HTTPException(403, "mcp_login_plugin_denied")
    return open_company_jwt(settings, claims["sid"], encrypted)
