"""T10/T27. Explicit repair after stopping writers. Never dispatch a turn here."""
from __future__ import annotations

import argparse
import asyncio

from bson import ObjectId

from . import node_identity as node


async def approve_transfer(db, *, tenant: str, binding_id: str, source: str, target: str, apply: bool):
    if source == target or source not in node.PEERS or target not in node.PEERS:
        raise ValueError("Select two distinct configured nodes")
    if await db.movo_nodes.find_one({"_id": source, "$expr": {"$gt": ["$until", "$$NOW"]}}):
        raise RuntimeError("Source node is still registered")
    query = {
        "tenant_id": tenant, "binding_id": binding_id, "current": True,
        "execution_location": "server", "home_node": source,
        "deleting": {"$ne": True}, "reconciliation_required": {"$ne": True},
        "active_turn.cancel_in_progress": {"$ne": True},
        "active_turn.status": "completed", "transfer_to": {"$in": [None, target]},
    }
    row = await db.agent_kernel_bindings.find_one(query)
    if not row or not row.get("checkpoint_message_id"):
        raise RuntimeError("No transferable completed session")
    active = row["active_turn"]
    if active.get("message_id") != row["checkpoint_message_id"]:
        raise RuntimeError("Checkpoint changed")
    if apply:
        result = await db.agent_kernel_bindings.update_one(
            {**query, "checkpoint_message_id": row["checkpoint_message_id"],
             "active_turn.message_id": active["message_id"], "active_turn.epoch": active["epoch"]},
            {"$set": {"transfer_to": target}},
        )
        if not result.matched_count:
            raise RuntimeError("Transfer lost a concurrent update")
    return "transfer_approved" if apply else "transfer_eligible"


async def reconcile_request(db, *, tenant: str, request_key: str, apply: bool):
    """Recover locators only. A claimed but unconfirmed action always needs review."""
    requests = db.movo_chat_requests
    row = await requests.find_one({"_id": request_key, "tenant_id": tenant})
    if not row:
        raise LookupError("No such request")
    if row["state"] not in {"reserved", "claiming"}:
        return row["state"]
    if await db.movo_nodes.find_one({
        "instance": row["owner_instance"], "$expr": {"$gt": ["$until", "$$NOW"]},
    }):
        raise RuntimeError("Original instance is still registered")
    scope = {"tenant_id": tenant, "conversation_id": row["conversation_id"], "current": True}
    binding = await db.agent_kernel_bindings.find_one(scope)
    active = (binding or {}).get("active_turn") or {}
    message_scope = {"main_id": tenant, "session_id": ObjectId(row["conversation_id"])}
    guard = {"_id": request_key, "nonce": row["nonce"], "state": row["state"]}
    if row["state"] == "reserved":
        # Only a new, still empty session or a preflight that did not write a
        # session can be retried against the exact same preallocated locator.
        if binding and (active or binding.get("home_node") != row["home_node"]):
            return "review_required"
        if await db.chat_messages.find_one(message_scope, {"_id": 1}):
            return "review_required"
        session = await db.chat_sessions.find_one({"_id": message_scope["session_id"]})
        if session and (session.get("main_id") != tenant or session.get("user_id") != row["user_id"]):
            return "review_required"
        change = {"state": "retryable", "resume_session": bool(session)}
    elif (row.get("message_id") and active.get("message_id") == row["message_id"]
          and active.get("claim_token") == "claim:" + request_key
          and active.get("epoch") and binding["binding_id"] == row.get("binding_id")
          and await db.chat_messages.find_one({**message_scope, "message_id": row["message_id"]})):
        change = {"state": "accepted", "epoch": active["epoch"]}
    else:
        return "review_required"
    if apply:
        changed = await requests.update_one(guard, {"$set": change, "$currentDate": {"updated_at": True}})
        if not changed.matched_count:
            raise RuntimeError("Request changed during reconciliation")
    return change["state"]


async def main():
    from app.core.db import close_db, get_db

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    kind = parser.add_mutually_exclusive_group(required=True)
    kind.add_argument("--request-key")
    kind.add_argument("--binding-id")
    parser.add_argument("--source")
    parser.add_argument("--target")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--writers-stopped", action="store_true")
    args = parser.parse_args()
    if not node.MULTI_NODE or (args.apply and not args.writers_stopped):
        parser.error("Load cluster settings and confirm writers stopped before applying")
    try:
        if args.binding_id:
            status = await approve_transfer(
                get_db(), tenant=args.tenant, binding_id=args.binding_id, source=args.source,
                target=args.target, apply=args.apply,
            )
        else:
            status = await reconcile_request(
                get_db(), tenant=args.tenant, request_key=args.request_key, apply=args.apply,
            )
        print("Applied" if args.apply else "Dry run", status)
    finally:
        close_db()


if __name__ == "__main__":
    asyncio.run(main())
