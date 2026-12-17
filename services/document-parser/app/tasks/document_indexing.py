from __future__ import annotations

from app.domain.jobs import IndexDocumentJobRequest
from app.services.document_indexing_service import run_document_index
from app.workers.job_runner import run_job
from app.workers.celery_app import celery_app


@celery_app.task(name="document.index", bind=True, max_retries=2)
def document_index_task(self, job_id: str, payload: dict) -> None:
    run_job(self, job_id, "document_index", IndexDocumentJobRequest, run_document_index)
