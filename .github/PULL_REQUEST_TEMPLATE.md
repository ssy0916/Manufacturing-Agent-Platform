## 变更说明

<!-- 这个 PR 解决了什么问题？对应哪个 Issue？ -->

## 变更类型

- [ ] feat：新能力（Skill / 工具 / MCP / Harness / 接口 / 页面）
- [ ] fix：缺陷修复
- [ ] docs：README / docs / 注释
- [ ] refactor / chore / ci：不改变外部行为的调整

## 影响范围

- [ ] Python（FastAPI / Agent Harness / Skill / MCP / RAG / 自动化）
- [ ] SpringBoot
- [ ] Vue 前端
- [ ] 文档 / CI / 部署脚本

## 自测清单

- [ ] `ruff check fastapi` 通过
- [ ] `cd fastapi && PYTHONPATH=. python -m pytest tests -q` 通过（或说明未运行原因）
- [ ] 涉及 SpringBoot：`cd springboot && mvn test` 通过
- [ ] 涉及前端：`cd vue && npm run build` 通过
- [ ] 涉及 Skill / 工具 / MCP：已登记权限矩阵并通过白名单与角色测试
- [ ] 未提交 `.env`、密钥、`fastapi/data/`、`.workbuddy/` 等运行产物
- [ ] README / docs / `.env.example` 已同步

## 测试与验证记录

<!-- 新增了哪些用例？关键输出是什么？如有破坏性变更请说明兼容性处理 -->

## 补充信息

<!-- 截图、接口示例、AI Coding Agent 使用说明（可选） -->
