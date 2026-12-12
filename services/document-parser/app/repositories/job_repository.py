from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.config import settings
from app.core.db import get_db


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _collection():
    return get_db()[settings.jobs_collection]


def ensure_job_indexes() -> None:
    collection = _collection()
    collection.create_index([("jobId", ASCENDING)], unique=True, name="job_id_unique")
    collection.create_index([("documentId", ASCENDING), ("createdAt", DESCENDING)], name="document_created")
    collection.create_index([("status", ASCENDING), ("createdAt", DESCENDING)], name="status_created")


def _serialize(job: dict[str, Any] | None) -> dict[str, Any] | None:
    if job is None:
        return None
    item = dict(job)
    item.pop("_id", None)
    if item.get("status") == "running" and not any(key in item for key in ("owner", "leaseUntil", "queue")):
        item["legacyUnowned"] = True
    item.pop("owner", None)
    item.pop("leaseUntil", None)
    for key in ("createdAt", "updatedAt", "startedAt", "finishedAt"):
        value = item.get(key)
        if isinstance(value, datetime):
            item[key] = value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        elif value is None:
            item[key] = ""
    return item


def create_job(job_id: str, job_type: str, payload: dict[str, Any], *, queue: str = "") -> dict[str, Any]:
    now = utcnow()
    document_id = str(payload.get("documentId") or "")
    main_id = str(payload.get("mainId") or "default")
    job = {
        "jobId": job_id,
        "jobType": job_type,
        "queue": queue or settings.celery_queue,
        "documentId": document_id,
        "mainId": main_id,
        "status": "queued",
        "progress": 0,
        "attempts": 0,
        "payload": payload,
        "result": {},
        "error": "",
        "createdAt": now,
        "updatedAt": now,
        "startedAt": None,
        "finishedAt": None,
    }
    _collection().insert_one(job)
    return _serialize(job) or {}


def reserve_job(job_id: str, job_type: str, payload: dict[str, Any], queue: str) -> dict | None:
    """A preview or auto-index submission can be retried after an HTTP timeout."""
    try:
        create_job(job_id, job_type, payload, queue=queue)
    except DuplicateKeyError:
        job = get_job(job_id)
        if (not job or job["jobType"] != job_type or job["mainId"] != payload["mainId"]
                or job["documentId"] != payload["documentId"]):
            raise
        return job
    return None


def adopt_legacy_job(job_id: str) -> dict:
    """Explicit operator action after the old process has stopped and been reconciled."""
    job = _collection().find_one_and_update(
        {"jobId": job_id, "status": "running", "owner": {"$exists": False},
         "leaseUntil": {"$exists": False}, "queue": {"$exists": False}},
        {"$set": {"status": "queued", "queue": settings.celery_queue, "updatedAt": utcnow(),
                  "legacyAdoptedAt": utcnow()}},
        return_document=ReturnDocument.AFTER,
    )
    if not job:
        raise RuntimeError("Not an unowned legacy running job")
    return job


LEASE_SECONDS = 120


def claim_job(job_id: str, job_type: str, owner: str) -> dict | None:
    now = utcnow()
    return _collection().find_one_and_update(
        {"jobId": job_id, "jobType": job_type, "$or": [
            {"status": "queued"},
            {"status": "running", "leaseUntil": {"$lte": now}},
        ]},
        {"$set": {"status": "running", "owner": owner, "updatedAt": now,
                  "startedAt": now, "leaseUntil": now + timedelta(seconds=LEASE_SECONDS)},
         "$inc": {"attempts": 1}},
        return_document=ReturnDocument.AFTER,
    )


def update_owned(job_id: str, owner: str, **fields: Any) -> bool:
    now = utcnow()
    result = _collection().update_one(
        {"jobId": job_id, "status": "running", "owner": owner, "leaseUntil": {"$gt": now}},
        {"$set": {"updatedAt": now, **fields}},
    )
    return bool(result.matched_count)


def update_job_progress(job_id: str, progress: int, *, owner: str) -> None:
    if not update_owned(job_id, owner, progress=max(0, min(100, progress))):
        raise RuntimeError("Document job lease was lost")


def mark_job_failed(job_id: str, error: str) -> None:
    now = utcnow()
    _collection().update_one(
        {"jobId": job_id, "status": "queued", "attempts": 0},
        {
            "$set": {
                "status": "failed",
                "error": error[:4000],
                "finishedAt": now,
                "updatedAt": now,
            }
        },
    )


def get_job(job_id: str) -> dict[str, Any] | None:
    return _serialize(_collection().find_one({"jobId": job_id}))
