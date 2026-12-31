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
                skill=ctx.skill,
            )
            config = {"configurable": {"thread_id": ctx.session_id}}
            if ctx.resume is not None:
                result = await graph.ainvoke(Command(resume=ctx.resume), config)
            else:
                result = await graph.ainvoke(
                    {"question": ctx.question, "session_id": ctx.session_id, "history": ctx.messages},
                    config,
                )

        if "__interrupt__" in result:
            # 审批挂起：把确认请求（含服务端签发的令牌与草稿摘要）发往前端弹窗，
            # 本轮 SSE 正常收尾，不占用连接等待用户点击；用户确认/取消后按同 sessionId 恢复。
            interrupts = result["__interrupt__"]
            approval = dict(interrupts[0].value) if interrupts else {}
            approval.setdefault("type", "draft_confirmation")
            approval.setdefault("sessionId", ctx.session_id)
            approval.setdefault("status", "waiting_approval")
            ctx.events.put_nowait({"type": "approval", "approval": approval})
            emit_step(ctx.events, {
                "type": "approval", "agent": "main_agent", "label": "调度主管",
                "text": "草稿写操作需要人工确认，请在弹窗中核对后确认或取消",
                "status": "waiting_approval", "engine": "langgraph",
                "key": "approval:main_agent",
            })
            return ""
        return result.get("answer", "")
