from collections import defaultdict
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import directory, traffic_allocations
from app.core import quota_policy as policy
from app.services.quota_batch import summaries


@pytest.mark.parametrize('module, key', [(directory, 'id'), (traffic_allocations, 'userId')])
def test_member_page_is_opt_in_and_keeps_tenant_filter(monkeypatch, module, key):
    db = defaultdict(MagicMock)
    empty_cursor = MagicMock()
    empty_cursor.to_list = AsyncMock(return_value=[])
    for name in (directory.DEPARTMENT_COLLECTION, directory.USER_ORG_REL_COLLECTION,
                 directory.USER_ROLE_COLLECTION, directory.USER_FIELD_VALUE_COLLECTION):
        db[name].find.return_value = empty_cursor
    users = db[module.USER_COLLECTION]
    users.count_documents = AsyncMock(return_value=3)
    records = [{'_id': str(n), 'name': 'a.b', 'space_type': 'personal'} for n in range(3)]
    cursor = users.find.return_value.sort.return_value
    cursor.to_list = AsyncMock(return_value=records)
    cursor.skip.return_value.limit.return_value.to_list = AsyncMock(return_value=records[2:])
    db[policy.ORG_COLLECTION].find_one = AsyncMock(return_value={})
    monkeypatch.setattr(module, 'get_db', lambda: db)
    monkeypatch.setattr(policy, 'get_db', lambda: db)
    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[module.get_current_admin_user] = lambda: {'main_id': 'tenant-a'}
    with TestClient(app) as client:
        legacy = client.get('/users')
        assert [row[key] for row in legacy.json()] == ['0', '1', '2']
        users.count_documents.assert_not_awaited()
        response = client.get('/users', params={'page': 2, 'pageSize': 2, 'keyword': ' a.b '})
        assert response.json() == {'items': legacy.json()[2:], 'total': 3}
        query = users.find.call_args.args[0]
        assert query['main_id'] == 'tenant-a'
        assert query['$or'][0]['name']['$regex'] == r'a\.b'
        users.count_documents.assert_awaited_once_with(query)
        users.find.return_value.sort.assert_called_with([('updated_at', -1), ('_id', -1)])
        cursor.skip.assert_called_once_with(2)
        cursor.skip.return_value.limit.assert_called_once_with(2)
        assert client.get('/users?page=0').status_code == 422


@pytest.mark.asyncio
async def test_batch_usage_by_period_respects_org_balance(monkeypatch):
    monkeypatch.delenv('MOVO_APPLY_QUOTA_OVERRIDES', raising=False)
    db = defaultdict(MagicMock)
    monkeypatch.setattr(policy, 'get_db', lambda: db)
    db[policy.ORG_COLLECTION].find_one = AsyncMock(return_value={})
    db[policy.ORG_QUOTA_POLICY_COLLECTION].find_one = AsyncMock(return_value={
        'total_tokens': 100, 'period': 'monthly', 'status': 'active',
    })
    monkeypatch.setattr(policy, 'sum_usage', AsyncMock(return_value=90))
    policies = db[policy.USER_QUOTA_POLICY_COLLECTION]
    policies.find.return_value.sort.return_value.__aiter__.return_value = [
        {'scope_id': 'a', 'period': 'daily', 'quota_tokens': 20},
    ]
    policies.find_one = AsyncMock(return_value={'period': 'monthly', 'quota_tokens': 40})
    windows = {}

    def aggregate(pipeline):
        match = pipeline[0]['$match']
        assert match['main_id'] == 'tenant-a'
        assert match['status'] == {'$ne': 'failed'}
        ids = tuple(match['user_id']['$in'])
        time = match['created_at']
        windows[ids] = time['$lt'] - time['$gte']
        cursor = MagicMock()
        cursor.__aiter__.return_value = [{'_id': uid, 'amount': 18} for uid in ids]
        return cursor

    usage = db[policy.TOKEN_USAGE_COLLECTION]
    usage.aggregate.side_effect = aggregate
    rows = await summaries('tenant-a', [{'_id': uid} for uid in 'abc'])
    assert windows[('a',)] == timedelta(days=1)
    assert windows[('b', 'c')] >= timedelta(days=28)
    assert usage.aggregate.call_count == 2
    assert rows['a']['remainingPoints'] == 2
    assert rows['b']['remainingPoints'] == 10
    assert rows['c']['remainingPoints'] == 10
