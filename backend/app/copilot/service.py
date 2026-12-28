from __future__ import annotations

import uuid
from functools import lru_cache
from typing import Any, AsyncIterator

from .graph import build_copilot_graph
from .store import CopilotStore, json_default


class CopilotService:
    def __init__(self, store: CopilotStore | None = None) -> None:
        self.store = store or CopilotStore()
        self.graph = build_copilot_graph()

    def _initial_state(self, request: dict[str, Any]) -> dict[str, Any]:
        session_id = request.get("session_id") or uuid.uuid4().hex
        return {
            "session_id": session_id,
            "message": request["message"],
            "phone_last4": request.get("phone_last4", ""),
            "idempotency_key": request.get("idempotency_key") or "",
            "missing_information": [],
            "tool_results": [],
            "trace": [],
            "citations": [],
            "proposal": None,
        }

    def _config(self) -> dict[str, Any]:
        return {"configurable": {"store": self.store}}

    def _response(self, state: dict[str, Any]) -> dict[str, Any]:
        return {
            "session_id": state["session_id"],
            "route": state.get("route", "unknown"),
            "status": state.get("status", "fallback_human"),
            "evidence_status": state.get("evidence_status", "fallback_human"),
            "answer": state.get("answer", ""),
            "citations": state.get("citations", []),
            "missing_information": state.get("missing_information", []),
            "proposal": state.get("proposal"),
            "degraded_reason": state.get("degraded_reason") or None,
            "trace": state.get("trace", []),
            "tool_results": state.get("tool_results", []),
        }

    def _record_trace(self, session_id: str, trace: list[dict[str, Any]]) -> None:
        for event in trace:
            self.store.add_event(
                session_id=session_id,
                node=str(event.get("node", "unknown")),
                status=str(event.get("status", "unknown")),
                payload=event.get("detail", {}),
            )

    def _finish(self, result: dict[str, Any]) -> None:
        self.store.finish_session(
            result["session_id"],
            route=result["route"],
            status=result["status"],
            evidence_status=result["evidence_status"],
            answer=result["answer"],
            payload=result,
        )

    def run(self, request: dict[str, Any]) -> dict[str, Any]:
        initial = self._initial_state(request)
        self.store.ensure_session(initial["session_id"], initial["message"])
        final_state = self.graph.invoke(initial, config=self._config())
        result = self._response(final_state)
        self._record_trace(result["session_id"], result["trace"])
        self._finish(result)
        return result

    async def stream(self, request: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        initial = self._initial_state(request)
        session_id = initial["session_id"]
        self.store.ensure_session(session_id, initial["message"])
        yield {
            "event": "session",
            "session_id": session_id,
            "status": "started",
        }

        seen_events = 0
        final_state: dict[str, Any] = initial
        try:
            async for snapshot in self.graph.astream(
                initial,
                config=self._config(),
                stream_mode="values",
            ):
                final_state = snapshot
                trace = snapshot.get("trace", [])
                for event in trace[seen_events:]:
                    sequence = self.store.add_event(
                        session_id=session_id,
                        node=str(event.get("node", "unknown")),
                        status=str(event.get("status", "unknown")),
                        payload=event.get("detail", {}),
                    )
                    yield {
                        "event": "stage",
                        "session_id": session_id,
                        "sequence": sequence,
                        "node": event.get("node", "unknown"),
                        "status": event.get("status", "unknown"),
                        "detail": event.get("detail", {}),
                    }
                seen_events = len(trace)
        except Exception as exc:  # pragma: no cover - runtime transport fallback
            yield {
                "event": "error",
                "session_id": session_id,
                "message": f"工作流执行失败：{exc}",
            }
            return

        result = self._response(final_state)
        self._finish(result)
        if result["proposal"]:
            yield {
                "event": "approval_required",
                "session_id": session_id,
                "proposal": result["proposal"],
            }

        answer = result["answer"]
        for start in range(0, len(answer), 48):
            yield {
                "event": "message_delta",
                "delta": answer[start : start + 48],
            }
        yield {
            "event": "done",
            "session_id": session_id,
            "result": result,
        }

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        payload = self.store.get_session(session_id)
        return _jsonable(payload) if payload is not None else None

    def list_proposals(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        return _jsonable(self.store.list_proposals(status=status, limit=limit))

    def review_proposal(
        self,
        *,
        proposal_id: str,
        decision: str,
        reviewer: str,
        note: str,
    ) -> dict[str, Any]:
        proposal = self.store.review_proposal(
            proposal_id=proposal_id,
            decision=decision,
            reviewer=reviewer,
            note=note,
        )
        return _jsonable(proposal)

    def metrics(self) -> dict[str, Any]:
        return self.store.metrics()


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    try:
        import json

        json.dumps(value)
        return value
    except TypeError:
        return json_default(value)


@lru_cache(maxsize=1)
def get_copilot_service() -> CopilotService:
    return CopilotService()
