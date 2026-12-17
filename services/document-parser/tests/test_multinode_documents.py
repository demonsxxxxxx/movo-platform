"""Isolated regression checks for the V11 to V13 document scenarios."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.config import settings
from app.services.vector_profile import fingerprint, verify_profile
from app.workers import job_runner
from app.workers.queues import inspect_queues, routes


def test_one_queue_per_task_and_reversible_legacy_mode():
    config = SimpleNamespace(celery_queue="old", preview_queue="p", parse_queue="a", index_queue="i",
                             queue_mode="legacy")
    assert set(routes(config).values()) == {"old"}
    config.queue_mode = "split"
    assert routes(config) == {"document.preview_convert": "p", "document.parse": "a", "document.index": "i"}
    assert set(routes(config, mode="legacy").values()) == {"old"}
    config.index_queue = "p"
    with pytest.raises(ValueError):
        routes(config)


def test_worker_readiness_distinguishes_missing_consumer(monkeypatch):
    app, redis = Mock(), Mock()
    app.control.inspect.return_value.active_queues.return_value = {
        "w1": [{"name": "p"}], "w2": [{"name": "a"}],
    }
    redis.llen.side_effect = lambda q: int(q == "a")
    redis.lindex.return_value = b'{"headers":{"movo_enqueued_at":100}}'
    monkeypatch.setattr("app.workers.queues.time.time", lambda: 119)
    status = inspect_queues(app, redis, {"a", "p", "i"})
    assert status["a"] == {"ready": True, "depth": 1, "consumers": 1, "oldestSeconds": 19}
    assert status["p"]["ready"]
    assert not status["i"]["ready"]


def test_redelivery_only_replays_durable_callback(monkeypatch):
    row = {"status": "queued", "queue": "p", "payload": {"documentId": "d"}, "attempts": 0}

    def claim(job_id, job_type, owner):
        if row["status"] != "queued":
            return None
        row.update(status="running", owner=owner, attempts=row["attempts"] + 1)
        return dict(row)

    def update(job_id, owner, **fields):
        assert row["owner"] == owner and row["status"] == "running"
        row.update(fields)
        return True

    task, model = Mock(max_retries=2), Mock()
    model.model_validate.return_value = SimpleNamespace(
        callback=SimpleNamespace(url="url", token="token"), mainId="tenant")
    task.retry.return_value = RuntimeError("retry")
    convert = Mock(return_value={"previewKey": "preview.pdf"})
    callback = Mock(side_effect=[TimeoutError("lost ACK"), None])
    monkeypatch.setattr(job_runner, "claim_job", claim)
    monkeypatch.setattr(job_runner, "get_job", lambda _: row)
    monkeypatch.setattr(job_runner, "update_owned", update)
    monkeypatch.setattr(job_runner, "post_callback", callback)
    with pytest.raises(RuntimeError, match="retry"):
        job_runner.run_job(task, "j", "preview_convert", model, convert)
    assert task.retry.call_args.kwargs["queue"] == "p"
    assert row["callbackStatus"] == "pending"
    job_runner.run_job(task, "j", "preview_convert", model, convert)
    job_runner.run_job(task, "j", "preview_convert", model, convert)
    assert convert.call_count == 1 and callback.call_count == 2
    assert callback.call_args_list[0] == callback.call_args_list[1]
    assert row["status"] == "succeeded" and row["callbackStatus"] == "confirmed"


def test_queue_redelivery_after_lost_claim_cannot_publish(monkeypatch):
    monkeypatch.setattr(job_runner, "claim_job", lambda *a: {"payload": {}, "attempts": 1})
    monkeypatch.setattr(job_runner, "update_owned", lambda *a, **kw: False)
    callback = Mock()
    monkeypatch.setattr(job_runner, "post_callback", callback)
    job_runner.run_job(Mock(), "j", "document_index", Mock(), Mock(return_value={}))
    callback.assert_not_called()


def test_index_and_query_profiles_do_not_silently_diverge(monkeypatch):
    monkeypatch.setattr(settings, "queue_mode", "split")
    store = SimpleNamespace(endpoint="https://shared", collection="Docs", distance="cosine")
    config = {"_mainId": "A", "embedding": {"provider": "default_azure", "dimension": 2}}
    digest = fingerprint(store, config, "rag")
    profiles = Mock()
    profiles.find_one.side_effect = lambda q: {"fingerprint": digest} if q["_id"] == "A" else None
    db = {"knowledge_vector_profiles": profiles}
    verify_profile(db, store, config, vectors=[[1.0, 0.0]])
    with pytest.raises(ValueError, match="dimension"):
        verify_profile(db, store, config, vectors=[[1.0]])
    with pytest.raises(ValueError, match="profile"):
        verify_profile(db, store, config, stage="raw")
    with pytest.raises(ValueError, match="profile"):
        verify_profile(db, store, {**config, "_mainId": "B"})
    store.endpoint = "https://other"
    with pytest.raises(ValueError, match="profile"):
        verify_profile(db, store, config)


def test_legacy_adoption_uses_conditional_ownership_and_is_not_automatic(monkeypatch):
    from app.repositories import job_repository as jobs
    store = Mock()
    monkeypatch.setattr(jobs, "_collection", lambda: store)
    store.find_one_and_update.side_effect = [{"jobId": "old", "status": "queued"}, None]
    assert jobs.adopt_legacy_job("old")["status"] == "queued"
    query, mutation = store.find_one_and_update.call_args.args
    assert query == {"jobId": "old", "status": "running", "owner": {"$exists": False},
                     "leaseUntil": {"$exists": False}, "queue": {"$exists": False}}
    assert mutation["$set"]["queue"] == settings.celery_queue
    with pytest.raises(RuntimeError):
        jobs.adopt_legacy_job("old")
    assert jobs._serialize({"status": "running"})["legacyUnowned"]
    assert "legacyUnowned" not in jobs._serialize({"status": "running", "owner": "new"})


def test_retry_of_auto_index_returns_existing_job_before_second_publish(monkeypatch):
    from app.repositories import job_repository as jobs
    payload = {"mainId": "tenant", "documentId": "document"}
    stored = {"jobId": "index_A", "jobType": "document_index", "status": "queued", **payload}
    monkeypatch.setattr(jobs, "create_job", Mock(side_effect=[stored, jobs.DuplicateKeyError("duplicate")]))
    monkeypatch.setattr(jobs, "get_job", lambda _: stored)
    assert jobs.reserve_job("index_A", "document_index", payload, "index") is None
    assert jobs.reserve_job("index_A", "document_index", payload, "index") == stored
