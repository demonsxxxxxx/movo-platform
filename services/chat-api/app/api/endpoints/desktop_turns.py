"""Owner-only text snapshots imported from one completed Desktop turn."""

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, StringConstraints
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.api.principal import ApiPrincipal, require_end_user_principal
from app.core.config import get_settings
from app.core.db import get_db

COLLECTION = "desktop_turn_snapshots"
router = APIRouter(prefix="/desktop-turns")
TurnText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=16_000)]
HISTORY_ORDER = [("created_at", -1), ("_id", -1)]
QUESTION_PREVIEW_LENGTH = 160


class DesktopTurnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    submission_id: UUID
    question: TurnText
    answer: TurnText


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index(
        [("main_id", 1), ("owner_user_id", 1), ("submission_id", 1)],
        unique=True,
        name="desktop_turn_owner_submission_unique",
    )
    await db[COLLECTION].create_index(
        [("main_id", 1), ("owner_user_id", 1), *HISTORY_ORDER],
        name="desktop_turn_owner_created_desc",
    )


def _pilot_enabled(response: Response) -> None:
    settings = get_settings()
    if not (settings.MOVO_ENTERPRISE_IDENTITY_ENABLED and settings.MOVO_DESKTOP_TURN_PILOT_ENABLED):
        raise HTTPException(status_code=404, detail="desktop_turn_not_found")
    response.headers["Cache-Control"] = "no-store"


def _owner(principal: ApiPrincipal) -> dict:
    return {"main_id": principal.main_id, "owner_user_id": principal.user_id}


def _utc(value: datetime) -> datetime:
    # MongoDB stores UTC; the current Motor client reads it as a naive datetime.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _history_cursor(cursor: str) -> tuple[datetime, ObjectId]:
    timestamp, separator, turn_id = cursor.partition("|")
    if separator and ObjectId.is_valid(turn_id):
        try:
            date = datetime.fromisoformat(timestamp)
            if date.tzinfo is not None and _utc(date).isoformat() == timestamp:
                return date, ObjectId(turn_id)
        except (ValueError, OverflowError):
            pass
    raise HTTPException(status_code=400, detail="desktop_turn_invalid_cursor")


def _preview(question: str) -> str:
    text = " ".join(question.split())
    if len(text) > QUESTION_PREVIEW_LENGTH:
        return text[:QUESTION_PREVIEW_LENGTH - 1].rstrip() + "…"
    return text


@router.post("", dependencies=[Depends(_pilot_enabled)])
async def save_desktop_turn(
    payload: DesktopTurnInput,
    principal: ApiPrincipal = Depends(require_end_user_principal),
) -> dict:
    collection = get_db()[COLLECTION]
    key = {**_owner(principal), "submission_id": str(payload.submission_id)}
    content = {"question": payload.question, "answer": payload.answer}
    try:
        row = await collection.find_one_and_update(
            key,
            {"$setOnInsert": {**key, **content, "created_at": datetime.now(timezone.utc)}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        row = await collection.find_one(key)
        if row is None:
            raise
    if any(row[field] != value for field, value in content.items()):
        raise HTTPException(status_code=409, detail="desktop_turn_submission_conflict")
    return {"code": 0, "data": {"id": str(row["_id"])}}


@router.get("", dependencies=[Depends(_pilot_enabled)])
async def list_desktop_turns(
    principal: ApiPrincipal = Depends(require_end_user_principal),
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
) -> dict:
    query = _owner(principal)
    if cursor is not None:
        timestamp, turn_id = _history_cursor(cursor)
        query["$or"] = [
            {"created_at": {"$lt": timestamp}},
            {"created_at": timestamp, "_id": {"$lt": turn_id}},
        ]

    rows = await (
        get_db()[COLLECTION].find(query, {"_id": 1, "question": 1, "created_at": 1})
        .sort(HISTORY_ORDER).limit(limit + 1).to_list(length=limit + 1)
    )
    items = [
        {"id": str(row["_id"]), "question_preview": _preview(row["question"]), "created_at": _utc(row["created_at"]).isoformat()}
        for row in rows[:limit]
    ]
    next_cursor = None
    if len(rows) > limit:
        last = items[-1]
        next_cursor = f'{last["created_at"]}|{last["id"]}'
    return {"code": 0, "data": {"items": items, "next_cursor": next_cursor}}


@router.get("/{turn_id}", dependencies=[Depends(_pilot_enabled)])
async def read_desktop_turn(
    turn_id: str,
    principal: ApiPrincipal = Depends(require_end_user_principal),
) -> dict:
    if not ObjectId.is_valid(turn_id):
        raise HTTPException(status_code=404, detail="desktop_turn_not_found")
    row = await get_db()[COLLECTION].find_one({**_owner(principal), "_id": ObjectId(turn_id)})
    if row is None:
        raise HTTPException(status_code=404, detail="desktop_turn_not_found")
    return {"code": 0, "data": {"messages": [
        {"role": "user", "content": row["question"]},
        {"role": "assistant", "content": row["answer"]},
    ]}}
