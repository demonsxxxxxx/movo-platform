"""Authoritative ASKAI Conversation-to-kernel binding records."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from pymongo import ReturnDocument

from .leased import LeasedBindings, LostTurnLease, lease_window


class BindingReplacementConflict(RuntimeError):
    """Another turn or profile refresh won the current-binding claim."""


class KernelBindingRepository(LeasedBindings):
    COLLECTION = "agent_kernel_bindings"

    def __init__(self, db: Any, *, node_id: str = "", instance_id: str = "", lease_seconds: int = 20) -> None:
        self.node_id = node_id.strip()
        self.instance_id = instance_id.strip()
        self.clustered = bool(self.node_id)
        if self.clustered != bool(self.instance_id) or lease_seconds <= 0:
            raise ValueError("node and instance identities must be configured together with a positive lease")
        self.lease_seconds = lease_seconds
        if self.clustered:
            self._results = db["agent_kernel_turn_results"]
        self._collection = db[self.COLLECTION]

    async def ensure_indexes(self) -> None:
        if self.clustered:
            await self._collection.create_index([("tenant_id", 1), ("active_turn.message_id", 1)])
            await self._collection.create_index([
                ("active_turn.owner_instance", 1), ("active_turn.cancel_requested_at", 1),
            ])
            await self._collection.create_index([
                ("current", 1), ("active_turn.status", 1), ("active_turn.lease_until", 1),
            ])
        await self._collection.create_index("binding_id", unique=True)
        await self._collection.create_index("kernel_session_id", unique=True)
        await self._collection.create_index(
            [("tenant_id", 1), ("conversation_id", 1)],
            unique=True,
            partialFilterExpression={"current": True},
            name="one_current_kernel_binding_per_conversation",
        )
        await self._collection.create_index([("tenant_id", 1), ("user_id", 1), ("conversation_id", 1)])

    async def create(
        self,
        *,
        tenant_id: str,
        user_id: str,
        conversation_id: str,
        kernel_session_id: str,
        runtime_id: str,
        profile_version: str,
        model_instance_id: str,
        kernel_version: str,
        preset_id: str = "askai-enterprise",
        execution_location: str = "server",
        dsh_workspace_id: str | None = None,
        device_id: str | None = None,
        source_workspace_id: str | None = None,
        git_branch: str | None = None,
        source_ref: str | None = None,
        base_commit: str | None = None,
        detached_head: bool = False,
        execution_mode: str | None = None,
        worktree: bool = False,
        replaces_binding_id: str | None = None,
        transfer_from_node: str | None = None,
        expected_checkpoint_id: str | None = None,
    ) -> dict[str, Any]:
        now = datetime.utcnow()
        if execution_location not in {"server", "desktop", "remote_sandbox"}:
            raise ValueError("unsupported execution_location")
        if execution_location == "server" and dsh_workspace_id:
            raise ValueError("server bindings cannot reference a local DSH workspace")
        if preset_id == "code" and execution_location == "server":
            raise ValueError("code preset requires desktop or remote_sandbox execution")
        replacement_claimed = False
        predecessor = None
        guard: dict[str, Any] = {}
        if self.clustered and replaces_binding_id:
            guard = {
                "home_node": transfer_from_node or self.node_id,
                "deleting": {"$ne": True}, "transfer_to": {"$in": [None, ""]},
                "active_turn.cancel_in_progress": {"$ne": True},
                "reconciliation_required": {"$ne": True},
            }
            if transfer_from_node:
                if not expected_checkpoint_id:
                    raise BindingReplacementConflict("missing approved checkpoint")
                guard["checkpoint_message_id"] = expected_checkpoint_id
                if transfer_from_node != self.node_id:
                    guard["transfer_to"] = self.node_id
            predecessor = await self._collection.find_one({
                "binding_id": replaces_binding_id, "tenant_id": tenant_id,
                "conversation_id": conversation_id, "current": True, **guard,
            })
            if predecessor is None:
                raise BindingReplacementConflict("binding is not eligible for replacement")
            guard["active_turn.epoch"] = (predecessor.get("active_turn") or {}).get("epoch")
        if replaces_binding_id:
            replaced = await self._collection.update_one(
                {
                    **guard,
                    "binding_id": replaces_binding_id,
                    "tenant_id": tenant_id,
                    "conversation_id": conversation_id,
                    "current": True,
                    "$or": [
                        {"active_turn": None},
                        {"active_turn.status": {"$in": ["completed", "failed", "cancelled"]}},
                    ],
                },
                {"$set": {"current": False, "status": "replacing", "updated_at": now}},
            )
            if replaced.matched_count == 0:
                raise BindingReplacementConflict("Conversation binding changed or is still running")
            replacement_claimed = True
        row = {
            "binding_id": f"akb-{uuid4()}",
            "tenant_id": tenant_id,
            "user_id": user_id,
            "conversation_id": conversation_id,
            "kernel_session_id": kernel_session_id,
            "runtime_id": runtime_id,
            "profile_version": profile_version,
            "model_instance_id": model_instance_id,
            "kernel": "dsh",
            "kernel_version": kernel_version,
            "preset_id": preset_id,
            "execution_location": execution_location,
            "dsh_workspace_id": dsh_workspace_id,
            "device_id": device_id,
            "source_workspace_id": source_workspace_id,
            "git_branch": git_branch,
            "source_ref": source_ref,
            "base_commit": base_commit,
            "detached_head": bool(detached_head),
            "execution_mode": execution_mode or ("worktree" if worktree else "local"),
            "worktree": bool(worktree),
            "status": "idle",
            "current": True,
            "event_cursor": 0,
            "active_turn": None,
            "replaces_binding_id": replaces_binding_id,
            "created_at": now,
            "updated_at": now,
        }
        if self.clustered:
            row["home_node"] = self.node_id
            if predecessor:
                row["previous_epoch"] = (predecessor.get("active_turn") or {}).get(
                    "epoch", predecessor.get("previous_epoch", 0),
                )
            if predecessor and predecessor.get("checkpoint_message_id"):
                row["checkpoint_message_id"] = predecessor["checkpoint_message_id"]
                if transfer_from_node or predecessor.get("restore_checkpoint_id"):
                    row["restore_checkpoint_id"] = row["checkpoint_message_id"]
        try:
            await self._collection.insert_one(row)
        except Exception:
            if replacement_claimed:
                current = await self._collection.find_one({
                    "tenant_id": tenant_id, "conversation_id": conversation_id, "current": True,
                })
                if current is None:
                    await self._collection.update_one(
                        {"binding_id": replaces_binding_id, "status": "replacing"},
                        {"$set": {"current": True, "status": "idle", "updated_at": datetime.utcnow()}},
                    )
            raise
        if replacement_claimed:
            await self._collection.update_one(
                {"binding_id": replaces_binding_id, "status": "replacing"},
                {"$set": {"status": "superseded", "updated_at": datetime.utcnow()}},
            )
        return row

    async def current(self, conversation_id: str, *, tenant_id: str, user_id: str) -> dict[str, Any] | None:
        # Conversation-scoped (session-sharing plan todo 13): the partial
        # unique index keeps ONE current binding per conversation, so every
        # member resolves the same binding — a participant never attempts
        # create_binding on a bound conversation, and recovery/finalize find
        # a rotated successor even when its user_id is another speaker's.
        # user_id stays in the signature for call-shape compatibility with
        # the existing runtime callers, but no longer scopes the read.
        return await self._collection.find_one(
            {
                "conversation_id": conversation_id,
                "tenant_id": tenant_id,
                "current": True,
            }
        )

    async def by_message(self, message_id: str, *, tenant_id: str) -> dict[str, Any] | None:
        # Conversation-scoped: the write stamps attribute a binding to its
        # author, but any member's poll must find it so the terminal/crash
        # recovery (ingest_once) runs for every member of the conversation
        # (session-sharing plan todo 7). user_id was dropped from the filter.
        return await self._collection.find_one(
            {
                "tenant_id": tenant_id,
                "active_turn.message_id": message_id,
            }
        )

    async def list_for_conversation(self, conversation_id: str, *, tenant_id: str) -> list[dict[str, Any]]:
        # Conversation-scoped read (session-sharing plan todo 12): every
        # binding row for the conversation, current or not — the owner-delete
        # cascade disposes all of them, and the viewer filter must not hide
        # a rotated binding from the deleter.
        cursor = self._collection.find(
            {
                "tenant_id": tenant_id,
                "conversation_id": conversation_id,
            }
        ).sort("created_at", 1)
        return [row async for row in cursor]

    async def by_kernel_session(
        self, kernel_session_id: str, *, tenant_id: str, user_id: str
    ) -> dict[str, Any] | None:
        return await self._collection.find_one({
            "kernel_session_id": kernel_session_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
        })

    async def by_kernel_session_for_tenant(
        self, kernel_session_id: str, *, tenant_id: str
    ) -> dict[str, Any] | None:
        return await self._collection.find_one({
            "kernel_session_id": kernel_session_id,
            "tenant_id": tenant_id,
        })

    async def update_runtime(self, binding_id: str, *, runtime_id: str, binding: dict | None = None) -> None:
        query: dict[str, Any] = {"binding_id": binding_id}
        if self.clustered:
            active = (binding or {}).get("active_turn") or {}
            if active.get("status") == "running":
                query.update(self._fence(binding))
            else:
                query.update({"current": True, "home_node": self.node_id,
                              "active_turn.epoch": active.get("epoch"), "active_turn.status": {"$ne": "running"}})
        result = await self._collection.update_one(
            query,
            {"$set": {"runtime_id": runtime_id, "updated_at": datetime.utcnow()}},
        )

        if self.clustered and result.matched_count == 0:
            raise LostTurnLease("binding changed while restoring runtime")

    async def update_git_state(self, binding_id: str, *, git_branch: str, head_commit: str) -> None:
        await self._collection.update_one(
            {"binding_id": binding_id, "current": True,
             **({"home_node": self.node_id} if self.clustered else {})},
            {"$set": {
                "git_branch": git_branch,
                "detached_head": False,
                "head_commit": head_commit,
                "updated_at": datetime.utcnow(),
            }},
        )

    def _active_scope(self, message_id: str) -> dict:
        if not self.clustered:
            return {}
        return {"current": True, "home_node": self.node_id,
                "active_turn.message_id": message_id, "active_turn.owner_instance": self.instance_id,
                "active_turn.status": "running", "active_turn.claim_state": "running", **lease_window()}

    async def advance_cursor(self, binding_id: str, cursor: int, *, message_id: str = "") -> None:
        await self._collection.update_one(
            {"binding_id": binding_id, **self._active_scope(message_id)},
            {"$max": {"event_cursor": int(cursor)}, "$set": {"updated_at": datetime.utcnow()}},
        )

    async def claim_turn(
        self,
        binding_id: str,
        *,
        message_id: str,
        request_id: str,
        turn_context: dict[str, Any] | None = None,
        turn_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if self.clustered:
            return await self._claim_leased(binding_id, {
                "message_id": message_id, "request_id": request_id, "status": "running",
                "turn_context": dict(turn_context or {}), "turn_metadata": dict(turn_metadata or {}),
            })
        now = datetime.utcnow()
        return await self._collection.find_one_and_update(
            {
                "binding_id": binding_id,
                "current": True,
                "$or": [{"active_turn": None}, {"active_turn.status": {"$in": ["completed", "failed", "cancelled"]}}],
            },
            {
                "$set": {
                    "status": "running",
                    "active_turn": {
                        "message_id": message_id,
                        "request_id": request_id,
                        "status": "running",
                        "turn_context": dict(turn_context or {}),
                        "turn_metadata": dict(turn_metadata or {}),
                        "started_at": now,
                    },
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )

    async def claim_turn_authorized(
        self,
        binding_id: str,
        *,
        message_id: str,
        request_id: str,
        claim_token: str,
        turn_context: dict[str, Any] | None = None,
        turn_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Conditionally claim the turn for the sequential admission.

        Same conditional-update shape as ``claim_turn()`` — the claim is the
        single atomic decision, so there is no separate pre-check to race —
        plus the three durable claim fields ``claim_state``,
        ``assistant_message_id`` and ``claim_token``. Idempotent for a
        re-admission: when the binding is already claimed, a caller carrying
        the SAME stable ``claim_token`` gets the existing claim back instead
        of a busy signal, so a client-timeout retry converges on the durable
        claim rather than appending a duplicate turn. A competing claim with
        a different token still returns None (the existing 409).
        """
        if self.clustered:
            return await self._claim_leased(binding_id, {
                "message_id": message_id, "request_id": request_id, "status": "running",
                "assistant_message_id": message_id, "claim_token": claim_token,
                "turn_context": dict(turn_context or {}), "turn_metadata": dict(turn_metadata or {}),
            })
        now = datetime.utcnow()
        claimed = await self._collection.find_one_and_update(
            {
                "binding_id": binding_id,
                "current": True,
                "$or": [
                    {"active_turn": None},
                    {"active_turn.status": {"$in": ["completed", "failed", "cancelled"]}},
                ],
            },
            {
                "$set": {
                    "status": "running",
                    "active_turn": {
                        "message_id": message_id,
                        "request_id": request_id,
                        "assistant_message_id": message_id,
                        "claim_token": claim_token,
                        "claim_state": "running",
                        "status": "running",
                        "turn_context": dict(turn_context or {}),
                        "turn_metadata": dict(turn_metadata or {}),
                        "started_at": now,
                    },
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if claimed is not None:
            return claimed
        return await self._collection.find_one(
            {
                "binding_id": binding_id,
                "current": True,
                "active_turn.claim_token": claim_token,
                "active_turn.claim_state": "running",
                "active_turn.status": "running",
            }
        )

    async def mark_plugin_command_head(
        self, binding_id: str, *, message_id: str, native_cursor: int,
    ) -> bool:
        result = await self._collection.update_one(
            {
                "binding_id": binding_id,
                "active_turn.message_id": message_id,
                "active_turn.status": "running",
                "active_turn.turn_context.selected_command_id": {"$exists": True},
                **self._active_scope(message_id),
            },
            {"$set": {"active_turn.command_after_cursor": max(0, int(native_cursor))}},
        )
        return result.matched_count > 0

    async def revoke_turn_credential(self, binding_id: str, *, message_id: str) -> None:
        await self._collection.update_one(
            {"binding_id": binding_id, "current": True, "active_turn.message_id": message_id,
             "active_turn.status": "running", **self._active_scope(message_id)},
            {"$set": {"active_turn.credential_cancelled": True}},
        )

    async def finish_turn(
        self, binding_id: str, *, message_id: str, status: str, binding: dict | None = None,
    ) -> bool:
        if status not in {"completed", "failed", "cancelled"}:
            raise ValueError(f"unsupported terminal turn status: {status}")
        now = datetime.utcnow()
        guard: dict = {}
        extra: dict = {}
        unset: dict = {}
        if self.clustered:
            if binding is not None:
                guard = self._fence(binding)
                if binding["active_turn"]["message_id"] != message_id or binding["binding_id"] != binding_id:
                    raise LostTurnLease("wrong turn target")
                guard.update({"active_turn.result_ref": binding["active_turn"]["result_ref"],
                              "active_turn.terminal_status": status})
                if binding["active_turn"]["claim_state"] == "reconciling" and binding.get("interrupted"):
                    extra.update({"reconciliation_required": True, "active_turn.reason": "lease_expired"})
            elif status == "failed":
                # Admission rollback prior to dispatch. No committed work may be displaced.
                guard = {**self._active_scope(message_id), "active_turn.result_ref": {"$exists": False},
                         "active_turn.terminal_status": {"$exists": False}}
            else:
                raise LostTurnLease("missing result reference")
            guard["active_turn.cancel_confirmed_at"] = {"$exists": status == "cancelled"}
            if status == "completed":
                extra["checkpoint_message_id"] = message_id
                unset["restore_checkpoint_id"] = ""
        result = await self._collection.update_one(
            {
                "binding_id": binding_id,
                "active_turn.message_id": message_id,
                "active_turn.status": "running",
                **guard,
            },
            {
                **({"$unset": unset} if unset else {}),
                "$set": {
                    **extra,
                    "status": "idle" if status == "completed" else status,
                    "active_turn.status": status,
                    # T3: the terminal claim state, so the restart sweep's
                    # predicate {"claim_state": "running"} agrees with this
                    # write and a finished binding is never re-swept.
                    "active_turn.claim_state": "finished",
                    "active_turn.finished_at": now,
                    "updated_at": now,
                }
            },
        )
        return result.matched_count > 0

    async def mark_disposed(self, binding_id: str, *, pending: bool = False) -> None:
        await self._collection.update_one(
            {"binding_id": binding_id, **({"home_node": self.node_id,
              "active_turn.status": {"$ne": "running"}} if self.clustered else {})},
            {
                "$set": {
                    "current": False,
                    "status": "disposal_pending" if pending else "disposed",
                    "active_turn": None,
                    "updated_at": datetime.utcnow(),
                }
            },
        )
