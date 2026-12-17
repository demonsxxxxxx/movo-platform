"""T24/T25. Settle a tenant-scoped preview attempt exactly once."""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
from typing import Any

import httpx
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
            {"$set": {"status": target, "dispatch_pending": False, "error": "" if succeeded else str(payload.get("error") or "Conversion failed")[:500]}},
        )
    # A duplicate may arrive after the source was deleted, or before cleanup completed.
    confirmed = await collection.find_one(
        {"_id": identifier, "attempt": attempt, "job_id": record["job_id"], "status": target},
    )
    if not confirmed:
        raise HTTPException(status_code=409, detail="Preview result already settled")
    source_file = root.expanduser().resolve() / str(record["source_key"])
    await asyncio.to_thread(source_file.unlink, missing_ok=True)


async def send_preview(
    collection: Any, identifier: str, row: dict[str, Any], settings: Any,
) -> dict[str, Any]:
    attempt, tenant_id = row["attempt"], row["tenant_id"]
    source_key, target_key = row["source_key"], row["preview_key"]
    guard = {"_id": identifier, "attempt": attempt, "status": "queued", "dispatch_pending": True}
    callback_base = os.getenv("MOVO_PREVIEW_CALLBACK_BASE_URL") or settings.BACKEND_INTERNAL_BASE_URL
    callback_url = f"{callback_base.rstrip('/')}/api/chat/file-previews/{identifier}/callback"
    callback_url = f"{callback_url}?attempt={attempt}"
    payload = {
        "documentId": identifier, "mainId": tenant_id,
        "source": {"storageType": "local", "storageKey": source_key, "filename": Path(source_key).name},
        "target": {"storageType": "local", "storageKey": target_key, "filename": "preview.pdf", "mimeType": "application/pdf"},
        "callback": {"url": callback_url, "token": settings.MOVO_DOC_PROCESSING_CALLBACK_TOKEN},
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                f"{settings.DOCUMENT_PROCESSING_BASE_URL.rstrip('/')}/api/jobs/preview-convert",
                json=payload, headers={"Authorization": f"Bearer {settings.DOCUMENT_PROCESSING_SERVICE_TOKEN}",
                                       "X-Movo-Preview-Attempt": attempt},
            )
            response.raise_for_status()
            body = response.json()
            if not body.get("jobId"):
                raise ValueError("Preview submission did not return a job ID")
        # An old API may have assigned its own ID during rolling deployment.
        patch = {"dispatch_pending": False, "job_id": body["jobId"], "error": ""}
        if body.get("status") == "failed":
            patch.update(status="failed", error="Preview conversion failed")
    except (httpx.HTTPError, ValueError) as exc:
        if isinstance(exc, httpx.HTTPStatusError) and 400 <= exc.response.status_code < 500:
            patch = {"dispatch_pending": False, "status": "failed", "error": "Preview submission refused"}
        else:
            # Delivery is uncertain. Retain the source and retry only the same attempt.
            patch = {"error": "Awaiting preview submission acknowledgement"}
    await collection.update_one(guard, {"$set": patch})
    confirmed = await collection.find_one({"_id": identifier}) or row
    return {"kind": "office", "status": confirmed["status"], "error": confirmed.get("error", "")}
