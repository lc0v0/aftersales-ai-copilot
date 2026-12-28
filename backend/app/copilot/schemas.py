from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CopilotChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=64)
    phone_last4: str = Field(default="", max_length=8)
    idempotency_key: str | None = Field(default=None, max_length=128)

    @field_validator("message")
    @classmethod
    def strip_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("问题不能为空。")
        return value


class ProposalSummary(BaseModel):
    model_config = ConfigDict(extra="allow")

    proposal_id: str
    session_id: str
    order_id: str
    action_type: str
    status: str
    idempotency_key: str
    payload: dict[str, Any]


class CopilotChatResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    session_id: str
    route: str
    status: str
    evidence_status: str
    answer: str
    citations: list[dict[str, Any]] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    proposal: ProposalSummary | None = None
    degraded_reason: str | None = None
    trace: list[dict[str, Any]] = Field(default_factory=list)
    tool_results: list[dict[str, Any]] = Field(default_factory=list)


class ProposalReviewRequest(BaseModel):
    reviewer: str = Field(default="human-reviewer", min_length=1, max_length=80)
    note: str = Field(default="", max_length=1000)


class SessionEventView(BaseModel):
    sequence: int
    node: str
    status: str
    payload: dict[str, Any]
    created_at: datetime


class SessionDetailResponse(BaseModel):
    session_id: str
    route: str
    status: str
    evidence_status: str
    answer: str
    payload: dict[str, Any]
    events: list[SessionEventView]
    proposals: list[ProposalSummary]
    created_at: datetime
    updated_at: datetime
