"""Redeem a dedicated organization plugin Runtime grant, never a browser session token."""

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.services.end_user_session import extract_bearer_token
from app.services.mcp_login_credential import REDEEM_PATH, mcp_login_enabled, redeem_runtime_credential
from app.services.mcp_turn_credential import redeem_turn_credential


router = APIRouter(include_in_schema=False)


class RedeemCredential(BaseModel):
    runtime: str = Field(pattern=r"^(mcp-login:[0-9a-f]{64}|mcp-turn:turn-[0-9a-f-]{36}:[0-9]+)$")
    tool: str | None = Field(default=None, max_length=64)


@router.post(REDEEM_PATH)
async def redeem_credential(body: RedeemCredential, response: Response, authorization: str | None = Header(default=None)):
    settings = get_settings()
    if not mcp_login_enabled(settings):
        raise HTTPException(404, "mcp_login_unavailable")
    grant = extract_bearer_token(authorization)
    if not grant or len(grant) > 4096:
        raise HTTPException(401, "mcp_login_required")
    if body.runtime.startswith("mcp-turn:"):
        token = await redeem_turn_credential(settings, grant, body.runtime, body.tool or "")
    else:
        token = await redeem_runtime_credential(settings, grant, body.runtime)
    response.headers["Cache-Control"] = "no-store"
    return {"access_token": token}
