"""Owner-only snapshots and read-only transcripts of Desktop turns."""

from datetime import datetime, timezone
import re
from typing import Annotated, Literal
from uuid import UUID

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.api.principal import ApiPrincipal, require_end_user_principal
from app.core.config import get_settings
from app.core.db import get_db

COLLECTION = "desktop_turn_snapshots"
router = APIRouter(prefix="/desktop-turns")
TurnText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=16_000)]
NATIVE_ID_PATTERN = r"(?:session-)?[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
NativeSessionId = Annotated[str, StringConstraints(strict=True, pattern=f"^{NATIVE_ID_PATTERN}$")]
HISTORY_ORDER = [("created_at", -1), ("_id", -1)]
QUESTION_PREVIEW_LENGTH = 160
MAX_TURN_INDEX = 2**53 - 1  # JavaScript's largest safe integer on the wire.
DETAIL_PAGE_SIZE = 30


class DesktopTurnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    submission_id: UUID
    question: TurnText
    answer: TurnText
    desktop_session_id: NativeSessionId | None = None
    turn_index: Annotated[int, Field(strict=True, ge=0, le=MAX_TURN_INDEX)] | None = None

    @model_validator(mode="after")
    def require_session_and_position_together(self):
        if (self.desktop_session_id is None) != (self.turn_index is None):
            raise ValueError("desktop_session_id and turn_index must be provided together")
        return self


class TranscriptEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssistantText(TranscriptEvent):
    kind: Literal["assistant_text"]
    text: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=4000)]


class FinalAnswer(TranscriptEvent):
    kind: Literal["final_answer"]


class ToolEvent(TranscriptEvent):
    tool_id: Annotated[int, Field(strict=True, ge=1, le=64)]


class ToolCall(ToolEvent):
    kind: Literal["tool_call"]
    name: Annotated[str, StringConstraints(strict=True, pattern=r"^[a-zA-Z0-9_.:-]{1,120}$")]
    argument_count: Annotated[int, Field(strict=True, ge=0, le=1000)] | None = None


class ToolResult(ToolEvent):
    kind: Literal["tool_result"]
    status: Literal["completed", "failed"]
    result_block_count: Annotated[int, Field(strict=True, ge=0, le=1000)] | None = None


class ToolApproval(ToolEvent):
    kind: Literal["tool_approval"]
    status: Literal["allowed", "rejected", "cancelled"]


class DesktopTranscript(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1]
    status: Literal["completed", "failed", "cancelled", "interrupted"]
    truncated: bool
    events: Annotated[list[Annotated[AssistantText | FinalAnswer | ToolCall | ToolResult | ToolApproval,
                                    Field(discriminator="kind")]], Field(max_length=64)]

    @model_validator(mode="after")
    def validate_event_order(self):
        calls, results = set(), set()
        final_seen = False
        for event in self.events:
            if isinstance(event, ToolCall):
                if event.tool_id in calls:
                    raise ValueError("duplicate tool call")
                calls.add(event.tool_id)
            elif isinstance(event, ToolEvent):
                if event.tool_id not in calls:
                    raise ValueError("tool event must follow its call")
                if isinstance(event, ToolResult):
                    if event.tool_id in results:
                        raise ValueError("duplicate tool result")
                    results.add(event.tool_id)
            elif isinstance(event, FinalAnswer):
                if final_seen:
                    raise ValueError("duplicate final answer")
                final_seen = True
        return self


