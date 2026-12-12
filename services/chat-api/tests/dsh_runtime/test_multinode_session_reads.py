"""V01, V08, V09, V10 regression tests with bounded Mongo cursor doubles."""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from app.dsh_runtime.conversation.repository import ConversationRepository
from app.dsh_runtime.events.repository import KernelEventRepository
from app.dsh_runtime.session_access import SessionReadDeniedError
from app.dsh_runtime.session_live import (
    SessionLiveService, build_live_cursor, parse_live_cursor,
)


class _Cursor:
    def __init__(self, count):
        self.count = count
        self.cap = None

    def sort(self, *args):
        return self

    def limit(self, cap):
        self.cap = cap
        return self

    async def __aiter__(self):
        assert self.cap is not None
        for i in range(min(self.count, self.cap)):
            yield {"event_id": str(i + 1), "stream_seq": i + 1}


class LiveReadTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.sid = str(ObjectId())
        self.session = {"next_message_seq": 1000}
        self.sessions = SimpleNamespace(find_one=AsyncMock(return_value=self.session))
        self.latest = AsyncMock(return_value={"seq": 1000, "content": "last", "message_id": "m"})
        self.repo = ConversationRepository(SimpleNamespace(
            chat_sessions=self.sessions,
            chat_messages=SimpleNamespace(find_one=self.latest),
        ))
        self.cursor = _Cursor(0)
        self.find = Mock(return_value=self.cursor)
        events = KernelEventRepository({
            "kernel_event_projections": SimpleNamespace(find=self.find),
            "kernel_event_inbox": None, "chat_messages": None,
        })
        self.authorize = AsyncMock(return_value=SimpleNamespace(user_id="u"))
        self.service = SessionLiveService(
            conversations=self.repo,
            participants=SimpleNamespace(list=AsyncMock(return_value=[])),
            events=events,
            bindings=SimpleNamespace(by_message=AsyncMock(return_value=None)),
            authorizer=SimpleNamespace(authorize_read=self.authorize),
        )

    async def poll(self, **kwargs):
        return await self.service.poll(self.sid, tenant_id="tenant", user_id="u", **kwargs)

    async def test_cancelled_retry_after_next_turn_uses_saved_terminal(self):
        from app.dsh_runtime.chat_service import DshChatService

        reader = SimpleNamespace(
            _conversations=SimpleNamespace(message=AsyncMock(return_value={
                "session_id": self.sid, "execution_events": [{"type": "run.cancelled"}],
            })),
            _bindings=SimpleNamespace(by_message=AsyncMock(return_value=None)),
            _events=SimpleNamespace(
                latest_for_message=AsyncMock(side_effect=[None, {"stream_seq": 8, "stream_seq_end": 12}]),
                list_for_message=AsyncMock(return_value=[]),
            ),
        )
        page = await DshChatService.snapshot(reader, "old", tenant_id="tenant", user_id="u", after_cursor=12)
        self.assertFalse(page["live"])
        self.assertEqual(page["status"], "cancelled")
        self.assertEqual(page["next_cursor"], 13)
        self.assertEqual([row["type"] for row in page["events"]], ["run.cancelled"])

    async def test_idle_poll_reads_two_projections_not_history(self):
        self.assertEqual((await self.poll()).frames, ())
        self.assertEqual(self.latest.await_count, 2)
        query, projection = self.latest.await_args.args
        self.assertEqual(query, {"main_id": "tenant", "session_id": ObjectId(self.sid)})
        self.assertEqual(self.latest.await_args.kwargs["sort"], [("seq", -1)])
        self.assertEqual(set(projection), {"_id", "content", "seq", "message_id"})
        self.find.assert_not_called()

    async def test_large_replay_is_limited_at_database(self):
        self.session["active_run"] = {"message_id": "m", "status": "running"}
        self.cursor.count = 10_000
        result = await self.poll()
        self.assertEqual(self.cursor.cap, 201)
        self.assertEqual(result.kind, "control")
        self.assertIn("replay_overflow", result.frames[0].data_json)
        self.assertEqual(self.find.call_args.args[0]["message_id"], "m")

    async def test_cross_thread_and_stale_resume_rejected_before_event_read(self):
        self.session["active_run"] = {"message_id": "m", "status": "running"}
        fields = parse_live_cursor((await self.poll()).cursor, session_id=self.sid)
        self.find.reset_mock()
        for invalid in ({"active_message_id": "other"}, {"revision": "a" * 64}):
            result = await self.poll(after=build_live_cursor({**fields, **invalid}))
            self.assertEqual(result.kind, "control")
            self.assertIn("cursor_invalid", result.frames[0].data_json)
        self.find.assert_not_called()

    async def test_above_high_water_probe_reads_one_row(self):
        self.session["active_run"] = {"message_id": "m", "status": "running"}
        fields = parse_live_cursor((await self.poll()).cursor, session_id=self.sid)
        result = await self.poll(after=build_live_cursor({**fields, "active_stream_seq": 99}))
        self.assertEqual(self.cursor.cap, 1)
        self.assertEqual(self.find.call_args.args[0]["stream_seq"], {"$gt": 98})
        self.assertIn("cursor_invalid", result.frames[0].data_json)

    async def test_revoked_resume_never_reads_projections(self):
        previous = await self.poll()
        self.authorize.side_effect = SessionReadDeniedError()
        with self.assertRaises(SessionReadDeniedError):
            await self.poll(after=previous.cursor)
        self.find.assert_not_called()

    async def test_reserved_conversation_id_is_reused_only_by_owner(self):
        self.sessions.insert_one = AsyncMock(side_effect=DuplicateKeyError("already admitted"))
        self.sessions.find_one.return_value = {"_id": ObjectId(self.sid)}
        kwargs = dict(tenant_id="tenant", user_id="u", title="test", conversation_id=self.sid)
        row = await self.repo.create(**kwargs)
        self.assertEqual(self.sessions.insert_one.await_args.args[0]["_id"], row["_id"])
        self.sessions.find_one.assert_awaited_once_with({
            "_id": ObjectId(self.sid), "main_id": "tenant", "user_id": "u",
        })
        self.sessions.find_one.return_value = None
        with self.assertRaises(LookupError):
            await self.repo.create(**kwargs)
