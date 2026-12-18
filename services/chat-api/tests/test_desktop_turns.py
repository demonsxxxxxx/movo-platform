from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

from app.api.endpoints import desktop_turns
from app.core.end_user_auth import build_session_token
from app.services import end_user_session


def test_native_session_groups_out_of_order_turns_and_preserves_old_links(client):
    browser, tokens, db, _ = client
    route = '/api/desktop-turns'
    owner, colleague = tokens['owner'], tokens['colleague']
    session = f'session-{uuid4()}'
    def send(question, turn, session_id=session, headers=owner):
        return browser.post(route, headers=headers, json={
            'submission_id': str(uuid4()), 'question': question, 'answer': 'A ' + question,
            'desktop_session_id': session_id, 'turn_index': turn,
        })
    later = send('second', 8)
    assert later.status_code == 200
    later_id = later.json()['data']['id']
    older = send('first', 7)
    older_id = older.json()['data']['id']
    assert older_id != later_id
    assert send('first', 7).json()['data']['id'] == older_id
    assert send('conflicting content', 7).status_code == 409
    other_session = str(uuid4())
    assert send('unrelated', 7, other_session).status_code == 200
    colleague_id = send('private to colleague', 7, headers=colleague).json()['data']['id']
    assert send('partial metadata', None).status_code == 422
    item_ids = [item['id'] for item in browser.get(route, headers=owner).json()['data']['items']]
    assert item_ids == [other_session, session]
    for link_id in (session, later_id, older_id):
        read = browser.get(f'{route}/{link_id}', headers=owner).json()['data']
        assert read['conversation_id'] == session
        assert [m['content'] for m in read['messages']] == ['first', 'A first', 'second', 'A second']
    assert browser.get(f'{route}/{older_id}', headers=colleague).status_code == 404
    assert browser.get(f'{route}/{colleague_id}', headers=owner).status_code == 404
    assert len(db[desktop_turns.COLLECTION].rows) == 4


def test_grouped_history_pages_only_the_owners_turns(client, monkeypatch):
    browser, tokens, _, _ = client
    route = '/api/desktop-turns'
    session = str(uuid4())
    monkeypatch.setattr(desktop_turns, 'DETAIL_PAGE_SIZE', 2)
    def send(index, account='owner'):
        assert browser.post(route, headers=tokens[account], json={
            'submission_id': str(uuid4()), 'desktop_session_id': session, 'turn_index': index,
            'question': str(index), 'answer': 'A ' + str(index),
        }).status_code == 200
    for index in (0, 1, 2, 3):
        send(index)
    send(9, 'colleague')
    url = f'{route}/{session}'
    latest = browser.get(url, headers=tokens['owner']).json()['data']
    assert [m['turn_index'] for m in latest['messages']] == [2, 2, 3, 3]
    older = browser.get(url, headers=tokens['owner'], params={'before_turn': latest['before_turn']}).json()['data']
    assert [m['turn_index'] for m in older['messages']] == [0, 0, 1, 1]
    assert older['before_turn'] is None
    assert browser.get(url, headers=tokens['colleague'], params={'before_turn': 2}).json()['data']['messages'] == []


def _matches(row, query):
    def _mongo_utc(value):
        # Motor returns naive UTC values with the application's current DB options.
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    for key, value in query.items():
        if key == "$or":
            if not any(_matches(row, branch) for branch in value):
                return False
        elif isinstance(value, dict) and "$lt" in value:
            if not _mongo_utc(row[key]) < value["$lt"]:
                return False
        elif _mongo_utc(row.get(key)) != value:
            return False
    return True


class MemoryCursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, keys):
        for field, direction in reversed(keys):
            self.rows.sort(key=lambda row: row[field], reverse=direction == -1)
        return self

    def limit(self, size):
        self.rows = self.rows[:size]
        return self

    async def to_list(self, length):
        return self.rows[:length]


