"""A test of an unsaved choice must not rewrite the saved model's health."""
import json
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import model_test_stream
from app.api.routes import models
from app.services import model_connectivity


@pytest.mark.parametrize("choice,preview", [
    ({}, None),
    ({"reasoning": {"preset": "reasoning_effort", "level": "low"}}, None),
    ({"reasoning": {"preset": "reasoning_effort", "level": "high"}}, {"body": {"reasoning_effort": "high"}}),
    ({"reasoning": None}, {"body": None}),
])
@pytest.mark.parametrize("failed", [True, False])
def test_stream_health_only_tracks_saved_configuration(monkeypatch, choice, preview, failed):
    app = FastAPI()
    app.include_router(models.router)
    app.dependency_overrides[models.get_current_admin_user] = lambda: {"main_id": "tenant"}
    instance = {
        "model_name": "alias", "provider_id": "provider", "capabilities": ["chat"],
        "reasoning": {"preset": "reasoning_effort", "level": "low", "body": {"reasoning_effort": "low"}},
    }
    monkeypatch.setattr(models, "find_instance_by_id", AsyncMock(return_value=instance))
    monkeypatch.setattr(models, "find_provider_by_id", AsyncMock(return_value={"provider_type": "openai_compatible"}))
    health = AsyncMock()
    monkeypatch.setattr(model_test_stream, "update_instance_health", health)
    requests = []

    def events(request):
        requests.append(json.loads(request.data))
        yield {"type": "error", "message": "failed"} if failed else {"type": "delta", "content": "ok"}

    monkeypatch.setattr(model_connectivity, "_iter_backend_sse_events", events)
    response = TestClient(app).post("/instances/model/test/stream", json={"prompt": "hello", **choice})
    assert response.status_code == 200
    types = [json.loads(line.removeprefix("data: "))["type"] for line in response.iter_lines() if line]
    assert types == (["start", "error"] if failed else ["start", "delta", "done"])
    expected = {"main_id": "tenant", "prompt": "hello"}
    if preview is not None:
        expected["preview"] = preview
        health.assert_not_awaited()
    else:
        assert [call.args[2] for call in health.await_args_list] == ["unknown", "failed" if failed else "healthy"]
    assert requests == [expected]
