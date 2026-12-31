# 系统架构说明

> 本文说明 Manufacturing Agent Platform 的分层结构、一次请求的完整链路，以及 Harness / 多 Agent / MCP / Skill / 人机闭环的工程边界。业务侧的完整接口清单见根目录 [README.md](../README.md)。

## 1. 总体分层

```mermaid
flowchart TB
    subgraph Client["客户端"]
        VUE["Vue 3 工作台<br/>SSE 时间线 / 草稿确认弹窗 / AI 自动化"]
    end

    subgraph Gateway["FastAPI 接入层（fastapi/main.py）"]
        CORS["CORS"]
        AUTH["JWT 鉴权 + RBAC<br/>/wms 写操作仅 admin"]
        ROUTE["按域切流中间件<br/>domain_routing → 防腐层"]
        R1["routers/agent.py"]
        R2["routers/skills.py"]
        R3["routers/observability.py / rag.py / document.py"]
        R4["业务路由 /wms/* · /agent/inquiry · /agent/wecom · /trade"]
    end

    subgraph Agent["Agent 工程层（fastapi/agent/）"]
        HARNESS["HarnessRuntime<br/>lifecycle · context · budget · trajectory"]
        DISPATCH["RuntimeDispatcher<br/>langgraph | native"]
        LG["LangGraphEngine<br/>StateGraph: plan → supervise → approval_gate → finalize"]
        NL["NativeLoopEngine<br/>轻量 ReAct 循环"]
        SKILLS["SkillRegistry / SkillRunner<br/>SKILL.md · 白名单 · 评测日志"]
        MCPREG["ToolRegistry<br/>16 本地 @tool + 6 远程 MCP 工具"]
        RAG["RAG 知识库<br/>IDF 哈希 / 远程 Embeddings"]
        OCR["OCR / PDF 解析 / 结构化提取"]
    end

    subgraph Backend["业务后端（springboot/）"]
        SB["SpringBoot 3.5<br/>唯一库存服务 · 采购 / 生产 / 贸易"]
        MCP["Spring AI MCP Server<br/>Streamable HTTP"]
    end

    subgraph Data["数据层"]
        SQLITE[("SQLite<br/>wms.db / ai_checkpoint.db / ai_rag.db")]
        PG[("PostgreSQL 16<br/>五 schema 业务真相源")]
    end

    VUE --> CORS --> AUTH --> ROUTE --> R1 & R2 & R3 & R4
    R1 --> HARNESS
    R2 --> SKILLS
    SKILLS --> MCPREG
    HARNESS --> DISPATCH --> LG & NL
    LG --> MCPREG
    NL --> MCPREG
    HARNESS --> RAG
    R4 --> OCR
    MCPREG -->|本地 @tool| SQLITE
    MCPREG -->|防腐层 call_domain| SB
    SB --> PG
    SB --- MCP
    MCP -.->|RemoteMcpClient| MCPREG
    R4 --> SQLITE
```

核心原则：

1. **业务系统是验证场景，Agent 工程是主体**：仓储/采购/生产流程提供真实工具、权限边界与人工审批场景，用来验证 Harness、Context Engineering、MCP 与 Skill 体系。
2. **协议不降低安全等级**：本地 `@tool`、远程 MCP 工具、Skill 声明的工具，全部汇入 `ToolRegistry`，共用 `agent/permissions.py` 的 `TOOL_CAPABILITIES` 与 `ai_tool_audit` 审计。
3. **AI 写边界**：AI 最多创建 `status=0` 草稿；审核、执行、改库存等高风险动作不注册为 AI 工具，必须走人工业务接口。
4. **默认零依赖可运行**：本地模式使用 SQLite 单文件库；生产可通过按域切流把仓储/采购/生产切到 SpringBoot + PostgreSQL。

## 2. 一次 `/agent/chat` 请求的链路