class MemoryCollection:
    def __init__(self, *rows):
        self.rows = list(rows)

    async def find_one(self, query, projection=None):
        return next((row for row in self.rows if all(row.get(k) == v for k, v in query.items())), None)

    def find(self, query, projection):
        return MemoryCursor([
            {key: row[key] for key in projection if key in row}
            for row in self.rows if _matches(row, query)
        ])

    def aggregate(self, stages):
        # Model Mongo's grouping and cursor semantics; the release smoke also
        # exercises the actual pipeline against MongoDB.
        grouped = {}
        source = [row for row in self.rows if _matches(row, stages[0]["$match"])]
        source.sort(key=lambda row: (row.get("turn_index", -1), desktop_turns._utc(row["created_at"]), row["_id"]))
        for row in source:
            identity = row.get("desktop_session_id") or row["_id"]
            latest = (desktop_turns._utc(row["created_at"]), row["_id"])
            group = grouped.setdefault(identity, {"_id": identity, "question": row["question"], "latest": latest})
            group["latest"] = max(group["latest"], latest)
        rows = list(grouped.values())
        if "$match" in stages[-3]:
            branches = stages[-3]["$match"]["$or"]
            rows = [row for row in rows if row["latest"] < (branches[1]["latest.time"], branches[1]["latest.id"]["$lt"])]
        rows.sort(key=lambda row: row["latest"], reverse=True)
        return MemoryCursor([{**row, "latest": dict(zip(("time", "id"), row["latest"]))}
                             for row in rows[:stages[-1]["$limit"]]])

    async def update_one(self, query, update):
        row = await self.find_one(query)
        if row is not None:
            if "$max" in update:
                for field, value in update["$max"].items():
                    row[field] = max(row.get(field, value), value)
            else:
                row.update(update["$set"])

    async def find_one_and_update(self, query, update, *, upsert, return_document):
        row = await self.find_one(query)
        if row is None:
            row = {"_id": ObjectId(), **update["$setOnInsert"]}
            if "desktop_session_id" in row and await self.find_one({k: row[k] for k in (
                "main_id", "owner_user_id", "desktop_session_id", "turn_index",
            )}):
                raise DuplicateKeyError("duplicate position")
            self.rows.append(row)
        return row


class MemoryDatabase(dict):
    def __getattr__(self, name):
        return self[name]


@pytest.fixture
def client(monkeypatch):
    settings = SimpleNamespace(
        MOVO_ENTERPRISE_IDENTITY_ENABLED=True,
        MOVO_DESKTOP_TURN_PILOT_ENABLED=True,
        MOVO_ENTERPRISE_MAIN_ID="test-org",
        END_USER_AUTH_SECRET="synthetic-secret-for-desktop-turn-tests",
    )
    db = MemoryDatabase({name: MemoryCollection() for name in (
        desktop_turns.COLLECTION, "end_users", "end_user_sessions", "user_identities",
    )})
    tokens = {}
    for name in ("owner", "colleague"):
        user, binding = ObjectId(), ObjectId()
        db["end_users"].rows.append({"_id": user, "main_id": "test-org", "status": "active"})
        db["user_identities"].rows.append({"_id": binding, "main_id": "test-org", "user_id": str(user),
            "provider": "ad", "provider_user_id": name, "bind_status": "bound"})
        db["end_user_sessions"].rows.append({"_id": ObjectId(), "token_id": name, "status": "active", "main_id": "test-org",
            "user_id": str(user), "auth_source": "enterprise-ad", "enterprise_work_id": name,
            "enterprise_binding_id": str(binding)})
        tokens[name] = {"Authorization": f"Bearer {build_session_token(settings.END_USER_AUTH_SECRET, name)}"}
    for module in (desktop_turns, end_user_session):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
        monkeypatch.setattr(module, "get_db", lambda: db)
    app = FastAPI()
    app.include_router(desktop_turns.router, prefix="/api")
    with TestClient(app) as browser:
        yield browser, tokens, db, settings


