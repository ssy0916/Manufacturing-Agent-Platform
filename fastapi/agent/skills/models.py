"""
Skill 领域模型：SKILL.md 的解析结果与工具绑定描述。

==================== Skill 与 Tool / Agent 的边界 ====================
- Tool：一次原子能力调用（查询库存、查低库存……），由 ToolRegistry + 权限矩阵约束；
- Skill：面向一类业务任务的操作手册（适用场景、步骤、输出要求、边界），通过 tools 字段
  声明自己允许使用哪些本地 @tool 或远程 MCP 工具；
- Agent：真正执行推理的模型循环。Skill 不是新的模型进程，而是给 Agent 的
  「任务级上下文 + 工具白名单 + 执行预算」，让同一套 Harness 可以按业务技能复用。

SkillSpec 使用 frozen dataclass，注册后不可变；SKILL.md 内容变化通过 definition_hash
识别并整份替换，避免执行中途被修改。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class SkillValidationError(ValueError):
    """SKILL.md 不符合规范（frontmatter 缺失、字段非法、目录名不一致等）。"""


class SkillNotFoundError(LookupError):
    """技能不存在或未通过加载校验。"""


class SkillPermissionError(PermissionError):
    """当前角色无权使用该技能。"""


@dataclass(frozen=True)
class SkillSpec:
    """一个可被 Harness 发现的 Skill 定义（来自 SKILL.md）。"""

    name: str
    title: str
    description: str
    version: str = "1.0.0"
    instructions: str = ""                      # SKILL.md 正文：操作手册
    tools: tuple[str, ...] = ()                 # 允许使用的工具名（本地 @tool 或远程 MCP 工具）
    keywords: tuple[str, ...] = ()              # 任务匹配关键词（Skill Discovery）
    allowed_roles: tuple[str, ...] = ("admin", "user")
    max_steps: int = 8                          # 单次执行允许的最大推理步数
    tags: tuple[str, ...] = ()
    source: str = "builtin"                     # builtin | custom
    path: str = ""                              # SKILL.md 相对/绝对路径（仅用于审计展示）
    definition_hash: str = ""                   # SKILL.md 内容摘要，用于识别热更新

    def to_dict(self, *, include_instructions: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "version": self.version,
            "tools": list(self.tools),
            "keywords": list(self.keywords),
            "allowedRoles": list(self.allowed_roles),
            "maxSteps": self.max_steps,
            "tags": list(self.tags),
            "source": self.source,
            "definitionHash": self.definition_hash,
        }
        if include_instructions:
            data["instructions"] = self.instructions
        return data


@dataclass(frozen=True)
class ToolBinding:
    """Skill 声明工具与 ToolRegistry 绑定后的解析结果。"""

    name: str
    description: str = ""
    source: str = "unknown"                     # local | mcp | unknown
    server: str | None = None
    capability: str = "unknown"
    risk: str = "high"
    confirmation_required: bool = True
    available: bool = False
    input_schema: dict[str, Any] = field(default_factory=dict)

    @property
    def is_mcp(self) -> bool:
        return self.source == "mcp"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "source": self.source,
            "server": self.server,
            "capability": self.capability,
            "risk": self.risk,
            "confirmationRequired": self.confirmation_required,
            "available": self.available,
            "inputSchema": self.input_schema,
        }
