from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.copilot.evaluation import generate_eval_cases
from app.copilot.service import CopilotService
from app.copilot.store import CopilotStore, ProposalConflictError
from app.server import app


def make_service(tmp_path: Path) -> CopilotService:
    store = CopilotStore(f"sqlite:///{(tmp_path / 'state.sqlite').as_posix()}")
    return CopilotService(store=store)


def test_order_query_completes_with_structured_fact(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    result = service.run(
        {
            "message": "帮我查订单 SO20260514000023 的物流状态",
            "phone_last4": "2315",
        }
    )
    assert result["route"] == "order_query"
    assert result["status"] == "completed"
    assert result["evidence_status"] == "sufficient"
    assert "SO20260514000023" in result["answer"]
    assert result["tool_results"][0]["tool"] == "query_order_status"


def test_policy_query_returns_citations(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    result = service.run({"message": "七天无理由退货需要满足什么条件？"})
    assert result["route"] == "policy_query"
    assert result["status"] == "completed"
    assert result["evidence_status"] == "sufficient"
    assert len(result["citations"]) >= 1
    assert "政策依据" in result["answer"]


def test_high_risk_action_creates_pending_proposal_idempotently(
    tmp_path: Path,
) -> None:
    service = make_service(tmp_path)
    request = {
        "message": "订单 SO20260514000002 还没发货，我想申请退款",
        "idempotency_key": "refund-demo-001",
    }
    first = service.run(request)
    second = service.run(request)

    assert first["route"] == "aftersale_resolution"
    assert first["evidence_status"] == "sufficient"
    assert first["proposal"] is not None
    assert first["proposal"]["status"] == "pending"
    assert first["proposal"]["payload"]["agent_can_execute"] is False
    assert first["proposal"]["proposal_id"] == second["proposal"]["proposal_id"]


def test_human_review_is_single_use_and_audited(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    result = service.run(
        {
            "message": "订单 SO20260514000002 还没发货，我想申请退款",
            "idempotency_key": "review-once-001",
        }
    )
    proposal_id = result["proposal"]["proposal_id"]
    approved = service.review_proposal(
        proposal_id=proposal_id,
        decision="approved",
        reviewer="qa-reviewer",
        note="approved in test",
    )
    assert approved["status"] == "approved"
    assert approved["reviewer"] == "qa-reviewer"

    with pytest.raises(ProposalConflictError):
        service.review_proposal(
            proposal_id=proposal_id,
            decision="approved",
            reviewer="qa-reviewer",
            note="duplicate",
        )

    metrics = service.metrics()
    assert metrics["proposals"]["approved"] == 1
    assert metrics["audit_events"] >= 2


def test_missing_order_id_requests_follow_up(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    result = service.run({"message": "我想申请未发货退款"})
    assert result["status"] == "needs_input"
    assert "订单号" in result["missing_information"]
    assert "订单号" in result["answer"]


def test_unrelated_policy_abstains(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    result = service.run({"message": "火星仓库的星际退货政策是什么？"})
    assert result["status"] == "abstain"
    assert result["evidence_status"] == "abstain"
    assert result["citations"] == []
    assert "不能自行补写" in result["answer"]


def test_api_health_and_stream_contract() -> None:
    client = TestClient(app)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    with client.stream(
        "POST",
        "/api/copilot/chat/stream",
        json={"message": "七天无理由退货需要满足什么条件？"},
    ) as response:
        body = "".join(response.iter_text())

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: session" in body
    assert "event: stage" in body
    assert "event: message_delta" in body
    assert "event: done" in body


def test_evaluation_dataset_is_deterministic_and_has_1200_cases() -> None:
    first = generate_eval_cases()
    second = generate_eval_cases()
    assert len(first) == 1200
    assert first[0] == second[0]
    assert first[-1] == second[-1]


def test_ui_chat_falls_back_to_controlled_workflow_without_model_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "demo-key")
    client = TestClient(app)
    response = client.post(
        "/api/chat",
        json={
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "七天无理由退货需要满足什么条件？",
                        }
                    ],
                }
            ],
            "tools": [],
        },
    )
    assert response.status_code == 200
    decoded = json.loads(response.text.strip()[2:])
    assert "政策依据" in decoded
