"""T25. Complete follow-up actions independently from a durable processing outcome."""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException


def auto_index_id(main_id: str, document_id: str, parse_job: str) -> str:
    source = f"{main_id}\0{document_id}\0{parse_job}"
    return "index_" + hashlib.sha256(source.encode()).hexdigest()[:32]


async def project_callback(
    db, document_id, kind, job_id, status, *, update_resource, activate, settings_for, submit_index,
):
    docs = db["knowledge_documents"]
    pending = kind + "_projection_pending"
    owner = kind + "_projection_owner"
    until = kind + "_projection_until"
    selector = {"_id": document_id, "deleted_at": None, kind + "_job_id": job_id,
                kind + "_status": status, pending: job_id}
    now = datetime.now(timezone.utc)
    token = uuid.uuid4().hex
    claimed = await docs.update_one(
        {**selector, "$or": [{owner: {"$exists": False}}, {until: {"$lte": now}}]},
        {"$set": {owner: token, until: now + timedelta(seconds=20)}},
    )
    if not claimed.matched_count:
        if await docs.find_one(selector):
            raise HTTPException(status_code=409, detail="Document callback in progress")
        return {"success": True}
    guard = {**selector, owner: token}
    try:
        doc = await docs.find_one(guard)
        if not doc:
            raise HTTPException(status_code=409, detail="Document callback superseded")
        if status == "failed":
            await update_resource(db, doc, {"status": "failed", "error": doc.get(kind + "_error", ""), "updated_at": now})
        elif kind == "index":
            await activate(db, doc, now)
        else:
            await _after_parse(db, doc, guard, now, update_resource, settings_for, submit_index)
        await docs.update_one(guard, {"$unset": {pending: "", owner: "", until: ""}})
    except Exception:
        await docs.update_one(guard, {"$unset": {owner: "", until: ""}})
        raise
    return {"success": True}


async def _after_parse(db, doc, guard, now, update_resource, settings_for, submit_index):
    docs = db["knowledge_documents"]
    main_id = str(doc.get("main_id") or "default")
    job_id = doc["parse_job_id"]
    index_id = auto_index_id(main_id, str(doc["_id"]), job_id)
    if doc.get("index_status") == "not_started":
        await update_resource(db, doc, {"status": "parsed", "error": "", "updated_at": now})
        config = await settings_for(main_id)
        if not (config.get("index") or {}).get("autoIndexAfterParse", True) or not doc.get("rag_chunk_count"):
            return
        # Publish the callback target before sending. A lost response reuses this ID.
        reserved = await docs.update_one(
            {**guard, "index_status": "not_started"},
            {"$set": {"index_status": "queued", "index_job_id": index_id, "index_error": "", "updated_at": now}},
        )
        if not reserved.matched_count:
            raise HTTPException(status_code=409, detail="Document index target changed")
    elif doc.get("index_status") == "queued" and doc.get("index_job_id") == index_id:
        config = await settings_for(main_id)
    else:
        return
    try:
        actual = submit_index(doc, config, parse_job=job_id)
        if actual != index_id:
            raise RuntimeError("Document API did not honor the automatic index ID")
    except Exception as exc:
        await docs.update_one(
            {**guard, "index_status": "queued", "index_job_id": index_id},
            {"$set": {"index_error": str(exc)[:2000]}},
        )
        raise


async def claim_parse_output(docs, document_id: str, job_id: str) -> dict:
    """Fence duplicate deliveries before replacing any existing document chunks."""
    now = datetime.now(timezone.utc)
    target = {"_id": document_id, "parse_job_id": job_id, "deleted_at": None,
              "parse_status": {"$nin": ["succeeded", "failed"]}}
    token = uuid.uuid4().hex
    result = await docs.update_one(
        {**target, "$or": [{"parse_output_job": {"$ne": job_id}}, {"parse_output_until": {"$lte": now}}]},
        {"$set": {"parse_output_job": job_id, "parse_output_owner": token,
                  "parse_output_until": now + timedelta(seconds=20)}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=409, detail="Parse output already claimed or superseded")
    return {**target, "parse_output_owner": token}