def test_owner_read_retry_and_private_scope(client):
    browser, tokens, db, _ = client
    payload = {"submission_id": str(uuid4()), "question": "test question", "answer": "test answer"}
    route = "/api/desktop-turns"
    assert browser.post(route, json=payload).status_code == 401
    first = browser.post(route, headers=tokens["owner"], json=payload)
    assert first.status_code == 200
    assert browser.post(route, headers=tokens["owner"], json=payload).json() == first.json()
    assert len(db[desktop_turns.COLLECTION].rows) == 1
    assert browser.post(route, headers=tokens["owner"], json={**payload, "answer": "different"}).status_code == 409
    url = f'{route}/{first.json()["data"]["id"]}'
    listing = browser.get(route, headers=tokens["owner"]).json()["data"]
    assert listing["next_cursor"] is None
    assert len(listing["items"]) == 1
    assert listing["items"][0]["id"] == first.json()["data"]["id"]
    read = browser.get(url, headers=tokens["owner"])
    assert read.headers["cache-control"] == "no-store"
    assert read.json()["data"]["messages"] == [
        {"role": "user", "content": "test question"},
        {"role": "assistant", "content": "test answer", "created_at": listing["items"][0]["created_at"]},
    ]
    assert browser.get(url, headers=tokens["colleague"]).status_code == 404
    assert browser.get(url).status_code == 401
    db["end_user_sessions"].rows[0]["status"] = "revoked"
    assert browser.get(url, headers=tokens["owner"]).status_code == 401
    assert browser.get(route, headers=tokens["owner"]).status_code == 401


def test_first_turn_transcript_round_trip_is_ordered_private_and_idempotent(client):
    browser, tokens, db, _ = client
    route = "/api/desktop-turns"
    owner = tokens["owner"]
    session = str(uuid4())
    events = [
        {"kind": "assistant_text", "text": "Preparing"},
        {"kind": "tool_call", "tool_id": 1, "name": "lookup", "argument_count": 2},
        {"kind": "tool_call", "tool_id": 2, "name": "read"},
        {"kind": "tool_result", "tool_id": 2, "status": "completed", "result_block_count": 1},
        {"kind": "tool_approval", "tool_id": 1, "status": "rejected"},
        {"kind": "tool_result", "tool_id": 1, "status": "failed"},
        {"kind": "final_answer"},
    ]
    transcript = {"version": 1, "status": "completed", "truncated": False, "events": events}
    payload = {"submission_id": str(uuid4()), "desktop_session_id": session, "turn_index": 1,
               "question": "First question", "answer": "Final answer", "transcript": transcript}
    assert browser.post(f"{route}/transcript", json=payload).status_code == 401
    saved = browser.post(f"{route}/transcript", headers=owner, json=payload)
    assert saved.status_code == 200
    assert browser.post(f"{route}/transcript", headers=owner, json=payload).json() == saved.json()
    assert browser.post(f"{route}/transcript", headers=owner,
                        json={**payload, "submission_id": str(uuid4())}).json() == saved.json()
    assert browser.post(f"{route}/transcript", headers=owner, json={**payload, "transcript": {
        **transcript, "events": events[:-1],
    }}).status_code == 409
    assert len(db[desktop_turns.COLLECTION].rows) == 1
    summary = browser.get(route, headers=owner).json()["data"]["items"][0]
    assert summary["id"] == session
    detail = browser.get(f"{route}/{session}", headers=owner).json()["data"]
    assert detail["messages"] == [
        {"role": "user", "content": "First question", "turn_index": 1},
        {"role": "assistant", "content": "Final answer", "turn_index": 1, "transcript": transcript,
         "created_at": summary["created_at"]},
    ]
    assert browser.get(f"{route}/{session}", headers=tokens["colleague"]).status_code == 404


def test_transcript_accepts_failed_turn_without_an_answer_and_rejects_unapproved_events(client):
    browser, tokens, _, _ = client
    transcript = {"version": 1, "status": "failed", "truncated": False, "events": []}
    payload = {"submission_id": str(uuid4()), "desktop_session_id": str(uuid4()), "turn_index": 1,
               "question": "First question", "answer": "", "transcript": transcript}
    route = "/api/desktop-turns/transcript"
    for events in (
        [{"kind": "tool_call", "tool_id": 1, "name": "read", "arguments": {"token": "do not store"}}],
        [{"kind": "tool_result", "tool_id": 1, "status": "failed"}],
        [{"kind": "system", "text": "do not store"}],
        [{"kind": "final_answer"}],
        [{"kind": "assistant_text", "text": "step"}] * 65,
    ):
        response = browser.post(route, headers=tokens["owner"],
                                json={**payload, "transcript": {**transcript, "events": events}})
        assert response.status_code == 422
    assert browser.post(route, headers=tokens["owner"], json=payload).status_code == 200


