from __future__ import annotations

from app.domain.jobs import ParseDocumentJobRequest
from app.services.document_parsing_service import run_document_parse
from app.workers.job_runner import run_job
from app.workers.celery_app import celery_app


@celery_app.task(name="document.parse", bind=True, max_retries=2)
def document_parse_task(self, job_id: str, payload: dict) -> None:
    run_job(self, job_id, "document_parse", ParseDocumentJobRequest, run_document_parse)
