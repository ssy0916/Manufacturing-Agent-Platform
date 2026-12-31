# 如何基于 Skill / MCP 扩展一个新 Agent

> 本文回答三个问题：**什么时候写 Skill、什么时候写工具、什么时候写专家 Agent？** 以及各自的最小改动与验证方法。所有示例与当前仓库代码一一对应。

## 1. 先选对扩展方式

| 扩展方式 | 适合场景 | 改动位置 | 是否需要写代码 |
| --- | --- | --- | --- |
| **Skill**（业务 SOP） | 一类任务有固定步骤、输出格式与工具白名单，希望可发现、可评估、可热加载 | `fastapi/agent/skills/builtin/<name>/SKILL.md` 或 `SKILLS_DIR` 自定义目录 | 仅需 Markdown + YAML；关联已有工具时零 Python 代码 |
| **本地 Tool**（`@tool`） | 需要新增一种原子数据查询/草稿能力 | `fastapi/agent/tools/*.py`、`agent/tools/__init__.py`、`agent/permissions.py`、`agent/registry.py` | 是 |
| **远程 MCP Tool** | 能力属于 SpringBoot 业务真相源，或希望跨语言/跨进程复用 | `springboot/.../mcp/McpTools.java`、`fastapi/agent/domain/catalog.py`、`agent/permissions.py` | 是（Java + Python 注册） |
| **专家 Agent** | 需要新的领域角色、独立提示词与最小工具集 | `fastapi/agent/registry.py`、`fastapi/agent/agents.py` | 是（少量代码） |

> 大多数情况下，**先问「已有工具能不能覆盖」**：能覆盖就写 Skill，不要新增工具；Skill 不可用时可回退到专家 Agent 或新增原子工具。

## 2. 最小示例：一个只读分析 Skill（约 10 行声明 + 手册）

在 `fastapi/agent/skills/builtin/low-stock-brief/SKILL.md`（或 `.env` 中 `SKILLS_DIR=./skills_custom` 对应目录）新建：

```markdown
---
name: low-stock-brief
title: 低库存日报摘要
description: 汇总当前低库存商品并给出优先级建议（只读）
version: 1.0.0
keywords: [低库存日报, 库存简报, 缺货清单]
tools: [query_low_stock, generate_replenishment_advice]
allowed_roles: [admin, user]
max_steps: 6
tags: [inventory, report]
---

# 低库存日报摘要
先调用 query_low_stock 获取预警清单，再调用 generate_replenishment_advice 获取补货建议；
按缺口从大到小排序，输出 Markdown 表格与 3 条以内结论；不得编造工具未返回的数据。
```

验证：

```bash
# 启动 FastAPI 后（或直接跑测试），管理员的 Bearer Token
curl -X POST http://localhost:8000/agent/skills/reload -H "Authorization: Bearer <ADMIN_TOKEN>"
curl http://localhost:8000/agent/skills/low-stock-brief -H "Authorization: Bearer <TOKEN>"
curl -X POST http://localhost:8000/agent/skills/low-stock-brief/run \
  -H "Authorization: Bearer <TOKEN>" -H "Content-Type: application/json" \
  -d '{"question":"今天哪些商品低库存？"}'
# 或者在对话中启用：
curl -N -X POST http://localhost:8000/agent/chat -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"sessionId":"demo-skill-1","message":"今天哪些商品低库存？","skill":"low-stock-brief"}'
```

**Skill 编写约束**

- `name` 必须等于目录名（`^[a-z][a-z0-9-]{1,48}$`）；
- `tools` 只能引用已在 `ToolRegistry` 注册 **且** 已登记 `TOOL_CAPABILITIES` 的工具（本地 `@tool` 或 `domain/catalog.py` 中的远程 MCP 工具名）；否则该 Skill 不会加载，`GET /agent/skills` 的 `errors` 会给出原因；
- `allowed_roles` 仅支持 `admin` / `user`；`max_steps` 范围 1~50；
- 正文是给模型的操作手册：**适用场景 / 输入槽位 / 执行步骤 / 判断规则 / 输出要求 / 边界与约束**，明确「只读」「不得编造」「缺字段写工具未返回」；
- 涉及写操作时只能声明 `DRAFT` 级草稿工具（`create_stock_in_draft`、`create_stock_out_draft`、`create_purchase_order_draft`、`create_production_order_draft`），且执行身份必须携带有效人工确认令牌；高风险审核/执行工具不存在于工具目录；
- 修改 SKILL.md 后无需重启：下一次访问或 `POST /agent/skills/reload` 会按目录指纹热加载；`definitionHash` 会变化，便于审计。

## 3. 给 Skill 关联远程 MCP 工具

内置 `procurement-planning` / `production-planning` 已经示范了关联方式：`tools` 中直接写远程工具名（如 `query_procurement_suggestions`）。要让一个新远程工具可用，按以下顺序补齐四处：

1. **SpringBoot 暴露能力**（`springboot/src/main/java/com/wms/mcp/McpTools.java`）：新增 `@Tool(description=...)` 方法，入口先 `RequestContext.require()`；只允许查询或 `status=0` 草稿，并写对应 Service 测试（`springboot/src/test/`）。
2. **FastAPI 远程工具目录**（`fastapi/agent/domain/catalog.py`）：在 `DOMAIN_TOOLS` 增加 `ToolSpec(name=..., description=..., input_schema={...}, server="springboot")`，并在 `_handler_factory` 的 `mapping` 中登记 `(domain, method, path)`。
3. **权限矩阵**（`fastapi/agent/permissions.py`）：在 `TOOL_CAPABILITIES` 增加 `(capability, risk, allowed_roles, confirmation_required)`；未登记的工具默认拒绝。
4. **展示名**（`fastapi/agent/registry.py`）：在 `TOOL_LABELS` 增加中文动作名（仅影响时间线展示）。

