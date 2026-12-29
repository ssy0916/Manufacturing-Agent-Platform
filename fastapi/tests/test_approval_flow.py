"""草稿人工确认弹窗闭环的服务端验收：触发/展示/确认/取消/状态同步/异常提示。"""

import asyncio
import json
from datetime import datetime, timedelta
from uuid import uuid4

from langchain_core.messages import AIMessageChunk, ToolMessage
from sqlalchemy import text

from agent.context import AgentActor, reset_agent_context, set_agent_context
from agent.harness import HarnessRuntime, RuntimeDispatcher, LANGGRAPH
from agent.harness.engines import LangGraphEngine
from core.approval import approval_error_message, mark_confirm_token, TOKEN_CANCELLED, TOKEN_CONSUMED
from core.database import SessionLocal
from routers.agent import stream_chat


class FakeMainAgent:
    """无 LLM 依赖的主管替身：产出与真实主管一致的分片。"""

    def __init__(self, events, draft_tool=False):
        self.events = events
        self.draft_tool = draft_tool

    async def astream(self, _inp, stream_mode=None):
        tool_name = "create_stock_in_draft" if self.draft_tool else "inventory_agent"
        yield ("messages", (AIMessageChunk(content="", tool_call_chunks=[
            {"id": "tc-1", "name": tool_name, "args": ""}
        ]), {}))
        yield ("messages", (ToolMessage(content="草稿已创建", tool_call_id="tc-1", name=tool_name), {}))
        yield ("messages", (AIMessageChunk(content="已按确认结果处理。"), {}))


def _runtime():
    return HarnessRuntime(dispatcher=RuntimeDispatcher({LANGGRAPH: LangGraphEngine()}))


def _frames_to_events(frames):
    out = []
    for frame in frames:
        lines = frame.strip().split("\n")
        out.append((lines[0].split(": ", 1)[1], json.loads(lines[1].split(": ", 1)[1])))
    return out


def _collect(monkeypatch, session_id, question, actor, *, require_approval=False, resume=None, runtime=None, draft_tool=False):
    monkeypatch.setattr(
        "agent.graphs.supervisor_graph.build_main_agent",
        lambda q: FakeMainAgent(q, draft_tool=draft_tool),
    )
    monkeypatch.setattr("routers.agent.get_harness_runtime", lambda: runtime or _runtime())

    async def _run():
        frames = []
        async for frame in stream_chat(
            session_id, [{"role": "user", "content": question}], actor,
            mode=LANGGRAPH, require_approval=require_approval, resume=resume,
        ):
            frames.append(frame)
        return frames

    return _frames_to_events(asyncio.run(_run()))


def test_approval_trigger_and_display_frame(monkeypatch):
    """触发草稿意图时下发 approval 帧，携带服务端令牌、摘要与等待态步骤。"""
    session = f"approval-trigger-{uuid4().hex[:10]}"
    actor = AgentActor(1, "admin", "admin", session)
    ctx = set_agent_context(actor)
    runtime = _runtime()
    try:
        events = _collect(monkeypatch, session, "帮我创建一张入库草稿", actor,
                          require_approval=True, runtime=runtime)
    finally:
        reset_agent_context(ctx)
    approvals = [p for e, p in events if e == "approval"]
    assert len(approvals) == 1
    payload = approvals[0]["approval"]
    assert payload["type"] == "draft_confirmation"
    assert len(payload["confirmToken"]) >= 16
    assert payload["capability"] == "in_order_draft"
    assert payload["expiresAt"]
    assert payload["riskHint"]
    assert approvals[0]["step"]["status"] == "waiting_approval"
    assert "done" in [e for e, _ in events]
    with SessionLocal() as db:
        row = db.execute(text(
            "SELECT status FROM ai_confirmation WHERE confirm_token = :t"
        ), {"t": payload["confirmToken"]}).fetchone()
        assert row is not None and row[0] == 0


def test_approval_confirm_and_cancel_state_sync(monkeypatch):
    """确认与取消均恢复同一断点，令牌状态与时间线 approval 步骤正确同步。"""
    for approved in (True, False):
        session = f"approval-decision-{uuid4().hex[:10]}"
        actor = AgentActor(1, "admin", "admin", session)
        ctx = set_agent_context(actor)
        runtime = _runtime()
        try:
            first = _collect(monkeypatch, session, "帮我创建一张入库草稿", actor,
                             require_approval=True, runtime=runtime)
            token = [p for e, p in first if e == "approval"][0]["approval"]["confirmToken"]
            actor_confirmed = AgentActor(1, "admin", "admin", session, confirmed=approved)
            second = _collect(
                monkeypatch, session, "确认创建草稿" if approved else "取消草稿操作", actor_confirmed,
                runtime=runtime, draft_tool=approved,
                resume={"approved": approved, "confirm_token": token},
            )
        finally:
            reset_agent_context(ctx)
        steps = [p for e, p in second if e == "step" and p["type"] == "approval"]
        assert len(steps) == 1
        assert steps[0]["status"] == ("done" if approved else "error")
        assert steps[0]["key"] == "approval:main_agent"
        assert not any(e == "approval" for e, _ in second), "恢复轮次不应再弹出确认框"
        with SessionLocal() as db:
            status = db.execute(text(
                "SELECT status FROM ai_confirmation WHERE confirm_token = :t"
            ), {"t": token}).scalar()
        assert status == (TOKEN_CONSUMED if approved else TOKEN_CANCELLED)
        if not approved:
            assert any("取消" in p["content"] for e, p in second if e == "token")
        else:
            assert any("确认" in p["text"] for e, p in second if e == "step" and p["type"] == "approval")


def test_approval_expired_and_foreign_token_error_messages(monkeypatch):
    """过期令牌恢复时被拒绝并给出可读异常提示；他人令牌不可操作。"""
    session = f"approval-err-{uuid4().hex[:10]}"
    actor = AgentActor(1, "admin", "admin", session)
    ctx = set_agent_context(actor)
    runtime = _runtime()
    try:
        first = _collect(monkeypatch, session, "帮我创建一张入库草稿", actor,
                         require_approval=True, runtime=runtime)
        token = [p for e, p in first if e == "approval"][0]["approval"]["confirmToken"]
        with SessionLocal() as db:
            db.execute(text(
                "UPDATE ai_confirmation SET expires_at = :e WHERE confirm_token = :t"
            ), {"e": datetime.now() - timedelta(minutes=1), "t": token})
            db.commit()
            assert "已过期" in approval_error_message(db, token, 1)
            assert "不属于当前登录用户" in approval_error_message(db, token, 999)
            assert mark_confirm_token(db, token, 999, TOKEN_CANCELLED) is False
        events = _collect(monkeypatch, session, "确认创建草稿", actor, runtime=runtime,
                          resume={"approved": True, "confirm_token": token})
    finally:
        reset_agent_context(ctx)
    steps = [p for e, p in events if e == "step" and p["type"] == "approval"]
    assert steps and steps[0]["status"] == "error"
    assert "已过期" in steps[0]["text"]
