import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

from app.services.dingtalk_department_sync import flatten_tree, sync_departments


def node(key, label, parent="1", children=()):
    return {"value": key, "parentId": parent, "label": label, "children": list(children)}


def database(existing):
    return SimpleNamespace(
        system_bootstrap=SimpleNamespace(find_one=AsyncMock(return_value={"completed": True})),
        org_units=SimpleNamespace(find=lambda _: SimpleNamespace(to_list=AsyncMock(return_value=existing)),
                                  insert_one=AsyncMock(), update_one=AsyncMock()),
    )


@pytest.mark.parametrize("payload", [[], [node("2", "A", "3")], [node("2", "A"), node("2", "B")]])
def test_rejects_partial_or_ambiguous_shape(payload):
    with pytest.raises(ValueError):
        flatten_tree(payload)


def test_preview_apply_and_repeat_touch_only_departments_and_keep_ids():
    root_id, finance_id, stale_id = ObjectId(), ObjectId(), ObjectId()
    root = {"_id": root_id, "code": "root", "name": "HQ"}
    old = {"_id": finance_id, "code": "dingtalk-2", "name": "Old", "source": "dingtalk", "source_dept_id": "2"}
    stale = {"_id": stale_id, "code": "dingtalk-4", "name": "Leave alone", "source": "dingtalk", "source_dept_id": "4"}
    existing = [root, old, stale]
    db = database(existing)
    rows = flatten_tree([node("2", "New", children=[node("3", "Child", "2")])])
    assert asyncio.run(sync_departments(db, "tenant", rows, apply=False)) == {
        "mode": "preview", "departments": 2, "created": 1, "updated": 1, "missing_retained": 1,
    }
    db.org_units.update_one.assert_not_awaited()
    db.org_units.insert_one.assert_not_awaited()
    asyncio.run(sync_departments(db, "tenant", rows, apply=True))
    scope, update = db.org_units.update_one.await_args.args
    assert scope == {"main_id": "tenant", "_id": finance_id, "source": "dingtalk"}
    child = db.org_units.insert_one.await_args.args[0]
    assert child["path_ids"] == [str(root_id), str(finance_id)]
    old.update(update["$set"])
    existing.append(child)
    assert asyncio.run(sync_departments(db, "tenant", rows, apply=True))["updated"] == 0
    db.org_units.insert_one.assert_awaited_once()
    db.org_units.update_one.assert_awaited_once()
