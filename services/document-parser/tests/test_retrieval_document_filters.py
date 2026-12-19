import asyncio
from threading import get_ident

import pytest
from pydantic import ValidationError

from app.api.routes import retrieval
from app.domain.jobs import RetrievalSearchRequest
from app.services import retrieval_service
from app.services.vector_store import WeaviateVectorStore


@pytest.mark.parametrize("mode", ["vector", "hybrid"])
def test_document_filters_restrict_both_sources_before_reranking_and_top_n(monkeypatch, mode):
    store = WeaviateVectorStore({})
    selected = ["doc-1", "doc-2"]
    other = {"documentId": "other", "chunkId": "other"}
    denied = {"documentId": "doc-2", "chunkId": "denied"}
    semantic = {"documentId": "doc-1", "chunkId": "semantic"}
    lexical = {"documentId": "doc-1", "chunkId": "lexical"}

    def query_store(method, path, body):
        assert (method, path) == ("POST", "/v1/graphql")
        query = body["query"]
        assert ("hybrid:" if mode == "hybrid" else "nearVector:") in query
        assert 'where: {operator: And, operands: [' in query
        assert 'path: ["mainId"], operator: Equal, valueText: "tenant"' in query
        assert 'path: ["knowledgeBaseId"], operator: Equal, valueText: "kb"' in query
        assert 'operator: Or, operands: [' in query
        for doc in selected:
            assert f'path: ["documentId"], operator: Equal, valueText: "{doc}"' in query
        return {"data": {"Get": {store.collection: [other, denied, semantic]}}}

    def authorize(items, *, main_id, user_id):
        assert (main_id, user_id) == ("tenant", "user")
        assert [item["chunkId"] for item in items] == ["denied", "semantic"]
        return [item for item in items if item["documentId"] != "doc-2"]

    def exact(query, *, main_id, user_id, knowledge_base_id, document_ids):
        assert (query, main_id, user_id, knowledge_base_id) == ("PX2024001", "tenant", "user", "kb")
        assert document_ids == selected
        return [other, lexical]

    def rerank(query, candidates, config):
        assert [item["chunkId"] for item in candidates] == ["semantic", "lexical"]
        return list(reversed(candidates))

    monkeypatch.setattr(retrieval_service, "_effective_config", lambda _: {})
    monkeypatch.setattr(retrieval_service, "embed_query", lambda *_: [0.1])
    monkeypatch.setattr(retrieval_service, "get_vector_store", lambda _: store)
    monkeypatch.setattr(store, "_request_json", query_store)
    monkeypatch.setattr(retrieval_service.knowledge_retrieval_access_policy, "filter_candidates", authorize)
    monkeypatch.setattr(retrieval_service, "exact_identifier_candidates", exact)
    monkeypatch.setattr(retrieval_service, "rerank", rerank)
    result = retrieval_service.search_knowledge(RetrievalSearchRequest(
        query="PX2024001", mainId="tenant", userId="user", knowledgeBaseId="kb", retrievalMode=mode,
        topN=1, rerank=True, filters={"documentIds": selected},
    ))
    assert result["total"] == 2
    assert [item["chunkId"] for item in result["items"]] == ["lexical"]


def test_empty_selection_does_not_fall_back_to_tenant_search(monkeypatch):
    monkeypatch.setattr(retrieval_service, "_effective_config", lambda _: {"retrieval": {"mode": "hybrid"}})
    monkeypatch.setattr(retrieval_service, "embed_query", lambda *_: pytest.fail("Unexpected embedding"))
    request = RetrievalSearchRequest(query="PX2024001", topN=1, filters={"documentIds": []})
    assert retrieval_service.search_knowledge(request) == {
        "query": "PX2024001", "retrievalMode": "hybrid", "topN": 1, "items": [], "total": 0,
    }


@pytest.mark.parametrize("ids", [None, "doc", [""], [{"id": "doc"}]])
def test_invalid_document_filters_are_rejected(ids):
    with pytest.raises(ValidationError, match="documentIds"):
        RetrievalSearchRequest(query="query", filters={"documentIds": ids})


def test_retrieval_does_not_block_the_event_loop(monkeypatch):
    request = RetrievalSearchRequest(query="query")
    monkeypatch.setattr(retrieval, "search_knowledge", lambda payload: {"thread": get_ident()})
    result = asyncio.run(retrieval.search_retrieval(request))
    assert result["thread"] != get_ident()
