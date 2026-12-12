"""Conditional cancellation requests. Only the leased owner may contact its local Host."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

_TERMINAL = {"completed", "failed", "cancelled"}
_RUNNING = {
    "current": True,
    "active_turn.status": "running",
    "active_turn.claim_state": "running",
    "active_turn.terminal_status": {"$exists": False},
    "active_turn.result_ref": {"$exists": False},
}


class CancelTargetChanged(Exception):
    """The supplied turn no longer identifies the running conversation."""


async def record_cancellation(
    collection: Any, *, tenant_id: str, user_id: str, conversation_id: str,
    message_id: str, epoch: int,
) -> str:
    """Called after the membership gate. Recheck the immutable initiator on the same CAS."""
    target = {
        "current": True, "tenant_id": tenant_id, "conversation_id": conversation_id,
        "active_turn.message_id": message_id, "active_turn.epoch": epoch,
        "active_turn.turn_metadata.initiator_user_id": user_id,
    }
    result = await collection.update_one(
        {**target, **_RUNNING, "active_turn.cancel_requested_at": {"$exists": False}},
        {
            "$currentDate": {"active_turn.cancel_requested_at": True},
            "$set": {"active_turn.credential_cancelled": True},
        },
    )
    if result.matched_count:
        return "stopping"
    existing = await collection.find_one(target)
    if existing:
        active = existing["active_turn"]
        status = active.get("terminal_status") or active.get("status")
        if status in _TERMINAL:
            return status
        if active.get("cancel_requested_at"):
            return "stopping"
    raise CancelTargetChanged()


class CancellationWorker:
    """One poller per process, independent of the web request and streaming connection."""

    def __init__(
        self, collection: Any, *, instance_id: str, node_id: str, tools: Any,
        stop_host: Any, task_for_message: Any, finalize: Any,
    ) -> None:
        self._collection = collection
        self._owner = {
            **_RUNNING,
            "home_node": node_id, "active_turn.owner_instance": instance_id,
            "active_turn.cancel_requested_at": {"$exists": True},
            "active_turn.lease_until": {"$type": "date"},
            "$expr": {"$gt": ["$active_turn.lease_until", "$$NOW"]},
        }
        self._tools = tools
        self._stop_host = stop_host
        self._task_for_message = task_for_message
        self._finalize = finalize

    async def run(self) -> None:
        # A slow DSH acknowledgement for one turn must not block other cancellations.
        pending: dict[str, asyncio.Task[None]] = {}
        try:
            while True:
                try:
                    async for row in self._collection.find(self._owner):
                        key = row["binding_id"]
                        if key not in pending or pending[key].done():
                            pending[key] = asyncio.create_task(self._attempt(row))
                    pending = {k: v for k, v in pending.items() if not v.done()}
                except Exception:
                    logger.exception("Could not scan cancellation intents")
                await asyncio.sleep(2)
        finally:
            for task in pending.values():
                task.cancel()
            await asyncio.gather(*pending.values(), return_exceptions=True)

    async def _attempt(self, binding: dict[str, Any]) -> None:
        try:
            await self.process(binding)
        except Exception:
            logger.exception("Cancellation awaiting retry", extra={"binding_id": binding["binding_id"]})

    async def process(self, binding: dict[str, Any]) -> None:
        active = binding["active_turn"]
        message_id = active["message_id"]
        target = {
            "tenant_id": binding["tenant_id"], "binding_id": binding["binding_id"],
            "active_turn.owner_instance": self._owner["active_turn.owner_instance"],
            "active_turn.epoch": active["epoch"], "active_turn.message_id": message_id,
        }
        allowed = {**target, **self._owner}
        unconfirmed = {**allowed, "active_turn.cancel_confirmed_at": {"$exists": False}}
        confirmed = {**allowed, "active_turn.cancel_confirmed_at": {"$exists": True}}
        # A retry after confirmation only finishes projection. Never recreate
        # the cross-turn admission guard or repeat a conversation-wide stop.
        guard = await self._collection.update_one(
            unconfirmed, {"$set": {"active_turn.cancel_in_progress": True}},
        )
        if guard.matched_count:
            try:
                conversation_id = binding["conversation_id"]
                await self._tools.cancel_conversation(
                    tenant_id=binding["tenant_id"],
                    user_id=active["turn_metadata"]["initiator_user_id"],
                    conversation_id=conversation_id,
                )
                if not await self._collection.find_one(unconfirmed):
                    return
                task = self._task_for_message(message_id)
                runner_was_active = task is not None and not task.done()
                reply = await self._stop_host(binding["kernel_session_id"])
                if reply.get("turnPending") is not False or reply.get("jobsPending") is not False:
                    return
                if self._tools.has_active_executions(conversation_id):
                    return
                if runner_was_active:
                    # A send may have been in flight while the Host reported
                    # idle. Settle the local sender, then ask the Host again.
                    await asyncio.wait({task}, timeout=2)
                    if not task.done():
                        if not await self._collection.find_one(unconfirmed):
                            return
                        task.cancel()
                        await asyncio.wait({task}, timeout=2)
                    if not task.done() or not await self._collection.find_one(unconfirmed):
                        return
                    reply = await self._stop_host(binding["kernel_session_id"])
                    if reply.get("turnPending") is not False or reply.get("jobsPending") is not False:
                        return
                if self._tools.has_active_executions(conversation_id):
                    return
                result = await self._collection.update_one(
                    unconfirmed, {
                        "$currentDate": {"active_turn.cancel_confirmed_at": True},
                        "$unset": {"active_turn.cancel_in_progress": ""},
                    },
                )
                if not result.matched_count:
                    return
            finally:
                # Completion may have won the race. Always release the exact
                # old turn's guard when stopping returned without confirmation.
                await self._collection.update_one(
                    {**target, "active_turn.cancel_in_progress": True},
                    {"$unset": {"active_turn.cancel_in_progress": ""}},
                )
        current = await self._collection.find_one(confirmed)
        if current:
            await self._finalize(binding=current, message_id=message_id, status="cancelled")
