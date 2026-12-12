"""Upgrade, configuration compatibility and sandbox ownership regressions."""
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from app.dsh_runtime.cluster_preflight import check_cluster, cluster_signature, migrate_bindings
from app.execution_isolation import task_audit as audit


class ClusterOperationsTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = SimpleNamespace(
            END_USER_AUTH_SECRET="e"*32, ASKAI_ADMIN_JWT_SECRET="a"*32,
            DSH_MODEL_GATEWAY_SIGNING_SECRET="d"*32, ADMIN_BACKEND_SERVICE_TOKEN="s"*32,
            DOCUMENT_PROCESSING_SERVICE_TOKEN="t"*32, MOVO_DOC_PROCESSING_CALLBACK_TOKEN="c"*32,
            MOVO_ENTERPRISE_IDENTITY_ENABLED=False,
        )

    async def test_legacy_active_turn_prevents_upgrade(self):
        db = AsyncMock()
        db.agent_kernel_bindings.find_one.return_value = {"_id": "legacy"}
        with self.assertRaisesRegex(RuntimeError, "legacy"):
            await check_cluster(db, self.settings, {"A": "http://a"})
        db.movo_cluster_config.update_one.assert_not_awaited()

    async def test_cluster_configuration_pinned_on_first_start(self):
        db = AsyncMock()
        db.agent_kernel_bindings.find_one.return_value = None
        db.system_bootstrap.find_one.return_value = {"main_id": "company"}
        db.movo_cluster_config.find_one.return_value = {"signature": cluster_signature(self.settings, "company")}
        await check_cluster(db, self.settings, {"A": "http://a"})
        self.settings.END_USER_AUTH_SECRET = "x"*32
        with self.assertRaisesRegex(RuntimeError, "differ"):
            await check_cluster(db, self.settings, {"A": "http://a"})
        self.assertNotIn("x"*32, str(db.movo_cluster_config.update_one.await_args))

    async def test_offline_migration_never_overwrites_confirmed_nodes(self):
        collection = AsyncMock()
        collection.find = MagicMock()
        collection.find.return_value.limit.return_value.__aiter__.return_value = []
        collection.count_documents.side_effect = [1, 1, 1, 0, 1, 0]
        collection.update_many.return_value.modified_count = 1
        result = await migrate_bindings(collection, "A", apply=True)
        self.assertEqual(result["updated"], 0)
        collection.update_many.assert_not_called()
        result = await migrate_bindings(collection, "A", apply=True)
        self.assertEqual(result["updated"], 1)
        query, update = collection.update_many.await_args.args
        self.assertEqual(query["home_node"], {"$in": [None, ""]})
        self.assertIn("$or", query)
        self.assertEqual(update["$set"]["home_node"], "A")

    async def test_foreign_sandbox_never_touches_local_manager(self):
        db = AsyncMock()
        db.sandbox_task_resources.find_one.return_value = {"resource_node": "A"}
        db.sandbox_task_audits.update_one.return_value.matched_count = 0
        with patch.multiple(audit.node_identity, MULTI_NODE=True, NODE_ID="B"), \
                patch.object(audit, "get_db", return_value=db), \
                patch.object(audit, "_manager_action") as manager, patch.object(audit, "task_workspace") as disk:
            self.assertFalse(await audit.finalize_task_audit(
                message_id="m", tenant_id="t", user_id="u", conversation_id="c", status="failed",
            ))
            self.assertFalse(await audit.cleanup_task_audit(message_id="m", audit_id="t:m"))
            manager.assert_not_called()
            disk.assert_not_called()
            db.sandbox_task_resources.update_one.assert_awaited_once()
            query = db.sandbox_task_audits.update_one.await_args.args[0]
            self.assertEqual(query["resource_node"], {"$in": ["B"]})
            self.assertEqual(query["resource_id"], audit.task_key("m"))

    async def test_cleanup_requires_confirmed_manager_release(self):
        db = AsyncMock()
        db.sandbox_task_audits.update_one.return_value.matched_count = 1
        with patch.multiple(audit.node_identity, MULTI_NODE=True, NODE_ID="A"), \
                patch.object(audit, "get_db", return_value=db), \
                patch.object(audit, "_manager_action", side_effect=TimeoutError), \
                patch.object(audit, "task_workspace") as disk, self.assertLogs(audit.logger, "ERROR"):
            self.assertFalse(await audit.cleanup_task_audit(message_id="m", audit_id="t:m"))
            disk.assert_not_called()
            db.sandbox_task_audits.update_one.assert_awaited_once()
            self.assertNotIn("cleanup_pending", db.sandbox_task_audits.update_one.await_args.args[1]["$set"])