```mermaid
sequenceDiagram
    autonumber
    participant C as 客户端(Vue)
    participant API as routers/agent.py
    participant RT as HarnessRuntime
    participant SK as SkillRegistry
    participant CTX as ContextEngine
    participant DP as RuntimeDispatcher
    participant LG as LangGraphEngine
    participant G as Supervisor StateGraph
    participant TR as ToolRegistry
    participant SSE as SSE 事件流

    C->>API: POST /agent/chat {sessionId, message, skill?}
    API->>API: JWT → 实时角色；会话归属校验；落库 user 消息
    API->>RT: stream_chat(...) 后台 Task
    RT->>SK: skill 存在时解析 + 角色校验
    alt 技能不存在 / 无权限
        RT-->>SSE: error 帧（越权写 denied 日志）
    end
    RT->>CTX: 历史预算 + 滚动摘要 + 构造 messages
    RT->>DP: select(question, mode, skill)
    DP-->>RT: skill 指定 → 固定 LANGGRAPH；否则按特征路由
    RT->>LG: run(EngineContext)
    LG->>G: StateGraph.ainvoke(question/history, thread_id=sessionId)
    G->>G: plan → supervise（主管 + 专家子图）
    G->>TR: 工具调用（guard 鉴权 + 审计）
    G-->>SSE: step / token 帧
    G-->>SSE: approval 帧（草稿需人工确认时 interrupt 挂起）
    RT->>RT: trajectory.persist + ai_skill_execution（如有 skill）
    SSE-->>C: done 帧（engine / traceId / skill?）
```

要点：

- `stream_chat` 只负责 HTTP/SSE：每轮独立的 `asyncio.Queue`、seq 编号、帧编码、超时/步数兜底与聊天记录落库；执行全部委托 `HarnessRuntime.run`。
- 专家内部事件（接手、工具开始/完成、回交）由 `agents.py` 的专家包装工具冒泡到同一队列，前端看到统一时间线。
- 消息历史只取 `user/assistant` 文本，不把历史工具轨迹重新塞回模型上下文；`ContextEngine` 对大历史做预算与滚动摘要。

## 3. Agent Harness

| 模块 | 文件 | 职责 |
| --- | --- | --- |
| Runtime | `agent/harness/runtime.py` | 统一入口：解析可选 Skill、构造预算/轨迹/上下文、选择引擎、落库任务与轨迹、发 `end` 哨兵 |
| Dispatcher | `agent/harness/dispatcher.py` | 路由：显式 `mode` > 全局配置 > Skill 固定 SOP > 任务特征（SOP 关键词 → LangGraph，探索关键词 → NativeLoop） |
| Engines | `agent/harness/engines/` | `LangGraphEngine`（状态机 + Checkpointer + 审批挂起）与 `NativeLoopEngine`（只读探索 ReAct）共享同一 `EngineContext` |
| Lifecycle | `agent/harness/lifecycle.py` | 生命周期阶段与统一事件发射（`emit_step/token/error/end`） |
| Context | `agent/harness/context.py` | 历史消息预算、滚动摘要、`build_messages` |
| Budget | `agent/harness/budget.py` | 步数 / Token / 绝对超时预算（`BudgetGuard`） |
| Trajectory | `agent/harness/trajectory.py` | 节点轨迹、步骤落库、成功工具去重列表（`tools_used`）、`ai_task` / `ai_trajectory` 持久化 |

`HarnessRuntime.run` 的关键取舍：**Harness 管「怎么跑」（生命周期、预算、上下文、轨迹、权限），引擎管「怎么决策」（StateGraph 或 ReAct 循环），Dispatcher 管「用哪条链路」**。详细边界见 [DESIGN_DECISIONS.md](DESIGN_DECISIONS.md)。

## 4. 多 Agent 协同

- **调度主管 `main_agent`**：理解意图、分派专家、整合最终答复；没有业务数据工具，只能调用专家包装工具。
- **4 位仓储专家**（`agent/agents.py`）：
  - `inventory_agent`：商品搜索 / 实时库存 / 库存流水 / 仓库结构；
  - `order_agent`：单据查询与 `create_stock_in_draft` / `create_stock_out_draft` 两个草稿写工具；
  - `analysis_agent`：低库存预警、补货建议；
  - `stats_agent`：趋势、仓库分布、单据状态、库存结构统计。
- **企业协同主管 `enterprise_supervisor`**（`agent/domain/enterprise_supervisor.py`）：跨域编排「库存不足 → 采购补货建议 → 生产计划影响」，入口 `POST /agent/enterprise/analyze`。
- **采购/生产域专家**：`procurement_agent`、`production_agent` 通过 6 个远程 MCP 工具经防腐层调用 SpringBoot。

上下文隔离：主管持有会话历史，专家只收到主管改写后的 `query`，只看到自己的最小工具集；主管只拿到专家最终摘要。这是「按角色提供最小必要上下文」的实现。

## 5. MCP 工具体系

