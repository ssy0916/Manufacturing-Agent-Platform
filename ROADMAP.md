# Roadmap

> 目标：以制造业仓储 / 采购 / 生产场景为验证载体，持续打磨一个可工程化、可观测、可扩展的多 Agent 运行时（Harness + Context Engineering + MCP + Skill）。

## 已完成

| 阶段 | 状态 | 核心交付 |
| --- | --- | --- |
| 阶段 0 边界整理 | 已完成 | `core/backend_adapter.py` 防腐层、`shared/` 事件与接口契约；既有路由与 SQLite 事务零回归 |
| 阶段 1 LangGraph 化 | 已完成 | 主管 `StateGraph`（plan / supervise / approval_gate / finalize）、`AsyncSqliteSaver` Checkpointer、`interrupt()/resume` 审批闭环 |
| 阶段 2 MCP + 轻量 Harness | 已完成 | `HarnessRuntime` / `RuntimeDispatcher` / ContextEngine / BudgetGuard / Trajectory；`ToolRegistry`、本地 AI 侧 MCP Server、双轨 MCP Client |
| 阶段 3 SpringBoot + PostgreSQL | 已完成 | 五 schema Flyway 基线、唯一库存服务、共享 JWT、Spring AI MCP Server、按域切流防腐层、`docker-compose.yml` |
| 阶段 4 采购/生产域与跨域协同 | 已完成 | 采购/生产全链路、6 个远程 MCP 工具与权限矩阵、Enterprise Supervisor、前端协同看板 |
| 企微端 AI 自动化 | 已完成 | 回调验签/解密、OCR/PDF 解析与大模型/规则结构化提取、自动询价比价、销售/采购订单、应收应付/对账、CRM |
| Checkpointer 可插拔 | 已完成 | `CHECKPOINT_BACKEND=sqlite|postgres`，`AsyncPostgresSaver` 自动 `setup()` |
| 统一监控与审计 | 已完成 | `/agent/observability/summary`、`/traces/{trace_id}`，引擎分布、成功率、权限拒绝与轨迹复现 |
| **Skill 工程化层** | 已完成 | `SKILL.md` 规范、自动发现/校验/热加载、本地工具与 MCP 工具绑定、角色权限、作用域白名单、`ai_skill_execution` 日志与评测、`/agent/skills/*` 接口、`/agent/chat` 可选 `skill` |
| **开源运营材料** | 已完成 | README 叙事重构、架构/扩展/设计决策文档、CONTRIBUTING、AGENTS.md、Issue/PR 模板、CI 三端检查与测试摘要 |
| **AI 算法应用模块与实验** | 已完成 | `ai_algo/` 独立包与 `/ai-algo/*` 路由、100 份合成标注集三方案评测、供应商四特征排序、AI 推理性能优化实验、前端评测/实验页签；已用真实 API 密钥完成 live 验证与 100 份真实模型评测，并修复 LangGraph 步数预算误计 token 分片等 4 个问题 |

## 下一步

### P1（优先）

- [x] **真实大模型 100 份识别评测复跑**：已用本地 `.env` 有效密钥完成 live 复跑（规则 F1 14.49% / LLM 84.01% / LLM+RAG 97.44%，目录匹配 99.28%），见 `ai_algo/reports/live_api_verification.md`
- [ ] **真实人工标注询价单替换**：将业务真实询价单按 `inquiry_eval_100.json` 结构完成双人标注与仲裁，重跑三方案评测
- [ ] **真实采购历史排序模型**：沉淀采购成交、验收与到货数据，训练 Learning-to-Rank 并与多特征加权基线做影子对比
- [ ] **对话路径 Skill 硬约束**：将 `skill.tools` 白名单下发到专家工具绑定层，使 `/agent/chat {skill}` 与 `SkillRunner` 同样具备工具级硬限制
- [ ] **Skill 语义匹配**：在关键词确定性匹配之外引入 embedding 召回与排序融合，并补充多 Skill 选择准确率评测集
- [ ] **Skill 组合编排**：支持 Skill 间依赖/串联（例如 `inventory-analysis` → `procurement-planning`），带统一预算与执行日志
- [ ] **真实 PostgreSQL 并发压测公开报告**：在 Docker/CI 环境执行 `scripts/pg_concurrency_benchmark.py`，输出可复现数据
- [ ] **前端 Skill 面板**：Skill 清单、执行记录、成功率/耗时可视化，支持一键试运行

### P2

- [ ] 上下文 Token 估算接入模型 tokenizer，替换字符近似
- [ ] Skill 效果评测集扩充与 CI 趋势报告（成功率、工具调用正确率、平均步数）
- [ ] 远程 MCP 工具动态发现结果与 Skill 的自动关联校验
- [ ] 英文 README（`README_EN.md`）与英文文档摘要
- [ ] 技术文章/演示视频：LangGraph 多 Agent、Harness 工程化、MCP 工具扩展、人工审批闭环、询价到采购自动化

## 版本记录

- **当前版本**：阶段 0~4 + 企微 AI 自动化 + Skill 工程化层 + 开源运营材料（详见本文件「已完成」与根目录 `README.md`）。
- 历史提交：`git log --oneline`。
