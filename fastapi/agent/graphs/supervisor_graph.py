"""
主管 LangGraph StateGraph：TypedDict 状态 + 条件边 + 专家 subgraph + SQLite Checkpointer。

==================== 与旧 Supervisor 的关系 ====================
阶段 1 不推翻已验证的 Supervisor + 4 专家结构，而是把它纳入 LangGraph 状态机：
- 4 个专家仍由 create_agent 编译的 LangGraph 子图实现，经 make_subagent_tools 包装为
  主管工具，按职责隔离提示词与最小工具集合；
- 主管外层从“裸 astream 循环”升级为 StateGraph（plan / supervise / approval_gate /
  finalize 节点 + 条件边 + Checkpointer + interrupt/resume）；
- 所有步骤事件与 token 仍写入每轮独立的 asyncio.Queue，由路由层统一编码为 SSE，
  因此前端协议与既有 16 个工具零回归。

==================== 审批与人工确认打通 ====================
approval_gate 节点调用 LangGraph interrupt() 挂起，恢复时传入
Command(resume={"approved": True, "confirm_token": "..."})，节点内部再用
core.ai_confirm.validate_confirm_tokens 校验令牌归属与有效期。
这样「草稿 + 人工确认令牌」与 LangGraph interrupt()/resume 共用同一套确认逻辑，
不再维护两套审批状态机。

==================== 事件标准化 ====================
节点通过 events 队列推送两类事件：
- step：{"type": "step", "step": {...}}，step 内含可选 key 供 running/done 同号覆盖；
- token：{"type": "token", "agent": "main_agent", "content": "..."}。
消费者（routers/agent.py::stream_chat）按到达顺序统一编号并输出 SSE，
不感知执行引擎是 LangGraph 还是 NativeLoop。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from langchain_core.messages import AIMessageChunk, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from agent.agents import build_main_agent
from agent.context import AgentActor
from agent.graphs.state import AgentState
from agent.registry import AGENT_MAP, TOOL_LABELS
from core.ai_confirm import validate_confirm_tokens
from core.approval import TOKEN_CONSUMED, TOKEN_CANCELLED, approval_error_message, issue_draft_approval, mark_confirm_token
from core.database import SessionLocal


DRAFT_TOOLS = {"create_stock_in_draft", "create_stock_out_draft"}


def _truncate(text: str, limit: int = 50) -> str:
    """把工具结果压成时间线摘要（换行替换空格，超长截断）。"""
    flat = str(text).replace("\n", " ").strip()
    return flat[:limit] + "..." if len(flat) > limit else flat


def _emit_step(events: asyncio.Queue | None, step: dict) -> None:
    """推送标准化步骤事件；events 为空时只记录、不阻塞调用方。"""
    if events is not None:
        events.put_nowait({"type": "step", "step": step})


def _emit_token(events: asyncio.Queue | None, content: str) -> None:
    if events is not None and content:
        events.put_nowait({"type": "token", "agent": "main_agent", "content": content})


def build_supervisor_graph(
    events: asyncio.Queue | None = None,
    *,
    actor: AgentActor | None = None,
    checkpointer: Any = None,
    main_agent_factory: Callable[[asyncio.Queue], Any] | None = None,
    context_engine: Any = None,
    budget: Any = None,
    trajectory: Any = None,
    trace_id: str = "",
    engine: str = "langgraph",
    require_approval: bool = False,
    skill: Any = None,
):
    """编译一轮请求的主管 StateGraph。

    参数：
    - events：本轮独立的 asyncio.Queue，节点实时推送 step/token 事件；
    - actor：服务端 JWT 身份（只用于审批令牌校验，不写入图状态）；
    - checkpointer：默认由调用方注入 SQLite Checkpointer，支持按 thread_id 断点恢复；
    - main_agent_factory：测试可注入假主管，避免依赖真实 LLM；
    - context_engine / budget / trajectory：阶段 2 Harness 共享组件，可选注入；
    - skill：可选的 SkillSpec（Skill 工程化层），注入主管提示词并记录轨迹；缺省零回归。
    """
    factory = main_agent_factory or build_main_agent
    started = time.perf_counter()

    async def plan(state: AgentState) -> dict:
        """上下文装配节点：经 ContextEngine 做历史预算与滚动摘要，决定是否先挂起人工审批。"""
        history = state.get("history") or []
        summary = context_engine.prepare(history) if context_engine is not None else ""
        if trajectory is not None:
            trajectory.record_node(
                "plan", trace_id, engine,
                {"skill": skill.name} if skill is not None else {},
            )
        # 草稿类写操作先审批再执行，避免“先建草稿再挂起”的倒挂流程
        approval_request = None
        if require_approval and actor is not None:
            with SessionLocal() as db:
                approval_request = issue_draft_approval(
                    db,
                    user_id=actor.user_id,
                    session_id=state.get("session_id") or actor.session_id or "",
                    capability="in_order_draft",
                    question=state.get("question", ""),
                    payload={"question": state.get("question", ""), "capability": "in_order_draft"},
                    summary=state.get("question", ""),
                )
        return {
            "route": "approval_gate" if require_approval else "supervise",
            "context_summary": summary,
            "approval_request": approval_request,
            "iteration": 1,
        }

    async def supervise(state: AgentState) -> dict:
        """主管节点：运行 Supervisor + 专家子图，把外层 dispatch/token 与专家内部事件合并入队。"""
        try:
            if skill is not None:
                try:
                    main_agent = factory(events, question=state.get("question") or "", skill=skill)
                except TypeError:  # 兼容未接收 skill 的旧工厂 / 测试替身
                    main_agent = None
            else:
                main_agent = None
            if main_agent is None:
                try:
                    main_agent = factory(events, question=state.get("question") or "")
                except TypeError:  # 兼容测试中注入的单参数假主管工厂
                    main_agent = factory(events)
        except TypeError:  # 极端兼容：工厂签名不接受 events 关键字形式
            main_agent = factory(events)
        history = state.get("history") or [{"role": "user", "content": state.get("question", "")}]
        answer_parts: list[str] = []
        dispatch: dict[str, tuple[float, str]] = {}  # tool_call_id -> (开始时间, 专家名)
        draft_invoked = False
        steps: list[dict] = []

        def _step_budget_exhausted() -> bool:
            """按“主管 LLM 轮次 / 专家分派次数”计步；流式 token chunk 不计步。"""
            if budget is None:
                return False
            if budget.allow_step():
                return False
            _emit_step(events, {"type": "error", "agent": "main_agent", "status": "error",
                                "text": "Agent 步骤数超限，已终止本轮对话"})
            return True

        # 本次主管推理记为一步；后续每发起一次新的专家分派再记一步
        if _step_budget_exhausted():
            raise RuntimeError("Agent 步骤数超限，已终止本轮对话")

        async for item in main_agent.astream(
            {"messages": history}, stream_mode=["messages", "updates"]
        ):
            mode, data = item
            if mode != "messages":
                continue
            chunk, _ = data
            if isinstance(chunk, AIMessageChunk) and chunk.tool_call_chunks:
                for tc in chunk.tool_call_chunks:
                    tc_id, tc_name = tc.get("id"), tc.get("name")
                    if not (tc_id and tc_name and tc_name in AGENT_MAP and tc_id not in dispatch):
                        continue
                    if _step_budget_exhausted():
                        raise RuntimeError("Agent 步骤数超限，已终止本轮对话")
                    if tc_name in DRAFT_TOOLS:
                        draft_invoked = True
                    dispatch[tc_id] = (time.perf_counter(), tc_name)
                    step = {
                        "type": "dispatch", "agent": "main_agent", "label": "调度主管",
                        "text": f"分派任务给{AGENT_MAP[tc_name]['label']}", "status": "running",
                        "from": "main_agent", "to": tc_name,
                        "key": f"dispatch:{tc_id}",  # 与下方 done 同键, 消费端复用同一 seq
                    }
                    steps.append(step)
                    _emit_step(events, step)
            elif isinstance(chunk, ToolMessage):
                info = dispatch.pop(chunk.tool_call_id, None)
                if info:
                    begin, to = info
                    step = {
                        "type": "dispatch", "agent": "main_agent", "label": "调度主管",
                        "text": f"{AGENT_MAP[to]['label']}已回交结果", "status": "done",
                        "from": "main_agent", "to": to,
                        "result": _truncate(chunk.content),
                        "duration": round(time.perf_counter() - begin, 2),
                        "key": f"dispatch:{chunk.tool_call_id}",
                    }
                    steps.append(step)
                    _emit_step(events, step)
            elif isinstance(chunk, AIMessageChunk) and isinstance(chunk.content, str) and chunk.content:
                answer_parts.append(chunk.content)
                _emit_token(events, chunk.content)
                if budget is not None:
                    budget.consume_tokens(len(chunk.content))

        answer = "".join(answer_parts)
        if trajectory is not None:
            trajectory.record_node("supervise", trace_id, engine, {"draft_invoked": draft_invoked})
        return {
            "answer": answer,
            "steps": steps,
            "needs_approval": False,
        }

    async def approval_gate(state: AgentState) -> dict:
        """人工确认节点：interrupt() 挂起并下发确认请求；resume 后按决策与令牌放行/取消。"""
        request = state.get("approval_request") or {
            "type": "draft_confirmation",
            "question": state.get("question", ""),
            "capability": "in_order_draft",
        }
        decision = interrupt(request)
        approved = bool(isinstance(decision, dict) and decision.get("approved"))
        token = decision.get("confirm_token") if isinstance(decision, dict) else None
        capability = request.get("capability", "in_order_draft")
        reason = ""
        # 默认拒绝：缺少服务端身份或确认令牌一律不放行，令牌由 ai_confirm 统一校验
        if approved:
            if actor is None or not token:
                approved = False
                reason = "缺少服务端身份或确认令牌"
            elif not validate_confirm_tokens(actor.user_id, [token], capability=capability):
                approved = False
                with SessionLocal() as db:
                    reason = approval_error_message(db, token, actor.user_id)
            else:
                with SessionLocal() as db:
                    ok_mark = mark_confirm_token(db, token, actor.user_id, TOKEN_CONSUMED)
                if not ok_mark:
                    approved = False
                    with SessionLocal() as db:
                        reason = approval_error_message(db, token, actor.user_id)
                else:
                    # 令牌已核销；草稿工具 guard 仍需前端在 confirmations 中携带同一令牌，
                    # 由 routers/agent.py 构造 confirmed=True 的 Actor，避免仅靠 resume 绕过校验。
                    pass
        else:
            reason = "用户已取消草稿操作" if decision is not None else "确认请求已拒绝"
            if token and actor is not None:
                with SessionLocal() as db:
                    mark_confirm_token(db, token, actor.user_id, TOKEN_CANCELLED)

        text = "人工确认通过，允许继续" if approved else reason
        step = {
            "type": "approval", "agent": "main_agent", "label": "调度主管",
            "text": text, "status": "done" if approved else "error",
            "duration": round(time.perf_counter() - started, 2),
            "key": "approval:main_agent",
        }
        _emit_step(events, step)
        if trajectory is not None:
            trajectory.record_node("approval_gate", trace_id, engine, {"approved": approved, "reason": reason})
        return {
            "approval_result": {**(decision or {}), "approved": approved, "reason": reason},
            "approval_status": "approved" if approved else "cancelled",
            "answer": "" if approved else f"{text}，未创建任何单据。",
            "needs_approval": False,
        }

    async def finalize(state: AgentState) -> dict:
        """汇总节点：输出统一 summary 步骤并记录轨迹。"""
        if state.get("approval_status") == "cancelled" and state.get("answer"):
            _emit_token(events, state["answer"])
        step = {
            "type": "summary", "agent": "main_agent", "label": "调度主管",
            "text": "主管整合最终答复", "status": "done",
            "duration": round(time.perf_counter() - started, 2),
        }
        _emit_step(events, step)
        if trajectory is not None:
            trajectory.record_node("finalize", trace_id, engine, {"answer_len": len(state.get("answer", ""))})
        return {"route": "end"}

    graph = StateGraph(AgentState)
    graph.add_node("plan", plan)
    graph.add_node("supervise", supervise)
    graph.add_node("approval_gate", approval_gate)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges(
        "plan",
        lambda state: state.get("route", "supervise"),
        {"approval_gate": "approval_gate", "supervise": "supervise"},
    )
    graph.add_conditional_edges(
        "approval_gate",
        lambda state: "supervise" if state.get("approval_status") == "approved" else "finalize",
        {"supervise": "supervise", "finalize": "finalize"},
    )
    graph.add_edge("supervise", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer)


__all__ = ["AgentState", "build_supervisor_graph", "DRAFT_TOOLS", "TOOL_LABELS"]