class DesktopTranscriptInput(DesktopTurnInput):
    answer: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=16_000)]
    desktop_session_id: NativeSessionId
    turn_index: Annotated[int, Field(strict=True, ge=0, le=MAX_TURN_INDEX)]
    transcript: DesktopTranscript

    @model_validator(mode="after")
    def validate_answer(self):
        if not self.answer and any(isinstance(event, FinalAnswer) for event in self.transcript.events):
            raise ValueError("final answer event requires answer text")
        return self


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
    await db[COLLECTION].create_index(
        [("main_id", 1), ("owner_user_id", 1), ("desktop_session_id", 1), ("turn_index", -1)],
        unique=True, partialFilterExpression={"desktop_session_id": {"$type": "string"}},
        name="desktop_turn_owner_session_position_unique",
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
    return await _save_turn(payload, principal)


@router.post("/transcript", dependencies=[Depends(_pilot_enabled)])
async def save_desktop_transcript(
    payload: DesktopTranscriptInput,
    principal: ApiPrincipal = Depends(require_end_user_principal),
) -> dict:
    return await _save_turn(payload, principal)


async def _save_turn(payload: DesktopTurnInput, principal: ApiPrincipal) -> dict:
    collection = get_db()[COLLECTION]
    key = {**_owner(principal), "submission_id": str(payload.submission_id)}
    content = {"question": payload.question, "answer": payload.answer}
    if isinstance(payload, DesktopTranscriptInput):
        content["transcript"] = payload.transcript.model_dump(exclude_none=True)
    position = None
    if payload.desktop_session_id is not None:
        fields = {"desktop_session_id": payload.desktop_session_id, "turn_index": payload.turn_index}
        content.update(fields)
        position = {**_owner(principal), **fields}
    try:
        row = await collection.find_one_and_update(
            key,
            {"$setOnInsert": {**key, **content, "created_at": datetime.now(timezone.utc)}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        row = await collection.find_one(key)
        if row is None and position is not None:
            row = await collection.find_one(position)
        if row is None:
            raise
    if any(row.get(field) != value for field, value in content.items()):
        raise HTTPException(status_code=409, detail="desktop_turn_submission_conflict")
    return {"code": 0, "data": {"id": str(row["_id"])}}


@router.get("", dependencies=[Depends(_pilot_enabled)])
async def list_desktop_turns(
    principal: ApiPrincipal = Depends(require_end_user_principal),
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
) -> dict:
    # Existing rows without a native session ID remain standalone. Use the native
    # ID for the grouped link, so its identity never depends on arrival order.
    stages = [
        {"$match": _owner(principal)},
        {"$project": {"question": 1, "created_at": 1, "desktop_session_id": 1, "turn_index": 1}},
        {"$sort": {"turn_index": 1, "created_at": 1, "_id": 1}},
        {"$group": {"_id": {"$ifNull": ["$desktop_session_id", "$_id"]},
                    "question": {"$first": "$question"},
                    "latest": {"$max": {"time": "$created_at", "id": "$_id"}}}},
    ]
    if cursor is not None:
        timestamp, turn_id = _history_cursor(cursor)
        stages.append({"$match": {"$or": [
            {"latest.time": {"$lt": timestamp}},
            {"latest.time": timestamp, "latest.id": {"$lt": turn_id}},
        ]}})
    stages.extend([{"$sort": {"latest.time": -1, "latest.id": -1}}, {"$limit": limit + 1}])
    rows = await get_db()[COLLECTION].aggregate(stages).to_list(length=limit + 1)
    items = [
        {"id": str(row["_id"]), "question_preview": _preview(row["question"]),
         "created_at": _utc(row["latest"]["time"]).isoformat()}
        for row in rows[:limit]
    ]
    next_cursor = None
    if len(rows) > limit:
        last = items[-1]
        next_cursor = f'{last["created_at"]}|{rows[limit - 1]["latest"]["id"]}'
    return {"code": 0, "data": {"items": items, "next_cursor": next_cursor}}


@router.get("/{turn_id}", dependencies=[Depends(_pilot_enabled)])
async def read_desktop_turn(
    turn_id: str,
    principal: ApiPrincipal = Depends(require_end_user_principal),
    before_turn: Annotated[int | None, Query(ge=0, le=MAX_TURN_INDEX)] = None,
) -> dict:
    owner = _owner(principal)
    collection = get_db()[COLLECTION]
    if ObjectId.is_valid(turn_id):
        row = await collection.find_one({**owner, "_id": ObjectId(turn_id)})
        if row is None:
            raise HTTPException(status_code=404, detail="desktop_turn_not_found")
        native_id = row.get("desktop_session_id")
        if native_id is None:
            return {"code": 0, "data": {"messages": _messages(row)}}
    else:
        if not re.fullmatch(NATIVE_ID_PATTERN, turn_id):
            raise HTTPException(status_code=404, detail="desktop_turn_not_found")
        native_id = turn_id
    query = {**owner, "desktop_session_id": native_id}
    if before_turn is not None:
        query["turn_index"] = {"$lt": before_turn}
    limit = DETAIL_PAGE_SIZE
    rows = await collection.find(query, {"_id": 1, "question": 1, "answer": 1, "turn_index": 1,
                                         "transcript": 1, "created_at": 1}).sort(
        [("turn_index", -1)]
    ).limit(limit + 1).to_list(length=limit + 1)
    if not rows and (before_turn is None or not await collection.find_one({**owner, "desktop_session_id": native_id}, {"_id": 1})):
        raise HTTPException(status_code=404, detail="desktop_turn_not_found")
    return {"code": 0, "data": {"conversation_id": native_id,
            "before_turn": rows[limit - 1]["turn_index"] if len(rows) > limit else None,
            "messages": [message for row in reversed(rows[:limit]) for message in _messages(row, row["turn_index"])]}}


def _messages(row: dict, turn_index: int | None = None) -> list[dict]:
    position = {"turn_index": turn_index} if turn_index is not None else {}
    assistant = {"role": "assistant", "content": row["answer"], **position}
    if isinstance(row.get("created_at"), datetime):
        assistant["created_at"] = _utc(row["created_at"]).isoformat()
    if row.get("transcript") is not None:
        assistant["transcript"] = row["transcript"]
    return [{"role": "user", "content": row["question"], **position}, assistant]
