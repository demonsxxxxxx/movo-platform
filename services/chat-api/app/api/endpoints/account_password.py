"""Self-service password changes; the user is always resolved from the session."""
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from app.core.db import get_db
from app.services.end_user_session import resolve_session_user
from app.services.enterprise_identity import SESSION_SOURCE
from app.services.account_password import change_account_password

router = APIRouter()


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    currentPassword: str = Field(min_length=1, max_length=128)
    newPassword: str = Field(min_length=10, max_length=128)


@router.post('/auth/password/change')
async def change_password(payload: ChangePasswordRequest, authorization: str | None = Header(default=None)) -> dict:
    resolved = await resolve_session_user(authorization)
    if resolved['session'].get('auth_source') == SESSION_SOURCE:
        raise HTTPException(403, 'enterprise_directory_read_only')
    await change_account_password(get_db(), resolved['user'], payload.currentPassword, payload.newPassword)
    return {'code': 0, 'data': {'loginRequired': True}}
