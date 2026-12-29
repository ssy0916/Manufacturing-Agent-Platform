"""
Harness Runtime：统一运行时外壳（阶段 2）。

==================== 职责 ====================
Harness 管「怎么跑」：生命周期、上下文装配、预算与超时、权限拦截、轨迹记录、失败恢复；
Dispatcher 管「用哪条链路」：LangGraphEngine（有状态 SOP/审批）或 NativeLoopEngine（探索）。
两条链路共用同一 Policy、MCP Client、Trajectory、Budget 与 SSE 事件协议。

==================== 与 routers/agent.py 的分工 ====================
stream_chat 只做 HTTP/SSE 层的事：创建每轮 events 队列、分配 seq、编码 SSE 帧、
超时与步数上限兜底、聊天记录落库；具体 Agent 执行全部委托给 HarnessRuntime.run。
"""

from __future__ import annotations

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
    ) -> str:
        """执行一轮任务，把标准化事件写入 events，返回最终答案文本。"""
        trace_id = uuid4().hex
        task_id = f"task-{trace_id[:16]}"
        budget = BudgetGuard(
            max_steps=settings.agent_max_steps,
            max_seconds=settings.agent_chat_timeout_seconds,
        )
        trajectory = TrajectoryRecorder(trace_id)
        messages = self.context_engine.build_messages(history, question)
        engine_name, engine = self.dispatcher.select(question, mode=mode)

        # meta 事件只供路由层追踪与步骤落库，不编码为 SSE 帧
        events.put_nowait({
            "type": "meta", "task_id": task_id, "trace_id": trace_id,
            "engine": engine_name, "trajectory": trajectory,
        })
        ctx = EngineContext(
            session_id=session_id, question=question, history=history, messages=messages,
            actor=actor, events=events, budget=budget, registry=self.registry,
            mcp_client=self.client, trajectory=trajectory, context_engine=self.context_engine,
            trace_id=trace_id, mode=mode, require_approval=require_approval, resume=resume,
        )
        status = "done"
        answer = ""
        try:
            answer = await engine.run(ctx)
        except Exception as exc:
            status = "error"
            emit_error(events, str(exc))
        finally:
            trajectory.persist(
                task_id=task_id, session_id=session_id, user_id=actor.user_id,
                question=question, engine=engine_name, route=engine_name, status=status,
                budget_used=budget.used_steps, summary=answer[:500],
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
