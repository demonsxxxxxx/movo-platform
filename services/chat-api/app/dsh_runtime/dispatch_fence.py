"""Scope DSH gateway credentials to the live turns of this Runtime.

A Runtime can host multiple concurrent Sessions. Its bearer is refreshed before
each send and periodically while running. Signing one proof per live Session
keeps concurrent turns working while invalidating old credentials on takeover.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from . import node_identity

_FIELDS = {
    "_id": 0, "kernel_session_id": 1, "active_turn.owner_instance": 1,
    "active_turn.epoch": 1, "active_turn.message_id": 1,
}


class DispatchDenied(RuntimeError):
    pass


def _authority(tenant: str, user: str, profile: str) -> dict[str, Any]:
    return {
        "tenant_id": tenant, "user_id": user, "profile_version": profile,
        "current": True, "home_node": node_identity.NODE_ID,
        "active_turn.owner_instance": node_identity.INSTANCE_ID,
        "active_turn.status": "running", "active_turn.claim_state": "running",
        "active_turn.credential_cancelled": {"$ne": True},
        "active_turn.cancel_requested_at": {"$exists": False},
        "active_turn.result_ref": {"$exists": False},
        "active_turn.terminal_status": {"$exists": False},
        "active_turn.lease_until": {"$type": "date"},
        "$expr": {"$gt": ["$active_turn.lease_until", "$$NOW"]},
    }


def _proof(binding: dict[str, Any]) -> str:
    active = binding["active_turn"]
    parts = [binding["kernel_session_id"], active["message_id"], active["owner_instance"], active["epoch"]]
    if not all(parts):
        raise DispatchDenied("Missing turn identity")
    return hashlib.blake2s(json.dumps(parts, separators=(",", ":")).encode(), digest_size=16).hexdigest()


async def credential_scope(snapshot: Any) -> dict[str, tuple[str, ...]]:
    if not node_identity.MULTI_NODE:
        return {}
    from app.core.db import get_db

    query = _authority(snapshot.tenant_id, snapshot.subject_user_id, snapshot.profile_version)
    cursor = get_db().agent_kernel_bindings.find(query, _FIELDS)
    return {"turn_proofs": tuple([_proof(row) async for row in cursor])}


async def require_dispatch(
    session_id: str | None, claims: Any, *, binding: dict[str, Any] | None = None,
) -> None:
    if not node_identity.MULTI_NODE:
        return
    from app.core.db import get_db

    if not session_id or not claims.user_id or not claims.turn_proofs:
        raise DispatchDenied("Missing live Session authorization")
    query = _authority(claims.tenant_id, claims.user_id, claims.profile_version)
    query["kernel_session_id"] = session_id
    if binding is not None:
        query["binding_id"] = binding["binding_id"]
        if not (binding.get("active_turn") or {}).get("epoch"):
            raise DispatchDenied("Missing turn lease")
        query["active_turn.message_id"] = binding["active_turn"]["message_id"]
        query["active_turn.epoch"] = binding["active_turn"]["epoch"]
    if getattr(claims, "model_instance_id", None):
        query["model_instance_id"] = claims.model_instance_id
    live = await get_db().agent_kernel_bindings.find_one(query, _FIELDS)
    if not live or _proof(live) not in claims.turn_proofs:
        raise DispatchDenied("Turn lease lost, cancelled or replaced")
