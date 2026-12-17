"""T25. Claim once, checkpoint the outcome before delivering its callback."""
from __future__ import annotations

import logging
import threading
import uuid
from datetime import timedelta

from app.integrations.callbacks.admin_api_client import post_callback
from app.repositories.job_repository import LEASE_SECONDS, claim_job, get_job, update_owned, utcnow

logger = logging.getLogger(__name__)


def _renew(stop: threading.Event, job_id: str, owner: str) -> None:
    while not stop.wait(LEASE_SECONDS / 3):
        try:
            if not update_owned(job_id, owner, leaseUntil=utcnow() + timedelta(seconds=LEASE_SECONDS)):
                return
        except Exception:
            logger.exception("Renewal failed for document job %s", job_id)
            return


def _retry(task, job, exc):
    # A rolling switch must not move retries from one queue into another.
    options = {"queue": job["queue"]} if job.get("queue") else {}
    raise task.retry(exc=exc, countdown=15, max_retries=20, **options)


def run_job(task, job_id: str, job_type: str, model, process) -> None:
    owner = uuid.uuid4().hex
    job = claim_job(job_id, job_type, owner)
    if not job:
        existing = get_job(job_id)
        if existing and existing["status"] == "running" and existing["jobType"] == job_type:
            if existing.get("legacyUnowned"):
                logger.error("Unowned legacy document job %s requires explicit reconciliation", job_id)
                raise RuntimeError("Unowned legacy document job requires operator review")
            # A redelivery after worker loss can arrive before the lease expires.
            if (task.request.delivery_info or {}).get("redelivered") or task.request.retries:
                _retry(task, existing, RuntimeError("Waiting for previous job lease"))
        return

    stop = threading.Event()
    heartbeat = threading.Thread(target=_renew, args=(stop, job_id, owner), daemon=True)
    heartbeat.start()
    try:
        request = model.model_validate(job["payload"])
        outcome = job.get("outcome")
        if not outcome:
            try:
                result = process(job_id, request, owner=owner)
                outcome = {"status": "succeeded", "result": result, "error": ""}
            except Exception as exc:
                if job["attempts"] <= task.max_retries:
                    if update_owned(job_id, owner, status="queued", error=str(exc)[:2000]):
                        _retry(task, job, exc)
                    return
                outcome = {"status": "failed", "result": {}, "error": str(exc)[:2000]}
            if not update_owned(job_id, owner, outcome=outcome, callbackStatus="pending"):
                return

        # Replays use only the saved outcome. The source may already have been removed.
        if not update_owned(job_id, owner, callbackStatus="sending"):
            return
        callback = {"jobId": job_id, "mainId": request.mainId, "status": outcome["status"],
                    **outcome["result"], "error": outcome["error"]}
        try:
            post_callback(request.callback.url, request.callback.token, callback)
        except Exception as exc:
            failures = int(job.get("callbackFailures", 0)) + 1
            if failures <= task.max_retries:
                if update_owned(job_id, owner, callbackFailures=failures, callbackStatus="pending",
                                status="queued", error=str(exc)[:2000]):
                    _retry(task, job, exc)
                return
            update_owned(job_id, owner, callbackStatus="failed", callbackFailures=failures,
                         status="failed", finishedAt=utcnow(), error="Callback failed: " + str(exc)[:2000])
            raise
        update_owned(job_id, owner, **outcome, progress=100, finishedAt=utcnow(), callbackStatus="confirmed")
        if outcome["status"] == "failed":
            raise RuntimeError(outcome["error"])
    finally:
        stop.set()
        heartbeat.join(timeout=1)
