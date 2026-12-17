"""T01/T04/T06. One execution process per configured DSH Host."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from .errors import DshRuntimeError

logger = logging.getLogger(__name__)
_flag = os.getenv("MOVO_MULTI_NODE", "").strip().lower()
if _flag not in {"", "0", "false", "off", "1", "true", "on"}:
    raise ValueError("Invalid MOVO_MULTI_NODE")
MULTI_NODE = _flag in {"1", "true", "on"}
NODE_ID = os.getenv("MOVO_NODE_ID", "").strip()
INSTANCE_ID = uuid4().hex
CAPACITY = int(os.getenv("MOVO_NODE_CAPACITY") or "4") if MULTI_NODE else 0
LEASE_SECONDS = int(os.getenv("MOVO_LEASE_SECONDS") or "20") if MULTI_NODE else 20
RENEW_SECONDS = int(os.getenv("MOVO_RENEW_SECONDS") or "5") if MULTI_NODE else 5
RECOVERY_SECONDS = int(os.getenv("MOVO_RECOVERY_SECONDS") or "2") if MULTI_NODE else 2
DRAIN_FILE = Path(os.getenv("MOVO_DRAIN_FILE") or "/tmp/movo-drain")
_reserved: set[str] = set()
_online = False


def configured_peers(raw: str, node_id: str) -> dict[str, str]:
    peers = json.loads(raw or "{}")
    if not isinstance(peers, dict) or not node_id or node_id not in peers:
        raise ValueError("MOVO_NODE_ID must be in MOVO_NODE_URLS")
    result = {}
    for name, url in peers.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) or not isinstance(url, str):
            raise ValueError("Invalid node ID or address")
        u = urlsplit(url)
        if (u.scheme not in {"http", "https"} or not u.hostname or u.username is not None
                or u.query or u.fragment or u.path not in ("", "/") or "\\" in url):
            raise ValueError("Expected an internal origin without credentials, path or query")
        result[name] = url.rstrip("/")
    if len(set(result.values())) != len(result):
        raise ValueError("Node origins must be distinct")
    return result


PEERS = configured_peers(os.getenv("MOVO_NODE_URLS", ""), NODE_ID) if MULTI_NODE else {}
if MULTI_NODE and (CAPACITY < 1 or RECOVERY_SECONDS < 1 or RENEW_SECONDS < 1
                   or 3 * RENEW_SECONDS > LEASE_SECONDS):
    raise ValueError("Invalid capacity or heartbeat configuration")


def is_draining() -> bool:
    return MULTI_NODE and DRAIN_FILE.exists()


def available_slots() -> int:
    return 0 if is_draining() or not _online else max(0, CAPACITY - len(_reserved))


def reserve_slot() -> str:
    if not available_slots():
        raise DshRuntimeError("execution_node_busy_or_draining")
    token = uuid4().hex
    _reserved.add(token)
    return token


def release_slot(token: str) -> None:
    _reserved.discard(token)


async def heartbeat(db, healthy: bool) -> None:
    """Use database time. A second live process with the same node ID cannot register."""
    global _online
    query = {"_id": NODE_ID, "$or": [
        {"instance": INSTANCE_ID}, {"$expr": {"$lte": ["$until", "$$NOW"]}},
    ]}
    slots = max(0, CAPACITY - len(_reserved)) if healthy and not is_draining() else 0
    # MongoDB disallows $expr on an upsert. Race first registration on the _id index.
    fields = [{"$set": {"instance": INSTANCE_ID, "slots": slots,
                        "until": {"$add": ["$$NOW", LEASE_SECONDS * 1000]}}}]
    try:
        if not (await db.movo_nodes.update_one(query, fields)).matched_count:
            await db.movo_nodes.update_one(
                {"_id": NODE_ID, "instance": INSTANCE_ID}, fields, upsert=True
            )
    except DuplicateKeyError as exc:
        _online = False
        raise DshRuntimeError("duplicate_live_node_id") from exc
    except Exception:
        _online = False
        raise
    _online = healthy


async def unregister(db) -> None:
    global _online
    _online = False
    await db.movo_nodes.delete_one({"_id": NODE_ID, "instance": INSTANCE_ID})


async def renew_while_running(bindings, claimed, runner: asyncio.Task) -> None:
    while not runner.done():
        await asyncio.sleep(RENEW_SECONDS)
        if runner.done():
            return
        try:
            if await asyncio.wait_for(bindings.renew_lease(claimed), timeout=RENEW_SECONDS):
                continue
        except Exception:
            logger.exception("Turn heartbeat failed")
        if not runner.done():
            runner.cancel()
        return


async def periodic(callback, period: int) -> None:
    while True:
        await asyncio.sleep(period)
        try:
            await callback()
        except Exception:
            logger.exception("Cluster background check failed")
