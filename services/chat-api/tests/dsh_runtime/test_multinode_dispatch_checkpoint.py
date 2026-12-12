"""T11 / T27. Gateway authority, signed epochs and fail-closed restore."""
import sys
from types import SimpleNamespace
from contextlib import ExitStack
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app.dsh_runtime import dispatch_fence, node_identity
from app.dsh_runtime.model_gateway.token import ModelGatewayTokenService
from app.dsh_runtime.tool_gateway.token import ToolGatewayTokenService
from app.dsh_runtime.profile.checkpoint import (
    CheckpointUnavailable, completed_history, restore_turn_inputs, validated_source,
)


class GatewayAuthorityTests(IsolatedAsyncioTestCase):
    def setUp(self):
        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.multiple(node_identity, MULTI_NODE=True, NODE_ID="A", INSTANCE_ID="A1"))
        self.snapshot = SimpleNamespace(tenant_id="t", subject_user_id="u", profile_version="p")
        self.binding = {
            "kernel_session_id": "s", "binding_id": "b",
            "active_turn": {"epoch": 1, "owner_instance": "A1", "message_id": "m"},
        }
        async def find(query, projection):
            self.assertEqual(query["active_turn.owner_instance"], "A1")
            yield self.binding

        self.repo = SimpleNamespace(find=find, find_one=AsyncMock(return_value=self.binding))
        self.db = SimpleNamespace(agent_kernel_bindings=self.repo)
        patches.enter_context(patch.dict(sys.modules, {"app.core.db": SimpleNamespace(get_db=lambda: self.db)}))

    async def test_signed_credentials_stop_working_after_epoch_changes(self):
        common = {"tenant_id": "t", "user_id": "u", "profile_version": "p"}
        scope = await dispatch_fence.credential_scope(self.snapshot)
        model = ModelGatewayTokenService("x" * 32)
        tools = ToolGatewayTokenService("x" * 32)
        signed = [
            model.verify(model.issue(**common, **scope, model_instance_id="model")),
            tools.verify(tools.issue(**common, **scope, tool_names=["test"], scopes=[])),
        ]
        for claims in signed:
            await dispatch_fence.require_dispatch("s", claims, binding=self.binding)
            query = self.repo.find_one.await_args.args[0]
            self.assertEqual(query["$expr"], {"$gt": ["$active_turn.lease_until", "$$NOW"]})
            self.assertEqual(query["active_turn.cancel_requested_at"], {"$exists": False})
            self.assertEqual(query["active_turn.epoch"], 1)
            self.assertEqual(query["active_turn.credential_cancelled"], {"$ne": True})
        self.binding["active_turn"]["epoch"] = 2
        for claims in signed:
            with self.assertRaises(dispatch_fence.DispatchDenied):
                await dispatch_fence.require_dispatch("s", claims)

    async def test_cancelled_or_missing_session_denied(self):
        claims = SimpleNamespace(tenant_id="t", user_id="u", profile_version="p",
                                 **await dispatch_fence.credential_scope(self.snapshot))
        self.repo.find_one.return_value = None
        for session in (None, "s"):
            with self.assertRaises(dispatch_fence.DispatchDenied):
                await dispatch_fence.require_dispatch(session, claims)

    async def test_single_node_does_not_require_gateway_proofs(self):
        node_identity.MULTI_NODE = False
        self.assertEqual(await dispatch_fence.credential_scope(self.snapshot), {})
        await dispatch_fence.require_dispatch(None, None)
        self.repo.find_one.assert_not_awaited()


class CheckpointTests(IsolatedAsyncioTestCase):
    def setUp(self):
        patches = ExitStack()
        self.addCleanup(patches.close)
        self.binding = {
            "checkpoint_message_id": "done", "restore_checkpoint_id": "done", "home_node": "A",
            "tenant_id": "t", "user_id": "u", "execution_location": "server", "conversation_id": "conv",
        }
        self.rows = [
            {"role": "user", "content": "remember 9876",
             "documents": [{"object_path": "u/file", "signed_url": "SECRET"}]},
            {"role": "assistant", "content": "ok", "message_id": "done",
             "execution_events": [{"type": "run.completed"}]},
        ]
        rows = SimpleNamespace(
            sort=lambda *a: SimpleNamespace(
                limit=lambda n: SimpleNamespace(to_list=AsyncMock(return_value=self.rows))
            )
        )
        uploads = SimpleNamespace(find_one=AsyncMock(return_value={"_id": "u/file"}))
        self.db = SimpleNamespace(
            chat_uploads=uploads,
            chat_messages=SimpleNamespace(find_one=AsyncMock(return_value={"seq": 2}), find=lambda *a: rows),
        )
        authorizer = SimpleNamespace(authorize_read=AsyncMock(return_value=SimpleNamespace(session={"_id": "conv"})))
        patches.enter_context(patch.dict(sys.modules, {
            "app.core.db": SimpleNamespace(get_db=lambda: self.db),
            "app.dsh_runtime.session_access": SimpleNamespace(SessionReadAuthorizer=lambda db: authorizer),
        }))

    async def test_restore_rechecks_upload_before_dispatch(self):
        source = await validated_source(self.binding, "u")
        self.assertEqual(source["_validated_transfer_from"], "A")
        prompt, context = await restore_turn_inputs(self.binding, "what?", {}, user_id="u")
        self.assertIn("9876", prompt)
        self.assertNotIn("SECRET", prompt)
        self.assertEqual(context["documents"], [{"object_path": "u/file"}])
        query = self.db.chat_uploads.find_one.await_args.args[0]
        self.assertEqual(query["main_id"], "t")
        self.assertEqual(query["user_id"], "u")
        self.db.chat_uploads.find_one.return_value = None
        with self.assertRaises(CheckpointUnavailable):
            await restore_turn_inputs(source, "what?", {}, user_id="u")

    async def test_corrupt_or_partial_checkpoint_refused(self):
        with self.assertRaises(CheckpointUnavailable):
            completed_history(self.rows, "other")
        self.rows[-1]["execution_events"] = [{"type": "run.failed"}]
        with self.assertRaises(CheckpointUnavailable):
            completed_history(self.rows, "done")
        with self.assertRaises(CheckpointUnavailable):
            await validated_source({**self.binding, "reconciliation_required": True}, "u")

    async def test_incomplete_pair_is_not_injected(self):
        failed = [
            {"role": "user", "content": "pending"},
            {"role": "assistant", "content": "partial", "execution_events": [{"type": "run.failed"}]},
        ]
        transcript, _ = completed_history(failed + self.rows, "done")
        self.assertNotIn("pending", transcript)
        self.assertNotIn("partial", transcript)
