from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.config import settings
from app.core.security import verify_service_token
from app.domain.jobs import IndexDocumentJobRequest, IndexDocumentJobResponse
from app.repositories.job_repository import create_job, mark_job_failed
from app.services.vector_profile import pin_profile
from app.tasks.document_indexing import document_index_task
from app.workers.queues import routes

router = APIRouter()


@router.post("/jobs/document-index", status_code=status.HTTP_202_ACCEPTED)
async def create_document_index_job(
    payload: IndexDocumentJobRequest,
    _: None = Depends(verify_service_token),
) -> IndexDocumentJobResponse:
    job_id = f"index_{uuid.uuid4().hex}"
    job_payload = payload.model_dump()
    if settings.queue_mode == "split":
        pin_profile(payload.mainId)
        job_payload["config"]["_requireSharedProfile"] = True
    queue = routes(settings)["document.index"]
    create_job(job_id, "document_index", job_payload, queue=queue)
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
