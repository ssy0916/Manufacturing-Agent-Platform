name: Feature request
description: 提出新能力或改进建议（新 Skill、新 MCP 工具、Harness / 评测增强等）
title: "[Feature] "
labels: ["enhancement"]
body:
  - type: dropdown
    id: kind
    attributes:
      label: 建议类型
      options:
        - 新增 Skill（SKILL.md）
        - 新增本地 @tool 或远程 MCP 工具
        - 新增专家 Agent
        - Harness / Context Engineering / 评测
        - 人工审批与安全边界
        - 前端 / 业务功能
        - 文档 / 开源运营
    validations:
      required: true
  - type: textarea
    id: problem
    attributes:
      label: 要解决的问题
      description: 当前哪里不够好？谁会受益？
    validations:
      required: true
  - type: textarea
    id: proposal
    attributes:
      label: 建议方案
      description: 可以描述期望的接口、SKILL.md 草稿、工具清单或交互流程
  - type: textarea
    id: alternatives
    attributes:
      label: 考虑过的替代方案
  - type: checkboxes
    id: principles
    attributes:
      label: 约束确认
      options:
        - label: 方案保持增量演进，不大改现有架构、不删除已有功能
        - label: 不引入绕过权限矩阵 / 人工确认的高风险 AI 工具
