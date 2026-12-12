"""T24/T25. Settle a tenant-scoped preview attempt exactly once."""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

from fastapi import HTTPException


def preview_id(tenant_id: str, object_path: str) -> str:
    value = f"{tenant_id}\0{object_path}".encode("utf-8")
    return hashlib.sha256(value).hexdigest()


async def settle_preview(
    collection: Any, identifier: str, attempt: str, payload: dict[str, Any], *, root: Path,
) -> None:
    record = await collection.find_one({"_id": identifier})
    if not record or record.get("attempt") != attempt:
        raise HTTPException(status_code=404, detail="Preview job not found")
    if not record.get("job_id"):
        # The worker may reach the callback before the submission response.
        raise HTTPException(status_code=409, detail="Preview submission has not been confirmed")
    if (record["job_id"] != payload.get("jobId")
            or preview_id(record["tenant_id"], record["object_path"]) != identifier
            or payload.get("mainId", record["tenant_id"]) != record["tenant_id"]):
        raise HTTPException(status_code=404, detail="Preview job not found")
    succeeded = payload.get("status") == "succeeded"
    if (not succeeded and payload.get("status") != "failed") or (
        succeeded and payload.get("previewKey") != record["preview_key"]
    ):
        raise HTTPException(status_code=409, detail="Preview result mismatch")
    target = "ready" if succeeded else "failed"
    if record["status"] == "queued":
        await collection.update_one(
            {"_id": identifier, "attempt": attempt, "job_id": record["job_id"],
             "tenant_id": record["tenant_id"], "preview_key": record["preview_key"], "status": "queued"},
            {"$set": {"status": target, "error": "" if succeeded else str(payload.get("error") or "Conversion failed")[:500]}},
        )
    # A duplicate may arrive after the source was deleted, or before cleanup completed.
    confirmed = await collection.find_one(
        {"_id": identifier, "attempt": attempt, "job_id": record["job_id"], "status": target},
    )
    if not confirmed:
        raise HTTPException(status_code=409, detail="Preview result already settled")
    source_file = root.expanduser().resolve() / str(record["source_key"])
    await asyncio.to_thread(source_file.unlink, missing_ok=True)
