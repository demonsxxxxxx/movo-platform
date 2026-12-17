from __future__ import annotations

from app.domain.jobs import PreviewConvertJobRequest
from app.services.preview_conversion_service import run_preview_conversion
from app.workers.job_runner import run_job
from app.workers.celery_app import celery_app


@celery_app.task(name="document.preview_convert", bind=True, max_retries=2)
def preview_convert_task(self, job_id: str, payload: dict) -> None:
    run_job(self, job_id, "preview_convert", PreviewConvertJobRequest, run_preview_conversion)
