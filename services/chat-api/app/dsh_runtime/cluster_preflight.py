"""Single-node upgrade and preflight guards. Run the migration offline, never from an API startup."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import re
from typing import Any


_SERVER = {"current": True, "execution_location": {"$nin": ["desktop", "remote_sandbox"]}}
_UNOWNED = {**_SERVER, "home_node": {"$in": [None, ""]}}
_IDLE = {"$or": [
    {"active_turn": None},
    {"active_turn.status": {"$in": ["completed", "failed", "cancelled"]}},
]}
_ACTIVE = {**_SERVER, "$nor": [_IDLE]}
_UNSAFE = {"$or": [
    _UNOWNED,
    {**_ACTIVE, "$or": [
        {"active_turn.owner_instance": {"$in": [None, ""]}},
        {"active_turn.epoch": {"$not": {"$gt": 0}}},
        {"active_turn.lease_until": {"$not": {"$type": "date"}}},
    ]},
]}


async def migrate_bindings(collection: Any, node: str, *, apply: bool = False) -> dict:
    """Bind only quiescent legacy server sessions on the original DSH host."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", node):
        raise ValueError("Invalid home node ID")
    active = await collection.count_documents(_ACTIVE)
    result = {
        "active": active,
        "sample_active": [r["binding_id"] async for r in
                          collection.find(_ACTIVE, {"binding_id": 1}).limit(20)],
        "eligible": await collection.count_documents({**_UNOWNED, **_IDLE}),
        "updated": 0,
    }
    if apply and not active:
        changed = await collection.update_many({**_UNOWNED, **_IDLE}, {"$set": {"home_node": node}})
        result["updated"] = changed.modified_count
    result["unresolved"] = await collection.count_documents(_UNSAFE)
    return result


def cluster_signature(settings: Any, main_id: str) -> str:
    """Compare shared config without persisting or printing any raw token."""
    keys = (
        "END_USER_AUTH_SECRET", "ASKAI_ADMIN_JWT_SECRET", "DSH_MODEL_GATEWAY_SIGNING_SECRET",
        "ADMIN_BACKEND_SERVICE_TOKEN", "DOCUMENT_PROCESSING_SERVICE_TOKEN",
        "MOVO_DOC_PROCESSING_CALLBACK_TOKEN",
    )
    material = {key: getattr(settings, key, "") for key in keys}
    for name, value in material.items():
        if not value.strip() or len(value.encode()) < 32:
            raise RuntimeError(f"Missing or short cluster secret: {name}")
    if settings.MOVO_ENTERPRISE_IDENTITY_ENABLED:
        if settings.MOVO_ENTERPRISE_MAIN_ID != main_id:
            raise RuntimeError("Enterprise organization differs from the initialized organization")
        material["company"] = settings.COMPANY_LOGIN_JWT_SECRET.get_secret_value()
        if not material["company"]:
            raise RuntimeError("Missing enterprise login secret")
    material["main_id"] = main_id
    key = material.pop("END_USER_AUTH_SECRET").encode()
    return hmac.new(key, json.dumps(material, sort_keys=True).encode(), hashlib.sha256).hexdigest()


async def check_cluster(db: Any, settings: Any, peers: dict[str, str]) -> None:
    invalid = {"$or": [_UNSAFE, {**_SERVER, "home_node": {"$nin": list(peers)}}]}
    if await db.agent_kernel_bindings.find_one(invalid, {"_id": 1}):
        raise RuntimeError("Unowned server bindings or legacy active turns. Run cluster_preflight offline")
    bootstrap = await db.system_bootstrap.find_one({"_id": "singleton", "completed": True}, {"main_id": 1})
    main_id = (bootstrap or {}).get("main_id")
    if not main_id:
        raise RuntimeError("Complete organization setup on a single node before enabling multi-node mode")
    signature = cluster_signature(settings, main_id)
    key = {"_id": "shared-config-v1"}
    await db.movo_cluster_config.update_one(key, {"$setOnInsert": {"signature": signature}}, upsert=True)
    saved = await db.movo_cluster_config.find_one(key)
    if not saved or not hmac.compare_digest(saved["signature"], signature):
        raise RuntimeError("Shared organization or cluster secrets differ between nodes")


async def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home-node", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--writers-stopped", action="store_true")
    args = parser.parse_args()
    if args.apply and not args.writers_stopped:
        parser.error("--apply requires --writers-stopped after quiescing all writers")
    from app.core.db import close_db, get_db

    try:
        result = await migrate_bindings(get_db().agent_kernel_bindings, args.home_node, apply=args.apply)
        print(json.dumps(result, sort_keys=True))
        return int(bool(result["active"] or (args.apply and result["unresolved"])))
    finally:
        close_db()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
