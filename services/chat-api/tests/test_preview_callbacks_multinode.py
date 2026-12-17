"""V12. Duplicate and mismatched preview callbacks cannot overwrite a published file."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.services.preview_callbacks import preview_id, settle_preview


def test_confirmation_is_idempotent_and_unauthorized_keys_do_not_mutate(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(b"document")
    identifier = preview_id("tenant", "doc")
    row = {"_id": identifier, "attempt": "a", "tenant_id": "tenant", "object_path": "doc",
           "status": "queued", "job_id": "j", "preview_key": "out.pdf", "source_key": "source"}

    def matches(query):
        return all(row.get(k) == v for k, v in query.items())

    def update(query, patch):
        assert matches(query)
        row.update(patch["$set"])

    store = SimpleNamespace(find_one=AsyncMock(side_effect=lambda q: row.copy() if matches(q) else None),
                            update_one=AsyncMock(side_effect=update))
    ok = {"jobId": "j", "status": "succeeded", "mainId": "tenant", "previewKey": "out.pdf"}

    def send(attempt="a", **payload):
        asyncio.run(settle_preview(store, identifier, attempt, {**ok, **payload}, root=tmp_path))

    for invalid in ({"jobId": "other"}, {"attempt": "old"}, {"mainId": "other"}, {"previewKey": "other"}):
        with pytest.raises(HTTPException):
            send(**invalid)
    assert source.exists() and store.update_one.await_count == 0
    send()
    assert row["status"] == "ready" and not source.exists()
    send()
    with pytest.raises(HTTPException):
        send(status="failed")
    assert row["status"] == "ready" and store.update_one.await_count == 1


def test_ambiguous_preview_dispatch_keeps_the_same_attempt(monkeypatch, tmp_path):
    import httpx
    from app.services.preview_callbacks import send_preview

    settings = SimpleNamespace(
        BACKEND_INTERNAL_BASE_URL="http://a", DOCUMENT_PROCESSING_BASE_URL="http://api",
        DOCUMENT_PROCESSING_SERVICE_TOKEN="token", MOVO_DOC_PROCESSING_CALLBACK_TOKEN="callback",
    )
    attempt = "a" * 32
    row = {"attempt": attempt, "tenant_id": "tenant", "job_id": "preview_" + attempt,
           "source_key": "file.docx", "preview_key": "preview.pdf", "status": "queued", "dispatch_pending": True}
    source = tmp_path / "file.docx"
    source.write_text("test")
    db = SimpleNamespace(
        update_one=AsyncMock(side_effect=lambda q, patch: row.update(patch["$set"])),
        find_one=AsyncMock(side_effect=lambda q: row.copy()),
    )
    ack = httpx.Response(202, json={"jobId": row["job_id"]}, request=httpx.Request("POST", "http://api"))
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.post.side_effect = [httpx.ReadTimeout("response lost"), ack]
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    asyncio.run(send_preview(db, "id", row, settings))
    assert row["dispatch_pending"] and row["status"] == "queued" and source.exists()
    asyncio.run(send_preview(db, "id", row, settings))
    assert not row["dispatch_pending"]
    assert [call.kwargs["headers"]["X-Movo-Preview-Attempt"] for call in client.post.call_args_list] == [attempt, attempt]
