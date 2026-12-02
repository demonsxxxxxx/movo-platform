"""Operator-run department import; never writes employee or authentication data."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from bson import ObjectId

from app.core.db import close_db, get_db

DEPARTMENT_ID = re.compile(r"[1-9][0-9]{0,9}\Z")
FIELD_NAMES = {"value", "parentId", "label", "children"}


def flatten_tree(payload: object) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    seen = {"1"}

    def walk(nodes: object, parent: str, depth: int) -> None:
        if not isinstance(nodes, list):
            raise ValueError("Invalid department list")
        for node in nodes:
            if depth > 12 or len(rows) >= 4999 or not isinstance(node, dict) or node.keys() != FIELD_NAMES:
                raise ValueError("Invalid department node or directory limit exceeded")
            key, label = node["value"], node["label"]
            if (not isinstance(key, str) or not DEPARTMENT_ID.fullmatch(key) or key in seen
                    or node["parentId"] != parent or not isinstance(label, str) or not label.strip()
                    or len(label.strip()) > 160 or any(ord(c) < 32 or ord(c) == 127 for c in label)):
                raise ValueError("Invalid or duplicate department identity")
            seen.add(key)
            rows.append((key, parent, label.strip()))
            walk(node["children"], key, depth + 1)

    walk(payload, "1", 1)
    if not rows:
        raise ValueError("Empty department snapshot")
    return rows


async def read_tree(base_url: str) -> list[tuple[str, str, str]]:
    url = urlsplit(base_url)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("A trusted HTTPS directory base URL is required")
    async with httpx.AsyncClient(timeout=8, trust_env=False, follow_redirects=False) as client:
        async with client.stream("GET", base_url.rstrip("/") + "/api/DingTalk/departs/pure") as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > 8 * 1024 * 1024:
                    raise ValueError("Department response too large")
                body.extend(chunk)
    return flatten_tree(json.loads(body))


async def sync_departments(db, main_id: str, rows: list[tuple[str, str, str]], *, apply: bool) -> dict:
    """Plan the whole snapshot before touching Mongo; leave missing nodes intact."""
    scope = {"main_id": main_id}
    if not await db.system_bootstrap.find_one({**scope, "_id": "singleton", "completed": True}):
        raise ValueError("An initialized MOVO tenant is required")
    existing = await db.org_units.find(scope).to_list(length=5001)
    if len(existing) > 5000:
        raise ValueError("Existing department limit exceeded")
    by_code = {row["code"]: row for row in existing}
    root = by_code.get("root")
    if not root or len(by_code) != len(existing):
        raise ValueError("Department root or codes are inconsistent")
    parents = {"1": root}
    plan = []
    for external_id, parent, name in rows:
        code = f"dingtalk-{external_id}"
        old = by_code.get(code)
        if old and (old.get("source") != "dingtalk" or old.get("source_dept_id") != external_id):
            raise ValueError("Department code conflicts with an unmanaged department")
        parent_row = parents[parent]
        fields = {"name": name, "parent_id": str(parent_row["_id"]),
                  "path_ids": [*parent_row.get("path_ids", []), str(parent_row["_id"])],
                  "path_names": [*parent_row.get("path_names", []), parent_row["name"]]}
        oid = old["_id"] if old else ObjectId()
        parents[external_id] = {"_id": oid, **fields}
        if not old or any(old.get(key) != value for key, value in fields.items()):
            plan.append((external_id, code, oid, fields, old))

    # In the pilot, do not recalculate an unrelated local subtree. The normal
    # MOVO department edit flow remains the owner of its descendants.
    changed_ids = {str(oid) for _, _, oid, _, old in plan if old}
    retained = [row for row in existing if row.get("source") == "dingtalk" and row.get("source_dept_id") not in parents]
    if any(changed_ids.intersection(row.get("path_ids", [])) for row in existing
           if row.get("source") != "dingtalk" or row.get("source_dept_id") not in parents):
        raise ValueError("A changed branch has descendants outside the snapshot")
    if len(existing) + sum(old is None for _, _, _, _, old in plan) > 5000:
        raise ValueError("Resulting department limit exceeded")

    if apply:
        now = datetime.now(timezone.utc)
        for external_id, code, oid, fields, old in plan:
            if old:
                await db.org_units.update_one({**scope, "_id": oid, "source": "dingtalk"},
                                              {"$set": {**fields, "updated_at": now}})
            else:
                await db.org_units.insert_one({**scope, **fields, "_id": oid, "code": code, "status": "active",
                                               "source": "dingtalk", "source_dept_id": external_id,
                                               "created_at": now, "updated_at": now})
    return {"mode": "apply" if apply else "preview", "departments": len(rows), "created": sum(not row[-1] for row in plan),
            "updated": sum(bool(row[-1]) for row in plan), "missing_retained": len(retained)}


async def run(args) -> None:
    try:
        rows = await read_tree(args.base_url)
        print(json.dumps(await sync_departments(get_db(), args.main_id, rows, apply=args.apply)))
    except (ValueError, httpx.HTTPError, RecursionError) as exc:
        raise SystemExit(f"Department sync stopped ({type(exc).__name__})") from None
    finally:
        close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--main-id", required=True)
    parser.add_argument("--apply", action="store_true")
    asyncio.run(run(parser.parse_args()))
