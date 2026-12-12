"""T21/T22. The API decides once where to send a job, workers bind explicitly."""
from __future__ import annotations

import json
import time
from typing import Any


def routes(settings: Any, *, mode: str | None = None) -> dict[str, str]:
    mode = settings.queue_mode if mode is None else mode
    names = {
        "document.preview_convert": settings.preview_queue,
        "document.parse": settings.parse_queue,
        "document.index": settings.index_queue,
    }
    if mode == "legacy":
        return dict.fromkeys(names, settings.celery_queue)
    if mode != "split":
        raise ValueError("Queue mode must be legacy or split")
    queues = [settings.celery_queue, *names.values()]
    if len(set(queues)) != len(queues) or any(not q or "," in q or q.strip() != q for q in queues):
        raise ValueError("Legacy, preview, parse and index require four distinct queue names")
    return names


def inspect_queues(app: Any, broker: Any, names: set[str]) -> dict[str, dict]:
    consumers = app.control.inspect(timeout=1).active_queues() or {}
    result = {}
    for name in sorted(names):
        count = sum(any(q["name"] == name for q in entries) for entries in consumers.values())
        # All MOVO jobs use Redis priority zero. Celery pushes new deliveries on the left.
        depth = broker.llen(name)
        oldest = broker.lindex(name, -1) if depth else None
        wait = None
        if oldest:
            try:
                start = json.loads(oldest)["headers"]["movo_enqueued_at"]
                wait = max(0, int(time.time() - float(start)))
            except (KeyError, ValueError, TypeError, OverflowError):
                pass  # A legacy message may have no timestamp.
        result[name] = {"ready": count > 0, "consumers": count, "depth": depth, "oldestSeconds": wait}
    return result
