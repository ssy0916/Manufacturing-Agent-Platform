"""
NativeLoopEngine：开放式查询与动态工具探索的轻量 ReAct 循环（plan → act → observe → reflect）。

==================== 安全边界 ====================
本引擎只暴露 READ 风险工具（来自 ToolRegistry），不暴露草稿与写工具；
写操作与审批挂起统一走 LangGraphEngine。即使模型提出写工具调用，
Registry.invoke 中的 TOOL_CAPABILITIES 也会默认拒绝并审计。

==================== 共享治理 ====================
步数/Token/超时来自同一 BudgetGuard，工具调用经同一 Policy 与 MCP Client，
事件经同一 asyncio.Queue 编码为 SSE，不另写一套权限、预算或观测。
"""

from __future__ import annotations

import time

from langchain_core.messages import ToolMessage

from agent.harness.engines.base import AgentEngine, EngineContext
from agent.harness.lifecycle import emit_error, emit_step, emit_token
from agent.llm import get_llm
from agent.permissions import READ


def _truncate(text: str, limit: int = 50) -> str:
    flat = str(text).replace("\n", " ").strip()
    return flat[:limit] + "..." if len(flat) > limit else flat


class NativeLoopEngine(AgentEngine):
    """轻量 ReAct 循环（injectable llm 便于评测与无网络单测）。"""

    def __init__(self, llm=None):
        self.llm = llm

    async def run(self, ctx: EngineContext) -> str:
        read_names = {spec.name for spec in ctx.registry.list_specs(risk=READ)}
        tools = [t for t in ctx.registry.local_tools() if t.name in read_names]
        bound = (self.llm or get_llm()).bind_tools(tools)
        messages = list(ctx.messages)
        ctx.trajectory.record_node("native_plan", ctx.trace_id, "native", {"tools": len(tools)})

        while ctx.budget.allow_step():
            reply = await bound.ainvoke(messages)
            if not getattr(reply, "tool_calls", None):
                content = reply.content if isinstance(reply.content, str) else str(reply.content or "")
                emit_token(ctx.events, content)
                ctx.budget.consume_tokens(len(content))
                ctx.trajectory.record_node("native_reflect", ctx.trace_id, "native", {"answer_len": len(content)})
                return content

            messages.append(reply)
            for tc in reply.tool_calls:
                name = tc.get("name", "")
                args = tc.get("args", {}) or {}
                tc_id = tc.get("id", "")
                key = f"native:{tc_id}"
                begin = time.perf_counter()
                emit_step(ctx.events, {
                    "type": "tool", "agent": "main_agent", "label": "调度主管",
                    "text": f"正在调用{name}", "status": "running", "tool": name, "key": key,
                })
                try:
                    result = await ctx.registry.invoke(name, args)
                    status = "done"
                except PermissionError as exc:
                    result = str(exc)
                    status = "error"
                emit_step(ctx.events, {
                    "type": "tool", "agent": "main_agent", "label": "调度主管",
                    "text": f"完成{name}" if status == "done" else f"拒绝{name}",
                    "status": status, "tool": name,
                    "result": _truncate(result),
                    "duration": round(time.perf_counter() - begin, 2),
                    "key": key,
                })
                messages.append(ToolMessage(content=result, tool_call_id=tc_id, name=name))
                ctx.budget.consume_tokens(len(result))
                ctx.trajectory.record_node("native_observe", ctx.trace_id, "native", {"tool": name, "status": status})

        msg = "Agent 步骤数超限，已终止本轮对话"
        emit_error(ctx.events, msg)
        raise RuntimeError(msg)