此时 `domain_registry().get("<tool_name>")` 可解析到 `source="mcp"` 的 `ToolSpec`，Skill 的 `tools` 即可引用；`SkillRegistry.describe()` 会把它列入 `mcpTools`，`SkillRunner` 会将其包装为带 JSON Schema 的 `StructuredTool` 绑定给模型，实际执行仍走 `ToolRegistry.invoke → authorize_tool`（本地模式 `BACKEND_MODE=local` 下远程工具调用会经防腐层访问 SpringBoot，未启动 SpringBoot 时工具返回失败文本，由模型如实说明）。

## 4. 新增一个本地 `@tool`

1. 在 `fastapi/agent/tools/` 对应模块用 `@tool` 装饰函数：函数名即工具名，docstring 即工具描述（会直接进入模型可见 schema），参数必须带类型注解；
2. 在 `fastapi/agent/tools/__init__.py` 把工具加入对应工具组（`INVENTORY_TOOLS` / `ORDER_TOOLS` / `WARNING_TOOLS` / `STATS_TOOLS`），`guard()` 会自动包上 `authorize_tool`；
3. 在 `fastapi/agent/permissions.py::TOOL_CAPABILITIES` 登记 `(capability, risk, allowed_roles, confirmation_required)`；
4. 在 `fastapi/agent/registry.py::TOOL_LABELS` 加中文名（可选但推荐）；
5. 同步测试：`tests/test_harness_eval.py` 中断言本地工具数量（当前 16 个，新增后需更新断言）、权限测试 `tests/test_ai_permissions.py`、以及新工具自身的业务测试；
6. 若希望某个 Skill 使用它，在对应 `SKILL.md` 的 `tools` 列表里加上工具名。

> 禁止新增审核、执行、删除、调整库存、改角色等高危工具；`FORBIDDEN_AI_ACTIONS` 与测试会静态校验。

## 5. 新增一个专家 Agent

以新增「供应商协同专家」为例：

1. `fastapi/agent/registry.py`：在 `AGENTS` 追加 `{"name": "supplier_agent", "label": "供应商协同专家", "desc": "..."}`，并在 `TOOL_LABELS` 登记其工具的中文名；
2. `fastapi/agent/agents.py`：
   - 新增该专家的 `system_prompt` 常量（写明职责边界、必须调用工具、输出摘要格式）；
   - `create_agent(model=get_llm(), tools=<工具组>, system_prompt=SUPPLIER_PROMPT)` 构建子图；
   - 在 `SUB_AGENTS` 列表追加 `("supplier_agent", SUPPLIER_AGENT)`；`make_subagent_tools()` 会自动为它生成主管可调用的包装工具，并复用同一 SSE 事件队列；
3. 如需新的业务工具，按第 4 节新增并加入该专家的工具组；
4. 运行 `GET /agent/agents` 验证清单，补充测试（参考 `tests/test_langgraph_flow.py` 的假主管 / 假专家替身写法）。

## 6. 用 Skill 验证扩展是否真正生效

```bash
cd fastapi
PYTHONPATH=. .venv/Scripts/python.exe -m pytest tests/test_skill_layer.py -q
```

`tests/test_skill_layer.py` 覆盖了：内置 Skill 自动发现与 MCP 绑定、关键词匹配、非法 SKILL.md 隔离、目录指纹热加载、角色拒绝（denied 日志）、工具白名单与越权调用拒绝、步数预算、执行日志与统计、`/agent/skills/*` 接口权限、`/agent/chat` 的 `skill` 注入与错误帧。新增 Skill/工具/专家后，建议按同样模式补测试。

## 7. 常见问题

| 现象 | 原因与处理 |
| --- | --- |
| `/agent/skills` 的 `errors` 出现「工具[xxx]未在 ToolRegistry 注册」 | `SKILL.md` 的 `tools` 写错，或远程工具未加入 `DOMAIN_TOOLS`；核对 `GET /agent/skills/{name}` 的 `toolNames` |
| 出现「未登记 AI 权限矩阵 TOOL_CAPABILITIES」 | 新工具忘记登记权限矩阵；未登记默认拒绝 |
| 出现「目录名[xxx]与技能 name[yyy]不一致」 | 目录名必须等于 frontmatter 的 `name` |
| `POST /agent/skills/{name}/run` 返回 403 | 当前登录角色不在 `allowed_roles` 内；`ai_skill_execution` 中会有 `status=denied` 记录 |
| `POST /agent/chat` 传了 `skill` 返回错误帧 | 技能不存在/校验失败，或角色无权限；错误信息会说明具体原因 |
| 远程 MCP 工具返回失败 | `BACKEND_MODE=local` 时远程工具仍需 SpringBoot 在线；先启动 `springboot`（或切流配置），本地 Skill 只读分析可先用本地工具 |
| 改了 SKILL.md 没生效 | 确认修改的是被加载的目录（内置或 `SKILLS_DIR`）；调用 `POST /agent/skills/reload` 强制刷新 |
