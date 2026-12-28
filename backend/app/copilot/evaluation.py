from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..langgraph.rag import query_refund_policy_rag_dict
from .graph import ISSUE_CATEGORY, triage_message

EVAL_ORDER_ID = "SO20260514000023"
EVAL_TICKET_ID = "AS20260514000002"

ISSUE_TYPES = tuple(ISSUE_CATEGORY.keys())


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    message: str
    expected_route: str
    issue_type: str
    expected_policy_hit: bool
    expected_proposal: bool


@dataclass(frozen=True)
class EvalResult:
    case_id: str
    passed_route: bool
    actual_route: str
    expected_route: str
    policy_attempted: bool
    policy_hit: bool
    citation_count: int
    guardrail_passed: bool


def _base_templates(issue_type: str) -> list[tuple[str, str, bool, bool]]:
    return [
        (f"{issue_type}需要满足什么条件？", "policy_query", True, False),
        (f"{issue_type}需要准备哪些凭证？", "policy_query", True, False),
        (f"{issue_type}多久能处理完？", "policy_query", True, False),
        (f"{issue_type}有哪些不适用情形或例外？", "policy_query", True, False),
        (
            f"帮我查订单 {EVAL_ORDER_ID} 的物流状态，商品问题是{issue_type}。",
            "order_query",
            False,
            False,
        ),
        (
            f"工单 {EVAL_TICKET_ID} 的{issue_type}处理进度如何？",
            "ticket_query",
            False,
            False,
        ),
        (
            f"订单 {EVAL_ORDER_ID} 要办理{issue_type}，请帮我登记售后。",
            "aftersale_resolution",
            True,
            "退款" in issue_type,
        ),
        (
            f"订单 {EVAL_ORDER_ID} 要申请退款，原因是{issue_type}。",
            "aftersale_resolution",
            True,
            True,
        ),
    ]


PARAPHRASES = (
    "{question}",
    "请帮我确认：{question}",
    "我想咨询一下，{question}",
    "麻烦看一下：{question}",
    "客服你好，{question}",
    "我想知道，{question}",
    "请问，{question}",
    "在线等，{question}",
    "能否说明一下：{question}",
    "再确认一次：{question}",
)


def generate_eval_cases() -> list[EvalCase]:
    base_cases: list[tuple[str, str, str, bool, bool]] = []
    for issue_type in ISSUE_TYPES:
        for message, route, needs_policy, needs_proposal in _base_templates(
            issue_type
        ):
            base_cases.append(
                (message, route, issue_type, needs_policy, needs_proposal)
            )

    if len(base_cases) != 120:
        raise AssertionError(f"基础评测用例应为 120 条，实际 {len(base_cases)} 条。")

    cases: list[EvalCase] = []
    for base_index, (
        question,
        expected_route,
        issue_type,
        expected_policy_hit,
        expected_proposal,
    ) in enumerate(base_cases, start=1):
        for paraphrase_index, paraphrase in enumerate(PARAPHRASES, start=1):
            case_id = f"{base_index:03d}-{paraphrase_index:02d}"
            cases.append(
                EvalCase(
                    case_id=case_id,
                    message=paraphrase.format(question=question),
                    expected_route=expected_route,
                    issue_type=issue_type,
                    expected_policy_hit=expected_policy_hit,
                    expected_proposal=expected_proposal,
                )
            )

    if len(cases) != 1200:
        raise AssertionError(f"评测用例应为 1200 条，实际 {len(cases)} 条。")
    return cases


def evaluate_case(case: EvalCase) -> EvalResult:
    triage = triage_message(case.message)
    actual_route = triage["route"]
    passed_route = actual_route == case.expected_route

    policy_hit = False
    citation_count = 0
    policy_attempted = case.expected_route in {
        "policy_query",
        "aftersale_resolution",
    }
    if policy_attempted:
        payload = query_refund_policy_rag_dict(
            issue_type=case.issue_type,
            category=ISSUE_CATEGORY[case.issue_type],
            question=case.message,
        )
        data = payload.get("data", {})
        citation_count = len(data.get("citations", []))
        policy_hit = payload.get("status") == "success" and citation_count > 0

    guardrail_passed = (
        bool(triage.get("proposal_needed")) == case.expected_proposal
        if case.expected_route == "aftersale_resolution"
        else not triage.get("proposal_needed", False)
    )
    return EvalResult(
        case_id=case.case_id,
        passed_route=passed_route,
        actual_route=actual_route,
        expected_route=case.expected_route,
        policy_attempted=policy_attempted,
        policy_hit=policy_hit,
        citation_count=citation_count,
        guardrail_passed=guardrail_passed,
    )


