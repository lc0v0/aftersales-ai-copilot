from __future__ import annotations

import operator
from typing import Annotated, Any

from typing_extensions import TypedDict


class CopilotState(TypedDict, total=False):
    session_id: str
    message: str
    phone_last4: str
    idempotency_key: str

    route: str
    order_id: str
    ticket_id: str
    issue_type: str | None
    category: str
    high_risk: bool
    proposal_needed: bool
    missing_information: list[str]

    fact_result: dict[str, Any]
    eligibility_result: dict[str, Any]
    policy_result: dict[str, Any]
    ticket_result: dict[str, Any]
    tool_results: Annotated[list[dict[str, Any]], operator.add]

    evidence_status: str
    degraded_reason: str
    status: str
    answer: str
    citations: list[dict[str, Any]]
    proposal: dict[str, Any] | None

    trace: Annotated[list[dict[str, Any]], operator.add]
