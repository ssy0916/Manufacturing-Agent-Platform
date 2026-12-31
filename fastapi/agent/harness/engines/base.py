"""执行引擎共享上下文与抽象基类（LangGraphEngine / NativeLoopEngine 共用）。"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent.context import AgentActor
from agent.harness.budget import BudgetGuard
from agent.harness.context import ContextEngine
from agent.harness.trajectory import TrajectoryRecorder
from agent.mcp.client import McpClient
from agent.mcp.registry import ToolRegistry

if TYPE_CHECKING:  # 仅类型注解使用，避免与 agent.skills -> agent.harness 产生循环导入
    from agent.skills.models import SkillSpec


@dataclass
class EngineContext:
    """单轮执行上下文：不含 user_id/role 之外的模型可写身份，actor 由 JWT 注入。"""

    session_id: str
    question: str
    history: list[dict]
    messages: list[dict]
    actor: AgentActor
    events: asyncio.Queue
    budget: BudgetGuard
    registry: ToolRegistry
    mcp_client: McpClient
    trajectory: TrajectoryRecorder
    context_engine: ContextEngine
    trace_id: str
    mode: str | None = None
    require_approval: bool = False
    resume: dict | None = None
    skill: "SkillSpec | None" = None  # 可选：本轮启用的 Skill（不传时行为与旧版完全一致）


class AgentEngine(ABC):
    """执行引擎统一接口：返回最终答复文本，同时把 step/token 事件写入 ctx.events。"""

    @abstractmethod
    async def run(self, ctx: EngineContext) -> str:
        """执行一轮任务。"""
