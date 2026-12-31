# 贡献指南（Contributing）

感谢你愿意改进 Manufacturing Agent Platform。项目坚持「**不大改现有架构、不删除已有功能、增量演进**」的原则，请先阅读 [docs/DESIGN_DECISIONS.md](docs/DESIGN_DECISIONS.md) 再动手。

## 1. 环境要求

- Python 3.11+（推荐使用项目内虚拟环境）
- Node.js 20+（仅修改前端时需要）
- JDK 17 + Maven（仅修改 `springboot/` 时需要）
- Docker（可选，用于一键启动 PostgreSQL / Redis / SpringBoot）

## 2. 本地启动

```bash
# 后端（SQLite 自动建库，无需安装数据库）
cd fastapi
python -m venv .venv && .venv/Scripts/activate      # Windows；Linux/macOS 用 source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                                 # 填入 TOKEN_SECRET / LLM_API_KEY 等
python main.py                                       # http://localhost:8000

# 前端
cd vue && npm install && npm run dev                 # http://localhost:90

# 业务后端（可选）
cd springboot && mvn test
```

## 3. 测试与静态检查（提交前必须通过）

```bash
# Python：104 个用例 + Ruff
cd fastapi
PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests -q
ruff check fastapi

# SpringBoot：10 个用例（H2 PostgreSQL 兼容模式）
cd springboot && mvn test

# 前端构建
cd vue && npm run build
```

- 测试使用独立测试库 `fastapi/data/wms_test.db`（`tests/conftest.py` 自动建库与清理），不会触碰开发库 `data/wms.db`。
- 新增功能需补充对应测试；修复缺陷需先写能复现的用例。
- CI（`.github/workflows/ci.yml`）会运行上述三端检查，并把 Python 测试摘要写入 Job Summary。

## 4. 开发约定

1. **安全边界不妥协**：
   - 新工具必须登记 `fastapi/agent/permissions.py::TOOL_CAPABILITIES`，未登记默认拒绝；
   - 禁止把审核、执行、删除、调整库存、改角色注册为 AI 工具（`FORBIDDEN_AI_ACTIONS`）；
   - AI 写操作仅允许 `status=0` 草稿，且必须经过人工确认令牌。
2. **数据库迁移**：业务表变更使用 Alembic 生成增量版本，禁止修改 `0001` 基线；AI 平台增量表放入 `core/ai_platform_db.py` 的幂等 DDL。
3. **配置**：新增配置项在 `core/config.py` 声明默认值，并同步 `.env.example` 注释；真实密钥只放本地 `.env`。
4. **Skill**：`SKILL.md` 遵循 [docs/EXTENDING_AGENT.md](docs/EXTENDING_AGENT.md) 的字段规范；`name` 与目录名一致；正文写清适用场景、步骤、输出与边界。
5. **不删功能、不破坏接口契约**：新增可选字段/参数须保持旧行为零回归；SSE 帧协议与统一响应体 `{code,msg,data}` / `{code,msg,rows,total}` 不变。
6. **中文注释与文档**：代码注释与 README/docs 使用中文，术语保留英文原文（Harness / MCP / Skill / Checkpointer 等）。
7. **格式化**：`ruff.toml` 约束 `line-length = 140`、双引号，至少通过 `ruff check fastapi`。

## 5. 分支与提交规范

- 分支命名：`feat/<简述>`、`fix/<简述>`、`docs/<简述>`、`chore/<简述>`；
- 提交信息采用 Conventional Commits，例如：
  - `feat: 落地 Skill 工程化层与 /agent/skills 接口`
  - `fix: 修复远程 MCP 工具 handler 工厂协程未等待`
  - `docs: 重构 README 为 Agent 平台叙事并补充扩展教程`
- 一个提交聚焦一件事；涉及行为变更时在提交正文说明影响范围与测试方式。

## 6. Pull Request 清单

- [ ] 本地通过 Python 测试（pytest + ruff）、SpringBoot 测试（如涉及）与前端构建（如涉及）
- [ ] 新增/修改的功能有对应测试，并说明覆盖了什么
- [ ] 权限矩阵、AI 写边界、密钥与 `.env` 未泄漏
- [ ] README / docs / `.env.example` 与代码保持一致
- [ ] 没有提交生成物（`data/`、`node_modules/`、`target/`、`.venv/`、`.workbuddy/` 等）

## 7. 使用 AI Coding Agent 参与开发

欢迎使用 Claude Code、Codex、OpenCode 等工具辅助开发，但请：

- 让工具读取根目录 [AGENTS.md](AGENTS.md) 的仓库约定；
- 对 AI 生成的改动执行同样的测试与审查标准，不盲信生成结果；
- 在 PR 描述中如实说明哪些部分借助了 AI 工具（仅供参考，不强制）。

## 8. 报告问题

使用 `.github/ISSUE_TEMPLATE/` 中的模板提交缺陷或需求，尽量包含：复现步骤、期望行为、实际行为、日志/Screenshot、运行环境（OS / Python / Node / JDK）。
