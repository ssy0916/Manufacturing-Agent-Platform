# AGENTS.md

本文件面向 Claude Code、Codex、OpenCode、Cursor 等 AI Coding Agent，约束在本仓库中读取上下文、修改代码与验证结果的流程。人类贡献者同样可参考 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 项目一句话

以制造业仓储 / 采购 / 生产为验证场景的可工程化多 Agent 平台：LangGraph `StateGraph` + 轻量 Harness + MCP 双轨工具 + SKILL.md 技能层，后端 FastAPI（AI 运行时与本地业务）+ SpringBoot（业务真相源与业务 MCP Server），前端 Vue 3，SQLite 默认 / PostgreSQL 生产。

## 仓库地图

| 目录 | 作用 |
| --- | --- |
| `fastapi/agent/harness/` | Harness：runtime / dispatcher / lifecycle / context / budget / trajectory / engines |
| `fastapi/agent/graphs/` | 主管 `StateGraph`、状态定义、Checkpointer（SQLite / PostgreSQL） |
| `fastapi/agent/mcp/` | `ToolRegistry`、本地 AI 侧 MCP Server、双轨 Client |
| `fastapi/agent/skills/` | Skill 工程化：`models/loader/registry/runner/evaluation` + `builtin/*/SKILL.md` |
| `fastapi/agent/tools/` | 16 个本地 `@tool`（guard 包装） |
| `fastapi/agent/domain/` | 6 个采购/生产远程 MCP 工具目录与 Enterprise Supervisor |
| `fastapi/agent/permissions.py` | AI 工具权限矩阵、默认拒绝、调用审计 |
| `fastapi/ai_algo/` | 独立 AI 算法模块：解析/规则+LLM 提取/RAG 物料匹配/缓存/限流/评测数据集与三项实验报告 |
| `fastapi/experiments/` | 性能与并发对比实验（`concurrency_benchmark.py`、`ai_inference_benchmark.py`） |
| `fastapi/routers/` | REST/SSE 路由：`agent.py`、`skills.py`、`observability.py`、`rag.py`、`document.py`、`wecom.py`、`inquiry.py`、`trade.py` 等 |
| `fastapi/core/` | 配置、数据库、认证、确认令牌、防腐层、按域切流、企微、自动化公共逻辑 |
| `springboot/` | 业务真相源（五 schema）+ Spring AI MCP Server |
| `vue/` | 前端工作台（含草稿确认弹窗、AI 自动化、采购/生产协同） |
| `docs/`、`README.md` | 架构、扩展教程、设计决策、使用说明 |
| `scripts/` | 迁移、PG 压测、部署、CI 验收脚本 |

## 常用命令

```bash
# Python 测试（注意：pytest.ini 已带 -q，命令行不要再叠加 -q，否则会隐藏汇总行）
cd fastapi
PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests -o addopts="" -q

# 静态检查
ruff check fastapi

# SpringBoot 测试
cd springboot && mvn test

# 前端构建
cd vue && npm run build

# 启动后端（需 fastapi/.env，不存在则从 .env.example 复制）
cd fastapi && python main.py
```

## 不可违反的约束

1. **增量演进**：不大改现有架构、不删除已有功能；新增可选参数/字段必须保持缺省行为零回归。
2. **权限矩阵是唯一权威**：任何新 AI 工具都必须登记 `fastapi/agent/permissions.py::TOOL_CAPABILITIES`；未登记默认拒绝；不要新增审核/执行/删除/改库存/改角色等高风险工具（`FORBIDDEN_AI_ACTIONS`）。
3. **AI 写边界**：AI 只能创建 `status=0` 草稿，且需服务端人工确认令牌；库存变更只走人工业务接口/唯一库存服务。
4. **MCP 安全口径**：远程 MCP 工具在 `ToolRegistry.invoke` 与 SpringBoot 侧都要鉴权，不能信任远程声明。
5. **数据库迁移**：不要修改 `fastapi/alembic/versions/0001_initial_schema.py` 基线；业务表变更新增 Alembic revision；AI 平台表放 `core/ai_platform_db.py` 的 `CREATE TABLE IF NOT EXISTS`。
6. **配置与密钥**：配置只在 `fastapi/core/config.py` 声明并同步 `.env.example`；绝不提交 `.env`、真实密钥、`fastapi/data/`、`.workbuddy/`、`node_modules/`、`target/`、`dist/`。
7. **Skill 规范**：`SKILL.md` 目录名必须等于 `name`；`tools` 只能引用已注册且已登记权限矩阵的工具；改完跑 `tests/test_skill_layer.py`。
8. **测试环境**：pytest 使用独立 `fastapi/data/wms_test.db`，不要针对开发库 `data/wms.db` 写测试断言。
9. **接口契约**：SSE 帧类型（`step / token / approval / done / error`）与统一响应体 `{code,msg,data}` / `{code,msg,rows,total}` 保持不变；仅可做向后兼容的字段追加。

## 常见改动应该改哪里

| 任务 | 需要修改/新增的位置 |
| --- | --- |
| 新增业务技能（SOP + 工具白名单） | `fastapi/agent/skills/builtin/<name>/SKILL.md`（或 `SKILLS_DIR` 自定义目录） |
| 新增原子工具 | `agent/tools/*.py` → `agent/tools/__init__.py` → `agent/permissions.py` → `agent/registry.py::TOOL_LABELS` → 测试 |
| 新增远程 MCP 工具 | `springboot/.../mcp/McpTools.java` → `agent/domain/catalog.py` → `agent/permissions.py` → `agent/registry.py` |
| 新增专家 Agent | `agent/registry.py::AGENTS` → `agent/agents.py`（prompt、`create_agent`、`SUB_AGENTS`） |
| 新增接口 | `fastapi/routers/<module>.py` + 注册到 `routers/__init__.py::ALL_ROUTERS` + 测试 |
| 新增配置 | `core/config.py` + `.env.example` + README 配置表 |
| 改文档 | 行为变化同步 README 与 `docs/`；测试数量变化同步 README「测试」节 |

详细教程见 [docs/EXTENDING_AGENT.md](docs/EXTENDING_AGENT.md)，架构见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，取舍见 [docs/DESIGN_DECISIONS.md](docs/DESIGN_DECISIONS.md)。

## 验证与交付

- 修改后至少运行与改动相关的 pytest 用例；涉及权限/工具/路由/审批时运行全量 `pytest tests` 与 `ruff check fastapi`。
- 涉及前端改动运行 `npm run build`；涉及 SpringBoot 改动运行 `mvn test`。
- 提交信息采用 Conventional Commits（`feat:` / `fix:` / `docs:` / `chore:`），一个提交聚焦一件事。
- 不要执行 `git push --force`、不要修改历史提交、不要跳过 hooks。
