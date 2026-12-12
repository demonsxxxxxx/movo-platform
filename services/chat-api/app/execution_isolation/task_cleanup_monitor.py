"""Retry durable sandbox cleanup independently of chat turn completion."""

from __future__ import annotations

import asyncio
import logging

from app.core.db import get_db
from app.dsh_runtime import node_identity
from .task_audit import cleanup_task_audit, finalize_task_audit, local_pending


logger = logging.getLogger(__name__)


async def retry_pending_task_cleanups() -> None:
    if node_identity.MULTI_NODE:
        waiting = get_db().sandbox_task_resources.find({
            "resource_node": node_identity.NODE_ID, "archive_pending": True,
        }).limit(20)
        async for row in waiting:
            try:
                await finalize_task_audit(
                    message_id=row["message_id"], tenant_id=row["tenant_id"], user_id=row["user_id"],
                    conversation_id=row["conversation_id"], status=row["terminal_status"],
                )
            except Exception:
                logger.exception("sandbox archive retry failed", extra={"message_id": row["message_id"]})
    cursor = get_db().sandbox_task_audits.find(
        local_pending(), {"_id": 1, "message_id": 1}
    ).limit(20)
    async for row in cursor:
        message_id = str(row.get("message_id") or "")
        if message_id:
            await cleanup_task_audit(message_id=message_id, audit_id=str(row["_id"]))


async def monitor_task_cleanups() -> None:
    while True:
        try:
            await retry_pending_task_cleanups()
        except Exception:
            logger.exception("sandbox task cleanup scan failed")
        await asyncio.sleep(60)
