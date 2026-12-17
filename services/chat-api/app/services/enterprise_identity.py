"""Verify the company login and provision native MOVO employee accounts."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import jwt
from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.product_edition import member_limit
from app.services.end_user_tenant_access import resolve_space_type


SESSION_SOURCE = "enterprise-ad"
ADMIN_GROUP = "movo_enterprise_admin"
SESSION_TTL_SECONDS = 8 * 60 * 60
WORK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+\-]{0,127}\Z")
REQUIRED_COMPANY_CLAIMS = {
    "workid", "username", "cnname", "depart", "role", "iat", "nbf", "exp", "iss", "aud",
}


class IdentityDenied(Exception):
    """The identity does not satisfy company or MOVO admission rules."""


class IdentityUnavailable(Exception):
    """The verifier or account provisioning is unavailable."""


@dataclass(frozen=True)
class CompanyIdentity:
    work_id: str
    username: str
    display_name: str
    is_admin: bool
    expires_at: int


def safe_work_id(value: object) -> str:
    if not isinstance(value, str) or not WORK_ID.fullmatch(value) or ".." in value:
        raise IdentityDenied
    return value


def is_enterprise_http_url(value: str) -> bool:
    """Accept explicitly configured HTTP or HTTPS endpoints, without URL credentials."""
    try:
        parsed = urlsplit(value)
        port = parsed.port
        return bool(
            parsed.scheme in {"http", "https"} and parsed.hostname and (port is None or port > 0)
            and parsed.username is None and parsed.password is None
            and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "\\?#" for c in value)
        )
    except ValueError:
        return False


def _required_text(claims: dict, name: str, max_length: int) -> str:
    value = claims[name]
    if (not isinstance(value, str) or not value or value != value.strip() or len(value) > max_length
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise IdentityDenied
    return value


def read_company_identity(settings: Any, token: str) -> CompanyIdentity:
    """Validate the same company JWT contract as AI Platform without a second service."""
    key = settings.COMPANY_LOGIN_JWT_SECRET.get_secret_value()
    issuer = settings.COMPANY_LOGIN_JWT_ISSUER.strip()
    audience = settings.COMPANY_LOGIN_JWT_AUDIENCE.strip()
    if len(key.encode()) < 32 or not issuer or not audience:
        raise IdentityUnavailable
    try:
        claims = jwt.decode(token, key, algorithms=["HS256"], issuer=issuer, audience=audience,
                            options={"require": list(REQUIRED_COMPANY_CLAIMS)})
    except (jwt.PyJWTError, TypeError, ValueError, OverflowError, RecursionError):
        raise IdentityDenied from None
    work_id = safe_work_id(claims["workid"])
    username = _required_text(claims, "username", 128)
    name = _required_text(claims, "cnname", 128)
    _required_text(claims, "depart", 160)
    roles = {role.strip().casefold() for role in _required_text(claims, "role", 512).split(",") if role.strip()}
    expiry = claims["exp"]
    if not roles or type(expiry) is not int or expiry <= 0:
        raise IdentityDenied
    admins = {value.strip().casefold() for value in settings.MOVO_ENTERPRISE_ADMIN_IDS.split(",") if value.strip()}
    is_admin = bool(roles & {"admin", "developer"} or admins & {work_id.casefold(), username.casefold()})
    return CompanyIdentity(work_id, username, name, is_admin, expiry)


async def ensure_ad_binding_index(db: Any) -> None:
    # Same index as the native employee directory; required for concurrent first sign-ins.
    await db.user_identities.create_index(
        [("main_id", 1), ("provider", 1), ("provider_user_id", 1)],
        unique=True, name="identity_provider_user_unique",
    )


async def _reserve_ad_binding(db: Any, scope: dict) -> dict:
    now = datetime.now(timezone.utc)
    # Reserve the same user ID for every retry, including after a partial write.
    try:
        link = await db.user_identities.find_one_and_update(
            scope, {"$setOnInsert": {
                "user_id": str(ObjectId()), "bind_status": "provisioning", "is_primary": True,
                "created_at": now, "updated_at": now,
            }}, upsert=True, return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        link = await db.user_identities.find_one(scope)
    if not link:
        raise IdentityUnavailable
    return link


async def _provision_employee(db: Any, link: dict, user_scope: dict, organization: dict, identity: CompanyIdentity) -> None:
    owned = {**user_scope, "enterprise_ad_binding_id": str(link["_id"])}
    if not await db.end_users.find_one(owned):
        limit = member_limit(organization)
        if limit is not None and await db.end_users.count_documents({"main_id": link["main_id"]}) >= limit:
            raise IdentityDenied
        now = datetime.now(timezone.utc)
        # The signed alias is only a display/login name. Never adopt a matching local account.
        fallback = f"ad-{link['user_id']}"
        preferred = identity.username
        if len(preferred) > 64 or await db.admin_accounts.find_one({"main_id": link["main_id"], "username": preferred}):
            preferred = fallback
        for name in dict.fromkeys([preferred, fallback]):
            try:
                await db.end_users.update_one(owned, {"$setOnInsert": {
                    "org_name": organization.get("org_name") or link["main_id"], "space_type": "enterprise",
                    "name": identity.display_name[:64], "login_name": name, "status": "active",
                    "source": "ad", "source_user_id": identity.work_id, "created_at": now, "updated_at": now,
                }}, upsert=True)
                break
            except DuplicateKeyError:
                if await db.end_users.find_one(owned):
                    break
        else:
            raise IdentityUnavailable
    await db.user_identities.update_one({"_id": link["_id"], "bind_status": "provisioning"}, {"$set": {
        "bind_status": "bound", "updated_at": datetime.now(timezone.utc),
    }})


async def resolve_ad_employee(db: Any, main_id: str, identity: CompanyIdentity) -> dict:
    organization = await db.organizations.find_one({"main_id": main_id})
    if not organization or resolve_space_type({}, organization) != "enterprise":
        raise IdentityDenied
    scope = {"main_id": main_id, "provider": "ad", "provider_user_id": identity.work_id}
    link = await db.user_identities.find_one(scope) or await _reserve_ad_binding(db, scope)
    user_id = link.get("user_id")
    if not isinstance(user_id, str) or not ObjectId.is_valid(user_id):
        raise IdentityDenied
    user_scope = {"main_id": main_id, "_id": ObjectId(user_id)}
    if link.get("bind_status") == "provisioning":
        await _provision_employee(db, link, user_scope, organization, identity)
        link = await db.user_identities.find_one({**scope, "_id": link["_id"], "user_id": user_id}) or {}
    if link.get("bind_status") != "bound":
        raise IdentityDenied
    user = await db.end_users.find_one({**user_scope, "status": "active"})
    if not user or resolve_space_type(user, organization) != "enterprise" or not user.get("login_name"):
        raise IdentityDenied
    return {**user, "enterprise_binding_id": str(link["_id"])}


async def refresh_admin_projection(db: Any, user: dict, is_admin: bool) -> dict | None:
    """Manage only enterprise-owned shadows; never adopt or overwrite a local admin."""
    scoped_name = {"main_id": user["main_id"], "username": user["login_name"]}
    link = {**scoped_name, "group_code": ADMIN_GROUP, "enterprise_user_id": str(user["_id"])}
    now = datetime.now(timezone.utc)
    if not is_admin:
        await db.admin_accounts.update_one(link, {"$set": {
            "status": "disabled", "updated_at": now, "enterprise_revision": secrets.token_urlsafe(24),
        }})
        await db.admin_sessions.update_many(
            {"main_id": user["main_id"], "enterprise_user_id": str(user["_id"]), "auth_source": SESSION_SOURCE, "status": "active"},
            {"$set": {"status": "revoked", "updated_at": now, "revoked_at": now}},
        )
        return None

    existing = await db.admin_accounts.find_one(scoped_name)
    if existing and (existing.get("group_code") != ADMIN_GROUP or existing.get("enterprise_user_id") != str(user["_id"])):
        return None
    if not existing:
        # Native admin-api has a unique (main_id, username) index.
        try:
            result = await db.admin_accounts.insert_one({
                **link, "status": "active", "display_name": user.get("name") or user["login_name"],
                "org_name": user.get("org_name") or "", "role_name": "Organization Administrator",
                "enterprise_revision": secrets.token_urlsafe(24),
                "created_at": now, "updated_at": now,
            })
        except DuplicateKeyError:
            return await db.admin_accounts.find_one({**link, "status": "active"})
        return await db.admin_accounts.find_one({"_id": result.inserted_id})
    await db.admin_accounts.update_one(link, {"$set": {"status": "active", "updated_at": now}})
    return await db.admin_accounts.find_one({**link, "status": "active"})
