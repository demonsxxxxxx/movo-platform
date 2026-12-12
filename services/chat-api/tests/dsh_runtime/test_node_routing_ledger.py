"""T01, T04, T06, T09, T10. Exercise real helpers without a Host or network."""
import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.dsh_runtime import node_identity as node
from app.dsh_runtime.node_routing import target_node
from app.dsh_runtime.request_ledger import RequestConflict, reserve


class MemoryRequests:
    def __init__(self):
        self.rows = {}

    async def insert_one(self, row):
        await asyncio.sleep(0)
        if row["_id"] in self.rows:
            raise DuplicateKeyError("duplicate request")
        self.rows[row["_id"]] = dict(row)

    async def find_one(self, query):
        return self.rows.get(query["_id"])

    async def update_one(self, query, update):
        current = self.rows[query["_id"]]
        assert current["nonce"] == query["nonce"]
        current.update(update["$set"])
        return SimpleNamespace(matched_count=1)


class MultiNodeRouting(IsolatedAsyncioTestCase):
    def test_config_only_accepts_known_origins(self):
        for config in ('{}', '{"A": "http://a/internal"}', '{"A": "https://user@a"}',
                       '{"A":"http://a","B":"http://a/"}'):
            with self.assertRaises(ValueError):
                node.configured_peers(config, "A")

    async def test_capacity_only_affects_unbound_conversations(self):
        async def candidates(query):
            self.assertIn("$expr", query)
            self.assertEqual(query["_id"]["$in"], ["B"])
            yield {"_id": "B", "slots": 2}

        lookup = AsyncMock(return_value={"home_node": "A"})
        db = SimpleNamespace(agent_kernel_bindings=SimpleNamespace(find_one=lookup),
                             movo_nodes=SimpleNamespace(find=candidates))
        with patch.multiple(node, NODE_ID="A", PEERS={"A": "http://a", "B": "http://b"},
                            available_slots=lambda: 0):
            self.assertEqual(await target_node(db, "t", None), "B")
            self.assertEqual(await target_node(db, "t", "old"), "A")
            lookup.return_value = {"home_node": "B"}
            with self.assertRaises(HTTPException):
                await target_node(db, "t", "old", inbound="A")
            lookup.return_value = {"home_node": ""}
            with self.assertRaises(HTTPException):
                await target_node(db, "t", "old")

    async def test_lease_loss_stops_the_runner(self):
        runner = asyncio.create_task(asyncio.sleep(20))
        repo = SimpleNamespace(renew_lease=AsyncMock(return_value=False))
        with patch.object(node, "RENEW_SECONDS", 0.01):
            await node.renew_while_running(repo, {}, runner)
        with self.assertRaises(asyncio.CancelledError):
            await runner

    async def test_twenty_first_submissions_allocate_one_locator(self):
        requests = MemoryRequests()
        payload = dict(tenant_id="t", user_id="u", user_message_id="m", text="question")
        attempts = await asyncio.gather(*(reserve(requests, payload) for _ in range(20)))
        self.assertEqual(sum(fresh for _, fresh in attempts), 1)
        self.assertEqual(len({r.conversation_id for r, _ in attempts}), 1)
        winner = next(r for r, fresh in attempts if fresh)
        await winner.protect("binding", "msg")
        await winner.record("accepted", epoch=2)
        replay, fresh = await reserve(requests, {**payload, "mcp_login": object()})
        self.assertFalse(fresh)
        self.assertEqual(replay.row["message_id"], "msg")
        self.assertEqual(replay.row["epoch"], 2)
        with self.assertRaises(RequestConflict):
            await reserve(requests, {**payload, "text": "different"})
        for variant in ({"tenant_id": "other"}, {"user_id": "other"}):
            other, fresh = await reserve(requests, {**payload, **variant})
            self.assertTrue(fresh)
            self.assertNotEqual(other.row["user_message_id"], winner.row["user_message_id"])
        with self.assertRaises(ValueError):
            await reserve(requests, {**payload, "user_message_id": ""})

    async def test_offline_repair_does_not_overwrite_unknown_effects(self):
        from app.dsh_runtime.cluster_handoff import reconcile_request

        db = AsyncMock()
        db.movo_nodes.find_one.return_value = None
        db.movo_chat_requests.find_one.return_value = {
            "_id": "k", "state": "claiming", "nonce": "n", "owner_instance": "a",
            "conversation_id": "0" * 24, "message_id": "m", "binding_id": "b",
        }
        db.agent_kernel_bindings.find_one.return_value = {"active_turn": {"message_id": "different"}}
        result = await reconcile_request(db, tenant="tenant", request_key="k", apply=True)
        self.assertEqual(result, "review_required")
        db.movo_chat_requests.update_one.assert_not_awaited()

    async def test_transfer_requires_idle_source_and_matching_checkpoint(self):
        from app.dsh_runtime.cluster_handoff import approve_transfer

        db = AsyncMock()
        db.movo_nodes.find_one.return_value = {"_id": "A"}
        kwargs = dict(tenant="tenant", binding_id="b", source="A", target="B", apply=True)
        with patch.object(node, "PEERS", {"A": "http://a", "B": "http://b"}):
            with self.assertRaises(RuntimeError):
                await approve_transfer(db, **kwargs)
            db.movo_nodes.find_one.return_value = None
            db.agent_kernel_bindings.find_one.return_value = {
                "checkpoint_message_id": "m", "active_turn": {"message_id": "m", "epoch": 7},
            }
            db.agent_kernel_bindings.update_one.return_value = SimpleNamespace(matched_count=1)
            self.assertEqual(await approve_transfer(db, **kwargs), "transfer_approved")
            scope, change = db.agent_kernel_bindings.update_one.await_args.args
            self.assertEqual(scope["active_turn.epoch"], 7)
            self.assertEqual(change, {"$set": {"transfer_to": "B"}})
