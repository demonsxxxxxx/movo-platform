"""Model management payloads shared by instance, default and connectivity routes."""
from typing import Any

from pydantic import BaseModel, Field

from app.services.model_reasoning import ReasoningChoice


class ModelInstancePayload(BaseModel):
    providerId: str = Field(min_length=1)
    groupId: str = Field(default="")
    orgId: str = Field(default="", max_length=80)
    displayName: str = Field(min_length=1, max_length=80)
    modelName: str = Field(min_length=1, max_length=120)
    baseUrl: str = Field(default="", max_length=300)
    apiVersion: str = Field(default="", max_length=40)
    apiKey: str = Field(default="", max_length=600)
    apiSecret: str = Field(default="", max_length=600)
    capabilities: list[str] = Field(default_factory=lambda: ["chat"])
    runtimeKind: str = Field(default="", max_length=40)
    imageSettings: dict[str, Any] = Field(default_factory=dict)
    reasoning: ReasoningChoice | None = None
    maxContextTokens: int = Field(default=0, ge=0, le=5000000)
    status: str = Field(default="active", pattern=r"^(active|disabled)$")
    isDefault: bool = False
    priority: int = Field(default=100, ge=1, le=999)
    pricing: dict[str, Any] | None = None


class ModelTestPayload(BaseModel):
    reasoning: ReasoningChoice | None = None
    prompt: str = Field(default="Reply in one sentence to test the current model connection.", max_length=500)


class DefaultChatModelPayload(BaseModel):
    reasoning: ReasoningChoice | None = None
