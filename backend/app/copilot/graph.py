from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, StateGraph

from ..langgraph.tools import (
    evaluate_refund_eligibility,
    query_after_sales_ticket,
    query_order_status,
    query_refund_policy_rag,
)
from .state import CopilotState
from .store import CopilotStore

ORDER_ID_RE = re.compile(r"\bSO\d{10,}\b", re.IGNORECASE)
TICKET_ID_RE = re.compile(r"\bAS\d{10,}\b", re.IGNORECASE)

ISSUE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("七天无理由", ("七天无理由", "7天无理由", "七日无理由")),
    ("质量问题", ("质量问题", "质量", "故障", "坏了", "杂音", "无法开机")),
    ("尺码不合适", ("尺码不合适", "尺码", "换码")),
    ("物流破损", ("物流破损", "运输破损", "运输损坏")),
    ("少件漏发", ("少件漏发", "少件", "漏发", "缺件")),
    ("未发货退款", ("未发货退款", "没发货退款", "未发货", "还没发货", "没发货", "取消订单")),
    ("保修咨询", ("保修", "三包", "维修")),
    ("发票问题", ("发票", "抬头", "税号")),
    ("地址修改", ("修改地址", "地址修改", "收货地址", "拦截")),
    ("催发货", ("催发货", "催促发货", "什么时候发货")),
    ("安装问题", ("安装问题", "安装", "上门安装")),
    ("配件缺失", ("配件缺失", "缺配件", "配件", "充电器")),
    ("包装破损", ("包装破损", "外包装", "包装箱")),
    ("漏液", ("漏液", "泄漏", "漏水", "鼓包")),
    ("过敏反馈", ("过敏", "红肿", "瘙痒")),
)

ISSUE_CATEGORY = {
    "七天无理由": "通用",
    "质量问题": "数码电子",
    "尺码不合适": "服饰鞋包",
    "物流破损": "物流配送",
    "少件漏发": "物流配送",
    "未发货退款": "退货退款",
    "保修咨询": "三包",
    "发票问题": "订单管理",
    "地址修改": "订单管理",
    "催发货": "订单管理",
    "安装问题": "家用电器",
    "配件缺失": "物流配送",
    "包装破损": "物流配送",
    "漏液": "美妆",
    "过敏反馈": "美妆",
}

POLICY_HINTS = (
    "政策",
    "规则",
    "条件",
    "凭证",
    "材料",
    "多久",
    "时效",
    "到账",
    "例外",
    "不适用",
    "sla",
    "优先级",
    "怎么处理",
    "如何办理",
)
ORDER_HINTS = (
    "订单",
    "物流",
    "快递",
    "配送",
    "到哪",
    "签收",
    "发货",
    "运单",
)
TICKET_HINTS = ("工单", "处理进度", "退款进度", "售后进度")
ACTION_HINTS = (
    "能不能退",
    "可以退",
    "申请退款",
    "我要退款",
    "想退",
    "退货",
    "换货",
    "赔付",
    "补偿",
    "创建售后",
    "登记售后",
    "投诉",
)
HIGH_RISK_HINTS = ("退款", "退货", "赔付", "补偿", "换货")
GREETING_HINTS = ("你好", "您好", "hello", "hi", "在吗")


def _parse_json(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, json.JSONDecodeError):
        return {
            "status": "failed",
            "message": "工具返回格式异常。",
            "data": {"raw": str(value)},
        }


