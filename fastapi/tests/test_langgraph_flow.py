"""阶段 1：LangGraph StateGraph、SQLite Checkpointer 与 interrupt/resume 审批测试。"""

import asyncio
from uuid import uuid4

from langchain_core.messages import AIMessageChunk, ToolMessage
from langgraph.types import Command

from agent.context import AgentActor
from agent.graphs import build_supervisor_graph, checkpoint_session
from core.ai_confirm import issue_confirm_token
from core.database import SessionLocal


class FakeMainAgent:
    """无 LLM 依赖的主管替身：产出与真实主管一致的 stream_mode=['messages', 'updates'] 分片。"""

    def __init__(self, events, draft_tool=False):
        self.events = events
        self.draft_tool = draft_tool

    async def astream(self, _inp, stream_mode=None):
        tool_name = "create_stock_in_draft" if self.draft_tool else "inventory_agent"
        yield ("messages", (AIMessageChunk(content="", tool_call_chunks=[
            {"id": "tc-1", "name": tool_name, "args": ""}
        ]), {}))
        yield ("messages", (ToolMessage(content="库存充足", tool_call_id="tc-1", name=tool_name), {}))
        yield ("messages", (AIMessageChunk(content="库存充足，无需补货。"), {}))


def _drain(events):
    items = []
    while not events.empty():
        items.append(events.get_nowait())
    return items


def test_supervisor_graph_emits_standardized_events():
    """StateGraph 节点产出统一 step/token 事件，dispatch running/done 共享 key。"""
    events = asyncio.Queue()

    async def _run():
        async with checkpoint_session() as saver:
            graph = build_supervisor_graph(
                events, main_agent_factory=lambda q: FakeMainAgent(q), checkpointer=saver
            )
            return await graph.ainvoke(
                {"question": "查库存", "history": [{"role": "user", "content": "查库存"}]},
                {"configurable": {"thread_id": f"graph-{uuid4().hex[:12]}"}},
            )

    out = asyncio.run(_run())
    emitted = _drain(events)
    steps = [e["step"] for e in emitted if e["type"] == "step"]
    tokens = [e for e in emitted if e["type"] == "token"]

    assert out["answer"] == "库存充足，无需补货。"
    assert out["route"] == "end"
    assert [s["type"] for s in steps] == ["dispatch", "dispatch", "summary"]
    assert steps[0]["key"] == steps[1]["key"] == "dispatch:tc-1"
    assert steps[0]["status"] == "running" and steps[1]["status"] == "done"
    assert "".join(t["content"] for t in tokens) == "库存充足，无需补货。"


def test_checkpointer_persists_thread_state():
    """SQLite Checkpointer 按 thread_id 持久化图状态，跨连接可见。"""
    thread_id = f"thread-{uuid4().hex[:12]}"

    async def _run():
        async with checkpoint_session() as saver:
            graph = build_supervisor_graph(
                asyncio.Queue(), main_agent_factory=lambda q: FakeMainAgent(q), checkpointer=saver
            )
            await graph.ainvoke(
                {"question": "查库存", "history": [{"role": "user", "content": "查库存"}]},
                {"configurable": {"thread_id": thread_id}},
            )
        async with checkpoint_session() as saver:
            return await saver.aget_tuple({"configurable": {"thread_id": thread_id}})

    snapshot = asyncio.run(_run())
    assert snapshot is not None
    assert snapshot.checkpoint["channel_values"].get("answer") == "库存充足，无需补货。"


def test_approval_interrupt_resume_with_confirm_token():
    """草稿审批经 interrupt() 挂起，resume 后由 ai_confirm 令牌校验放行/拒绝。"""
    session_id = f"approval-{uuid4().hex[:12]}"
    with SessionLocal() as db:
        good_token = issue_confirm_token(db, 1, session_id, "in_order_draft", {"qty": 1}, 0.9)
    bad_token = "invalid-confirm-token-0000000000000000"

    async def _run(token):
        events = asyncio.Queue()
        config = {"configurable": {"thread_id": f"approval-thread-{uuid4().hex[:12]}"}}
        async with checkpoint_session() as saver:
            graph = build_supervisor_graph(
                events,
                main_agent_factory=lambda q: FakeMainAgent(q),
                checkpointer=saver,
                actor=AgentActor(1, "admin", "admin", session_id),
                require_approval=True,
            )
            first = await graph.ainvoke(
                {"question": "建入库草稿", "history": [{"role": "user", "content": "建入库草稿"}]},
                config,
            )
            assert "__interrupt__" in first, "草稿写操作应触发人工审批挂起"
            assert first["__interrupt__"][0].value["type"] == "draft_confirmation"
        # 关闭上一个 Checkpointer 连接后重新打开，验证跨连接断点恢复
        async with checkpoint_session() as saver:
            graph = build_supervisor_graph(
                events,
                main_agent_factory=lambda q: FakeMainAgent(q),
                checkpointer=saver,
                actor=AgentActor(1, "admin", "admin", session_id),
                require_approval=True,
            )
            resumed = await graph.ainvoke(
                Command(resume={"approved": True, "confirm_token": token}), config
            )
        return resumed, _drain(events)

    approved, emitted_ok = asyncio.run(_run(good_token))
    assert approved["approval_result"]["approved"] is True
    assert any(e.get("step", {}).get("type") == "approval" and e["step"]["status"] == "done"
               for e in emitted_ok)

    denied, emitted_bad = asyncio.run(_run(bad_token))
    assert denied["approval_result"]["approved"] is False
    assert any(e.get("step", {}).get("type") == "approval" and e["step"]["status"] == "error"
               for e in emitted_bad)
