"""V03/V05. Binding admission, expiry, event and result fences."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.dsh_runtime.bindings import KernelBindingRepository
from app.dsh_runtime.bindings.leased import LostTurnLease


def _lease():
    db = {"agent_kernel_bindings": AsyncMock(), "agent_kernel_turn_results": AsyncMock()}
    repository = KernelBindingRepository(db, node_id="A", instance_id="a1")
    row = {
        "tenant_id": "tenant", "binding_id": "binding", "home_node": "A", "current": True,
        "active_turn": {
            "message_id": "message", "epoch": 9, "owner_instance": "a1",
            "status": "running", "claim_state": "running",
        },
    }
    return repository, row


def test_claim_preserves_literal_context_and_uses_server_time():
    repo, row = _lease()
    repo._collection.find_one_and_update.return_value = row
    asyncio.run(repo.claim_turn_authorized(
        "binding", message_id="message", request_id="request", claim_token="claim",
        turn_context={"text": "$$NOW"},
    ))
    query, update = repo._collection.find_one_and_update.await_args.args
    assert query["home_node"] == "A"
    assert query["active_turn.cancel_in_progress"] == {"$ne": True}
    assert query["reconciliation_required"] == {"$ne": True}
    literal, generated = update[0]["$set"]["active_turn"]["$mergeObjects"]
    assert literal["$literal"]["turn_context"]["text"] == "$$NOW"
    assert generated["lease_until"] == {"$add": ["$$NOW", 20_000]}
    assert generated["epoch"]["$add"][0]["$ifNull"][0] == "$active_turn.epoch"
    assert query["deleting"] == {"$ne": True}
    assert query["transfer_to"] == {"$in": [None, ""]}


def test_rejected_renewal_never_revives_expired_lease():
    repo, row = _lease()
    repo._collection.update_one.return_value = SimpleNamespace(matched_count=0)
    assert not asyncio.run(repo.renew_lease(row))
    query, _ = repo._collection.update_one.await_args.args
    assert query["$expr"] == {"$gt": ["$active_turn.lease_until", "$$NOW"]}
    assert query["active_turn.epoch"] == 9
    assert query["active_turn.owner_instance"] == "a1"
    assert query["active_turn.message_id"] == "message"
    row["active_turn"]["owner_instance"] = "other"
    assert not asyncio.run(repo.renew_lease(row))
    assert repo._collection.update_one.await_count == 1


def test_recovery_never_dispatches_or_uses_unknown_home():
    repo, row = _lease()
    assert repo.expired_claims()["home_node"] == {"$type": "string", "$ne": ""}
    assert repo.expired_claims()["$expr"] == {"$lte": ["$active_turn.lease_until", "$$NOW"]}
    row["active_turn"]["claim_state"] = "reconciling"
    assert not asyncio.run(repo.owns_turn(row, dispatch=True))
    row["active_turn"]["claim_state"] = "running"
    row["home_node"] = "B"
    assert not asyncio.run(repo.owns_turn(row))
    repo._collection.find_one.assert_not_awaited()


def test_stale_result_is_not_published():
    repo, row = _lease()
    repo._collection.update_one.return_value = SimpleNamespace(matched_count=0)
    with pytest.raises(LostTurnLease):
        asyncio.run(repo.commit_result(row, "message", {"status": "completed"}))
    query, update = repo._collection.update_one.await_args.args
    assert query["active_turn.result_ref"] == {"$exists": False}
    assert query["active_turn.pending"] == {"$in": [None, {}]}
    assert query["active_turn.cancel_confirmed_at"] == {"$exists": False}
    ref = update["$set"]["active_turn.result_ref"]
    assert "result_ref" not in row["active_turn"]
    assert repo._results.insert_one.await_args.args[0]["_id"] == ref
    repo._results.delete_one.assert_awaited_once_with({"_id": ref})


def test_terminal_event_cannot_preempt_a_confirmed_stop():
    repo, _ = _lease()
    repo._collection.update_one.return_value = SimpleNamespace(matched_count=0)
    with pytest.raises(LostTurnLease):
        asyncio.run(repo.accept_publication("tenant", "message", {"kind": "batch"}, "completed"))
    query, _ = repo._collection.update_one.await_args.args
    assert query["active_turn.cancel_confirmed_at"] == {"$exists": False}
    assert query["active_turn.terminal_status"] == {"$exists": False}
    assert query["active_turn.claim_state"] == "running"


def test_real_mongo_competing_owners_and_replay(real_mongo_db):
    """Run with the existing isolated Mongo fixture, no production collections."""
    db = real_mongo_db.db
    owner = KernelBindingRepository(db, node_id="A", instance_id="a1")
    other = KernelBindingRepository(db, node_id="B", instance_id="b1")
    restarted = KernelBindingRepository(db, node_id="A", instance_id="a2")

    async def scenario():
        await owner.ensure_indexes()
        key = uuid4().hex
        created = await owner.create(
            tenant_id=key, user_id="speaker", conversation_id=key, kernel_session_id=key,
            runtime_id="runtime", profile_version="profile", model_instance_id="model",
            kernel_version="test",
        )
        binding_id = created["binding_id"]

        async def claim(repository, token):
            return await repository.claim_turn_authorized(
                binding_id, message_id=uuid4().hex, request_id=uuid4().hex,
                claim_token=token, turn_context={"text": "$$NOW"},
            )

        assert await claim(other, "foreign") is None
        winners = [v for v in await asyncio.gather(claim(owner, "x"), claim(owner, "y")) if v]
        assert len(winners) == 1
        original = winners[0]
        active = original["active_turn"]
        message_id = active["message_id"]
        assert active["turn_context"]["text"] == "$$NOW"
        assert active["epoch"] == 1
        assert (await claim(owner, active["claim_token"]))["active_turn"] == active
        assert await owner.renew_lease(original)
        assert await other.take_expired(original) is None
        ref = await owner.accept_publication(key, message_id, {"kind": "side", "rows": []}, None)
        with pytest.raises(LostTurnLease):
            await owner.commit_result(original, message_id, {"status": "completed"})
        await owner.finish_publication(key, message_id, ref)
        committed = {"status": "completed", "content": "saved"}
        await owner.commit_result(original, message_id, committed)
        await db.agent_kernel_bindings.update_one(
            {"binding_id": binding_id},
            {"$set": {"active_turn.lease_until": datetime(2000, 1, 1, tzinfo=timezone.utc)}},
        )
        assert not await owner.renew_lease(original)
        contenders = await asyncio.gather(other.take_expired(original), restarted.take_expired(original))
        assert sum(bool(item) for item in contenders) == 1
        winner, taken = next((r, v) for r, v in zip((other, restarted), contenders) if v)
        assert taken["active_turn"]["epoch"] == 2
        assert not await winner.owns_turn(taken, dispatch=True)
        assert not await owner.owns_turn(original)
        assert await winner.committed_result(taken) == committed
        assert not await owner.finish_turn(binding_id, message_id=message_id, status="completed", binding=original)
        assert await winner.finish_turn(binding_id, message_id=message_id, status="completed", binding=taken)
        next_claim = await claim(owner, "new")
        assert next_claim["checkpoint_message_id"] == message_id
        assert next_claim["active_turn"]["epoch"] == 3

    real_mongo_db.run(scenario())


def test_partial_admission_stops_on_lost_lease():
    from app.dsh_runtime.conversation.repository import ConversationRepository

    repo, row = _lease()
    row["conversation_id"] = "c"
    row["active_turn"].update(
        turn_metadata={"initiator_user_id": "speaker"}, request_id="r",
        admission={"message_id": "q", "content": "original"},
    )
    repo._collection.find_one.side_effect = [{"_id": "first"}, None]
    conversation = SimpleNamespace(append_message=AsyncMock(), mark_active_run=AsyncMock())
    with pytest.raises(LostTurnLease):
        asyncio.run(ConversationRepository.project_admission(conversation, row, repo))
    conversation.append_message.assert_awaited_once()
    conversation.mark_active_run.assert_not_awaited()
    repo._collection.update_one.assert_not_awaited()


def test_real_mongo_expired_admission_only_replays_original_pair(real_mongo_db):
    from app.dsh_runtime.conversation.repository import ConversationRepository

    db = real_mongo_db.db
    owner = KernelBindingRepository(db, node_id="A", instance_id="a1")
    peer = KernelBindingRepository(db, node_id="B", instance_id="b1")
    conversations = ConversationRepository(db)

    async def scenario():
        await owner.ensure_indexes()
        await conversations.ensure_indexes()
        tenant = uuid4().hex
        session = await conversations.create(tenant_id=tenant, user_id="speaker", title="admission")
        scope = dict(tenant_id=tenant, user_id="speaker", conversation_id=str(session["_id"]))
        created = await owner.create(
            **scope, kernel_session_id=tenant, runtime_id="runtime", profile_version="profile",
            model_instance_id="model", kernel_version="test",
        )
        claim = await owner.claim_turn_authorized(
            created["binding_id"], message_id="reply", request_id="request", claim_token="claim",
            turn_metadata={"initiator_user_id": "speaker"},
        )
        payload = {"message_id": "question", "content": "original"}
        await owner.stage_admission(claim, payload)
        await conversations.append_message(**scope, **payload, role="user")
        await db.agent_kernel_bindings.update_one(
            {"binding_id": created["binding_id"]},
            {"$set": {"active_turn.lease_until": datetime(2000, 1, 1, tzinfo=timezone.utc)}},
        )
        taken = await peer.take_expired(claim)
        assert taken["active_turn"]["admission"] == payload
        with pytest.raises(LostTurnLease):
            await conversations.project_admission(claim, owner)
        await conversations.project_admission(taken, peer)
        await conversations.clear_active_run(**scope, message_id="reply", epoch=2)
        with pytest.raises(LookupError):
            await conversations.mark_active_run(**scope, message_id="reply", run_id="request", epoch=1)
        rows = await conversations.list_messages(tenant, scope["conversation_id"])
        assert [r["message_id"] for r in rows] == ["question", "reply"]
        assert "active_run" not in await db.chat_sessions.find_one({"_id": session["_id"]})
        await conversations.mark_active_run(**scope, message_id="next", run_id="next", epoch=3)
        await conversations.clear_active_run(**scope, message_id="reply", epoch=2)
        current = await db.chat_sessions.find_one({"_id": session["_id"]})
        assert current["active_run"]["message_id"] == "next"

    real_mongo_db.run(scenario())
