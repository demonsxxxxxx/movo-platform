"""Session-bound credential handoff to the approved enterprise Connector."""

from __future__ import annotations

import base64
import binascii
from datetime import timezone
import hmac
import re
import secrets
import time
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
import jwt

from app.services.end_user_session import resolve_session_by_id


CONNECTOR_NAME = "dsh-mcp-connector"
REDEEM_PATH = "/internal/dsh/mcp-login-credential"
GRANT_AUDIENCE = "movo-dsh-mcp-login"
FIXTURE_ISSUER = "movo-mcp-poc-fixture"


def fixture_poc_enabled(settings: Any) -> bool:
    # The current Connector writes the derived MCP client configuration. Do
    # not hand real company credentials to that loader in this proof of concept.
    return (settings.MOVO_ENTERPRISE_IDENTITY_ENABLED and settings.MOVO_ENTERPRISE_MCP_POC_ENABLED
            and settings.COMPANY_LOGIN_JWT_ISSUER == FIXTURE_ISSUER)


def mcp_login_enabled(settings: Any) -> bool:
    return fixture_poc_enabled(settings) or (
        settings.MOVO_ENTERPRISE_IDENTITY_ENABLED
        and bool(re.fullmatch(r"[0-9a-f]{64}", settings.MOVO_ENTERPRISE_MCP_CONNECTOR_DIGEST))
    )


def approved_connector(settings: Any, plugin: dict) -> bool:
    return plugin.get("name") == CONNECTOR_NAME and (
        fixture_poc_enabled(settings) or (
            mcp_login_enabled(settings) and plugin.get("source_scope") == "organization"
            and plugin.get("archive_digest") == settings.MOVO_ENTERPRISE_MCP_CONNECTOR_DIGEST
        )
    )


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
    if (session.get("auth_source") != "enterprise-ad" or not session.get("mcp_company_credential")
            or not session.get("expires_at") or not approved_connector(settings, plugin)):
        raise HTTPException(401, "mcp_login_required")
    session_id = session["token_id"]
    scope = f"{session_id}:{plugin['installation_id']}:{profile_version}"
    isolation = "mcp-login:" + hmac.digest(_key(settings, b"isolation"), scope.encode(), "sha256").hex()
    expiry, ttl = session_expiry(session)
    grant = jwt.encode({
        "aud": GRANT_AUDIENCE, "exp": expiry, "sid": session_id,
        "tenant": session["main_id"], "sub": session["user_id"], "plugin": plugin["installation_id"],
        "version": plugin["version"], "profile": profile_version, "runtime": isolation,
    }, _key(settings, b"grant"), algorithm="HS256")
    return isolation, {
        "url": settings.BACKEND_INTERNAL_BASE_URL.rstrip("/") + REDEEM_PATH,
        "grant": grant, "pluginId": plugin["installation_id"], "pluginVersion": plugin["version"],
        "pluginDigest": plugin.get("archive_digest", ""), "expiresAt": str(expiry),
    }, ttl


def session_expiry(session: dict) -> tuple[int, int]:
    expiry = session.get("expires_at")
    if expiry is None:
        raise HTTPException(401, "mcp_login_required")
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    expires_at = int(expiry.timestamp())
    ttl = expires_at - int(time.time())
    if ttl <= 0:
        raise HTTPException(401, "mcp_login_required")
    return expires_at, ttl


def open_company_jwt(settings: Any, sid: str, encrypted: str | None) -> str:
    try:
        packed = base64.urlsafe_b64decode(encrypted)
        return AESGCM(_key(settings, b"storage")).decrypt(packed[:12], packed[12:], sid.encode()).decode()
    except (InvalidTag, binascii.Error, ValueError, TypeError):
        raise HTTPException(401, "mcp_login_required") from None


async def redeem_runtime_credential(settings: Any, grant: str, isolation: str) -> str:
    try:
        claims = jwt.decode(grant, _key(settings, b"grant"), algorithms=["HS256"], audience=GRANT_AUDIENCE,
                            options={"require": ["aud", "exp", "sid", "tenant", "sub", "plugin", "version", "profile", "runtime"]})
        if not all(isinstance(claims[k], str) and claims[k] for k in ("sid", "tenant", "sub", "plugin", "version", "profile", "runtime")):
            raise ValueError
        if claims["runtime"] != isolation:
            raise ValueError
    except (jwt.PyJWTError, ValueError, TypeError, RecursionError, OverflowError):
        raise HTTPException(401, "mcp_login_required") from None

    resolved = await resolve_session_by_id(claims["sid"])
    session = resolved["session"]
    if (session.get("auth_source") != "enterprise-ad" or resolved["main_id"] != claims["tenant"]
            or session.get("user_id") != claims["sub"] or not session.get("mcp_company_credential")):
        raise HTTPException(401, "mcp_login_required")
    # A disabled/uninstalled connector must not redeem credentials already granted at launch.
    from app.dsh_runtime.profile.plugins import MongoPluginCatalog

    plugins = await MongoPluginCatalog().list_enabled(claims["tenant"], claims["sub"])
    if not any(approved_connector(settings, p) and p["installation_id"] == claims["plugin"]
               and p["version"] == claims["version"] for p in plugins):
        raise HTTPException(403, "mcp_login_plugin_denied")
    return open_company_jwt(settings, claims["sid"], session["mcp_company_credential"])