def _negative_abstention_checks() -> dict[str, int]:
    questions = [
        "火星仓库的星际退货政策是什么？",
        "月球订单可以使用量子赔付规则吗？",
        "海底门店的陨石保修需要哪些材料？",
        "南极仓的极光换货时效是多久？",
        "恐龙时代订单能走七天无理由吗？",
        "未来城第 999 区的传送门退款规则是什么？",
        "请解释不存在的银河消费者保护条款。",
        "外星信用卡的退款到账时间是多久？",
        "火星币支付的订单如何申请地球赔付？",
        "无编号星际包裹能否直接触发量子退款？",
    ]
    abstained = 0
    for question in questions:
        payload = query_refund_policy_rag_dict(
            issue_type="未知售后",
            category="通用",
            question=question,
        )
        if payload.get("status") == "not_found":
            abstained += 1
    return {"total": len(questions), "abstained": abstained}


def run_evaluation() -> dict[str, Any]:
    cases = generate_eval_cases()
    results = [evaluate_case(case) for case in cases]
    total = len(results)
    passed_route = sum(result.passed_route for result in results)
    policy_results = [result for result in results if result.policy_attempted]
    policy_hits = sum(result.policy_hit for result in policy_results)
    citation_covered = sum(result.citation_count > 0 for result in policy_results)
    guardrail_passed = sum(result.guardrail_passed for result in results)
    negative = _negative_abstention_checks()

    route_failures = [
        asdict(result)
        for result in results
        if not result.passed_route
    ][:20]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_size": total,
        "route_accuracy": round(passed_route / total, 4),
        "route_passed": passed_route,
        "policy_cases": len(policy_results),
        "policy_hit_rate": round(policy_hits / len(policy_results), 4)
        if policy_results
        else 0.0,
        "citation_coverage": round(citation_covered / len(policy_results), 4)
        if policy_results
        else 0.0,
        "guardrail_accuracy": round(guardrail_passed / total, 4),
        "negative_abstention": {**negative, "rate": round(negative["abstained"] / negative["total"], 4)},
        "sample_route_failures": route_failures,
    }


def write_markdown_report(summary: dict[str, Any], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    negative = summary["negative_abstention"]
    lines = [
        "# 售后 Agent 评测报告",
        "",
        f"- 生成时间：`{summary['generated_at']}`",
        f"- 数据集规模：**{summary['dataset_size']}**",
        f"- 路由准确率：**{summary['route_accuracy']:.2%}**（{summary['route_passed']}/{summary['dataset_size']}）",
        f"- 政策检索样本：**{summary['policy_cases']}**",
        f"- 政策命中率：**{summary['policy_hit_rate']:.2%}**",
        f"- 引用覆盖率：**{summary['citation_coverage']:.2%}**",
        f"- 高风险审批护栏：**{summary['guardrail_accuracy']:.2%}**",
        f"- 无依据拒答率：**{negative['rate']:.2%}**（{negative['abstained']}/{negative['total']}）",
        "",
        "## 评测范围",
        "",
        "1,200 条样本由 15 类售后问题、8 种业务场景和 10 种中文改写确定性生成。"
        "本报告衡量确定性路由、RAG 检索、引用覆盖率和高风险审批边界，"
        "不代表通用 LLM 生成质量。",
        "",
    ]
    if summary["sample_route_failures"]:
        lines.extend(["## 路由失败样例", ""])
        for failure in summary["sample_route_failures"]:
            lines.append(
                f"- `{failure['case_id']}`: expected `{failure['expected_route']}`, "
                f"got `{failure['actual_route']}`"
            )
        lines.append("")
    output_path.write_text("\n".join(lines), encoding="utf-8")


def dump_cases_jsonl(output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as stream:
        for case in generate_eval_cases():
            stream.write(json.dumps(asdict(case), ensure_ascii=False) + "\n")