def test_pilot_disabled_and_rejects_unapproved_fields(client):
    browser, tokens, _, settings = client
    route = "/api/desktop-turns"
    payload = {"submission_id": str(uuid4()), "question": "probe", "answer": "ok"}
    assert browser.post(route, headers=tokens["owner"], json={**payload, "owner_user_id": "other"}).status_code == 422
    assert browser.post(route, headers=tokens["owner"], json={**payload, "question": " "}).status_code == 422
    settings.MOVO_DESKTOP_TURN_PILOT_ENABLED = False
    assert browser.post(route, headers=tokens["owner"], json=payload).status_code == 404


def test_duplicate_key_recovers_existing_record(client, monkeypatch):
    browser, tokens, db, _ = client
    route = "/api/desktop-turns"
    payload = {"submission_id": str(uuid4()), "question": "Q", "answer": "A"}
    first = browser.post(route, headers=tokens["owner"], json=payload)

    async def duplicate(*args, **kwargs):
        raise DuplicateKeyError("simulated concurrent upsert")

    monkeypatch.setattr(db[desktop_turns.COLLECTION], "find_one_and_update", duplicate)
    assert browser.post(route, headers=tokens["owner"], json=payload).json() == first.json()


def test_list_owner_records_in_time_order_with_stable_pagination(client):
    browser, tokens, db, _ = client
    route = "/api/desktop-turns"
    owner, colleague = (str(user["_id"]) for user in db["end_users"].rows)
    rows = db[desktop_turns.COLLECTION].rows

    def add(object_id, owner_id, tenant, hour, question):
        rows.append({
            "_id": ObjectId(f"{object_id:024x}"),
            "main_id": tenant,
            "owner_user_id": owner_id,
            "created_at": datetime(2026, 12, 3, hour),
            "question": question,
            "answer": "private answer not included in the list",
        })

    add(4, owner, "test-org", 10, "older")
    add(1, owner, "test-org", 11, "first at the same time")
    add(2, owner, "test-org", 11, "line\n\t" + "长" * 250)
    add(3, owner, "different-org", 12, "same owner in a different tenant")
    add(5, colleague, "test-org", 12, "someone else's question")

    assert browser.get(route).status_code == 401
    assert browser.get(route, headers=tokens["colleague"]).json()["data"] == {
        "items": [{"id": f"{5:024x}", "question_preview": "someone else's question", "created_at": "2026-12-03T12:00:00+00:00"}],
        "next_cursor": None,
    }
    assert browser.get(route, headers=tokens["colleague"], params={"userId": owner}).status_code == 403
    first = browser.get(route, headers=tokens["owner"], params={"limit": 1})
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    first_data = first.json()["data"]
    first_item, = first_data["items"]
    assert set(first_item) == {"id", "question_preview", "created_at"}
    assert first_item["id"] == f"{2:024x}"
    assert first_item["question_preview"].startswith("line 长") and first_item["question_preview"].endswith("…")
    assert len(first_item["question_preview"]) == 160
    assert first_item["created_at"] == "2026-12-03T11:00:00+00:00"
    assert first_data["next_cursor"]

    second = browser.get(route, headers=tokens["owner"], params={"limit": 2, "cursor": first_data["next_cursor"]})
    assert second.status_code == 200
    assert second.json()["data"] == {
        "items": [
            {"id": f"{1:024x}", "question_preview": "first at the same time", "created_at": "2026-12-03T11:00:00+00:00"},
            {"id": f"{4:024x}", "question_preview": "older", "created_at": "2026-12-03T10:00:00+00:00"},
        ],
        "next_cursor": None,
    }
    # A cursor is only a sort position; replaying it under another account never exposes owner data.
    assert browser.get(route, headers=tokens["colleague"], params={"cursor": first_data["next_cursor"]}).json()["data"] == {
        "items": [], "next_cursor": None,
    }


def test_list_bounds_and_disabled_pilot(client):
    browser, tokens, _, settings = client
    route = "/api/desktop-turns"
    assert browser.get(route, headers=tokens["owner"]).json()["data"] == {"items": [], "next_cursor": None}
    assert browser.get(route, headers=tokens["owner"], params={"limit": 0}).status_code == 422
    assert browser.get(route, headers=tokens["owner"], params={"limit": 51}).status_code == 422
    assert browser.get(route, headers=tokens["owner"], params={"cursor": "bad cursor"}).status_code == 400
    settings.MOVO_DESKTOP_TURN_PILOT_ENABLED = False
    assert browser.get(route, headers=tokens["owner"]).status_code == 404
