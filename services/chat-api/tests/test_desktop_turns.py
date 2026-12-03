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
            {key: row[key] for key in projection}
            for row in self.rows if _matches(row, query)
        ])

    async def update_one(self, query, update):
        row = await self.find_one(query)
        if row is not None:
            row.update(update["$set"])

    async def find_one_and_update(self, query, update, *, upsert, return_document):
        row = await self.find_one(query)
        if row is None:
            row = {"_id": ObjectId(), **update["$setOnInsert"]}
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
        {"role": "user", "content": "test question"}, {"role": "assistant", "content": "test answer"},
    ]
    assert browser.get(url, headers=tokens["colleague"]).status_code == 404
    assert browser.get(url).status_code == 401
    db["end_user_sessions"].rows[0]["status"] = "revoked"
    assert browser.get(url, headers=tokens["owner"]).status_code == 401
    assert browser.get(route, headers=tokens["owner"]).status_code == 401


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
