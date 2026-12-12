"""T26. Detect incompatible effective settings across index and query nodes."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from app.core.config import settings


def fingerprint(store, config: dict[str, Any], stage: str) -> str:
    embedding = config.get("embedding") or {}
    provider = embedding.get("provider") or "model_center"
    if provider == "model_center":
        from app.services.model_center_runtime import resolve_model_instance

        instance = embedding.get("modelInstanceId") or ""
        runtime = resolve_model_instance(config["_mainId"], instance, "embedding")
        model = [instance, runtime["baseUrl"], runtime["modelName"], runtime.get("apiVersion")]
    else:
        model = [settings.azure_embedding_endpoint, settings.azure_embedding_deployment_name,
                 settings.azure_embedding_api_version]
    attributes = [store.endpoint.rstrip("/"), store.collection, store.distance, stage,
                  provider, model, int(embedding.get("dimension") or 1536)]
    return hashlib.sha256(json.dumps(attributes).encode()).hexdigest()


def verify_profile(
    db, store, config: dict[str, Any], *, stage: str = "rag", vectors=None, pin: bool = False,
) -> None:
    if settings.queue_mode != "split" and not config.get("_requireSharedProfile"):
        return
    dimension = int((config.get("embedding") or {}).get("dimension") or 1536)
    if vectors is not None and any(len(vector) != dimension for vector in vectors):
        raise ValueError("Embedding dimension mismatch")
    digest = fingerprint(store, config, stage)
    # Only the API writes the expected profile. A worker cannot bless its own settings.
    profiles = db["knowledge_vector_profiles"]
    query = {"_id": config["_mainId"]}
    row = profiles.find_one(query)
    if row is None and pin:
        profiles.update_one(query, {"$setOnInsert": {"fingerprint": digest}}, upsert=True)
        row = profiles.find_one(query)
    if not row or row["fingerprint"] != digest:
        raise ValueError("Vector profile mismatch, check shared collection and embedding configuration")


def pin_profile(main_id: str) -> None:
    from app.core.db import get_db
    from app.services.retrieval_service import _effective_config
    from app.services.vector_store import get_vector_store

    config = _effective_config(main_id)
    verify_profile(get_db(), get_vector_store(config), config, pin=True)
