"""V06/V07: cancellation is durable, scoped and confirmed independently of request ACK."""

import asyncio
import copy
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from app.dsh_runtime.cancel_intents import CancelTargetChanged, CancellationWorker, record_cancellation
from app.enterprise_capabilities.tools.cancellation import ActiveCapabilityExecutions


class Binding:
    """One-document test double. Mongo time is 10, lease expires at 20."""

    def __init__(self):
        self.data = {
            "tenant_id": "t", "conversation_id": "c", "home_node": "a",
            "binding_id": "b", "kernel_session_id": "kernel", "current": True,
            "active_turn": {
                "status": "running", "claim_state": "running", "epoch": 1,
                "message_id": "m", "owner_instance": "worker", "lease_until": 20,
                "turn_metadata": {"initiator_user_id": "u"},
            },
        }
        self.dates = 0

    async def find_one(self, criteria):
        for key, value in criteria.items():
            if key == "$expr":
                assert value == {"$gt": ["$active_turn.lease_until", "$$NOW"]}
                if self.data["active_turn"]["lease_until"] <= 10:
                    return None
                continue
            actual = self.data
            for k in key.split("."):
                actual = actual.get(k)
            if isinstance(value, dict):
                if value.get("$type") == "date":
                    if not isinstance(actual, int):
                        return None
                    continue
                assert "$exists" in value
                if value["$exists"] != (actual is not None):
                    return None
            elif value != actual:
                return None
        return copy.deepcopy(self.data)

    async def update_one(self, criteria, update):
        if not await self.find_one(criteria):
            return SimpleNamespace(matched_count=0)
        for op, changes in update.items():
            for key, value in changes.items():
                field = key.removeprefix("active_turn.")
                if op == "$currentDate":
                    self.dates += 1
                    self.data["active_turn"][field] = self.dates
                elif op == "$unset":
                    self.data["active_turn"].pop(field, None)
                else:
                    assert op == "$set"
                    self.data["active_turn"][field] = value
        return SimpleNamespace(matched_count=1)


class CancellationTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.bindings = Binding()
        self.active = self.bindings.data["active_turn"]
        self.tools = SimpleNamespace(cancel_conversation=AsyncMock(), has_active_executions=Mock(return_value=False))
        self.stop = AsyncMock(return_value={"turnPending": False, "jobsPending": False})
        self.done = AsyncMock()
        self.worker = CancellationWorker(
            self.bindings, instance_id="worker", node_id="a", tools=self.tools,
            stop_host=self.stop, task_for_message=lambda _: None, finalize=self.done,
        )

    async def request(self, **changes):
        args = dict(tenant_id="t", user_id="u", conversation_id="c", message_id="m", epoch=1)
        return await record_cancellation(self.bindings, **{**args, **changes})

    async def test_target_and_actor_checked_in_the_write(self):
        for invalid in ({"epoch": 2}, {"tenant_id": "other"}, {"message_id": "next"},
                        {"user_id": "other"}, {"conversation_id": "other"}):
            with self.assertRaises(CancelTargetChanged):
                await self.request(**invalid)
        self.assertNotIn("cancel_requested_at", self.active)
        self.assertNotIn("credential_cancelled", self.active)

    async def test_request_is_repeatable_and_does_not_stop_a_local_host(self):
        self.assertEqual(["stopping"] * 5, await asyncio.gather(*(self.request() for _ in range(5))))
        self.assertEqual(self.bindings.dates, 1)
        self.assertTrue(self.active["credential_cancelled"])
        self.tools.cancel_conversation.assert_not_awaited()
        self.stop.assert_not_awaited()

    async def test_expired_or_wrong_owner_or_stale_snapshot_never_stops_host(self):
        await self.request()
        snapshot = copy.deepcopy(self.bindings.data)
        for key, value in (("lease_until", 10), ("owner_instance", "stale"), ("epoch", 2), ("message_id", "next")):
            old = self.active[key]
            self.active[key] = value
            await self.worker.process(snapshot)
            self.active[key] = old
        self.stop.assert_not_awaited()
        self.tools.cancel_conversation.assert_not_awaited()

    async def test_host_and_tool_quiescence_required(self):
        await self.request()
        for reply in ({}, {"turnPending": True, "jobsPending": False},
                      {"turnPending": False, "jobsPending": True}):
            self.stop.return_value = reply
            await self.worker.process(self.bindings.data)
        self.stop.return_value = {"turnPending": False, "jobsPending": False}
        self.tools.has_active_executions.return_value = True
        await self.worker.process(self.bindings.data)
        self.done.assert_not_awaited()
        self.assertNotIn("cancel_confirmed_at", self.active)
        self.tools.has_active_executions.return_value = False
        await self.worker.process(self.bindings.data)
        self.done.assert_awaited_once()
        self.assertEqual(self.done.await_args.kwargs["status"], "cancelled")
        self.assertIn("cancel_confirmed_at", self.active)
        self.assertNotIn("cancel_in_progress", self.active)

    async def test_completion_wins_when_already_committed(self):
        await self.request()

        async def complete(_):
            self.assertTrue(self.active["cancel_in_progress"])
            self.active["terminal_status"] = "completed"
            return {"turnPending": False, "jobsPending": False}

        self.stop.side_effect = complete
        await self.worker.process(self.bindings.data)
        self.assertEqual("completed", await self.request())
        self.assertNotIn("cancel_in_progress", self.active)
        self.assertNotIn("cancel_confirmed_at", self.active)
        self.done.assert_not_awaited()

    async def test_confirmed_retry_does_not_relock_or_repeat_stop(self):
        await self.request()
        snapshot = copy.deepcopy(self.bindings.data)
        updates = []
        update = self.bindings.update_one

        async def capture(criteria, write):
            result = await update(criteria, write)
            if result.matched_count:
                updates.append(write)
            return result

        self.bindings.update_one = capture
        self.done.side_effect = RuntimeError("crash before projection")
        with self.assertRaises(RuntimeError):
            await self.worker.process(snapshot)
        self.assertIn("cancel_confirmed_at", self.active)
        self.assertNotIn("cancel_in_progress", self.active)
        confirmation = next(w for w in updates if "$currentDate" in w)
        self.assertIn("active_turn.cancel_in_progress", confirmation["$unset"])
        updates.clear()
        self.done.side_effect = None
        await self.worker.process(snapshot)
        self.assertEqual(updates, [])
        self.stop.assert_awaited_once()
        self.tools.cancel_conversation.assert_awaited_once()
        self.assertEqual(self.done.await_count, 2)

    async def test_idle_reply_during_inflight_send_is_rechecked_after_runner_settles(self):
        await self.request()
        runner = asyncio.create_task(asyncio.sleep(0))
        self.worker._task_for_message = lambda _: runner
        replies = [
            {"turnPending": False, "jobsPending": False},
            {"turnPending": True, "jobsPending": False},
        ]

        async def stop(_):
            # The send completes while cancellation is in flight.
            await runner
            return replies.pop(0)

        self.stop.side_effect = stop
        await self.worker.process(self.bindings.data)
        self.assertEqual(self.stop.await_count, 2)
        self.done.assert_not_awaited()
        self.assertNotIn("cancel_confirmed_at", self.active)
        self.assertNotIn("cancel_in_progress", self.active)

    async def test_dispatch_denied_after_credential_refresh(self):
        from app.dsh_runtime.gateway import DshAgentKernelGateway

        transport = SimpleNamespace(request=AsyncMock())
        gateway = DshAgentKernelGateway(transport)
        gateway._sessions["kernel"] = SimpleNamespace(runtime_id="runtime")
        request = SimpleNamespace(
            session_id="kernel", content=[], temporal_context=object(),
        )
        events = []

        async def refresh(_):
            events.append("refresh")

        async def check():
            events.append("check")
            return False

        gateway._refresh_model_credential = refresh
        with self.assertRaises(asyncio.CancelledError):
            await gateway.send(request, before_dispatch=check)
        with self.assertRaises(asyncio.CancelledError):
            await gateway.execute_plugin_command("kernel", "command", "/run", before_dispatch=check)
        self.assertEqual(events, ["refresh", "check"] * 2)
        transport.request.assert_not_awaited()

    async def test_task_cancellation_signal_is_not_a_stop_confirmation(self):
        active = ActiveCapabilityExecutions()
        registered = asyncio.Event()

        async def tool():
            active.register("action", "c")
            registered.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(tool())
        await registered.wait()
        active.cancel_conversation("c")
        self.assertTrue(active.has_active("c"))
        self.assertFalse(active.has_active("other"))
        await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(active.has_active("c"))
