"""T11. No automatic replay of a dispatched external action on timeout."""
from contextlib import ExitStack
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from pymongo.errors import DuplicateKeyError

from app.dsh_runtime import node_identity
from app.enterprise_capabilities.tools import repository
from app.enterprise_capabilities.tools.contracts import EnterpriseActionReceipt


class ExternalReceiptTests(IsolatedAsyncioTestCase):
    def setUp(self):
        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.object(node_identity, "MULTI_NODE", True))
        self.collection = AsyncMock()
        patches.enter_context(patch.object(repository, "get_db", return_value={
            name: self.collection for name in (
                "enterprise_action_receipts", "enterprise_tool_approvals",
                "enterprise_tool_audit", "enterprise_session_approval_grants",
            )
        }))
        self.repo = repository.EnterpriseToolRepository()
        self.receipt = EnterpriseActionReceipt(
            action_id="action", idempotency_key="key", status="running",
            execution_owner="worker", tenant_id="tenant", user_id="user",
            conversation_id="conversation", kernel_session_id="session",
            profile_version="profile", tool_name="submit", request_digest="request",
            operation_digest="operation", review_required=True,
        )

    async def test_unknown_effect_remains_blocked_even_under_another_key(self):
        await self.repo.ensure_indexes()
        self.collection.create_index.assert_any_await(
            "operation_digest", unique=True, name="one_unconfirmed_external_effect",
            partialFilterExpression={"review_required": True, "operation_digest": {"$type": "string"}},
        )
        self.collection.find_one.return_value = None
        await self.repo.start_receipt(self.receipt)
        doc = self.collection.insert_one.await_args.args[0]
        self.assertTrue(doc["review_required"])
        self.assertEqual(doc["request_digest"], "request")
        self.collection.find_one_and_update.return_value = {**doc, "status": "timed_out"}
        timed_out = await self.repo.finish_receipt("action", status="timed_out", uncertain=True)
        changes = self.collection.find_one_and_update.await_args.args[1]["$set"]
        self.assertNotIn("review_required", changes)
        self.assertTrue(timed_out.review_required)
        self.collection.insert_one.side_effect = DuplicateKeyError("same unresolved operation")
        with self.assertRaises(repository.UnconfirmedExternalAction):
            await self.repo.start_receipt(self.receipt.model_copy(update={
                "action_id": "another", "idempotency_key": "retry",
            }))

    async def test_success_releases_operation_and_duplicate_reads_receipt(self):
        self.collection.find_one.return_value = None
        await self.repo.start_receipt(self.receipt)
        doc = self.collection.insert_one.await_args.args[0]
        final = {**doc, "status": "succeeded", "review_required": False}
        self.collection.find_one_and_update.return_value = final
        await self.repo.finish_receipt("action", status="succeeded")
        changes = self.collection.find_one_and_update.await_args.args[1]["$set"]
        self.assertFalse(changes["review_required"])
        self.collection.find_one.return_value = final
        replay = await self.repo.start_receipt(self.receipt)
        self.assertEqual(replay.status, "succeeded")
        self.collection.insert_one.assert_awaited_once()