- **ToolRegistry**（`agent/mcp/registry.py`）：把本地 `@tool` 与远程 MCP 工具统一为 `ToolSpec`（`source=local|mcp`、`server`、`capability`、`risk`、`confirmation_required`、`input_schema`）。权限始终取 `TOOL_CAPABILITIES`，远程工具不能自定义风险级别。
- **LocalMcpClient**：进程内直调 `ToolRegistry`，零网络开销。
- **RemoteMcpClient**（`agent/mcp/client.py`）：官方 Python MCP SDK Streamable HTTP，`list_tools()` 动态发现并注册，`call_tool()` 执行前先 `authorize_tool`。
- **本地 AI 侧 MCP Server**（`agent/mcp/local_server.py`，FastMCP）：暴露 `recognize_document`、`query_low_stock`、`stats_inventory_structure` 等 AI 侧能力，不提供审核/执行/改库存。
- **业务侧 MCP Server**（`springboot/.../mcp/McpTools.java`，Spring AI `@Tool`）：`queryInventory`、`queryLowStock`、`queryStockDocuments`、`createStockInDraft`、`suggestPurchase`、`queryPurchaseOrders`、`queryProductionOrders`、`queryCapacityAdvice`、`createPurchaseOrderDraft`、`createProductionOrderDraft`；每个工具入口执行 `RequestContext.require()`，写操作只建草稿。
- **跨域远程工具目录**（`agent/domain/catalog.py`）：6 个 `ToolSpec(source="mcp", server="springboot")` 经防腐层 `call_domain` 调用 SpringBoot REST，权限矩阵与确认令牌与本地工具一致。

## 6. Skill 工程化体系

```mermaid
flowchart LR
    U["用户问题 / /agent/chat skill=..."] --> SKR["SkillRegistry<br/>发现 · 校验 · 热加载 · 匹配 · 角色权限"]
    MD["SKILL.md<br/>frontmatter + 手册正文"] --> SKR
    SKR --> RUN["SkillRunner / 主管 Prompt 注入"]
    RUN --> BIND["作用域工具绑定<br/>本地 @tool + 远程 MCP 工具"]
    BIND --> TR["ToolRegistry<br/>authorize_tool + ai_tool_audit"]
    TR --> LOG["ai_skill_execution<br/>状态 · 工具 · 步数 · 耗时"]
    LOG --> EVAL["/agent/skills/eval/summary<br/>成功率 · 平均耗时 · 工具使用"]
```

- **发现**：`loader.py` 扫描 `agent/skills/builtin/*/SKILL.md` 与 `SKILLS_DIR` 配置的自定义目录；目录名必须等于 `name`；frontmatter 必填 `name/title/description/tools`，可选 `version/keywords/allowed_roles/max_steps/tags`。
- **校验**：`SkillRegistry._validate_tools` 要求每个声明工具在 `ToolRegistry` 已注册且登记于 `TOOL_CAPABILITIES`；失败的技能不加载并出现在 `errors` 中。
- **热加载**：目录指纹（路径 + mtime + size）变化时 `refresh()` 自动整表替换；`POST /agent/skills/reload` 强制重扫。`SkillSpec` 不可变并带 `definition_hash`。
- **执行**：
  - 独立入口 `POST /agent/skills/{name}/run` → `SkillRunner`：角色校验 → 只绑定白名单工具 → ReAct 循环（`BudgetGuard(max_steps)`）→ 每次调用经 `ToolRegistry.invoke` 强制鉴权 → 写 `ai_skill_execution`；
  - 对话入口 `POST /agent/chat {skill: "..."}`：固定路由 `LangGraphEngine`，将 SKILL.md 操作手册与关联工具注入主管提示词，`done` 帧返回 `skill`，执行结果同样写入 `ai_skill_execution`。
- **评测**：`evaluation.py` 聚合 `status ∈ {done,error,denied}`、成功率、平均耗时、平均步数与工具使用分布。

## 7. Context Engineering 与持久化

| 层次 | 实现 | 说明 |
| --- | --- | --- |
| 会话记忆 | `chat_session` / `chat_message` + `ContextEngine` | 多轮 user/assistant 历史；历史超预算时保留最近消息并生成滚动摘要 |
| 任务级上下文 | Skill 注入（`agents._build_main_prompt`） | SKILL.md 操作手册 + 关联工具清单，仅在本轮启用 skill 时追加 |
| 领域规则 | `agent/rag/` | 内置业务规则知识块，IDF 哈希本地向量（离线零依赖）+ 远程 Embeddings 自动回退；主管按问题检索 Top-K 注入 |
| 执行状态 | LangGraph Checkpointer | `AsyncSqliteSaver` / `AsyncPostgresSaver` 可插拔（`CHECKPOINT_BACKEND`），`thread_id=sessionId` 支持 `interrupt()/resume` 断点恢复与审批 |
| 轨迹与评测 | `ai_task` / `ai_execution_step` / `ai_trajectory` / `ai_tool_audit` / `ai_skill_execution` | 由 `core/ai_platform_db.py` 幂等建表，不改 Alembic 基线；SQLite 主库短事务写入 |

