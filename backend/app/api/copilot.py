from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from ..copilot.schemas import (
    CopilotChatRequest,
    CopilotChatResponse,
    ProposalReviewRequest,
)
from ..copilot.service import get_copilot_service
from ..copilot.store import (
    ProposalConflictError,
    ProposalNotFoundError,
)

router = APIRouter(prefix="/api/copilot", tags=["aftersale-copilot"])


def _to_response(payload: dict) -> CopilotChatResponse:
    return CopilotChatResponse.model_validate(payload)


@router.post("/chat", response_model=CopilotChatResponse)
def chat(request: CopilotChatRequest) -> CopilotChatResponse:
    return _to_response(get_copilot_service().run(request.model_dump()))


@router.post("/chat/stream")
def chat_stream(request: CopilotChatRequest) -> StreamingResponse:
    async def event_stream():
        async for event in get_copilot_service().stream(request.model_dump()):
            event_name = event.pop("event")
            data = json.dumps(event, ensure_ascii=False)
            yield f"event: {event_name}\ndata: {data}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/sessions/{session_id}")
def get_session(session_id: str) -> dict:
    payload = get_copilot_service().get_session(session_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="会话不存在。")
    return payload


@router.get("/proposals")
def list_proposals(
    status: str | None = Query(default=None, pattern="^(pending|approved|rejected)$"),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    proposals = get_copilot_service().list_proposals(status=status, limit=limit)
    return {"items": proposals, "count": len(proposals)}


@router.post("/proposals/{proposal_id}/approve")
def approve_proposal(
    proposal_id: str,
    request: ProposalReviewRequest,
) -> dict:
    return _review_proposal(proposal_id, "approved", request)


@router.post("/proposals/{proposal_id}/reject")
def reject_proposal(
    proposal_id: str,
    request: ProposalReviewRequest,
) -> dict:
    return _review_proposal(proposal_id, "rejected", request)


def _review_proposal(
    proposal_id: str,
    decision: str,
    request: ProposalReviewRequest,
) -> dict:
    try:
        return get_copilot_service().review_proposal(
            proposal_id=proposal_id,
            decision=decision,
            reviewer=request.reviewer,
            note=request.note,
        )
    except ProposalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProposalConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/metrics")
def metrics() -> dict:
    return get_copilot_service().metrics()
