name: Bug report
description: 报告一个可复现的缺陷（Agent 行为、接口、Skill、MCP、前端或文档）
title: "[Bug] "
labels: ["bug"]
body:
  - type: markdown
    attributes:
      value: |
        感谢反馈！请尽量提供可复现的最小信息。安全相关问题请勿在公开 Issue 中粘贴密钥或真实业务数据。
  - type: dropdown
    id: area
    attributes:
      label: 影响范围
      options:
        - Agent Harness / 路由 / 预算 / 轨迹
        - 多 Agent 协同 / SSE 时间线
        - MCP 工具（本地 / 远程 / SpringBoot）
        - Skill 工程化（SKILL.md / 注册 / 执行 / 评测）
        - 人工审批与确认令牌
        - 业务功能（仓储 / 采购 / 生产 / 自动化）
        - 前端界面
        - 文档 / 部署 / CI
    validations:
      required: true
  - type: textarea
    id: what-happened
    attributes:
      label: 问题描述
      description: 实际发生了什么？期望是什么？
    validations:
      required: true
  - type: textarea
    id: reproduce
    attributes:
      label: 复现步骤
      placeholder: |
        1. 启动 fastapi（BACKEND_MODE=local）
        2. 调用 POST /agent/skills/... 或 /agent/chat ...
        3. 观察到 ...
    validations:
      required: true
  - type: textarea
    id: logs
    attributes:
      label: 日志 / 截图 / 请求与响应
      render: shell
  - type: input
    id: version
    attributes:
      label: 版本 / 提交
      placeholder: 例如 main@0311cf1 或本地分支名
  - type: input
    id: env
    attributes:
      label: 运行环境
      placeholder: Windows 11 / Python 3.11 / Node 22 / JDK 17 / Docker
