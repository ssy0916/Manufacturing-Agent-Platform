# 设计决策记录（ADR 摘要）

> 记录本项目在 Harness、Context Engineering、MCP、Skill 与安全边界上的关键取舍，便于面试/评审时解释「为什么这样拆」。每条包含：背景 → 决策 → 理由 → 代价与边界。

## 1. Harness 与纯 LangGraph 的边界

**背景**：项目已有 `create_agent` 专家 + Supervisor StateGraph，是否还需要一层自研 Harness？

**决策**：保留 LangGraph 负责「有状态决策」，在其外加一层很薄的 `HarnessRuntime`，统一生命周期、上下文、预算、轨迹与执行引擎路由。

| 关注点 | 归属 |
| --- | --- |
| 节点/边/条件跳转、Checkpointer、`interrupt()/resume` | LangGraph `StateGraph`（`LangGraphEngine`） |
| 开放式只读探索（ReAct 循环） | `NativeLoopEngine` |
| 选哪个引擎、步数/Token/超时预算、上下文装配、轨迹落库、Skill 解析与日志 | Harness（`runtime.py` / `dispatcher.py` / `context.py` / `budget.py` / `trajectory.py`） |

**理由**：

- 如果只有 LangGraph，每个入口都要重复写预算、轨迹、上下文和错误发射逻辑；换引擎（如 ReAct 探索）要另起一套。
- 如果只有自研循环，会丢掉 LangGraph 的 Checkpointer 与 `interrupt()/resume` 审批恢复能力。
- 两条引擎共享同一 `EngineContext`、权限矩阵与 SSE 事件协议，前端协议不随引擎变化。

**代价**：多一层抽象；因此把 Harness 保持「薄」——只做横切治理，不做业务决策。

## 2. Dispatcher：按任务特征路由，而非全量走一个引擎

**决策**（`agent/harness/dispatcher.py`）：优先级为「显式 `mode` > 全局配置 `HARNESS_DISPATCHER_MODE` > 启用 Skill → 固定 `langgraph` > SOP 关键词 → `langgraph` > 探索关键词 → `native` > 默认 `langgraph`」。

**理由**：

- 有写操作、审批挂起、补货建议、跨域协同的请求需要状态机与 Checkpointer，走 `LangGraphEngine`；
- 纯查询/统计类问题走 `NativeLoopEngine`（只暴露 `READ` 风险工具），步骤更少、时延更低；
- 语义不明时保守回退 `langgraph`，保证审批与审计链路不丢；
- 关键词路由是确定性的，`tests/test_harness_eval.py::test_eval_routing_accuracy` 可以在离线环境复现 100% 准确率，不依赖 LLM 路由调用。

**代价**：关键词表需要维护；后续可引入 LLM 路由或 embedding 路由，但应作为可评测的替换项，而非直接取代确定性基线。

## 3. Skill vs Tool vs Agent

| 概念 | 回答的问题 | 约束层 |
| --- | --- | --- |
| Tool | 「能调用什么原子能力」 | `ToolRegistry` + `TOOL_CAPABILITIES` + guard 审计 |
| Skill | 「一类业务任务按什么手册、用哪些工具、允许谁用、步数上限多少」 | `SKILL.md` frontmatter + `SkillRegistry` 校验 + `SkillRunner` 白名单 |
| Agent | 「谁来做推理与决策」 | 专家提示词 + 最小工具集 + 主管分派（上下文隔离） |

**决策**：Skill 不引入新的模型进程，也不是权限放大器。它是**任务级上下文 + 工具白名单 + 执行预算**的组合，复用同一 Harness：

- 独立执行：`SkillRunner` 只把 `SKILL.md` 声明的工具绑定给模型，模型伪造其他工具名会被白名单直接拒绝，合法工具仍经 `ToolRegistry.invoke → authorize_tool`；
- 对话内执行：`/agent/chat` 传 `skill` 时固定走 `LangGraphEngine`，把操作手册注入主管提示词，并把授权工具清单作为软约束提示给模型。
  - 为什么对话内不做工具硬裁剪：主管—专家子图与 16 个工具在阶段 1 已稳定，硬裁剪会改动专家绑定与既有 SSE 行为；因此把**硬白名单放在独立 `SkillRunner`**，对话路径先做上下文级接入，保持零回归。这是一个有意的阶段性取舍，后续可在 `EngineContext` 中下发工具白名单到专家绑定层。

## 4. Skill 为什么用 `SKILL.md` + 目录指纹热加载

**决策**：每个 Skill 一个目录 + `SKILL.md`（YAML frontmatter + Markdown 正文），`loader.py` 结构校验，`SkillRegistry` 二次校验工具是否注册且登记权限矩阵，按目录指纹（路径 + mtime + size）自动热更新，`SkillSpec` 不可变并带 `definition_hash`。

**理由**：

- 技能定义可随仓库版本管理、可 Review、可 diff，不需要额外数据库表；
- 目录名与 `name` 强一致、非法技能隔离并上报 `errors`，避免一个坏文件拖垮整个清单；
- 指纹热加载让新增/修改技能无需重启；不可变 `SkillSpec` 保证执行中的任务不受热更新影响；
- 关键词匹配（`match()`）确定性、可评测，不调用 LLM；后续可扩展语义匹配，但保留关键词作为可解释命中依据。

