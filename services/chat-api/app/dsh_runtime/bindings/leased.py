"""MongoDB server-time leases and fenced, replayable turn publications.

Only the binding document authorizes a publication. Materializers may repeat
a previously authorized immutable write, never an unaccepted payload.
"""
from __future__ import annotations

from typing import Any
from uuid import uuid4

from pymongo import ReturnDocument


class LostTurnLease(RuntimeError):
    """The caller no longer owns this particular claim."""


def lease_window(*, expired: bool = False) -> dict[str, Any]:
    return {
        "active_turn.lease_until": {"$type": "date"},
        "$expr": {"$lte" if expired else "$gt": ["$active_turn.lease_until", "$$NOW"]},
    }


class LeasedBindings:
    node_id: str
    instance_id: str
    lease_seconds: int
    clustered: bool
    _collection: Any
    _results: Any

    def _until(self) -> dict:
        return {"$add": ["$$NOW", self.lease_seconds * 1000]}

    async def _claim_leased(self, binding_id: str, turn: dict) -> dict | None:
        token = turn.get("claim_token")
        query = {
            "binding_id": binding_id,
            "current": True,
            "home_node": self.node_id,
            "reconciliation_required": {"$ne": True},
            "deleting": {"$ne": True}, "transfer_to": {"$in": [None, ""]},
            "active_turn.cancel_in_progress": {"$ne": True},
            "$or": [
                {"active_turn": None},
                {"active_turn.status": {"$in": ["completed", "failed", "cancelled"]}},
            ],
        }
        if token:
            query["active_turn.claim_token"] = {"$ne": token}
        # Literal-wrap all user-controlled values in aggregation expressions.
        claimed = await self._collection.find_one_and_update(
            query,
            [{"$set": {
                "active_turn": {"$mergeObjects": [
                    {"$literal": {**turn, "owner_instance": self.instance_id, "claim_state": "running"}},
                    {
                        "epoch": {"$add": [{"$ifNull": ["$active_turn.epoch", {"$ifNull": ["$previous_epoch", 0]}]}, 1]},
                        "lease_until": self._until(),
                        "started_at": "$$NOW",
                    },
                ]},
                "updated_at": "$$NOW",
                "status": "running",
            }}],
            return_document=ReturnDocument.AFTER,
        )
        if claimed or not token:
            return claimed
        # A retry only locates the original message. It cannot extend its lease.
        return await self._collection.find_one({
            "binding_id": binding_id, "current": True, "home_node": self.node_id,
            "active_turn.claim_token": token,
        })

    def _fence(self, binding: dict, *, dispatch: bool = False) -> dict:
        active = binding.get("active_turn") or {}
        state = active.get("claim_state")
        if (not self.clustered or not active.get("message_id")
                or not active.get("epoch") or active.get("owner_instance") != self.instance_id
                or state not in ("running", "reconciling")
                or (state == "running" and binding.get("home_node") != self.node_id)
                or (dispatch and state != "running")):
            raise LostTurnLease("unknown or foreign turn lease")
        scope = {
            "current": True, "tenant_id": binding["tenant_id"], "binding_id": binding["binding_id"],
            "home_node": binding["home_node"],
            "active_turn.message_id": active["message_id"], "active_turn.status": "running",
            "active_turn.claim_state": state, "active_turn.epoch": active["epoch"],
            "active_turn.owner_instance": self.instance_id, **lease_window(),
        }
        if dispatch:
            scope.update({
                "active_turn.cancel_requested_at": {"$exists": False},
                "active_turn.credential_cancelled": {"$ne": True},
                "active_turn.result_ref": {"$exists": False},
                "active_turn.terminal_status": {"$exists": False},
            })
        return scope

    async def owns_turn(self, binding: dict, *, dispatch: bool = False) -> bool:
        if not self.clustered:
            return True
        try:
            scope = self._fence(binding, dispatch=dispatch)
        except LostTurnLease:
            return False
        return await self._collection.find_one(scope, {"_id": 1}) is not None

    async def renew_lease(self, binding: dict) -> bool:
        if not self.clustered:
            return True
        try:
            scope = self._fence(binding)
        except LostTurnLease:
            return False
        result = await self._collection.update_one(
            scope, [{"$set": {"active_turn.lease_until": self._until()}}],
        )
        return result.matched_count == 1

    @staticmethod
    def expired_claims() -> dict:
        # Never infer that missing migration fields constitute an expired lease.
        return {
            "current": True,
            "home_node": {"$type": "string", "$ne": ""},
            "active_turn.status": "running",
            "active_turn.claim_state": {"$in": ["running", "reconciling"]},
            "active_turn.epoch": {"$gt": 0},
            "active_turn.owner_instance": {"$type": "string", "$ne": ""},
            **lease_window(expired=True),
        }

    async def take_expired(self, binding: dict) -> dict | None:
        """Acquire only reconciliation rights. Never attach or dispatch on the old Host."""
        active = binding["active_turn"]
        return await self._collection.find_one_and_update(
            {
                "$and": [self.expired_claims(), {
                    "binding_id": binding["binding_id"], "tenant_id": binding["tenant_id"],
                    "home_node": binding["home_node"],
                    "active_turn.message_id": active["message_id"],
                    "active_turn.owner_instance": active["owner_instance"],
                    "active_turn.epoch": active["epoch"],
                }],
            },
            [{"$set": {
                "active_turn.claim_state": "reconciling",
                "active_turn.owner_instance": {"$literal": self.instance_id},
                "active_turn.epoch": {"$add": ["$active_turn.epoch", 1]},
                "active_turn.lease_until": self._until(),
                "active_turn.credential_cancelled": True,
                "active_turn.recovery_at": "$$NOW",
                "updated_at": "$$NOW",
            }}],
            return_document=ReturnDocument.AFTER,
        )

    async def stage_admission(self, binding: dict, rows: dict) -> None:
        """Commit one authorized message pair before either row becomes visible."""
        scope = self._fence(binding, dispatch=True)
        scope["active_turn.admission"] = {"$exists": False}
        result = await self._collection.update_one(scope, {"$set": {"active_turn.admission": rows}})
        if not result.matched_count:
            raise LostTurnLease("admission was not authorized")
        binding["active_turn"]["admission"] = rows

    async def finish_admission(self, binding: dict) -> None:
        result = await self._collection.update_one(
            self._fence(binding), {"$unset": {"active_turn.admission": ""}},
        )
        if not result.matched_count:
            raise LostTurnLease("admission ownership changed")
        binding["active_turn"].pop("admission", None)

    async def accept_publication(
        self, tenant_id: str, message_id: str, batch: dict, terminal: str | None,
    ) -> str:
        """Atomically authorize a short-lived outbox entry before projection.

        An execution may only be reclaimed for recovery, never resumed by
        another executor with the same message ID. This also fences side-band
        writers that have no binding snapshot.
        """
        ref = uuid4().hex
        query = {
            "current": True, "tenant_id": tenant_id, "home_node": self.node_id,
            "active_turn.message_id": message_id,
            "active_turn.status": "running", "active_turn.claim_state": "running",
            "active_turn.owner_instance": self.instance_id,
            "active_turn.result_ref": {"$exists": False}, **lease_window(),
        }
        changes = {f"active_turn.pending.{ref}": batch}
        if terminal:
            query["active_turn.terminal_status"] = {"$exists": False}
            query["active_turn.cancel_confirmed_at"] = {"$exists": terminal == "cancelled"}
            changes["active_turn.terminal_status"] = terminal
        elif batch["kind"] == "batch":
            query["active_turn.terminal_status"] = {"$exists": False}
        accepted = await self._collection.update_one(query, {"$set": changes})
        if accepted.matched_count != 1:
            raise LostTurnLease("turn no longer accepts new events")
        return ref

    async def finish_publication(self, tenant_id: str, message_id: str, ref: str) -> None:
        # Acknowledging materialization of this exact ref is always safe,
        # even after recovery acquired the next epoch.
        path = f"active_turn.pending.{ref}"
        await self._collection.update_one(
            {"tenant_id": tenant_id, "active_turn.message_id": message_id, path: {"$exists": True}},
            {"$unset": {path: ""}},
        )

    async def commit_result(self, binding: dict, message_id: str, data: dict) -> None:
        """The reference CAS decides the winner before any visible terminal writes."""
        active = binding["active_turn"]
        if message_id != active["message_id"]:
            raise LostTurnLease("wrong result target")
        status = data["status"]
        ref = uuid4().hex
        scope = self._fence(binding)
        scope.update({
            "active_turn.result_ref": {"$exists": False},
            "active_turn.pending": {"$in": [None, {}]},
            "active_turn.admission": {"$exists": False},
            "active_turn.terminal_status": {"$in": [None, status]},
            "active_turn.cancel_confirmed_at": {"$exists": status == "cancelled"},
        })
        await self._results.insert_one({
            "_id": ref, "tenant_id": binding["tenant_id"], "binding_id": binding["binding_id"],
            "message_id": message_id, "epoch": active["epoch"], "result": data,
        })
        result = await self._collection.update_one(
            scope,
            {"$set": {"active_turn.result_ref": ref, "active_turn.terminal_status": status}},
        )
        if result.matched_count != 1:
            await self._results.delete_one({"_id": ref})
            raise LostTurnLease("another publisher won or the lease expired")
        active["result_ref"] = ref

    async def committed_result(self, binding: dict) -> dict:
        active = binding["active_turn"]
        row = await self._results.find_one({
            "_id": active["result_ref"], "tenant_id": binding["tenant_id"],
            "binding_id": binding["binding_id"], "message_id": active["message_id"],
        })
        if row is None:
            raise LostTurnLease("committed result payload missing")
        return row["result"]