## 8. Human-in-the-loop 安全执行

1. **工具层**：`agent/tools/__init__.py::guard` 在每个本地工具执行前调用 `authorize_tool`；远程 MCP 工具在 `ToolRegistry.invoke` 显式调用；未登记工具默认拒绝并审计。
2. **权限矩阵**：`READ`（admin/user 只读）、`DRAFT`（仅 admin 且需确认令牌）、`HIGH`（审核/执行/删除/改库存/改角色，不注册为工具，`FORBIDDEN_AI_ACTIONS` 常量与测试静态断言）。
3. **审批闭环**：草稿意图触发 `approval` SSE 帧（含服务端签发的一次性令牌、草稿摘要、风险提示、过期时间）→ 前端 `DraftApprovalDialog.vue` 展示 → 确认/取消后携带 `confirmations + resume` 恢复 → `approval_gate` 节点用 `validate_confirm_tokens` 校验归属与有效期并核销令牌；过期/越权/重复确认一律拒绝。
4. **双重防线**：即使草稿工具被调用，业务层也只创建 `status=0` 草稿，不直接改库存。

## 9. 跨端与业务域

- **按域切流**（`core/domain_routing.py` / `remote_contract.py` / `routing_dispatcher.py` / `backend_adapter.py`）：`BACKEND_MODE=local`（默认）走本地 SQLite；`remote` + `BACKEND_REMOTE_DOMAINS` 将指定域经防腐层翻译为 SpringBoot 路径/字段并透传 JWT 与 `X-Request-ID`；写请求不降级，避免双写。
- **SQLite 本地业务**：唯一库存服务 `core/stock_service.py` / `core/stock.py`，条件更新 + `BEGIN IMMEDIATE` + 幂等 request_id + 乐观锁 version。
- **SpringBoot 业务真相源**：`common / security / system / audit / document / warehouse / procurement / production / mcp / trade` 分域，Flyway 五 schema 基线 + `V2__mro_trade.sql`；唯一库存服务以条件 UPDATE + 乐观锁 + request_id 幂等 + 同事务流水/审计实现。
- **企微 AI 自动化**：`core/wecom.py`（回调验签 + AES 解密 + 开放 API）、`agent/document_parser.py`（PDF/图片/文本解析 + 大模型/规则结构化提取）、`core/automation.py`、`routers/wecom.py|inquiry.py|trade.py`、`models/automation.py`。

## 10. 可观测性与评测

- `GET /agent/observability/summary`：任务成功率、引擎分布、步骤耗时、工具调用审计与拒绝数、预算使用；
- `GET /agent/observability/traces/{trace_id}`：单轮轨迹与步骤时间线复现；
- `GET /agent/skills/eval/summary`、`/{name}/stats`、`/executions`：Skill 成功率、平均耗时/步数、工具使用与执行日志；
- 测试内评测：`tests/test_harness_eval.py`（路由准确率、工具参数正确率、预算与摘要、双引擎 SSE 协议一致性、MCP 双轨权限）、`tests/test_skill_layer.py`（Skill 发现/校验/热加载/权限/白名单/评测/API/chat 接入）。

## 11. 关键文件索引

| 主题 | 文件 |
| --- | --- |
| FastAPI 入口 / 中间件 | `fastapi/main.py` |
| Harness | `fastapi/agent/harness/` |
| 多 Agent 组装 | `fastapi/agent/agents.py`、`fastapi/agent/registry.py` |
| LangGraph 状态机 | `fastapi/agent/graphs/supervisor_graph.py`、`checkpointer.py` |
| MCP | `fastapi/agent/mcp/`、`fastapi/agent/domain/catalog.py`、`springboot/.../mcp/McpTools.java` |
| Skill | `fastapi/agent/skills/`、`fastapi/routers/skills.py` |
| 权限与确认 | `fastapi/agent/permissions.py`、`fastapi/core/approval.py`、`fastapi/core/ai_confirm.py` |
| RAG / OCR | `fastapi/agent/rag/`、`fastapi/agent/ocr.py`、`fastapi/agent/document_parser.py` |
| 企微与自动化 | `fastapi/core/wecom.py`、`fastapi/core/automation.py`、`fastapi/routers/wecom.py`、`inquiry.py`、`trade.py` |
| 测试 | `fastapi/tests/`、`springboot/src/test/` |
