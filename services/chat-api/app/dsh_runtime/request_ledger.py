"""T09/T10. Bind a retry to one session before the first session write."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from typing import Any
from uuid import uuid4

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from . import node_identity as node
from .errors import DshRuntimeError


class RequestConflict(RuntimeError):
    def __init__(self, code: str, conversation_id: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.conversation_id = conversation_id


def _digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


@dataclass
class Reservation:
    collection: Any
    row: dict
    protected: bool = False

    @property
    def key(self) -> str:
        return self.row["_id"]

    @property
    def conversation_id(self) -> str:
        return self.row["conversation_id"]

    @property
    def guard(self) -> dict:
        return {"_id": self.key, "nonce": self.row["nonce"]}

    async def record(self, state: str, **fields: Any) -> None:
        result = await self.collection.update_one(
            self.guard, {"$set": {"state": state, **fields}, "$currentDate": {"updated_at": True}},
        )
        if not result.matched_count:
            raise DshRuntimeError("request_reservation_lost")

    async def protect(self, binding_id: str, message_id: str) -> None:
        # A lost response to the next CAS does not prove the claim failed.
        self.protected = True
        await self.record("claiming", binding_id=binding_id, message_id=message_id)

    async def forget_unclaimed(self) -> None:
        await self.collection.delete_one({**self.guard, "state": {"$in": ["reserved", "claiming"]}})


async def reserve(collection, kwargs: dict) -> tuple[Reservation, bool]:
    client_id = kwargs.get("user_message_id")
    if not client_id:
        raise ValueError("valid_user_message_id_required")
    tenant, user = kwargs["tenant_id"], kwargs["user_id"]
    key = _digest([tenant, user, client_id])
    payload = {k: v for k, v in kwargs.items()
               if k not in {"mcp_login", "claim_token", "user_message_id"} and v is not None}
    row = {
        "_id": key, "nonce": uuid4().hex, "tenant_id": tenant, "user_id": user,
        "digest": _digest(payload), "owner_instance": node.INSTANCE_ID,
        "home_node": node.NODE_ID, "state": "reserved", "updated_at": datetime.utcnow(),
        "conversation_id": kwargs.get("conversation_id") or str(ObjectId()),
        "user_message_id": "u_" + key,
    }
    try:
        await collection.insert_one(row)
        return Reservation(collection, row), True
    except DuplicateKeyError:
        prior = await collection.find_one({"_id": key})
        if not prior:
            raise RequestConflict("request_retry")
        if prior["digest"] != row["digest"]:
            raise RequestConflict("request_content_mismatch")
        if prior["state"] == "retryable":
            if prior["home_node"] != node.NODE_ID:
                raise RequestConflict("request_retry", prior["conversation_id"])
            changed = await collection.update_one(
                {"_id": key, "nonce": prior["nonce"], "state": "retryable"},
                {"$set": {"nonce": row["nonce"], "state": "reserved", "owner_instance": node.INSTANCE_ID},
                 "$currentDate": {"updated_at": True}},
            )
            if changed.matched_count:
                return Reservation(collection, {**prior, "nonce": row["nonce"]}, True), True
        return Reservation(collection, prior, True), False


def reserve_once(prepare):
    """Keep single-node identity and user message storage unchanged."""
    @wraps(prepare)
    async def wrapped(self, **kwargs):
        if not node.MULTI_NODE:
            return await prepare(self, **kwargs)
        from app.core.db import get_db
        from .session_access import SessionReadAuthorizer
        from .chat_service import PreparedTurn

        db = get_db()
        request, fresh = await reserve(db.movo_chat_requests, kwargs)
        if not fresh:
            prior = request.row
            if prior["state"] != "accepted":
                # Never dispatch while the original claim is unresolved.
                raise RequestConflict("request_pending", request.conversation_id)
            await SessionReadAuthorizer(db).authorize_read(
                request.conversation_id, tenant_id=kwargs["tenant_id"], user_id=kwargs["user_id"],
            )
            return PreparedTurn(
                conversation_id=request.conversation_id, message_id=prior["message_id"],
                user_message_id=prior["user_message_id"], binding_id=prior["binding_id"],
                epoch=prior["epoch"], replay=True,
            )
        slot = None
        try:
            slot = node.reserve_slot()
            if request.row.get("resume_session"):
                kwargs["conversation_id"] = request.conversation_id
            kwargs.update(user_message_id=request.row["user_message_id"],
                          claim_token="claim:" + request.key, _reservation=request)
            turn = await prepare(self, **kwargs)
            task = self._tasks.get(turn.message_id)
            if task is None:
                node.release_slot(slot)
            else:
                task.add_done_callback(lambda _: node.release_slot(slot))
            return turn
        except BaseException:
            if slot:
                node.release_slot(slot)
            if request.row.get("state") == "retryable":
                await request.collection.update_one(
                    {**request.guard, "state": "reserved"}, {"$set": {"state": "retryable"}}
                )
            elif not request.protected:
                await request.forget_unclaimed()
            raise
    return wrapped
