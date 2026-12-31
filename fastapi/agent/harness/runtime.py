"""
Harness Runtime：统一运行时外壳（阶段 2）。

==================== 职责 ====================
Harness 管「怎么跑」：生命周期、上下文装配、预算与超时、权限拦截、轨迹记录、失败恢复；
Dispatcher 管「用哪条链路」：LangGraphEngine（有状态 SOP/审批）或 NativeLoopEngine（探索）。
两条链路共用同一 Policy、MCP Client、Trajectory、Budget 与 SSE 事件协议。

==================== 可选 Skill（Skill 工程化层） ====================
调用方传入 skill（SKILL.md 的 name）时：
1. 从 SkillRegistry 解析并校验角色权限，校验失败直接发 error 事件并记录 denied 日志；
2. Dispatcher 固定选择 LangGraphEngine（Skill = 业务 SOP）；
3. Skill 上下文（操作手册 + 工具白名单说明）经 build_main_agent 注入主管提示词；
4. 本轮结束（成功或失败）写入 ai_skill_execution，供效果评估聚合。
不传 skill 时上述分支全部跳过，行为与旧版完全一致（零回归）。

==================== 与 routers/agent.py 的分工 ====================
stream_chat 只做 HTTP/SSE 层的事：创建每轮 events 队列、分配 seq、编码 SSE 帧、
超时与步数上限兜底、聊天记录落库；具体 Agent 执行全部委托给 HarnessRuntime.run。
"""

from __future__ import annotations

import time
from uuid import uuid4

from agent.context import AgentActor
from agent.harness.budget import BudgetGuard
from agent.harness.context import ContextEngine
from agent.harness.dispatcher import LANGGRAPH, NATIVE, RuntimeDispatcher
from agent.harness.engines.base import EngineContext
from agent.harness.engines.langgraph_engine import LangGraphEngine
from agent.harness.engines.native_loop import NativeLoopEngine
from agent.harness.lifecycle import emit_end, emit_error
from agent.harness.trajectory import TrajectoryRecorder
from agent.mcp.client import LocalMcpClient, McpClient
from agent.mcp.registry import ToolRegistry, shared_registry
from core.config import settings


class HarnessRuntime:
    """全平台统一的 Agent 运行时外壳。"""

    def __init__(
        self,
        registry: ToolRegistry | None = None,
        client: McpClient | None = None,
        context_engine: ContextEngine | None = None,
        dispatcher: RuntimeDispatcher | None = None,
    ):
        self.registry = registry or shared_registry()
        self.client = client or LocalMcpClient(self.registry)
        self.context_engine = context_engine or ContextEngine()
        self.dispatcher = dispatcher or RuntimeDispatcher({
            LANGGRAPH: LangGraphEngine(),
            NATIVE: NativeLoopEngine(),
        })

    async def run(
        self,
        *,
        session_id: str,
        question: str,
        history: list[dict],
        actor: AgentActor,
        events,
        mode: str | None = None,
        require_approval: bool = False,
        resume: dict | None = None,
        skill: str | None = None,
    ) -> str:
        """执行一轮任务，把标准化事件写入 events，返回最终答案文本。"""
        started = time.perf_counter()
        trace_id = uuid4().hex
        task_id = f"task-{trace_id[:16]}"
        execution_id = f"skill-{trace_id[:16]}"
        skill_spec = None
        if skill:
            from agent.skills import get_skill_registry, record_execution

            skill_registry = get_skill_registry()
            skill_spec = skill_registry.get(skill)
            if skill_spec is None:
                emit_error(events, f"技能[{skill}]不存在或未通过校验")
                emit_end(events)
                return ""
            reason = skill_registry.permission_reason(skill_spec, actor)
            if reason:
                record_execution(
                    execution_id=execution_id, skill_name=skill_spec.name,
                    skill_version=skill_spec.version, user_id=actor.user_id, username=actor.username,
                    session_id=session_id, question=question, status="denied", error=reason,
                    trace_id=trace_id,
                )
                emit_error(events, reason)
                emit_end(events)
                return ""

        budget = BudgetGuard(
            max_steps=settings.agent_max_steps,
            max_seconds=settings.agent_chat_timeout_seconds,
        )
        trajectory = TrajectoryRecorder(trace_id)
        messages = self.context_engine.build_messages(history, question)
        # 启用 Skill 时固定走有状态 SOP 链路（见 dispatcher.classify_task）
        engine_name, engine = self.dispatcher.select(question, mode=mode, skill=skill_spec is not None)

        # meta 事件只供路由层追踪与步骤落库，不编码为 SSE 帧
        events.put_nowait({
            "type": "meta", "task_id": task_id, "trace_id": trace_id,
            "engine": engine_name, "trajectory": trajectory,
            "skill": skill_spec.name if skill_spec is not None else None,
        })
        ctx = EngineContext(
            session_id=session_id, question=question, history=history, messages=messages,
            actor=actor, events=events, budget=budget, registry=self.registry,
            mcp_client=self.client, trajectory=trajectory, context_engine=self.context_engine,
            trace_id=trace_id, mode=mode, require_approval=require_approval, resume=resume,
            skill=skill_spec,
        )
        status = "done"
        error_text = ""
        answer = ""
        try:
            answer = await engine.run(ctx)
        except Exception as exc:
            status = "error"
            error_text = str(exc)
            emit_error(events, error_text)
        finally:
            trajectory.persist(
                task_id=task_id, session_id=session_id, user_id=actor.user_id,
                question=question, engine=engine_name, route=engine_name, status=status,
                budget_used=budget.used_steps, summary=answer[:500],
            )
            if skill_spec is not None:
                from agent.skills import record_execution

                record_execution(
                    execution_id=execution_id, skill_name=skill_spec.name,
                    skill_version=skill_spec.version, user_id=actor.user_id, username=actor.username,
                    session_id=session_id, question=question, status=status,
                    tools_used=trajectory.tools_used, steps_count=budget.used_steps,
                    budget_used=budget.used_steps,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    answer_summary=answer[:500], error=error_text, trace_id=trace_id,
                )
            emit_end(events)
        return answer


_RUNTIME: HarnessRuntime | None = None


def get_harness_runtime() -> HarnessRuntime:
    """返回进程内共享的 HarnessRuntime（工具注册表与 MCP Client 复用）。"""
    global _RUNTIME
    if _RUNTIME is None:
        _RUNTIME = HarnessRuntime()
    return _RUNTIME
