"""T23. Inspect a cutover or redeliver one explicitly selected stalled job."""
from __future__ import annotations

import argparse
import json
import time

from redis import Redis

from app.core.config import settings
from app.core.db import get_db
from app.repositories.job_repository import adopt_legacy_job, utcnow
from app.workers.celery_app import celery_app
from app.workers.queues import inspect_queues, routes

TASKS = {"preview_convert": "document.preview_convert",
         "document_parse": "document.parse", "document_index": "document.index"}


def inventory() -> dict:
    names = set(routes(settings, mode="split").values()) | {settings.celery_queue}
    with Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2) as broker:
        queues = inspect_queues(celery_app, broker, names)
    inspector = celery_app.control.inspect(timeout=2)
    jobs = get_db()[settings.jobs_collection]
    for name, details in queues.items():
        where = {"queue": name}
        if name == settings.celery_queue:
            where = {"$or": [{"queue": name}, {"queue": {"$exists": False}}]}
        details["unsettled"] = jobs.count_documents({**where, "status": {"$in": ["queued", "running"]}})
    for field in ("active", "reserved", "scheduled"):
        responses = getattr(inspector, field)()
        if not responses:
            raise RuntimeError("Cannot verify worker inventory")
        for details in queues.values():
            details[field] = []
        for entries in responses.values():
            for row in entries:
                delivery = row.get("request", row)
                queue = (delivery.get("delivery_info") or {}).get("routing_key")
                if queue in queues:
                    queues[queue][field].append(delivery["id"])
    return queues


def redeliver(job_id: str) -> None:
    job = get_db()[settings.jobs_collection].find_one({
        "jobId": job_id, "$or": [{"status": "queued"}, {"status": "running", "leaseUntil": {"$lte": utcnow()}}],
    })
    if not job:
        raise RuntimeError("No queued or expired job for that ID")
    publish_existing(job)


def publish_existing(job: dict) -> None:
    job_id = job["jobId"]
    # Reuse the original job and queue. The worker still needs its conditional claim.
    celery_app.send_task(TASKS[job["jobType"]], args=[job_id, job["payload"]], task_id=job_id,
                         queue=job.get("queue") or settings.celery_queue,
                         headers={"movo_enqueued_at": time.time()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--redeliver")
    action.add_argument("--adopt-legacy", metavar="JOB_ID", help="Only after reconciling a stopped legacy worker")
    action.add_argument("--check", choices=["legacy", "split"])
    action.add_argument("--drained", choices=["legacy", "split"])
    args = parser.parse_args()
    if args.adopt_legacy:
        publish_existing(adopt_legacy_job(args.adopt_legacy))
    elif args.redeliver:
        redeliver(args.redeliver)
    else:
        state = inventory()
        print(json.dumps({"mode": settings.queue_mode, "queues": state}, indent=2))
        if args.check or args.drained:
            for name in set(routes(settings, mode=args.check or args.drained).values()):
                queue = state[name]
                if args.check and not queue["ready"]:
                    raise SystemExit(1)
                if args.drained and any(queue[field] for field in ("depth", "unsettled", "active", "reserved", "scheduled")):
                    raise SystemExit(1)
