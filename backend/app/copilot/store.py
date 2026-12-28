from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from .models import (
    ActionProposal,
    AuditLog,
    Base,
    WorkflowEvent,
    WorkflowSession,
)

APP_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = APP_ROOT / "data" / "copilot_state.sqlite"


class ProposalNotFoundError(LookupError):
    pass


class ProposalConflictError(RuntimeError):
    pass


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


class CopilotStore:
    def __init__(self, database_url: str | None = None) -> None:
        url = database_url or os.getenv("COPILOT_DATABASE_URL")
        if not url:
            DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            url = f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"

        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        self.engine = create_engine(url, connect_args=connect_args, future=True)
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(
            bind=self.engine,
            class_=Session,
            expire_on_commit=False,
            future=True,
        )

    def ensure_session(self, session_id: str, user_message: str) -> None:
        with self.session_factory() as db:
            existing = db.scalar(
                select(WorkflowSession).where(
                    WorkflowSession.session_id == session_id
                )
            )
            if existing:
                existing.user_message = user_message
                existing.status = "running"
                existing.updated_at = datetime.now(timezone.utc)
            else:
                db.add(
                    WorkflowSession(
                        session_id=session_id,
                        user_message=user_message,
                    )
                )
            db.commit()

    def add_event(
        self,
        session_id: str,
        node: str,
        status: str,
        payload: dict[str, Any] | None = None,
    ) -> int:
        with self.session_factory() as db:
            current = db.scalar(
                select(func.max(WorkflowEvent.sequence)).where(
                    WorkflowEvent.session_id == session_id
                )
            )
            sequence = int(current or 0) + 1
            db.add(
                WorkflowEvent(
                    session_id=session_id,
                    sequence=sequence,
                    node=node,
                    status=status,
                    payload_json=json.dumps(payload or {}, ensure_ascii=False),
                )
            )
            db.commit()
            return sequence

    def finish_session(
        self,
        session_id: str,
        *,
        route: str,
        status: str,
        evidence_status: str,
        answer: str,
        payload: dict[str, Any],
    ) -> None:
        with self.session_factory() as db:
            row = db.scalar(
                select(WorkflowSession).where(
                    WorkflowSession.session_id == session_id
                )
            )
            if row is None:
                raise LookupError(f"会话不存在: {session_id}")
            row.route = route
            row.status = status
            row.evidence_status = evidence_status
            row.answer = answer
            row.payload_json = json.dumps(
                payload,
                ensure_ascii=False,
                default=json_default,
            )
            row.updated_at = datetime.now(timezone.utc)
            db.commit()

    def create_proposal(
        self,
        *,
        session_id: str,
        order_id: str,
        action_type: str,
        idempotency_key: str,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        with self.session_factory() as db:
            existing = db.scalar(
                select(ActionProposal).where(
                    ActionProposal.idempotency_key == idempotency_key
                )
            )
            if existing:
                return self._proposal_dict(existing), False

            proposal = ActionProposal(
                proposal_id=f"AP{datetime.now(timezone.utc):%Y%m%d}{uuid.uuid4().hex[:8].upper()}",
                session_id=session_id,
                order_id=order_id,
                action_type=action_type,
                status="pending",
                idempotency_key=idempotency_key,
                payload_json=json.dumps(payload, ensure_ascii=False),
            )
            db.add(proposal)
            db.flush()
            db.add(
                AuditLog(
                    entity_type="proposal",
                    entity_id=proposal.proposal_id,
                    action="proposal_created",
                    actor="agent",
                    detail_json=json.dumps(payload, ensure_ascii=False),
                )
            )
            db.commit()
            return self._proposal_dict(proposal), True

    def review_proposal(
        self,
        *,
        proposal_id: str,
        decision: str,
        reviewer: str,
        note: str,
    ) -> dict[str, Any]:
        if decision not in {"approved", "rejected"}:
            raise ValueError("decision 必须是 approved 或 rejected。")

        with self.session_factory() as db:
            proposal = db.scalar(
                select(ActionProposal).where(
                    ActionProposal.proposal_id == proposal_id
                )
            )
            if proposal is None:
                raise ProposalNotFoundError(f"审批单不存在: {proposal_id}")
            if proposal.status != "pending":
                raise ProposalConflictError(
                    f"审批单 {proposal_id} 已处于 {proposal.status} 状态，不能重复处理。"
                )

            proposal.status = decision
            proposal.reviewer = reviewer
            proposal.review_note = note
            proposal.reviewed_at = datetime.now(timezone.utc)
            db.add(
                AuditLog(
                    entity_type="proposal",
                    entity_id=proposal.proposal_id,
                    action=decision,
                    actor=reviewer,
                    detail_json=json.dumps(
                        {"note": note, "order_id": proposal.order_id},
                        ensure_ascii=False,
                    ),
                )
            )
            db.commit()
            return self._proposal_dict(proposal)

    def list_proposals(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        with self.session_factory() as db:
            statement = select(ActionProposal).order_by(
                ActionProposal.created_at.desc()
            )
            if status:
                statement = statement.where(ActionProposal.status == status)
            rows = db.scalars(statement.limit(limit)).all()
            return [self._proposal_dict(row) for row in rows]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self.session_factory() as db:
            row = db.scalar(
                select(WorkflowSession).where(
                    WorkflowSession.session_id == session_id
                )
            )
            if row is None:
                return None

            events = db.scalars(
                select(WorkflowEvent)
                .where(WorkflowEvent.session_id == session_id)
                .order_by(WorkflowEvent.sequence)
            ).all()
            proposals = db.scalars(
                select(ActionProposal)
                .where(ActionProposal.session_id == session_id)
                .order_by(ActionProposal.created_at)
            ).all()
            return {
                "session_id": row.session_id,
                "route": row.route,
                "status": row.status,
                "evidence_status": row.evidence_status,
                "answer": row.answer,
                "payload": json.loads(row.payload_json),
                "events": [
                    {
                        "sequence": event.sequence,
                        "node": event.node,
                        "status": event.status,
                        "payload": json.loads(event.payload_json),
                        "created_at": event.created_at,
                    }
                    for event in events
                ],
                "proposals": [
                    self._proposal_dict(proposal) for proposal in proposals
                ],
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }

    def metrics(self) -> dict[str, Any]:
        with self.session_factory() as db:
            total_sessions = db.scalar(select(func.count(WorkflowSession.id))) or 0
            completed_sessions = (
                db.scalar(
                    select(func.count(WorkflowSession.id)).where(
                        WorkflowSession.status == "completed"
                    )
                )
                or 0
            )
            sufficient_sessions = (
                db.scalar(
                    select(func.count(WorkflowSession.id)).where(
                        WorkflowSession.evidence_status == "sufficient"
                    )
                )
                or 0
            )
            pending = (
                db.scalar(
                    select(func.count(ActionProposal.id)).where(
                        ActionProposal.status == "pending"
                    )
                )
                or 0
            )
            approved = (
                db.scalar(
                    select(func.count(ActionProposal.id)).where(
                        ActionProposal.status == "approved"
                    )
                )
                or 0
            )
            rejected = (
                db.scalar(
                    select(func.count(ActionProposal.id)).where(
                        ActionProposal.status == "rejected"
                    )
                )
                or 0
            )
            audit_events = db.scalar(select(func.count(AuditLog.id))) or 0

        return {
            "sessions": total_sessions,
            "completed_sessions": completed_sessions,
            "evidence_sufficient_sessions": sufficient_sessions,
            "proposals": {
                "pending": pending,
                "approved": approved,
                "rejected": rejected,
            },
            "audit_events": audit_events,
        }

    @staticmethod
    def _proposal_dict(row: ActionProposal) -> dict[str, Any]:
        return {
            "proposal_id": row.proposal_id,
            "session_id": row.session_id,
            "order_id": row.order_id,
            "action_type": row.action_type,
            "status": row.status,
            "idempotency_key": row.idempotency_key,
            "payload": json.loads(row.payload_json),
            "reviewer": row.reviewer,
            "review_note": row.review_note,
            "created_at": row.created_at,
            "reviewed_at": row.reviewed_at,
        }


def json_default(value: Any) -> Any:
    return _json_default(value)
