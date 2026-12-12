import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.document_callbacks import auto_index_id, project_callback


class Documents:
    def __init__(self, kind):
        self.row = {"_id": "doc", "main_id": "tenant", "deleted_at": None,
                    "index_status": "not_started", "rag_chunk_count": 1,
                    kind + "_status": "succeeded", kind + "_job_id": "job",
                    kind + "_projection_pending": "job"}

    def matches(self, where):
        return all(self.row.get(k) == v for k, v in where.items() if k != "$or")

    async def find_one(self, where):
        return dict(self.row) if self.matches(where) else None

    async def update_one(self, where, patch):
        matched = self.matches(where)
        if matched:
            self.row.update(patch.get("$set", {}))
            for key in patch.get("$unset", {}):
                self.row.pop(key, None)
        return SimpleNamespace(matched_count=int(matched))


@pytest.mark.parametrize("kind", ["parse", "index"])
def test_callback_retries_unfinished_projection_then_stops(kind):
    docs = Documents(kind)
    action = AsyncMock(side_effect=[RuntimeError("temporary failure"), None])
    submit = Mock(return_value=auto_index_id("tenant", "doc", "job"))

    def replay():
        return asyncio.run(project_callback(
            {"knowledge_documents": docs}, "doc", kind, "job", "succeeded",
            update_resource=action, activate=action, settings_for=AsyncMock(return_value={}), submit_index=submit,
        ))

    with pytest.raises(RuntimeError, match="temporary"):
        replay()
    assert docs.row[kind + "_projection_pending"] == "job"
    assert replay() == replay() == {"success": True}
    assert action.await_count == 2
    assert submit.call_count == int(kind == "parse")
    assert kind + "_projection_pending" not in docs.row


def test_missing_index_ack_reuses_same_callback_target():
    docs = Documents("parse")
    expected = auto_index_id("tenant", "doc", "job")
    submit = Mock(side_effect=[TimeoutError("response lost"), expected])
    update_resource = AsyncMock()

    def replay():
        return asyncio.run(project_callback(
            {"knowledge_documents": docs}, "doc", "parse", "job", "succeeded",
            update_resource=update_resource, activate=AsyncMock(), settings_for=AsyncMock(return_value={}),
            submit_index=submit,
        ))

    with pytest.raises(TimeoutError):
        replay()
    assert docs.row["index_job_id"] == expected
    assert replay() == {"success": True}
    assert [call.kwargs["parse_job"] for call in submit.call_args_list] == ["job", "job"]
    assert update_resource.await_count == 1


def test_stale_parse_cannot_replace_chunks_after_a_new_attempt():
    from fastapi import HTTPException
    from app.services.document_callbacks import claim_parse_output

    docs = Documents("parse")
    docs.row["parse_status"] = "queued"
    with pytest.raises(HTTPException) as caught:
        asyncio.run(claim_parse_output(docs, "doc", "old"))
    assert caught.value.status_code == 409
    assert "parse_output_owner" not in docs.row
