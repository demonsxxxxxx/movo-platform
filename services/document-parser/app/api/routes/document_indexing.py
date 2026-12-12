from __future__ import annotations

import hashlib
import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, status

from app.core.config import settings
from app.core.security import verify_service_token
from app.domain.jobs import IndexDocumentJobRequest, IndexDocumentJobResponse
from app.repositories.job_repository import mark_job_failed, reserve_job
from app.services.vector_profile import pin_profile
from app.tasks.document_indexing import document_index_task
from app.workers.queues import routes

router = APIRouter()


@router.post("/jobs/document-index", status_code=status.HTTP_202_ACCEPTED)
async def create_document_index_job(
    payload: IndexDocumentJobRequest,
    _: None = Depends(verify_service_token),
    parse_job: Annotated[str | None, Header(alias="X-Movo-Parse-Job", max_length=160)] = None,
) -> IndexDocumentJobResponse:
    job_id = f"index_{uuid.uuid4().hex}"
    if parse_job:
        source = f"{payload.mainId}\0{payload.documentId}\0{parse_job}"
        job_id = "index_" + hashlib.sha256(source.encode()).hexdigest()[:32]
    job_payload = payload.model_dump()
    if settings.queue_mode == "split":
        pin_profile(payload.mainId)
        job_payload["config"]["_requireSharedProfile"] = True
    queue = routes(settings)["document.index"]
    existing = reserve_job(job_id, "document_index", job_payload, queue)
    if existing is not None:
        if existing["status"] == "failed" and existing.get("attempts") == 0:
            raise HTTPException(status_code=503, detail="Previous index dispatch failed")
        return IndexDocumentJobResponse(jobId=job_id, status=existing["status"])
    try:
        document_index_task.apply_async(
            args=[job_id, job_payload],
            task_id=job_id,
            queue=queue,
            headers={"movo_enqueued_at": time.time()},
        )
    except Exception as exc:
        mark_job_failed(job_id, str(exc))
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="任务队列不可用") from exc
    return IndexDocumentJobResponse(jobId=job_id, status="queued")
