"""One-time, offline Web chat reset for an initialized MOVO enterprise.

Run via reset-web-chat.sh. No imports from the application or startup hooks.
The active plan is stored before any deletion so an interrupted standalone
MongoDB deployment can resume without selecting newly created conversations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone

from bson import BSON, ObjectId
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_preferences import ReadPreference
from pymongo.write_concern import WriteConcern

BATCH = 2000
RECEIPTS = "movo_web_chat_resets"
# Delete dependents first. Keep the session root until its children are gone.
# Both string and ObjectId references occur in the chat stores.
TARGETS = (
    ("kernel_event_projections", "tenant_id", "conversation_id"),
    ("kernel_event_inbox", "tenant_id", "conversation_id"),
    ("session_participants", "main_id", "conversation_id"),
    ("execution_logs", "main_id", "session_id"),
    ("execution_runs_v3", "main_id", "session_id"),
    ("chat_messages", "main_id", "session_id"),
    ("agent_kernel_bindings", "tenant_id", "conversation_id"),
    ("chat_sessions", "main_id", "_id"),
)


class Refused(Exception):
    """Messages are fixed by this program and contain no user/connection data."""


def batches(ids):
    for offset in range(0, len(ids), BATCH):
        yield ids[offset:offset + BATCH]


def references(ids):
    return {"$in": [*ids, *map(str, ids)]}


def filters(tenant, ids):
    refs = references(ids)
    for name, field, key in TARGETS:
        yield name, {field: tenant, key: {"$in": ids} if key == "_id" else refs}


def protected_ids(db, tenant):
    """Desktop and remote Code share the list and message stores with Web."""
    excluded = set()
    for row in db.agent_kernel_bindings.find(
        {"tenant_id": tenant, "$or": [
            {"execution_location": {"$nin": ["server", None]}},
            {"preset_id": "code"},
            {"device_id": {"$nin": ["", None]}},
        ]}, {"conversation_id": 1},
    ):
        excluded.add(str(row.get("conversation_id")))
    # Desktop Code snapshots can outlast a binding.
    for row in db.session_history_snapshots.find({"main_id": tenant}, {"session_id": 1}):
        excluded.add(str(row.get("session_id")))
    return excluded


def inspect_scope(db, tenant, frozen=None):
    excluded = protected_ids(db, tenant)
    ids = []
    kept = 0
    blockers = {}
    digest = hashlib.sha256()
    digest.update(BSON.encode({"db": db.name, "tenant": tenant, "scope": "web-chat-v1"}))
    queries = [{"main_id": tenant}] if frozen is None else (
        {"main_id": tenant, "_id": {"$in": group}} for group in batches(frozen)
    )
    projection = dict(active_run=1, pending_approval_count=1, execution_location=1,
                      runtime_preset_id=1, updated_at=1, message_count=1)
    for query in queries:
        for row in db.chat_sessions.find(query, projection).sort("_id", 1):
            oid = row["_id"]
            if not isinstance(oid, ObjectId):
                raise Refused("Unexpected chat session ID type. Inspect the target database.")
            if (str(oid) in excluded or row.get("execution_location") not in (None, "server")
                    or row.get("runtime_preset_id") == "code"):
                if frozen is not None:
                    raise Refused("A frozen session is now protected. Keep writers stopped.")
                kept += 1
                continue
            if row.get("active_run") is not None or row.get("pending_approval_count"):
                blockers["active_or_pending_chats"] = blockers.get("active_or_pending_chats", 0) + 1
            ids.append(oid)
            digest.update(BSON.encode({"id": oid, "updated": row.get("updated_at"),
                                       "messages": row.get("message_count")}))
    if frozen is not None:
        # Some roots may already have been removed before interruption.
        ids = frozen
        if excluded.intersection(map(str, ids)):
            raise Refused("A frozen session is now protected. Keep writers stopped.")
    counts = {name: 0 for name, _, _ in TARGETS}
    for group in batches(ids):
        for name, query in filters(tenant, group):
            counts[name] += db[name].count_documents(query)
        refs = references(group)
        checks = {
            "active_bindings": ("agent_kernel_bindings", {
                "tenant_id": tenant, "conversation_id": refs, "$or": [
                    {"active_turn.claim_state": "running"},
                    {"active_turn.status": {"$nin": [None, "completed", "failed", "cancelled"]}},
                    {"status": {"$in": ["running", "replacing", "suspended"]}},
                ],
            }),
            "enabled_fixed_jobs": ("scheduled_jobs", {
                "main_id": tenant, "session_id": refs, "enabled": True,
                "session_mode": {"$ne": "new_per_run"},
            }),
            "open_suspensions": ("runtime_suspensions", {
                "task_id": refs, "status": {"$in": ["suspended", "ready", "resuming"]},
            }),
        }
        for reason, (name, query) in checks.items():
            count = db[name].count_documents(query)
            if count:
                blockers[reason] = blockers.get(reason, 0) + count
    # Queued runs may not have a session_id yet.
    runs = db.scheduled_job_runs.count_documents({
        "main_id": tenant, "status": {"$in": ["queued", "dispatching", "running"]},
    })
    if runs:
        blockers["unfinished_scheduled_runs"] = runs
    digest.update(BSON.encode(counts))
    return ids, {"counts": counts, "protected_chats": kept, "blockers": blockers,
                 "plan": digest.hexdigest()}


def reset(db, tenant, *, apply=None, resume=None, writers_stopped=False, backup_verified=False):
    if not tenant or tenant.strip() != tenant or tenant == "default":
        raise Refused("An explicit non-default enterprise main ID is required.")
    if not db.system_bootstrap.find_one(
        {"_id": "singleton", "completed": True, "main_id": tenant}, {"_id": 1}
    ):
        raise Refused("The requested enterprise does not match this initialized database.")
    if apply is not None and resume is not None:
        raise Refused("Choose apply or resume.")
    writing = apply is not None or resume is not None
    if writing and not (writers_stopped and backup_verified):
        raise Refused("Stop writers and verify a backup before applying or resuming.")

    receipts = db[RECEIPTS]
    existing = receipts.find_one({"_id": tenant})
    if existing is not None:
        if existing.get("state") == "complete":
            return {"state": "already_complete", "counts": existing["counts"]}
        if existing.get("state") != "started" or not existing.get("plan"):
            raise Refused("Unknown reset receipt. Inspect offline before continuing.")
        if not writing:
            return {"state": "interrupted_or_running", "plan": existing["plan"],
                    "original_counts": existing["counts"]}
        if resume != existing["plan"]:
            raise Refused("Reset already started. Stop the other operator before explicit resume.")
        original = existing["ids"]
        if not isinstance(original, list) or not all(isinstance(i, ObjectId) for i in original):
            raise Refused("Invalid frozen session list.")
        ids, summary = inspect_scope(db, tenant, original)
        if any(count > existing["counts"][name] for name, count in summary["counts"].items()):
            raise Refused("Frozen scope grew after interruption. Inspect offline before continuing.")
        plan = existing["plan"]
    else:
        if resume is not None:
            raise Refused("No interrupted operation exists.")
        ids, summary = inspect_scope(db, tenant)
        plan = summary["plan"]
        if not writing:
            return {"state": "blocked" if summary["blockers"] else "preview", **summary}
        if apply != plan:
            raise Refused("Preview does not match this database and selection. Preview again.")

    if summary["blockers"]:
        raise Refused("Unresolved chat or scheduled work. Drain or disable it before reset.")
    if existing is None:
        receipt = {"_id": tenant, "state": "started", "plan": plan, "ids": ids,
                   "counts": summary["counts"], "started_at": datetime.now(timezone.utc)}
        if len(BSON.encode(receipt)) >= 16 * 1024 * 1024:
            raise Refused("Reset manifest exceeds the MongoDB document limit. Nothing changed.")
        try:
            receipts.insert_one(receipt)
        except DuplicateKeyError:
            raise Refused("Another operator already started this reset.") from None

    removed = {name: 0 for name, _, _ in TARGETS}
    for group in batches(ids):
        for name, query in filters(tenant, group):
            removed[name] += db[name].delete_many(query).deleted_count
    if removed != summary["counts"]:
        raise Refused("Counts changed during reset. Keep writers stopped and inspect the receipt.")
    for group in batches(ids):
        for name, query in filters(tenant, group):
            if db[name].find_one(query, {"_id": 1}):
                raise Refused("Verification found remaining records. Keep writers stopped.")
    done = receipts.update_one(
        {"_id": tenant, "state": "started", "plan": plan},
        {"$set": {"state": "complete", "finished_at": datetime.now(timezone.utc)},
         "$unset": {"ids": ""}},
    )
    if done.matched_count != 1:
        raise Refused("Reset receipt changed. Check completion before restarting.")
    return {"state": "complete", "removed_this_run": removed}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--database", required=True, help="Expected MONGODB_DB")
    parser.add_argument("--main-id", required=True, help="Initialized enterprise main ID")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", metavar="PLAN")
    action.add_argument("--resume", metavar="PLAN")
    parser.add_argument("--writers-stopped", action="store_true")
    parser.add_argument("--backup-verified", action="store_true")
    args = parser.parse_args(argv)
    uri = os.environ.get("MONGODB_URI", "")
    if (not uri or not args.database or args.database in {"admin", "config", "local"}
            or args.database != os.environ.get("MONGODB_DB")):
        raise Refused("Missing Mongo configuration or unexpected database.")
    with MongoClient(uri, serverSelectionTimeoutMS=8000, appname="movo-web-chat-reset") as client:
        db = client.get_database(args.database, read_preference=ReadPreference.PRIMARY,
                                 write_concern=WriteConcern(w="majority", wtimeout=30000))
        result = reset(db, args.main_id, apply=args.apply, resume=args.resume,
                       writers_stopped=args.writers_stopped, backup_verified=args.backup_verified)
    print(json.dumps(result, sort_keys=True))
    return 2 if result["state"] in {"blocked", "interrupted_or_running"} else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Refused as error:
        sys.exit(str(error))
    except (PyMongoError, ValueError, OSError) as error:
        # Driver error messages can contain connection details.
        sys.exit(f"Reset stopped ({type(error).__name__}). Check the receipt before any retry.")