**代价**：目录 mtime 在极端文件系统上可能精度不足（每次 `refresh()` 同时比对 size，必要时可调用 `/reload` 强制刷新）；关键词匹配不等于语义理解，复杂问法可能需显式指定 `skill`。

## 5. Context Engineering 的四层治理

**决策**（`agent/harness/context.py` + `agents.py` + `agent/skills/` + `agent/rag/`）：

1. **会话上下文**：`ContextBudget` 保留最近 12 条原文、单条最多 2000 字符、更早历史折叠为最多 400 字符的确定性滚动摘要（字符近似 Token，不引入额外分词依赖）；
2. **任务上下文**：专家只接收主管改写的 query；启用 Skill 时追加 SKILL.md 操作手册与关联工具；
3. **领域规则上下文**：RAG 检索业务规则 Top-K（`RAG_TOP_K`）注入主管提示词，检索异常静默降级；
4. **能力与结果上下文**：主管只看到专家工具，NativeLoop 只看 `READ` 工具；工具结果限量摘要，主管只拿专家最终文本。

**理由**：不同类型上下文生命周期不同，混在一起会导致长会话膨胀或规则污染实时数据。分层后，每一层都可以独立评测与替换。

**边界**：滚动摘要是规则式截断，不做 LLM 摘要（为了确定性/零额外成本/可复现评测）；Token 使用字符近似而非真实 tokenizer。

## 6. MCP 只是协议，不是安全边界

**决策**：无论本地 `@tool`、远程 MCP 工具还是 SpringBoot `@Tool`，权限都由本侧 `TOOL_CAPABILITIES` 强制执行，未登记默认拒绝并写 `ai_tool_audit`。

**理由**：

- 远程 Server 的声明不可信（可能被替换、配置错误或版本漂移）；
- 协议切换不应让权限退化：`ToolRegistry.invoke` 对远程工具先 `authorize_tool`，SpringBoot 侧 `RequestContext.require()` 再二次校验，形成双重防线；
- 被拒绝的调用同样审计，且保留「尝试调用未登记工具」的记录，便于发现模型误路由或提示注入。

**边界**：FastMCP stdio 独立进程模式下的身份透传需要网关支持，当前默认在 FastAPI 进程内复用 `ContextVar` 身份，文档已说明该限制。

## 7. Human-in-the-loop：草稿 + 一次性令牌 + `interrupt()/resume`

**决策**：AI 写操作只允许 `DRAFT` 级草稿工具；草稿意图先发 `approval` SSE 帧并签发服务端一次性令牌，前端弹窗确认后携带 `confirmations + resume` 恢复，`approval_gate` 节点校验并核销令牌；过期、越权、重复确认一律拒绝；取消置为已取消状态。

**理由**：

- 提示词无法作为安全边界，模型可能被注入或误解；
- 令牌由服务端签发并绑定用户、能力、载荷哈希与有效期，模型无法在回答中伪造；
- 即使令牌校验通过，草稿业务层仍只创建 `status=0` 单据，库存变更仍走人工审核/执行接口；
- `LangGraph` 的 Checkpointer 让挂起与恢复可跨连接持久化，SSE 不必保持连接等待用户点击。

**代价**：前端需要维护确认弹窗状态与 `confirmations` 传递；测试需覆盖令牌核销、重复确认与取消路径（已有 `tests/test_approval_flow.py`、`tests/test_langgraph_flow.py`）。

## 8. 数据库与迁移策略

**决策**：

- 业务表由 Alembic 管理（`0001` 基线 + `0002` 自动化域）；AI 平台表（`ai_task`、`ai_execution_step`、`ai_trajectory`、`ai_tool_audit`、`ai_skill_execution` 等）由 `core/ai_platform_db.py::ensure_ai_platform_tables()` 幂等建表，不改 Alembic 基线；
- 默认 `BACKEND_MODE=local` 使用 SQLite（WAL + `BEGIN IMMEDIATE` + 只读引擎/Session）；生产可按域切流到 SpringBoot + PostgreSQL，写请求永不降级，避免双写；
- 配置只来自 `fastapi/.env`（`.env.example` 为模板，真实密钥不入库）。

**理由**：本地零依赖可运行、演示与测试稳定；老库升级只增不删；AI 平台表与业务表同库便于按 `user_id` 审计隔离，同时保留后续迁到 PostgreSQL `ai_platform` schema 的路径。

## 9. 已识别的权衡与后续方向

| 项 | 现状 | 后续 |
| --- | --- | --- |
| Skill 语义匹配 | 关键词确定性匹配 | 在保留关键词回退的前提下增加 embedding 语义召回 |
| 对话内 Skill 工具约束 | 上下文注入（软约束），硬白名单在 `SkillRunner` | 将允许工具清单下发到专家绑定层，实现对话路径硬约束 |
| Skill 组合编排 | 单 Skill 执行 | Skill 间依赖/串联与评测集（多 Skill 选择准确率） |
| 上下文估算 | 字符近似 Token | 接入模型 tokenizer 与真实 token 预算 |
| 真实 PG 压测 | 脚本 `scripts/pg_concurrency_benchmark.py` 已提供，开发机未实跑 | 在 Docker/CI 环境执行并公开报告 |
| 前端 Skill 面板 | 目前通过接口与既有工作台使用 | 增加 Skill 列表、执行记录与评测可视化页面 |
