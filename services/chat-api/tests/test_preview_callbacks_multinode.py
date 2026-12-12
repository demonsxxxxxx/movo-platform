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
