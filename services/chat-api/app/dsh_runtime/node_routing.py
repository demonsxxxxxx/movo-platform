"""T04. Forward authenticated operations only to configured internal origins."""
from __future__ import annotations

from typing import Any

import httpx
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from . import node_identity as node

_RESPONSE_HEADERS = {
    "content-type", "cache-control", "x-accel-buffering", "x-chat-heartbeat-seconds",
    "x-session-id", "x-message-id", "x-user-message-id", "x-execution-protocol",
    "x-turn-epoch", "x-agent-kernel", "retry-after",
}


async def target_node(db, tenant_id: str, conversation_id: str | None,
                      *, inbound: str | None = None, transfer: bool = False) -> str:
    if inbound is not None and inbound != node.NODE_ID:
        raise HTTPException(409, "node_route_changed")
    if conversation_id:
        binding = await db.agent_kernel_bindings.find_one(
            {"tenant_id": tenant_id, "conversation_id": conversation_id, "current": True},
            {"home_node": 1, "execution_location": 1, "transfer_to": 1},
        )
        if binding:
            if binding.get("execution_location", "server") != "server":
                return node.NODE_ID
            target = (binding.get("transfer_to") if transfer else None) or binding.get("home_node")
            if not target or target not in node.PEERS:
                raise HTTPException(409, "node_ownership_unresolved")
            if inbound and target != node.NODE_ID:
                raise HTTPException(409, "node_route_changed")
            return target
        # A previous binding may be in the middle of an atomic replacement.
        if await db.agent_kernel_bindings.find_one(
            {"tenant_id": tenant_id, "conversation_id": conversation_id}, {"_id": 1}
        ):
            raise HTTPException(409, "binding_rotation_in_progress")
    if inbound or (conversation_id and not transfer):
        return node.NODE_ID
    candidates = {node.NODE_ID: node.available_slots()}
    async for row in db.movo_nodes.find({
        "_id": {"$in": [k for k in node.PEERS if k != node.NODE_ID]},
        "slots": {"$gt": 0}, "$expr": {"$gt": ["$until", "$$NOW"]},
    }):
        candidates[row["_id"]] = int(row["slots"])
    # A heartbeat is advisory. The receiving process reserves the actual slot.
    return max(candidates, key=candidates.get)


async def relay(target: str, method: str, path: str, authorization: str | None,
                *, payload: Any = None, params=None, message_key: str | None = None):
    if target == node.NODE_ID:
        return None
    if target not in node.PEERS or not authorization:
        raise HTTPException(503, "node_unavailable")
    headers = {"Authorization": authorization, "X-Movo-Target": target}
    if message_key:
        headers["X-User-Message-Id"] = message_key
    client = httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(120, connect=4))
    try:
        kwargs = {"json": payload.model_dump(mode="json", by_alias=True)} if payload is not None else {}
        request = client.build_request(method, node.PEERS[target] + path, headers=headers,
                                       params=params, **kwargs)
        upstream = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(503, "owner_unreachable") from exc
    except BaseException:
        await client.aclose()
        raise

    async def body():
        try:
            async for part in upstream.aiter_bytes():
                yield part
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        body(), status_code=upstream.status_code,
        headers={k: v for k, v in upstream.headers.items() if k.lower() in _RESPONSE_HEADERS},
    )


async def forward_chat(request, authorization, *, tenant_id, user_id,
                       conversation_id, message_key, forwarded):
    from app.core.db import get_db
    from .session_access import SessionReadAuthorizer, SessionReadDeniedError

    db = get_db()
    if conversation_id:
        try:
            await SessionReadAuthorizer(db).authorize_read(
                conversation_id, tenant_id=tenant_id, user_id=user_id
            )
        except SessionReadDeniedError as exc:
            raise HTTPException(404, "session_not_found") from exc
    from .request_ledger import _digest
    prior = await db.movo_chat_requests.find_one(
        {"_id": _digest([tenant_id, user_id, message_key])}, {"state": 1, "home_node": 1},
    )
    if prior and prior["state"] != "retryable":
        # A replay reads the durable result and never allocates a slot.
        return None
    if prior:
        target = prior["home_node"]
        if forwarded and target != node.NODE_ID:
            raise HTTPException(409, "node_route_changed")
    else:
        target = await target_node(db, tenant_id, conversation_id, inbound=forwarded, transfer=True)
    return await relay(target, "POST", "/api/chat/completions", authorization,
                       payload=request, message_key=message_key)