def _invoke_tool(tool: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    try:
        if hasattr(tool, "invoke"):
            return _parse_json(tool.invoke(kwargs))
        return _parse_json(tool(**kwargs))
    except Exception as exc:  # pragma: no cover - defensive runtime fallback
        return {
            "status": "failed",
            "message": f"工具调用失败：{exc}",
            "data": {},
        }


def infer_issue_type(message: str) -> str | None:
    normalized = message.lower()
    for issue_type, patterns in ISSUE_PATTERNS:
        if any(pattern.lower() in normalized for pattern in patterns):
            return issue_type
    return None


def triage_message(message: str) -> dict[str, Any]:
    normalized = message.lower()
    order_match = ORDER_ID_RE.search(message)
    ticket_match = TICKET_ID_RE.search(message)
    order_id = order_match.group(0).upper() if order_match else ""
    ticket_id = ticket_match.group(0).upper() if ticket_match else ""
    issue_type = infer_issue_type(message)

    has_policy_hint = any(hint in normalized for hint in POLICY_HINTS)
    has_order_hint = any(hint in normalized for hint in ORDER_HINTS)
    has_ticket_hint = any(hint in normalized for hint in TICKET_HINTS)
    has_action_hint = any(hint in normalized for hint in ACTION_HINTS)

    if ticket_id or has_ticket_hint:
        route = "ticket_query"
    elif has_policy_hint and not (order_id and has_action_hint and issue_type):
        route = "policy_query"
    elif order_id or has_order_hint:
        route = "aftersale_resolution" if issue_type and has_action_hint else "order_query"
    elif issue_type and has_action_hint:
        route = "aftersale_resolution"
    elif any(hint in normalized for hint in GREETING_HINTS) and len(message) <= 30:
        route = "general"
    elif has_policy_hint or issue_type:
        route = "policy_query"
    else:
        route = "general"

    missing: list[str] = []
    if route in {"order_query", "aftersale_resolution"} and not order_id:
        missing.append("订单号")
    if route == "aftersale_resolution" and not issue_type:
        missing.append("售后问题类型")
    if route == "ticket_query" and not (ticket_id or order_id):
        missing.append("工单号或订单号")

    return {
        "route": route,
        "order_id": order_id,
        "ticket_id": ticket_id,
        "issue_type": issue_type,
        "category": ISSUE_CATEGORY.get(issue_type or "", "通用"),
        "high_risk": route == "aftersale_resolution"
        and any(hint in message for hint in HIGH_RISK_HINTS),
        "proposal_needed": route == "aftersale_resolution"
        and bool(order_id)
        and bool(issue_type)
        and any(hint in message for hint in HIGH_RISK_HINTS),
        "missing_information": missing,
    }


def _trace(node: str, status: str, **detail: Any) -> dict[str, Any]:
    return {"node": node, "status": status, "detail": detail}


def triage_node(state: CopilotState) -> dict[str, Any]:
    result = triage_message(state["message"])
    return {
        **result,
        "trace": [
            _trace(
                "triage",
                "success",
                route=result["route"],
                issue_type=result["issue_type"],
                order_id=result["order_id"],
            )
        ],
    }


def facts_node(state: CopilotState) -> dict[str, Any]:
    route = state["route"]
    updates: dict[str, Any] = {}
    tool_results: list[dict[str, Any]] = []
    trace_items: list[dict[str, Any]] = []

    if route == "ticket_query":
        result = _invoke_tool(
            query_after_sales_ticket,
            {
                "ticket_id": state.get("ticket_id", ""),
                "order_id": state.get("order_id", ""),
            },
        )
        updates["ticket_result"] = result
        tool_results.append({"tool": "query_after_sales_ticket", "result": result})
        trace_items.append(
            _trace(
                "ticket_fact_agent",
                result.get("status", "unknown"),
                message=result.get("message", ""),
            )
        )
    else:
        order_result = _invoke_tool(
            query_order_status,
            {
                "order_id": state["order_id"],
                "phone_last4": state.get("phone_last4", ""),
            },
        )
        updates["fact_result"] = order_result
        tool_results.append({"tool": "query_order_status", "result": order_result})
        trace_items.append(
            _trace(
                "order_fact_agent",
                order_result.get("status", "unknown"),
                message=order_result.get("message", ""),
            )
        )

        if route == "aftersale_resolution" and state.get("issue_type"):
            eligibility = _invoke_tool(
                evaluate_refund_eligibility,
                {
                    "order_id": state["order_id"],
                    "issue_type": state["issue_type"],
                },
            )
            updates["eligibility_result"] = eligibility
            tool_results.append(
                {"tool": "evaluate_refund_eligibility", "result": eligibility}
            )
            trace_items.append(
                _trace(
                    "policy_fact_agent",
                    eligibility.get("status", "unknown"),
                    message=eligibility.get("message", ""),
                )
            )

    updates["tool_results"] = tool_results
    updates["trace"] = trace_items
    return updates


def policy_node(state: CopilotState) -> dict[str, Any]:
    fact = state.get("fact_result", {})
    fact_data = fact.get("data", {}) if isinstance(fact, dict) else {}
    order = fact_data.get("order", {})
    items = fact_data.get("items", [])
    product_name = ""
    if items and isinstance(items[0], dict):
        product_name = items[0].get("product_name_snapshot") or items[0].get(
            "product_name", ""
        )

    result = _invoke_tool(
        query_refund_policy_rag,
        {
            "issue_type": state.get("issue_type") or "",
            "category": state.get("category", "通用"),
            "question": state["message"],
            "order_status": order.get("order_status", ""),
            "product_name": product_name,
        },
    )
    return {
        "policy_result": result,
        "tool_results": [{"tool": "query_refund_policy_rag", "result": result}],
        "trace": [
            _trace(
                "policy_rag_agent",
                result.get("status", "unknown"),
                citations=len(result.get("data", {}).get("citations", [])),
            )
        ],
    }


def evidence_node(state: CopilotState) -> dict[str, Any]:
    route = state["route"]
    missing = list(state.get("missing_information", []))
    if missing:
        return {
            "evidence_status": "needs_input",
            "degraded_reason": "缺少继续办理所需的信息。",
            "trace": [
                _trace(
                    "evidence_checker",
                    "needs_input",
                    missing_information=missing,
                )
            ],
        }

    if route == "general":
        return {
            "evidence_status": "sufficient",
            "degraded_reason": "",
            "trace": [_trace("evidence_checker", "sufficient", source="general")],
        }

    if route in {"order_query", "aftersale_resolution"}:
        fact_status = state.get("fact_result", {}).get("status", "failed")
        if fact_status == "forbidden":
            return {
                "evidence_status": "needs_identity",
                "degraded_reason": "手机号后四位校验失败，不能返回订单信息。",
                "trace": [
                    _trace(
                        "evidence_checker",
                        "needs_identity",
                        source="order_fact",
                    )
                ],
            }
        if fact_status != "success":
            return {
                "evidence_status": "fallback_human",
                "degraded_reason": "订单事实查询失败或未找到订单，需要人工核实。",
                "trace": [
                    _trace(
                        "evidence_checker",
                        "fallback_human",
                        source="order_fact",
                    )
                ],
            }

        if route == "aftersale_resolution":
            eligibility_status = state.get("eligibility_result", {}).get(
                "status", "failed"
            )
            if eligibility_status != "success":
                return {
                    "evidence_status": "fallback_human",
                    "degraded_reason": "退款规则不可用，已阻止模型自行判断。",
                    "trace": [
                        _trace(
                            "evidence_checker",
                            "fallback_human",
                            source="refund_rule",
                        )
                    ],
                }

            policy = state.get("policy_result", {})
            policy_status = policy.get("status", "failed")
            citations = policy.get("data", {}).get("citations", [])
            if policy_status != "success" or not citations:
                return {
                    "evidence_status": "fallback_human",
                    "degraded_reason": "售后政策证据不足，未自动形成处置承诺。",
                    "trace": [
                        _trace(
                            "evidence_checker",
                            "fallback_human",
                            source="policy_rag",
                        )
                    ],
                }
            return {
                "evidence_status": "sufficient",
                "degraded_reason": "",
                "trace": [
                    _trace(
                        "evidence_checker",
                        "sufficient",
                        order_fact=True,
                        refund_rule=True,
                        policy_citations=len(citations),
                    )
                ],
            }

        return {
            "evidence_status": "sufficient",
            "degraded_reason": "",
            "trace": [
                _trace(
                    "evidence_checker",
                    "sufficient",
                    source="order_fact",
                )
            ],
        }

    if route == "ticket_query":
        status = state.get("ticket_result", {}).get("status", "failed")
        if status == "success":
            return {
                "evidence_status": "sufficient",
                "degraded_reason": "",
                "trace": [
                    _trace(
                        "evidence_checker",
                        "sufficient",
                        source="ticket_fact",
                    )
                ],
            }
        return {
            "evidence_status": "needs_input" if status == "not_found" else "fallback_human",
            "degraded_reason": "工单事实不足，无法确认当前进度。",
            "trace": [
                _trace(
                    "evidence_checker",
                    "fallback_human",
                    source="ticket_fact",
                )
            ],
        }

    policy = state.get("policy_result", {})
    policy_status = policy.get("status", "failed")
    citations = policy.get("data", {}).get("citations", [])
    if policy_status == "success" and citations:
        return {
            "evidence_status": "sufficient",
            "degraded_reason": "",
            "trace": [
                _trace(
                    "evidence_checker",
                    "sufficient",
                    policy_citations=len(citations),
                )
            ],
        }
    if policy_status == "not_found":
        return {
            "evidence_status": "abstain",
            "degraded_reason": "知识库没有足够证据回答该问题。",
            "trace": [
                _trace(
                    "evidence_checker",
                    "abstain",
                    policy_citations=0,
                )
            ],
        }
    return {
        "evidence_status": "fallback_human",
        "degraded_reason": "政策检索工具不可用，已降级转人工。",
        "trace": [
            _trace(
                "evidence_checker",
                "fallback_human",
                tool_status=policy_status,
            )
        ],
    }


def proposal_node(
    state: CopilotState, config: RunnableConfig
) -> dict[str, Any]:
    if not state.get("proposal_needed"):
        return {
            "proposal": None,
            "trace": [_trace("approval_boundary", "skipped", reason="非高风险动作")],
        }

    store: CopilotStore = config["configurable"]["store"]
    raw_key = state.get("idempotency_key") or hashlib.sha256(
        "|".join(
            [
                state["session_id"],
                state.get("order_id", ""),
                state.get("issue_type") or "",
                state["message"],
            ]
        ).encode("utf-8")
    ).hexdigest()
    key = raw_key[:128]
    payload = {
        "issue_type": state.get("issue_type"),
        "message": state["message"],
        "evidence_status": state.get("evidence_status"),
        "requires_human_approval": True,
        "agent_can_execute": False,
    }
    proposal, created = store.create_proposal(
        session_id=state["session_id"],
        order_id=state.get("order_id", ""),
        action_type="refund_or_compensation_review",
        idempotency_key=key,
        payload=payload,
    )
    return {
        "proposal": proposal,
        "trace": [
            _trace(
                "approval_boundary",
                "success",
                proposal_id=proposal["proposal_id"],
                created=created,
                agent_can_execute=False,
            )
        ],
    }


def _citation_lines(citations: list[dict[str, Any]]) -> str:
    if not citations:
        return ""
    lines = ["", "", "**政策依据**"]
    seen: set[str] = set()
    for citation in citations[:3]:
        title = citation.get("title", "售后政策")
        section = citation.get("section_title", "")
        label = f"{title} - {section}" if section else title
        if label in seen:
            continue
        seen.add(label)
        lines.append(f"- {label}")
    return "\n".join(lines)


def _order_answer(fact: dict[str, Any]) -> str:
    data = fact.get("data", {})
    order = data.get("order", {})
    shipment = data.get("shipment", {}) or {}
    order_status = order.get("order_status", "未知")
    delivery = shipment.get("delivery_status", "暂无物流")
    company = shipment.get("shipping_company", "")
    tracking = shipment.get("tracking_no", "")
    eta = shipment.get("estimated_delivery", "")

    lines = [
        f"订单 **{order.get('order_id', '')}** 当前状态为 **{order_status}**。",
        f"物流状态：**{delivery}**。",
    ]
    if company or tracking:
        lines.append(f"承运信息：{company or '未知承运商'}，运单号 {tracking or '暂无'}。")
    if eta:
        lines.append(f"预计送达：{eta}。")
    return "\n\n".join(lines)


def _ticket_answer(result: dict[str, Any]) -> str:
    tickets = result.get("data", {}).get("tickets", [])
    if not tickets:
        return "没有查询到匹配的售后工单，请补充工单号或订单号。"
    lines = [f"共查询到 **{len(tickets)}** 个售后工单："]
    for bundle in tickets[:3]:
        ticket = bundle.get("ticket", {})
        lines.append(
            f"- **{ticket.get('ticket_id', '')}**：{ticket.get('issue_type', '')}，"
            f"当前状态 **{ticket.get('status', '')}**，优先级 {ticket.get('priority', '')}。"
        )
    return "\n\n".join(lines)


def resolution_node(state: CopilotState) -> dict[str, Any]:
    evidence_status = state.get("evidence_status", "fallback_human")
    route = state["route"]

    if evidence_status == "needs_input":
        missing = "、".join(state.get("missing_information", [])) or "必要信息"
        answer = (
            f"为了继续处理，我还需要你补充：**{missing}**。"
            "提供后我会重新查询并校验结果。"
        )
        status = "needs_input"
    elif evidence_status == "needs_identity":
        answer = (
            "本次订单信息校验未通过。请提供正确的**手机号后四位**后再查询；"
            "在身份校验通过前，我不会展示订单或物流详情。"
        )
        status = "needs_identity"
    elif evidence_status == "abstain":
        answer = (
            "当前售后知识库没有检索到足够证据，因此我不能自行补写政策结论。"
            "你可以补充商品品类、售后类型或具体场景，我会重新检索；也可以转人工客服核实。"
        )
        status = "abstain"
    elif evidence_status == "fallback_human":
        reason = state.get("degraded_reason") or "关键事实或规则不可用。"
        answer = (
            f"当前链路已触发安全降级：{reason}"
            "该问题不会由模型自行作出退款或赔付承诺，建议转人工客服继续核实。"
        )
        status = "human_review"
    elif route == "general":
        answer = (
            "你好，我可以协助查询订单物流、售后政策、退款资格和工单进度。"
            "请提供订单号、工单号或具体售后场景。"
        )
        status = "completed"
    elif route == "order_query":
        answer = _order_answer(state.get("fact_result", {}))
        status = "completed"
    elif route == "ticket_query":
        answer = _ticket_answer(state.get("ticket_result", {}))
        status = "completed"
    elif route == "policy_query":
        policy = state.get("policy_result", {}).get("data", {})
        answer = policy.get("answer", "已检索到相关政策，请结合引用依据查看。")
        required_evidence = policy.get("required_evidence") or []
        processing_time = policy.get("processing_time") or ""
        if required_evidence:
            answer += "\n\n**常见所需凭证**：" + "、".join(required_evidence[:4])
        if processing_time:
            answer += f"\n\n**参考时效**：{processing_time}"
        status = "completed"
    else:
        fact = state.get("fact_result", {})
        eligibility = state.get("eligibility_result", {}).get("data", {})
        policy = state.get("policy_result", {}).get("data", {})
        order = fact.get("data", {}).get("order", {})
        eligible = eligibility.get("eligible")
        conclusion = "可以继续进入人工审核" if eligible else "当前条件下需要人工复核"
        answer = (
            f"订单 **{order.get('order_id', state.get('order_id', ''))}** 的"
            f"「{state.get('issue_type')}」诉求已完成事实与规则核查。\n\n"
            f"初步结论：**{conclusion}**。{eligibility.get('reason', '')}\n\n"
            f"政策说明：{policy.get('answer', '')}"
        )
        if state.get("proposal"):
            answer += (
                "\n\n该诉求涉及退款、退货、换货或赔付等高风险动作。"
                f"我已生成审批单 **{state['proposal']['proposal_id']}**，"
                "Agent 不会直接执行退款，必须由人工审批。"
            )
        status = "completed"

    citations = (
        state.get("policy_result", {}).get("data", {}).get("citations", [])
        if evidence_status == "sufficient"
        else []
    )
    if answer and citations and route != "order_query":
        answer += _citation_lines(citations)

    return {
        "answer": answer,
        "citations": citations,
        "status": status,
        "trace": [
            _trace(
                "resolution_agent",
                status,
                evidence_status=evidence_status,
                citations=len(citations),
            )
        ],
    }


def route_after_triage(state: CopilotState) -> str:
    if state["route"] in {"order_query", "ticket_query", "aftersale_resolution"}:
        if state.get("missing_information"):
            return "evidence"
        return "facts"
    if state["route"] == "policy_query":
        return "policy"
    return "evidence"


def route_after_facts(state: CopilotState) -> str:
    if state["route"] == "aftersale_resolution":
        return "policy"
    return "evidence"


def route_after_evidence(state: CopilotState) -> str:
    if state.get("evidence_status") == "sufficient" and state.get("proposal_needed"):
        return "proposal"
    return "resolution"


def build_copilot_graph() -> Any:
    workflow = StateGraph(CopilotState)
    workflow.add_node("triage", triage_node)
    workflow.add_node("facts", facts_node)
    workflow.add_node("policy", policy_node)
    workflow.add_node("evidence", evidence_node)
    workflow.add_node("proposal", proposal_node)
    workflow.add_node("resolution", resolution_node)

    workflow.set_entry_point("triage")
    workflow.add_conditional_edges(
        "triage",
        route_after_triage,
        {
            "facts": "facts",
            "policy": "policy",
            "evidence": "evidence",
        },
    )
    workflow.add_conditional_edges(
        "facts",
        route_after_facts,
        {
            "policy": "policy",
            "evidence": "evidence",
        },
    )
    workflow.add_edge("policy", "evidence")
    workflow.add_conditional_edges(
        "evidence",
        route_after_evidence,
        {
            "proposal": "proposal",
            "resolution": "resolution",
        },
    )
    workflow.add_edge("proposal", "resolution")
    workflow.add_edge("resolution", END)
    return workflow.compile()
