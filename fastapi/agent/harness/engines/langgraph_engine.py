"""
LangGraphEngine：有状态 SOP、跨专家协同与审批挂起恢复的执行链路。

复用阶段 1 的主管 StateGraph + SQLite Checkpointer + interrupt()/resume，
与 NativeLoopEngine 共享同一 Policy、MCP Client、Budget、Trajectory 与 SSE 协议。
"""

from __future__ import annotations

from langgraph.types import Command

from agent.graphs import build_supervisor_graph, checkpoint_session
from agent.harness.engines.base import AgentEngine, EngineContext
from agent.harness.lifecycle import emit_step


class LangGraphEngine(AgentEngine):
    """基于 LangGraph StateGraph 的有状态执行引擎。"""

    async def run(self, ctx: EngineContext) -> str:
        async with checkpoint_session() as saver:
            graph = build_supervisor_graph(
                ctx.events,
                actor=ctx.actor,
                checkpointer=saver,
                context_engine=ctx.context_engine,
                budget=ctx.budget,
                trajectory=ctx.trajectory,
                trace_id=ctx.trace_id,
                engine="langgraph",
                require_approval=ctx.require_approval,
            )
            config = {"configurable": {"thread_id": ctx.session_id}}
            if ctx.resume is not None:
                result = await graph.ainvoke(Command(resume=ctx.resume), config)
            else:
                result = await graph.ainvoke(
                    {"question": ctx.question, "history": ctx.messages}, config
                )

        if "__interrupt__" in result:
            # 审批挂起：发 waiting_approval 步骤并正常结束本轮 SSE，不占用连接等待 120 秒
            emit_step(ctx.events, {
                "type": "approval", "agent": "main_agent", "label": "调度主管",
                "text": "草稿写操作需要人工确认，请通过确认令牌恢复任务",
                "status": "waiting_approval", "engine": "langgraph",
            })
            return ""
        return result.get("answer", "")
