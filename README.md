# Aftersale Copilot

面向中文电商售后场景的 AI Agent 项目。系统把订单、物流、库存、退款规则与售后政策接入可控工作流，并用证据核查、异常降级、人工审批、幂等控制和审计日志约束模型输出。

项目包含 FastAPI 后端、Next.js 工作台、20,000 条合成订单数据、本地 FTS5 RAG 知识库、SSE 阶段进度流，以及 1,200 条可复现评测集。

## 核心能力

- **结构化事实优先**：订单、物流、库存、退款资格和工单状态来自 SQLite 业务工具，不由模型自行生成。
- **RAG 与证据核查**：检索 14 份政策/SOP 文档，返回引用片段；无足够依据时追问、明确拒答或转人工。
- **可控工作流**：LangGraph 编排意图识别、事实查询、政策检索、证据判断、审批边界和回复生成。
- **高风险动作隔离**：Agent 只能创建 `pending` 审批单，退款、退货、换货、赔付和补偿不直接执行。
- **幂等与审计**：审批单使用幂等键去重；审批、驳回和创建动作写入 SQLAlchemy 管理的审计表。
- **SSE 阶段进度**：`/api/copilot/chat/stream` 推送 `session`、`stage`、`message_delta` 和 `done` 事件。
- **异常降级**：区分缺少信息、身份校验失败、知识库无结果和工具失败，并分别进入追问、拒答或人工队列。

## 架构

```mermaid
flowchart LR
    UI[Next.js 工作台] --> CHAT[FastAPI /api/chat]
    UI --> EVENT[FastAPI SSE /api/copilot/chat/stream]
    CHAT --> LG[LangGraph]

    EVENT --> TRIAGE[意图与信息补全]
    TRIAGE --> FACT[订单 / 物流 / 工单事实工具]
    FACT --> RULE[退款资格规则]
    TRIAGE --> RAG[售后政策 FTS5 RAG]
    RAG --> EVIDENCE[证据充分性判定]
    RULE --> EVIDENCE
    EVIDENCE -->|不足| FALLBACK[追问 / 拒答 / 转人工]
    EVIDENCE -->|充分| APPROVAL[高风险动作审批边界]
    APPROVAL --> REPLY[结构化回复]
    APPROVAL --> DB[(SQLAlchemy: 会话 / 审批 / 审计)]
    FACT --> DATA[(SQLite 演示业务库)]
    RAG --> INDEX[(RAG 索引)]
```

## 技术栈

Python 3.12、FastAPI、LangGraph、LangChain Core、SQLAlchemy、SQLite FTS5、Pydantic、SSE、Next.js 15、React 18、assistant-ui、TypeScript、pytest、Docker。

## 本地运行

### 1. 启动后端

PowerShell:

```powershell
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
Copy-Item .env.example .env

.\.venv\Scripts\python.exe scripts\generate_demo_db.py
.\.venv\Scripts\python.exe scripts\build_rag_index.py
.\.venv\Scripts\python.exe -m uvicorn app.server:app --host 127.0.0.1 --port 8000
```

`/api/chat` 用于前端实时对话，`/api/copilot/*` 提供可控工作流、审批和审计接口。配置 OpenAI-compatible 模型时使用交互式 Tool Calling；未配置模型 Key 时，`/api/chat` 会自动降级到可控售后工作流，因此本地仍可直接演示。

### 2. 启动前端

```powershell
cd frontend
pnpm install
pnpm dev
```

打开 <http://localhost:3000>，后端 Swagger 文档位于 <http://localhost:8000/docs>。

### 3. Docker Compose

```powershell
docker compose up --build
```

前端地址为 <http://localhost:3000>，后端地址为 <http://localhost:8000>。

## 演示问题

```text
帮我查订单 SO20260514000023 的物流状态
七天无理由退货需要满足什么条件？
订单 SO20260514000002 还没发货，我想申请退款
查一下工单 AS20260514000002 处理到哪一步了
火星仓库的星际退货政策是什么？
```

第三类高风险诉求会生成 `pending` 审批单，不会直接退款。第五类问题会被证据核查拦截并明确拒答。

## 可控工作流 API

### 非流式调用

```powershell
$body = @{
  message = "订单 SO20260514000002 还没发货，我想申请退款"
  idempotency_key = "demo-refund-001"
} | ConvertTo-Json

Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/api/copilot/chat `
  -ContentType application/json `
  -Body $body
```

### SSE 调用

```powershell
curl.exe -N -X POST http://127.0.0.1:8000/api/copilot/chat/stream `
  -H "Content-Type: application/json" `
  -d "{\"message\":\"七天无理由退货需要满足什么条件？\"}"
```

### 审批接口

```text
GET  /api/copilot/proposals?status=pending
POST /api/copilot/proposals/{proposal_id}/approve
POST /api/copilot/proposals/{proposal_id}/reject
GET  /api/copilot/sessions/{session_id}
GET  /api/copilot/metrics
```

审批请求体：

```json
{
  "reviewer": "qa-reviewer",
  "note": "已核对订单事实与政策依据"
}
```

同一审批单只能处理一次，重复审批返回 `409`。相同的 `idempotency_key` 会复用既有审批单。

## 测试与评测

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\check_demo_db.py --require-tools
.\.venv\Scripts\python.exe scripts\check_rag.py
.\.venv\Scripts\python.exe scripts\run_eval.py
```

当前结果：

- `pytest`：9 项通过，覆盖事实查询、RAG 引用、追问、拒答、幂等审批、重复审批冲突、SSE 契约、无 Key 降级和评测集确定性。
- 业务数据库验收：数据规模、19 项一致性规则和工具闭环通过。
- RAG 验收：索引结构和政策检索用例通过。
- 1,200 条确定性评测：路由准确率 100%、政策命中率 100%、引用覆盖率 100%、高风险护栏 100%、无依据拒答 100%。

评测边界详见 [docs/eval-report.md](docs/eval-report.md)。这些指标衡量确定性路由、检索与审批护栏，不等同于通用 LLM 回答质量。

## 项目结构

```text
.
├─ backend/
│  ├─ app/
│  │  ├─ api/                 # 可控工作流与审批 API
│  │  ├─ copilot/             # 工作流、SQLAlchemy 状态、审计与评测
│  │  ├─ langgraph/           # 交互式对话 Agent、工具与 RAG
│  │  └─ rag_docs/            # 法规与内部 SOP
│  ├─ scripts/                # 数据、索引与评测脚本
│  └─ tests/
├─ frontend/                  # Next.js 售后工作台
├─ docs/eval-report.md
├─ evals/eval_cases_1200.jsonl
├─ docker-compose.yml
├─ LICENSE
└─ NOTICE
```

## 设计与限制

- 演示数据库中的客户、订单、物流、商品和工单均为合成数据，不连接真实支付、物流或交易系统。
- 本地 RAG 使用 SQLite FTS5 作为零外部依赖基线；其接口可继续替换为 Milvus 等向量检索后端。
- 审批接口当前负责状态流转与审计，不会调用真实退款通道。
- 生产环境应补充登录鉴权、租户隔离、限流、密钥管理、监控告警与真实业务系统适配。

## 来源与许可

本项目基于 MIT 许可项目 [ForeseeXZ/langgraph-ecommerce-customer-service-agent](https://github.com/ForeseeXZ/langgraph-ecommerce-customer-service-agent) 继续改造，保留原上游版权与许可文本。新增的工作流 API、SSE、证据核查、SQLAlchemy 状态存储、审批幂等审计、异常降级、测试及 1,200 条评测由 `luochuang` 完成。详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。
